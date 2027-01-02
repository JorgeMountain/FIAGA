"""Embeddings locales de cada bloque, unidad normativa y fila del corpus unificado."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from threading import Lock

import numpy as np

_LOAD_LOCK = Lock()
# El carril vectorial ya se ejecuta en el grupo de carriles. Usar trabajadores
# de cálculo independientes y compartidos evita esperas circulares entre peticiones.
_WORKERS = 4
_VECTOR_POOL = ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="unified-dot")
_PARALLEL_MIN_ROWS = 65_536
REPO = "minishlab/potion-multilingual-128M"
REVISION = "73908c3438cf03b6a01bcb9611d62b23d0726f08"
ARTIFACTS = {
    "model.safetensors": "14b5eb39cb4ce5666da8ad1f3dc6be4346e9b2d601c073302fa0a31bf7943397",
    "tokenizer.json": "19f1909063da3cfe3bd83a782381f040dccea475f4816de11116444a73e1b6a1",
}
FORMAT = "fiaga-dense-v1"
DIM = 256
KEY_BYTES = 96
DB_NAMES = ("corpus_master", "corpus_text", "normativa_estructurada", "tabular_store")
LANES = ("documental", "normative", "tabular")
MODEL_KEY = f"{REPO}@{REVISION}:mean-l2:title-v1"


def _digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _stat(path):
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_size, st.st_mtime_ns)


def _stamp(folder):
    data = {}
    for name in DB_NAMES:
        path = folder / f"{name}.sqlite"
        wal = _stat(Path(str(path) + "-wal"))
        data[name] = [_stat(path), wal if wal and wal[0] else None]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _model_dir(cache_dir):
    if cache_dir is None:
        from .config import Settings

        cache_dir = Settings.load().data_dir / "semantic"
    return Path(cache_dir) / "models" / REVISION


def install_model(cache_dir):
    """Descarga explícita de pesos y vocabulario fijados. No carga código remoto."""
    import urllib.request

    folder = _model_dir(cache_dir)
    folder.mkdir(parents=True, exist_ok=True)
    for name, digest in ARTIFACTS.items():
        path = folder / name
        if path.is_file() and _digest(path) == digest:
            continue
        url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}"
        temp = folder / f"{name}.{uuid.uuid4().hex}.part"
        try:
            with urllib.request.urlopen(url, timeout=120) as response, temp.open("xb") as out:
                while chunk := response.read(1024 * 1024):
                    out.write(chunk)
            if _digest(temp) != digest:
                raise ValueError("El modelo descargado no corresponde a la versión de FIAGA.")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


class Encoder:
    """Model2Vec. Promedio de subpalabras sin símbolos especiales, normalizado en L2."""

    def __init__(self, cache_dir):
        from tokenizers import Tokenizer

        folder = _model_dir(cache_dir)
        if any(_digest(folder / name) != digest for name, digest in ARTIFACTS.items()):
            raise ValueError("La huella del modelo vectorial no coincide.")
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        # Este artefacto fijado tiene un único tensor F32. Mapearlo evita una
        # copia de 512 MB y no requiere cargar extensiones ni código del repositorio.
        weights = folder / "model.safetensors"
        with weights.open("rb") as f:
            length = int.from_bytes(f.read(8), "little")
            spec = json.loads(f.read(length))["embeddings"]
        shape = (self.tokenizer.get_vocab_size(), DIM)
        if spec != {"shape": list(shape), "dtype": "F32", "data_offsets": [0, 4 * shape[0] * DIM]}:
            raise ValueError("Formato del modelo vectorial incompatible.")
        self.table = np.memmap(weights, mode="r", offset=8 + length, dtype="<f4", shape=shape)

    def encode(self, texts):
        encodings = self.tokenizer.encode_batch_fast(texts, add_special_tokens=False)
        rows = [item.ids or [0] for item in encodings]
        lengths = np.fromiter(map(len, rows), dtype=np.int64, count=len(rows))
        tokens = np.fromiter(
            (token for row in rows for token in row), dtype=np.int32, count=int(lengths.sum())
        )
        values = np.add.reduceat(self.table[tokens], lengths.cumsum() - lengths, axis=0)
        values /= np.maximum(np.linalg.norm(values, axis=1, keepdims=True), 1e-12)
        return values


def _connect(folder, name):
    path = folder / f"{name}.sqlite"
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _documents(folder):
    with closing(_connect(folder, "corpus_master")) as conn:
        return {
            did: (sha, title or "")
            for did, sha, title in conn.execute("""
            SELECT d.doc_id,d.sha256,d.title FROM documents d
            WHERE d.lane IN ('documental','normative','tabular')
              AND d.extract_status IN ('ready','partial') AND d.is_latest=1
              AND d.catalog_validity!='superseded' AND d.sensitivity!='restricted_pii'
              AND EXISTS (SELECT 1 FROM document_locations l
                          JOIN collections c ON c.collection_id=l.collection_id
                          WHERE l.doc_id=d.doc_id AND l.is_active=1
                          AND c.default_sensitivity!='restricted_pii'
                          AND l.collection_id!='restringido-pii'
                          AND l.sensitivity_override!='restricted_pii')
        """)
        }


def _units(folder, lane):
    if lane == "documental":
        with closing(_connect(folder, "corpus_text")) as conn:
            yield from conn.execute(
                "SELECT doc_id,block_id,clean_text FROM document_blocks ORDER BY doc_id,seq"
            )
    elif lane == "normative" and (folder / "normativa_estructurada.sqlite").is_file():
        with closing(_connect(folder, "normativa_estructurada")) as conn:
            yield from conn.execute(
                "SELECT doc_id,unit_id,coalesce(nullif(search_text,''),clean_text) "
                "FROM norm_units ORDER BY doc_id,unit_id"
            )
    elif lane == "tabular" and (folder / "tabular_store.sqlite").is_file():
        with closing(_connect(folder, "tabular_store")) as conn:
            for sheet, did, idx, name in conn.execute(
                "SELECT sheet_id,doc_id,sheet_index,sheet_name FROM workbook_sheets "
                "ORDER BY doc_id,sheet_index"
            ):
                for number, body in conn.execute(
                    "SELECT excel_row_num,row_text FROM sheet_rows WHERE sheet_id=? "
                    "ORDER BY excel_row_num",
                    (sheet,),
                ):
                    yield did, f"{idx}:{number}", f"{name}\n{body}" if body and body.strip() else ""


def _encode_batch(encoder, texts):
    # Procesar también los bloques anormalmente extensos sin retener millones de
    # subpalabras en RAM. Se promedian los segmentos, sin descartar el final.
    if max(map(len, texts)) <= 12000:
        return encoder.encode(texts)
    result = []
    for text in texts:
        parts = [text[i : i + 12000] for i in range(0, len(text), 12000)]
        grouped = [encoder.encode(parts[i : i + 8]).sum(axis=0) for i in range(0, len(parts), 8)]
        vector = np.sum(grouped, axis=0)
        result.append(vector / max(1e-12, np.linalg.norm(vector)))
    return np.array(result, dtype="<f4")


def _embedding_input(title, body):
    return f"{title[:180]}\n{body}".strip()


class _Reuse:
    """Lee en orden la generación anterior y contrasta su índice con sus bases."""

    def __init__(self, folder, cache_dir):
        self.folder = Path(folder)
        self.cache_dir = cache_dir
        self.source = _current(self.folder, cache_dir)
        status, _, signature = self.source
        if status != "ready" or signature is None:
            raise ValueError("El índice anterior está incompleto o desactualizado.")
        model = _model_dir(cache_dir)
        if any(_digest(model / name) != digest for name, digest in ARTIFACTS.items()):
            raise ValueError("La huella del modelo vectorial no coincide.")
        # Revalidar los tres archivos aunque la búsqueda ya los haya abierto.
        self.matrix, self.keys, self.groups, _ = _read_maps(*signature[:4])
        self.docs = _documents(self.folder)
        self.reused = 0

    def validate(self):
        if _current(self.folder, self.cache_dir) != self.source:
            raise ValueError("Cambió el corpus o el índice anterior durante la reutilización.")

    def _previous(self, lane):
        groups = iter(g for g in self.groups if g[1] == lane)
        remaining = 0
        for did, key, body in _units(self.folder, lane):
            if did not in self.docs or not body or not body.strip():
                continue
            if not remaining:
                group = next(groups, None)
                if group is None:
                    raise ValueError("Faltan pasajes en el índice anterior.")
                owner, _, sha, offset, remaining = group
            encoded = str(key).encode("utf-8")
            if owner != did or sha != self.docs[did][0] or bytes(self.keys[offset]) != encoded:
                raise ValueError("El índice anterior no corresponde a los pasajes originales.")
            yield did, encoded, body, offset
            remaining -= 1
            offset += 1
        if remaining or next(groups, None) is not None:
            raise ValueError("Sobran pasajes en el índice anterior.")

    def begin(self, lane):
        self.lane = lane
        self.rows = self._previous(lane)
        self.row = next(self.rows, None)

    def end(self):
        # Completar también la validación de documentos eliminados o restringidos.
        for _ in self.rows:
            pass

    def _order(self, key):
        return tuple(map(int, key.split(b":"))) if self.lane == "tabular" else key

    def match(self, did, doc, encoded, text):
        # En los tres carriles se ordena por doc_id. Dentro de una tabla o una
        # norma también podemos resincronizar filas añadidas o eliminadas por clave.
        while self.row is not None:
            old_id, old_key, body, offset = self.row
            if old_id > did:
                return None
            if old_id == did:
                if old_key != encoded and self.lane != "documental":
                    if self._order(old_key) > self._order(encoded):
                        return None
                else:
                    self.row = next(self.rows, None)
                    if (
                        old_key == encoded
                        and self.docs[did] == doc
                        and _embedding_input(doc[1], body) == text
                    ):
                        return offset
                    return None
            self.row = next(self.rows, None)
        return None

    def batch(self, encoder, texts, offsets):
        reused = [i for i, offset in enumerate(offsets) if offset is not None]
        if not reused:
            return _encode_batch(encoder, texts)
        matrix = np.empty((len(texts), DIM), dtype="<f4")
        matrix[reused] = self.matrix[[offsets[i] for i in reused]]
        new = [i for i, offset in enumerate(offsets) if offset is None]
        if new:
            encoded = _encode_batch(encoder, [texts[i] for i in new])
            if encoded.shape != (len(new), DIM):
                raise ValueError("El codificador produjo un vector inválido.")
            matrix[new] = encoded
        self.reused += len(reused)
        return matrix


def build_index(corpus_dir, cache_dir=None, *, encoder=None, progress=None, reuse_from=None):
    folder = Path(corpus_dir)
    root = folder / "vector_index"
    start = time.monotonic()
    stamp = _stamp(folder)
    docs = _documents(folder)
    encoder = encoder or Encoder(cache_dir)
    reuse = _Reuse(reuse_from, cache_dir) if reuse_from is not None else None
    generation = uuid.uuid4().hex
    work = root / generation
    work.mkdir(parents=True, exist_ok=False)
    groups = []
    skipped = Counter()
    counts = Counter()
    total = 0
    with (work / "vectors.f32").open("xb") as vectors, (work / "keys.bin").open("xb") as keys:
        for lane in LANES:
            batch = []
            offsets = []
            if reuse:
                reuse.begin(lane)
            chars = 0

            def flush():
                if not batch:
                    return
                matrix = (
                    reuse.batch(encoder, batch, offsets) if reuse else _encode_batch(encoder, batch)
                )
                if matrix.shape != (len(batch), DIM) or not np.isfinite(matrix).all():
                    raise ValueError("El codificador produjo un vector inválido.")
                matrix.astype("<f4", copy=False).tofile(vectors)
                batch.clear()
                offsets.clear()

            for did, key, body in _units(folder, lane):
                if did not in docs or not body or not body.strip():
                    skipped[lane] += 1
                    continue
                sha, title = docs[did]
                encoded = str(key).encode("utf-8")
                if not encoded or len(encoded) > KEY_BYTES or b"\x00" in encoded:
                    raise ValueError("Identificador de pasaje inválido.")
                if not groups or groups[-1][:2] != [did, lane]:
                    groups.append([did, lane, sha, total, 0])
                groups[-1][4] += 1
                keys.write(encoded.ljust(KEY_BYTES, b"\x00"))
                text = _embedding_input(title, body)
                if reuse:
                    offsets.append(reuse.match(did, docs[did], encoded, text))
                batch.append(text)
                chars += len(text)
                counts[lane] += 1
                total += 1
                if len(batch) >= 1024 or chars >= 220000:
                    flush()
                    chars = 0
                if progress and total % 10000 == 0:
                    progress(
                        dict(
                            lane=lane,
                            total=total,
                            seconds=round(time.monotonic() - start, 1),
                            **({"reused": reuse.reused} if reuse else {}),
                        )
                    )
            flush()
            if reuse:
                reuse.end()
            if progress:
                progress(
                    dict(
                        lane=lane,
                        total=total,
                        seconds=round(time.monotonic() - start, 1),
                        **({"reused": reuse.reused} if reuse else {}),
                    )
                )
    if not total:
        raise ValueError("El corpus no contiene pasajes elegibles.")
    meta = dict(
        format=FORMAT,
        model=MODEL_KEY,
        source=stamp,
        dimension=DIM,
        generation=generation,
        counts=dict(counts),
        skipped=dict(skipped),
        total=total,
        eligible_docs=len(docs),
        indexed_docs=len({g[0] for g in groups}),
        files={name: _digest(work / name) for name in ("vectors.f32", "keys.bin")},
        seconds=round(time.monotonic() - start, 2),
    )
    (work / "groups.json").write_text(json.dumps(groups, separators=(",", ":")), encoding="utf-8")
    meta["files"]["groups.json"] = _digest(work / "groups.json")
    if reuse:
        meta.update(reused=reuse.reused, encoded=total - reuse.reused)
    pointer = root / f"{generation}.json"
    pointer.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    if reuse:
        reuse.validate()
    if stamp != _stamp(folder):
        raise ValueError("El corpus cambió. Se conserva la generación publicada anteriormente.")
    os.replace(pointer, root / "current.json")
    return meta


_FILES = ("vectors.f32", "keys.bin", "groups.json")


def _map_guard(path, size):
    """Detectar escrituras con igual tamaño y fecha antes de reutilizar un mapa.

    En archivos grandes se leen solo los extremos. Esta señal de invalidación
    complementa el SHA-256 completo que exige _read_maps al abrir la generación.
    """
    edge = 64 * 1024
    if size <= 2 * edge:
        return _digest(path)
    with path.open("rb") as stream:
        first = stream.read(edge)
        stream.seek(-edge, os.SEEK_END)
        last = stream.read(edge)
    if len(first) != edge or len(last) != edge:
        raise ValueError("Lectura incompleta del índice.")
    return hashlib.sha256(first + last).hexdigest()


def _current(corpus_dir, cache_dir, *, for_read=True):
    root = Path(corpus_dir) / "vector_index"
    pointer = root / "current.json"
    if not pointer.is_file():
        return "missing", None, None
    info = json.loads(pointer.read_text(encoding="utf-8"))
    stamp = _stamp(Path(corpus_dir))
    if (
        info["format"] != FORMAT
        or info["dimension"] != DIM
        or info["model"] != MODEL_KEY
        or info["source"] != stamp
    ):
        return "stale", None, None
    if not re.fullmatch("[a-f0-9]{32}", info["generation"]):
        raise ValueError("Identificador de índice inválido.")
    folder = root / info["generation"]
    model_dir = _model_dir(cache_dir)
    models = tuple(_stat(model_dir / name) for name in ARTIFACTS)
    if not all(models):
        return "model_missing", None, None
    file_stats = tuple(_stat(folder / name) for name in _FILES)
    if not all(file_stats):
        return "incomplete", None, None
    sizes = info["total"]
    if sizes < 1 or file_stats[0][0] != sizes * DIM * 4 or file_stats[1][0] != sizes * KEY_BYTES:
        raise ValueError("Tamaño de índice incoherente.")
    if for_read:
        # Mantener la misma clave para _maps y _schema, sin cambiar la firma
        # persistente de los expedientes al actualizar el lector.
        file_stats = tuple(
            (*stat, _map_guard(folder / name, stat[0]))
            for name, stat in zip(_FILES, file_stats, strict=True)
        )
    signature = (
        folder,
        sizes,
        tuple(info["files"][n] for n in _FILES),
        file_stats,
        model_dir.parent.parent,
        models,
    )
    return "ready", info, signature


def index_signature(corpus_dir, cache_dir=None):
    """Marca económica para invalidar la caché de preparación al publicar un índice."""
    try:
        status, info, signature = _current(corpus_dir, cache_dir, for_read=False)
        if info is None:
            return {"status": status}
        return {
            "status": status,
            "model": MODEL_KEY,
            "generation": info["generation"],
            "fingerprint": hashlib.sha256(str(signature[1:]).encode()).hexdigest(),
            "total": info["total"],
        }
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        return {"status": "invalid"}


@lru_cache(maxsize=2)
def _encoder(cache_dir, models):
    return Encoder(cache_dir)


@lru_cache(maxsize=2)
def _maps(folder, total, digests, stats):
    return _read_maps(folder, total, digests, stats)


def _read_maps(folder, total, digests, stats):
    if tuple(_digest(folder / name) for name in _FILES) != digests:
        raise ValueError("La huella del índice no coincide.")
    groups = json.loads((folder / "groups.json").read_text(encoding="utf-8"))
    start = 0
    ends = []
    for did, lane, sha, offset, count in groups:
        if not did or lane not in LANES or offset != start or count < 1 or not sha:
            raise ValueError("Rangos de documentos inválidos.")
        start += count
        ends.append(start)
    if start != total:
        raise ValueError("El índice tiene pasajes sin documento.")
    return (
        np.memmap(folder / "vectors.f32", dtype="<f4", mode="r", shape=(total, DIM)),
        np.memmap(folder / "keys.bin", dtype=f"S{KEY_BYTES}", mode="r", shape=(total,)),
        groups,
        np.asarray(ends, dtype=np.int64),
    )


def _ranges(groups, allowed, lanes):
    start = end = None
    for did, lane, _, offset, count in groups:
        if lane not in lanes or did not in allowed:
            continue
        if end != offset:
            if start is not None:
                yield start, end
            start = offset
        end = offset + count
    if start is not None:
        yield start, end


def _score_parts(ranges, count):
    """Repartir solo filas autorizadas, incluso si hay huecos entre grupos."""
    capacity = (count + _WORKERS - 1) // _WORKERS
    remaining = capacity
    part = []
    for start, end in ranges:
        while start < end:
            stop = min(end, start + remaining)
            part.append((start, stop))
            remaining -= stop - start
            start = stop
            if not remaining:
                yield part
                part = []
                remaining = capacity
    if part:
        yield part


def _score_rows(matrix, vector, scores, ranges):
    for start, end in ranges:
        np.einsum("ij,j->i", matrix[start:end], vector, out=scores[start:end])


def _score_allowed(matrix, vector, scores, ranges, *, parallel):
    ranges = list(ranges)
    count = sum(end - start for start, end in ranges)
    if not parallel or count < _PARALLEL_MIN_ROWS:
        _score_rows(matrix, vector, scores, ranges)
    else:
        # Los intervalos de _ranges son disjuntos. No cambiar el producto ni
        # combinar sumas parciales de una fila. La selección sigue siendo global.
        tasks = []
        try:
            for part in _score_parts(ranges, count):
                tasks.append(_VECTOR_POOL.submit(_score_rows, matrix, vector, scores, part))
        finally:
            wait(tasks)
        for task in tasks:
            task.result()
    return count


def _best(scores, limit):
    """Orden estable incluso ante muchos pasajes idénticos en la frontera del top k."""
    if limit >= len(scores):
        chosen = np.arange(len(scores))
    else:
        threshold = np.partition(scores, len(scores) - limit)[-limit]
        if threshold <= 0:
            chosen = np.flatnonzero(scores > 0)
        else:
            higher = np.flatnonzero(scores > threshold)
            same = np.flatnonzero(scores == threshold)[: limit - len(higher)]
            chosen = np.concatenate((higher, same))
    return chosen[np.lexsort((chosen, -scores[chosen]))]


def _diverse_top(scores, groups, ends, limit):
    """El cupo se aplica antes del corte global, incluso con miles de filas idénticas."""
    starts = np.r_[0, ends[:-1]]
    maxima = np.maximum.reduceat(scores, starts)
    pool = []
    cap = max(3, limit // 8)
    # Un documento puede tener bloques y artículos. Buscar dos grupos por
    # documento evita perder el siguiente libro cuando se llena un cupo.
    for g in _best(maxima, 2 * limit):
        if maxima[g] <= 0:
            break
        start, end = starts[g], ends[g]
        for i in _best(scores[start:end], cap):
            if scores[start + i] <= 0:
                break
            pool.append((start + i, g))
    counts = Counter()
    returned = 0
    for i, g in sorted(pool, key=lambda item: (-scores[item[0]], item[0])):
        did = groups[g][0]
        if counts[did] < cap:
            counts[did] += 1
            yield i, groups[g]
            returned += 1
            if returned == limit:
                return


@lru_cache(maxsize=2)
def _schema(folder, signature):
    """Índice auxiliar de títulos de columna. Se comparte solo la representación."""
    _, keys, groups, _ = _maps(*signature[:4])
    offsets = {
        did: (start, start + count) for did, lane, _, start, count in groups if lane == "tabular"
    }
    if not offsets:
        return None
    labels = {}
    sheets = []
    positions = []
    with closing(_connect(folder, "tabular_store")) as conn:
        for did, sheet, name, n, columns in conn.execute(
            "SELECT doc_id,sheet_index,sheet_name,row_count,columns_json "
            "FROM workbook_sheets WHERE row_count>0 ORDER BY doc_id,sheet_index"
        ):
            if did not in offsets:
                continue
            start, stop = offsets[did]
            end = start + n
            prefix = f"{sheet}:".encode()
            # Si se omitieron filas vacías, mantener la vía normal por fila.
            if (
                end > stop
                or not bytes(keys[start]).startswith(prefix)
                or not bytes(keys[end - 1]).startswith(prefix)
            ):
                del offsets[did]
                continue
            offsets[did] = (end, stop)
            fields = dict.fromkeys(
                text.strip()[:300]
                for text in [name, *json.loads(columns)]
                if isinstance(text, str) and len(text.strip()) >= 4
            )
            if fields:
                first = len(positions)
                positions.extend(labels.setdefault(v, len(labels)) for v in fields)
                sheets.append((did, start, end, first, len(positions)))
    if not sheets:
        return None
    encoder = _encoder(*signature[4:])
    words = list(labels)
    field_vectors = np.vstack(
        [encoder.encode(words[i : i + 256]) for i in range(0, len(words), 256)]
    )
    return sheets, np.asarray(positions), field_vectors, words


def _route_sheets(schema, vector, scores, allowed_ids, limit):
    """Un encabezado pertinente puede quedar diluido en una fila de muchas columnas."""
    if not schema:
        return {}
    sheets, labels, matrix, words = schema
    mask = np.zeros(len(matrix), dtype=bool)
    visible = []
    for did, start, end, first, stop in sheets:
        if did in allowed_ids:
            mask[labels[first:stop]] = True
            visible.append((start, end, first, stop))
    if not visible:
        return {}
    similarities = np.zeros(len(matrix), dtype=np.float32)
    similarities[mask] = np.einsum("ij,j->i", matrix[mask], vector)
    per_column = similarities[labels]
    best = np.asarray([per_column[a:b].max() for _, _, a, b in visible])
    enhanced = {}
    for k in _best(best, 2 * limit):
        start, end = visible[k][:2]
        i = start + int(scores[start:end].argmax())
        if best[k] >= 0.35 and scores[i] > 0:
            # Conservar solo una fila representativa por hoja con esta bonificación.
            a, b = visible[k][2:]
            field = words[labels[a + int(per_column[a:b].argmax())]]
            enhanced[i] = (float(scores[i]), float(best[k]), field)
            scores[i] = max(scores[i], 0.4 * scores[i] + 0.6 * best[k])
    return enhanced


def preload_index(corpus_dir, cache_dir):
    """Verifica y abre los recursos compartidos sin consultar ningún expediente."""
    folder = Path(corpus_dir)
    status, _, signature = _current(folder, cache_dir)
    if signature is not None:
        with _LOAD_LOCK:
            _maps(*signature[:4])
            _encoder(*signature[4:])
            _schema(folder, signature)
        if _current(folder, cache_dir)[2] != signature:
            return "stale"
    return status


class CorpusVectorSearch:
    """Coseno exacto. Las matrices se comparten, los permisos son de cada consulta."""

    def __init__(self, corpus_dir, cache_dir=None, *, parallel=True):
        self.folder = Path(corpus_dir)
        self.cache_dir = cache_dir
        self.parallel = parallel
        self.diagnostics = {"status": "pending"}

    @property
    def available(self):
        self.diagnostics = index_signature(self.folder, self.cache_dir)
        return self.diagnostics["status"] == "ready"

    def search(self, query, *, allowed_ids, lanes=LANES, limit=32):
        started = time.monotonic()
        if not allowed_ids or not query.strip() or not lanes or limit <= 0:
            self.diagnostics = {"status": "empty_scope"}
            return []
        try:
            status, info, signature = _current(self.folder, self.cache_dir)
            self.diagnostics = {"status": status}
            if signature is None:
                return []
            # Varias peticiones pueden llegar juntas en frío. Validar y abrir los
            # archivos una sola vez, sin serializar la búsqueda ni compartir permisos.
            with _LOAD_LOCK:
                matrix, keys, groups, ends = _maps(*signature[:4])
                encoder = _encoder(*signature[4:])
            vector = _encode_batch(encoder, [query])[0]
            scores = np.zeros(len(matrix), dtype=np.float32)
            eligible = _score_allowed(
                matrix, vector, scores, _ranges(groups, allowed_ids, lanes), parallel=self.parallel
            )
            boosted = {}
            if "tabular" in lanes and eligible:
                with _LOAD_LOCK:
                    schema = _schema(self.folder, signature)
                boosted = _route_sheets(schema, vector, scores, allowed_ids, limit)
            # Las columnas cortas y el texto corrido tienen distribuciones distintas.
            # Conservar pistas de hojas diferentes antes de fundir los dos órdenes.
            picks = {}
            books = set()
            for i in boosted:
                if len(picks) >= limit // 4:
                    break
                group = groups[int(ends.searchsorted(i, side="right"))]
                if group[0] not in books:
                    picks[i] = group
                    books.add(group[0])
            for i, group in _diverse_top(scores, groups, ends, limit):
                if len(picks) == limit:
                    break
                picks[i] = group
            result = []
            for i, (did, lane, sha, _, _) in picks.items():
                hit = dict(
                    doc_id=did,
                    lane=lane,
                    sha256=sha,
                    key=bytes(keys[i]).decode("utf-8"),
                    score=float(scores[i]),
                )
                if i in boosted:
                    hit["row_cosine"], hit["header_cosine"], hit["header"] = boosted[i]
                result.append(hit)
            if _current(self.folder, self.cache_dir)[2] != signature:
                self.diagnostics = {"status": "stale"}
                return []
            self.diagnostics = dict(
                status="ready",
                model=MODEL_KEY,
                generation=info["generation"],
                total=len(matrix),
                scored=eligible,
                hits=len(result),
                header_hits=sum("header_cosine" in hit for hit in result),
                ms=round((time.monotonic() - started) * 1000, 2),
            )
            return result
        except (
            KeyError,
            ValueError,
            OSError,
            TypeError,
            AttributeError,
            ImportError,
            RuntimeError,
        ) as exc:
            self.diagnostics = {"status": "invalid", "error_type": type(exc).__name__}
            return []


def main():
    import argparse

    from .config import Settings

    parser = argparse.ArgumentParser(description="Búsqueda vectorial local del corpus FIAGA")
    parser.add_argument("action", choices=("install", "build", "status"))
    parser.add_argument("--corpus-dir", type=Path)
    parser.add_argument("--cache-dir", type=Path)
    args = parser.parse_args()
    settings = Settings.load()
    folder = args.corpus_dir or settings.resolved_corpus_dir
    cache = args.cache_dir or settings.data_dir / "semantic"
    if args.action == "install":
        install_model(cache)
        print("Modelo local verificado.")
    elif args.action == "build":
        info = build_index(folder, cache, progress=lambda row: print(json.dumps(row), flush=True))
        print(json.dumps(info, indent=2))
    else:
        print(json.dumps(index_signature(folder, cache), indent=2))


if __name__ == "__main__":
    main()
