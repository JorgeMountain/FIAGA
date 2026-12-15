"""Recuperación RA de FIAGA V2. Índice por ámbito y apoyo independiente por escrito."""

import re
import threading
from collections import Counter, deque
from copy import copy
from dataclasses import dataclass
from itertools import cycle, islice
from math import lcm

import faiss
import numpy as np

from .ra_editions import EditionIndex
from .ra_references import ReferenceIndex
from .ra_titles import query_text as query_text
from .source_ra_lexical import BM25, tokenize
from .source_ra_passages import PassageIndex

_TURNS = "NPENPNDHNPENPNDNNPENPNHP"
_REFILL = "NPNEDH"
_DEPTH = 48
_WRITTEN_SCORE_BYTES = 24 * 1024**2
_RRF_BASE = lcm(*range(61, 61 + _DEPTH))
_worker = threading.local()


def _init_faiss_worker():
    # Algunos runtimes de Windows comparten el límite entre trabajadores.
    # Escribir siempre el mismo valor y nunca restaurarlo sobre otra búsqueda.
    # En runtimes con estado por hilo cada trabajador debe inicializarse.
    if not getattr(_worker, "configured", False):
        faiss.omp_set_num_threads(1)
        _worker.configured = True


def channel(row):
    """La función de búsqueda jamás modifica categoría, vigencia o usos permitidos."""
    category = row["category"]
    if row.get("case_id") or category == "case_evidence":
        return "E"
    if category in ("institutional_norm", "national_norm"):
        return "N"
    if category == "historical_attachment":
        title = (row.get("title") or "").strip().casefold()
        if (row.get("collection_id") or "").endswith("-archivo-actas") or re.match(
            r"actas?\b", title
        ):
            return "D"
        if re.match(r"resoluci[oó]n(?:es)?\b", title) or re.fullmatch(
            r"serie\s+\d+", (row.get("historical_group") or "").strip(), re.I
        ):
            return "P"
    return "H"


def _prefix(scores, rows):
    values = scores[rows]
    if len(rows) > _DEPTH:
        threshold = np.partition(values, -_DEPTH)[-_DEPTH]
        better = np.flatnonzero(values > threshold)
        tied = np.flatnonzero(values == threshold)[: _DEPTH - len(better)]
        rows = rows[np.concatenate((better, tied))]
    return sorted((int(i) for i in rows if scores[i] > 0), key=lambda i: (-scores[i], i))


def _row_dtype(row_count):
    # Se almacena un desplazamiento de base cero. La API nativa de FAISS
    # sigue recibiendo índices int64 al evaluar un subconjunto.
    return np.int32 if row_count <= 2**31 else np.int64


def dense_bytes(row_count, vector_bytes, prepared=None):
    """Vectores y posiciones retenidos por los canales de la proyección."""
    count = row_count if prepared is None else prepared
    return count * (vector_bytes + np.dtype(_row_dtype(row_count)).itemsize)


class _Dense:
    def __init__(self, rows, matrix, selected):
        self.rows = rows
        self.index = faiss.IndexFlatIP(matrix.shape[1])
        for start in range(0, len(selected), 8192):
            self.index.add(matrix[selected[start : start + 8192]])

    def nearest(self, q):
        n = len(self.rows)
        k = min(n, _DEPTH + 1)
        while True:
            distances, indices = self.index.search(q, k)
            if k == n or distances[0, _DEPTH - 1] > distances[0, -1]:
                break
            # FAISS puede cortar un empate en cualquier posición del grupo.
            k = min(n, 2 * k)
        candidates = zip(distances[0].tolist(), self.rows[indices[0]].tolist())
        return [i for _, i in sorted(candidates, key=lambda pair: (-pair[0], pair[1]))[:_DEPTH]]

    def subset(self, q, rows):
        indices = np.searchsorted(self.rows, rows).astype(np.int64)
        present = self.rows[indices.clip(max=len(self.rows) - 1)] == rows
        ids = indices[present]
        scores = np.empty(len(ids), dtype=np.float32)
        if len(ids):
            self.index.compute_distance_subset(
                1, faiss.swig_ptr(q), len(ids), faiss.swig_ptr(scores), faiss.swig_ptr(ids)
            )
        return present, scores


def _fuse(lexical, dense):
    # Una contribución por lista. Orden de empates exacto antes de redondear.
    rrf = Counter()
    for rows in (lexical, dense):
        for rank, i in enumerate(rows, 1):
            rrf[i] += _RRF_BASE // (60 + rank)
    return sorted(rrf, key=lambda i: (-rrf[i], i))


def _allocate(groups):
    queues = {k: deque(rows) for k, rows in groups.items()}
    refill = cycle(_REFILL)
    result = []
    for turn in _TURNS:
        key = (
            turn
            if queues.get(turn)
            else next((k for k in islice(refill, len(_REFILL)) if queues.get(k)), None)
        )
        if key is None:
            break
        result.append((key, queues[key].popleft()))
    return result


def _ranks(values):
    # Las puntuaciones empatadas reciben el rango del primer elemento del grupo.
    return 40.0 / (40 + np.searchsorted(np.sort(-values), -values))


def _rerank(original, bonuses, lexical, dense, query, protected, limit):
    rows = np.asarray(original, dtype=np.int64)
    rows = np.union1d(rows, bonuses[0]) if bonuses else np.sort(rows)
    bm = lexical[rows]
    scores = 0.25 * _ranks(bm) * (bm > 0)
    if dense is not None and query is not None:
        present, values = dense.subset(query, rows)
        scores[present] += 0.30 * _ranks(values)
    if bonuses:
        ids, values = bonuses
        scores[np.searchsorted(rows, ids)] += values
    chosen = original[:protected]
    fixed = set(chosen)
    for j in np.argsort(-scores, kind="stable"):
        if len(chosen) == limit:
            break
        i = int(rows[j])
        if i not in fixed:
            chosen.append(i)
    return chosen


@dataclass(frozen=True)
class _Written:
    owner: object
    queries: dict
    support: np.ndarray
    scores: dict[str, np.ndarray]


class RAIndex:
    """Filas canónicas autorizadas y agrupadas por fuente, con vectores completos o parciales."""

    def __init__(self, rows, vectors=None, *, prepared_terms=None, positions=None, previous=None):
        self.rows = rows
        self._identity = object()
        self.references = ReferenceIndex(rows)
        # Guardar referencias a las cadenas inmutables. Comparar con los diccionarios
        # vivos no detectaría una corrección realizada en la propia fila original.
        self._titles = tuple(row.get("title", "") for row in rows)
        self._quotes = tuple(row["quote"] for row in rows)
        channels = [channel(row) for row in rows]
        reuse = self._reuse(previous) if previous is not None else None
        if reuse is None or not np.any(reuse >= 0):
            self.lexical = BM25(rows, prepared_terms)
            self.passages = PassageIndex(rows, channels)
        else:
            self.lexical = BM25(
                rows, prepared_terms, previous=previous.lexical, reuse=reuse
            )
            self.passages = PassageIndex(rows, channels, previous=previous.passages, reuse=reuse)
        self.editions = EditionIndex(rows, lexical=self.lexical)
        labels = np.asarray(channels, dtype="U1")
        self.groups = {k: np.flatnonzero(labels == k) for k in "NEPDH"}
        self.dense = {}
        self.dimension = None
        self.labels = labels
        if vectors is not None:
            self._add_vectors(positions, vectors)

    def _reuse(self, previous):
        # Correspondencia uno a uno. Las variantes de ámbito (canal, exclusión
        # del original, permiso o versión) se obtienen siempre del nuevo conjunto.
        old = {row.get("chunk_id", i): i for i, row in enumerate(previous.rows)}
        reuse = np.full(len(self.rows), -1, dtype=np.int32)
        for i, row in enumerate(self.rows):
            j = old.pop(row.get("chunk_id", i), None)
            if (
                j is not None
                and self._titles[i] == previous._titles[j]
                and self._quotes[i] == previous._quotes[j]
            ):
                reuse[i] = j
        return reuse

    def with_vectors(self, positions, vectors):
        """Compartir solo las estructuras de texto. FAISS siempre usa las filas de esta sesión."""
        result = copy(self)
        result.dense = {}
        result._add_vectors(positions, vectors)
        return result

    def _add_vectors(self, positions, vectors):
        matrix = np.asarray(vectors, dtype=np.float32)
        ids = np.arange(len(self.rows)) if positions is None else np.asarray(positions)
        if (
            matrix.ndim != 2
            or not matrix.shape[1]
            or ids.shape != (len(matrix),)
            or ids.dtype.kind not in "iu"
            or np.any(ids < 0)
            or np.any(ids >= len(self.rows))
            or np.any(ids[1:] <= ids[:-1])
        ):
            raise ValueError("Índice vectorial incompatible con los pasajes autorizados.")
        self.dimension = matrix.shape[1]
        for start in range(0, len(matrix), 8192):
            norms = np.linalg.norm(matrix[start : start + 8192], axis=1)
            if not np.allclose(norms, 1.0, atol=2.0e-6):
                raise ValueError("Vectores sin normalizar.")
        for k in self.groups:
            selected = np.flatnonzero(self.labels[ids] == k)
            if len(selected):
                # Limitar la copia transitoria aun cuando predomine un solo canal.
                offsets = ids[selected].astype(_row_dtype(len(self.rows)), copy=False)
                self.dense[k] = _Dense(offsets, matrix, selected)

    def prepare(self, texts, *, descriptions=None):
        texts = tuple(texts)
        if descriptions is None:
            descriptions = [t.partition("\n")[2] or t for t in texts]
        queries = {}
        for text, description in zip(texts, descriptions, strict=True):
            description = description.strip() or text
            if not text or not text.endswith(description):
                raise ValueError("La consulta no conserva la descripción de la solicitud.")
            title = text[: -len(description)].strip()
            queries[text] = (Counter(tokenize(text)), title, description)
        # La selección necesita el mismo BM25 que el apoyo del escrito. Guardar
        # solo en esta sesión, antes de repartir el trabajo entre los lectores.
        scores = {}

        def values():
            remaining = _WRITTEN_SCORE_BYTES
            for text in texts:
                if text in scores:
                    yield scores[text]
                    continue
                value = self.lexical.score(queries[text][0])
                if value.nbytes <= remaining:
                    value.flags.writeable = False
                    scores[text] = value
                    remaining -= value.nbytes
                yield value

        support = self.passages.written_support(values())
        return _Written(self._identity, queries, support, scores)

    def search(self, text, prepared, vector=None):
        if prepared.owner is not self._identity or text not in prepared.queries:
            raise ValueError("La consulta no corresponde al escrito o al índice autorizado.")
        words, title, description = prepared.queries[text]
        query = None
        if vector is not None and self.dense:
            query = np.ascontiguousarray(vector, dtype=np.float32).reshape(1, -1)
            if query.shape[1] != self.dimension or not np.isclose(np.linalg.norm(query), 1.0):
                raise ValueError("Vector de consulta inválido.")
            _init_faiss_worker()
        lexical = prepared.scores.get(text)
        if lexical is None:
            lexical = self.lexical.score(words)
        return self._select(lexical, title, description, prepared.support, query)

    def _select(self, lexical, title, description, support, query):
        groups = {}
        for k, rows in self.groups.items():
            dense = self.dense[k].nearest(query) if k in self.dense and query is not None else []
            groups[k] = _fuse(_prefix(lexical, rows), dense)
        baseline = _allocate(groups)
        protected = Counter(k for k, _ in baseline[:8])
        counts = Counter(k for k, _ in baseline)
        bonuses = self.passages.bonuses(title, description, support)
        for k in ("N", "P"):
            if counts[k]:
                groups[k] = _rerank(
                    groups[k],
                    bonuses.get(k),
                    lexical,
                    self.dense.get(k),
                    query,
                    protected[k],
                    counts[k],
                )
        # Se conserva el reparto original también con índices pequeños y cupos reasignados.
        queues = {k: deque(v) for k, v in groups.items()}
        return [
            {**self.rows[queues[k].popleft()], "retrieval_channel": f"ra_{k}"} for k, _ in baseline
        ]
