"""Embeddings multilingües locales; complementan la búsqueda sin certificar hechos.

El modelo se instala explícitamente con ``python -m pqrs_claro.source_semantic
--download``. Importar este módulo o buscar no inicia descargas. Los vectores se
guardan en una base separada de los expedientes y sólo se puntúan los fragmentos
que el llamador ya autorizó para la consulta.
"""

from __future__ import annotations

import argparse
import hashlib
import heapq
import json
import math
import os
import shutil
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

MODEL_NAME = "intfloat/multilingual-e5-small"
MODEL_REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
MODEL_FILE = "onnx/model_qint8_avx512_vnni.onnx"
MODEL_SHA256 = "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88"
MODEL_KEY = f"{MODEL_NAME}@{MODEL_REVISION}:{MODEL_FILE}:mean-l2:e5-prefix:v1"
MODEL_ARTIFACTS = (MODEL_FILE, "config.json", "tokenizer.json", "tokenizer_config.json",
                   "special_tokens_map.json")
DEFAULT_CACHE_DIR = Path("data/semantic")
DEFAULT_MATRIX_CACHE_BYTES = 512 * 1024 * 1024
_DocumentKeys = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]
_artifact_cache = OrderedDict()
_artifact_lock = threading.Lock()


def _model_path(cache_dir: Path) -> Path:
    return cache_dir / "models" / MODEL_REVISION


def _artifact_signature(paths):
    signature = []
    for path in paths:
        try:
            stat = path.stat()
            signature.append((stat.st_dev, stat.st_ino, stat.st_size,
                              stat.st_mtime_ns, stat.st_ctime_ns))
        except OSError:
            signature.append(None)
    return tuple(signature)


def model_artifact_hashes(cache_dir, *, verify=False):
    """Fingerprint in loader order. Searches can force a byte check even with unchanged stats."""
    directory = _model_path(Path(cache_dir)).resolve()
    paths = [directory / name for name in MODEL_ARTIFACTS]
    with _artifact_lock:
        signature = _artifact_signature(paths)
        cached = _artifact_cache.get(directory)
        if not verify and cached and cached[0] == signature:
            _artifact_cache.move_to_end(directory)
            return cached[1]
        hashes = []
        for path, metadata in zip(paths, signature, strict=True):
            if metadata is None:
                hashes.append(None)
                continue
            try:
                with path.open("rb") as stream:
                    hashes.append(hashlib.file_digest(stream, "sha256").hexdigest())
            except OSError:
                hashes.append(None)
        hashes = tuple(hashes)
        _artifact_cache[directory] = signature, hashes
        _artifact_cache.move_to_end(directory)
        if len(_artifact_cache) > 8:
            _artifact_cache.popitem(last=False)
        return hashes


def vector_key_from_hashes(model_key, hashes):
    # The old logical key alone cannot establish which tokenizer produced a vector.
    identity = ",".join(value or "-" for value in hashes).encode("ascii")
    return f"{model_key}:artifacts-v1:{hashlib.sha256(identity).hexdigest()}"


def vector_cache_key(cache_dir, model_key=MODEL_KEY, *, verify=False):
    return vector_key_from_hashes(model_key, model_artifact_hashes(cache_dir, verify=verify))


def download_model(cache_dir: Path = DEFAULT_CACHE_DIR) -> Path:
    """Descarga únicamente archivos públicos del modelo, en una revisión fija."""
    from huggingface_hub import snapshot_download

    target = _model_path(Path(cache_dir))
    snapshot_download(
        MODEL_NAME,
        revision=MODEL_REVISION,
        local_dir=target,
        allow_patterns=[
            MODEL_FILE,
            "config.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "onnx/special_tokens_map.json",
        ],
    )
    # El repositorio publica este archivo junto al ONNX; FastEmbed lo busca
    # junto a tokenizer.json. Se copia literalmente, sin modificar el modelo.
    shutil.copyfile(
        target / "onnx" / "special_tokens_map.json", target / "special_tokens_map.json"
    )
    return target


def _load_model(cache_dir: Path, *, threads: int | None = None) -> Any:
    """Siempre offline, también cuando el modelo todavía no fue instalado."""
    model_path = _model_path(cache_dir)
    if not (model_path / MODEL_FILE).is_file():
        raise FileNotFoundError("modelo local no instalado")
    with (model_path / MODEL_FILE).open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != MODEL_SHA256:
            raise ValueError("La huella del modelo local no coincide con la revisión instalada")
    from fastembed import TextEmbedding
    from fastembed.common.model_description import ModelSource, PoolingType

    # FastEmbed documenta este registro para E5-small. Un nombre propio impide
    # confundir el ONNX cuantizado y fijado con otros archivos del mismo modelo.
    registered_name = "pqrs-claro/multilingual-e5-small-local-qint8"
    if not any(item["model"] == registered_name for item in TextEmbedding.list_supported_models()):
        TextEmbedding.add_custom_model(
            model=registered_name,
            pooling=PoolingType.MEAN,
            normalization=True,
            sources=ModelSource(hf=MODEL_NAME),
            dim=384,
            model_file=MODEL_FILE,
        )
    return TextEmbedding(
        model_name=registered_name,
        cache_dir=str(cache_dir / "models"),
        specific_model_path=str(model_path),
        local_files_only=True,
        threads=threads or max(1, min(4, (os.cpu_count() or 2) // 2)),
        providers=["CPUExecutionProvider"],
    )


class ResidentSemanticModel:
    """One immutable FastEmbed engine for the lifetime of the interactive service."""

    def __init__(self):
        self._lock = threading.Lock()
        self._key = None
        self._model = None

    def __call__(self, cache_dir):
        with self._lock:
            try:
                directory = _model_path(cache_dir).resolve()
                threads = max(1, min(4, (os.cpu_count() or 2) // 2))
                artifacts = model_artifact_hashes(cache_dir, verify=True)
                if None in artifacts:
                    raise FileNotFoundError("Faltan archivos del modelo local")
                key = (directory, MODEL_KEY, MODEL_SHA256, threads, artifacts)
                if key != self._key:
                    self._model = None
                    model = _load_model(cache_dir, threads=threads)
                    if model_artifact_hashes(cache_dir, verify=True) != artifacts:
                        raise ValueError("Los archivos de E5 cambiaron durante la carga del modelo")
                    self._model, self._key = model, key
                return self._model
            except Exception:
                self._model = self._key = None
                raise

    def discard(self, failed_model):
        with self._lock:
            if self._model is failed_model:
                self._model = self._key = None

    def clear(self):
        with self._lock:
            self._model = self._key = None


def _document_text(chunk: dict[str, Any]) -> str:
    # Sólo contenido original y título. No incorporar evaluaciones, aprobaciones
    # ni hechos inferidos al vector que representa el documento.
    return f"{chunk.get('title', '')}\n{chunk.get('quote', '')}".strip()


def _text_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _top_positions(scores, eligible, limit):
    """Exact top-k, including boundary ties and the original stable ID ordering."""
    import numpy as np

    def order(position):
        return -float(scores[position]), str(eligible[position].get("chunk_id", ""))

    if limit >= len(scores):
        return sorted(range(len(scores)), key=order)
    boundary = len(scores) - limit
    threshold = np.partition(scores, boundary)[boundary]
    better = np.flatnonzero(scores > threshold).tolist()
    # argpartition alone can discard the smaller chunk_id at the cutoff. Keep
    # every threshold tie eligible; nsmallest also keeps input order for equal IDs.
    tied = np.flatnonzero(scores == threshold)
    selected = heapq.nsmallest(
        limit - len(better), tied,
        key=lambda position: str(eligible[position].get("chunk_id", "")),
    )
    return sorted([*better, *selected], key=order)


class SemanticIndex:
    """Índice reutilizable por ejecución y persistente por huella de contenido.

    ``prepare`` permite indexar una vez, antes de recorrer los numerales.
    ``rank`` también prepara los fragmentos nuevos si hubo una actualización.
    Nunca devuelve contenido presente sólo en la caché y ausente de ``eligible``.
    Cualquier fallo desactiva este canal durante la instancia, conserva la caché
    parcial y deja una advertencia para que el servicio continúe con búsqueda léxica.
    """

    def __init__(
        self,
        cache_dir: Path | str = DEFAULT_CACHE_DIR,
        *,
        model_factory: Callable[[Path], Any] | None = None,
        model_key: str = MODEL_KEY,
        vector_key: str | None = None,
        batch_size: int = 8,
        threads: int | None = None,
        matrix_cache_bytes: int = DEFAULT_MATRIX_CACHE_BYTES,
        preparation_budget_seconds: float | None = None,
        stop_event: threading.Event | None = None,
        document_keys: _DocumentKeys | None = None,
    ) -> None:
        if preparation_budget_seconds is not None and (
            not math.isfinite(preparation_budget_seconds) or preparation_budget_seconds < 0
        ):
            raise ValueError("El presupuesto de preparación debe ser finito y no negativo")
        self.cache_dir = Path(cache_dir)
        self.model_key = model_key
        self.vector_key = vector_key or vector_cache_key(self.cache_dir, model_key, verify=True)
        self._caller_verified_key = vector_key is not None
        self.batch_size = max(1, batch_size)
        self.warning: str | None = None
        self.diagnostics: dict[str, Any] = {
            "model": model_key,
            "cached": 0,
            "encoded": 0,
            "prepared": 0,
            "total": 0,
            "pending": 0,
            "complete": False,
            "budget_exhausted": False,
            "cancelled": False,
            "queries": 0,
            "matrix_builds": 0,
            "matrix_hits": 0,
            "matrix_cache_bytes": 0,
            "matrix_cache_budget_bytes": max(0, matrix_cache_bytes),
        }
        self._factory = model_factory or (lambda path: _load_model(path, threads=threads))
        self._model: Any = None
        self._vectors: dict[str, Any] = {}
        self._passage_dimension: int | None = None
        self._queries: OrderedDict[str, Any] = OrderedDict()
        self._matrices: OrderedDict[tuple[str, ...], Any] = OrderedDict()
        self._scope_keys = document_keys if matrix_cache_bytes > 0 else None
        self._last_matrix: tuple[tuple[str, ...], Any] | None = None
        self._matrix_budget = max(0, matrix_cache_bytes)
        self._failed = False
        self._lock = threading.RLock()
        self._preparation_budget = preparation_budget_seconds
        self._preparation_deadline: float | None = None
        self._preparation_deferred = False
        self._stop_event = stop_event

    def _cancelled(self) -> bool:
        return bool(self._stop_event is not None and self._stop_event.is_set())

    @property
    def partial_keys(self) -> _DocumentKeys | None:
        """Solo huellas y referencias a las cadenas del ámbito, nunca vectores parciales."""
        if self._preparation_deferred and not self._failed and not self._cancelled():
            return self._scope_keys
        return None

    def _document_keys(self, eligible, *, cache=True):
        if cache and self._scope_keys is not None:
            titles, quotes, keys = self._scope_keys
            if len(eligible) == len(keys) and all(
                chunk.get("title", "") == title and chunk.get("quote", "") == quote
                for chunk, title, quote in zip(eligible, titles, quotes, strict=True)
            ):
                return keys
        keys = tuple(_text_key(_document_text(chunk)) for chunk in eligible)
        if cache and self._matrix_budget > 0:
            self._scope_keys = (
                tuple(chunk.get("title", "") for chunk in eligible),
                tuple(chunk.get("quote", "") for chunk in eligible),
                keys,
            )
        return keys

    def prepared_document_vectors(self) -> dict[str, Any] | None:
        """Only the complete corpus can seed a fresh, query-empty index."""
        if self.warning or not self.diagnostics["complete"]:
            return None
        return self._vectors.copy()

    def use_document_vectors(self, vectors: dict[str, Any]) -> None:
        if self._queries or self._matrices or self._vectors:
            raise ValueError("Se requiere un índice de consultas nuevo.")
        self._vectors = vectors.copy()
        self.diagnostics["cached"] = len(vectors)
        self._complete(len(vectors))

    def _progress(self, total: int, pending: int, progress=None) -> None:
        self.diagnostics.update(total=total, pending=pending, prepared=total - pending,
                                complete=pending == 0)
        if progress:
            progress(dict(self.diagnostics))

    def _complete(self, total: int, progress=None) -> None:
        self._preparation_deferred = False
        self.warning = None
        self.diagnostics.update(budget_exhausted=False, cancelled=False)
        self._progress(total, 0, progress)

    def _defer(self, *, cancelled: bool) -> None:
        self._preparation_deferred = True
        self.diagnostics.update(cancelled=cancelled, budget_exhausted=not cancelled)
        self.warning = (
            "La búsqueda por significado tiene cobertura parcial: "
            f"{self.diagnostics['prepared']} de {self.diagnostics['total']} fragmentos "
            "únicos preparados. "
            + ("La preparación se interrumpió. " if cancelled else
               "La preparación pendiente superó el tiempo disponible para esta consulta. ")
            + "La búsqueda por texto e identificadores conserva todo el alcance autorizado; "
            "la falta de una coincidencia no acredita ausencia documental. "
            "Los vectores terminados se conservan para completar el índice después."
        )

    def _embedding_model(self) -> Any:
        if self._model is None:
            model = self._factory(self.cache_dir)
            if vector_cache_key(self.cache_dir, self.model_key,
                                verify=not self._caller_verified_key) != self.vector_key:
                raise ValueError("Los archivos de E5 cambiaron durante la carga del modelo")
            self._model = model
        return self._model

    def _fail(self, error: Exception) -> None:
        if self._model is not None and isinstance(self._factory, ResidentSemanticModel):
            self._factory.discard(self._model)
        self._failed = True
        self.warning = (
            "La búsqueda por significado no está disponible; se conserva la búsqueda "
            "por texto e identificadores. "
            f"Detalle: {type(error).__name__}: {error}"
        )

    @staticmethod
    def _normalize(vector: Any) -> Any:
        import numpy as np

        result = np.asarray(vector, dtype=np.float32)
        if result.ndim != 1 or not result.size or not np.isfinite(result).all():
            raise ValueError("El modelo produjo un vector inválido")
        norm = np.linalg.norm(result)
        if not math.isfinite(norm) or norm <= 0:
            raise ValueError("El modelo produjo un vector vacío")
        return result / norm

    def _read_batch(self, rows, pending):
        """Validar en bloque sin cambiar el producto escalar float32 de _normalize."""
        import numpy as np

        if not rows:
            return
        width = rows[0][1]
        if (isinstance(width, int) and width > 0
                and all(d == width and len(b) == 4 * width for _, d, b in rows)):
            raw = b"".join(b for _, _, b in rows)
            matrix = np.frombuffer(raw, dtype="<f4").reshape(len(rows), width)
            if np.isfinite(matrix).all() and matrix.any(axis=1).all():
                # norm(axis=1) no tiene el mismo orden de suma que norm(vector).
                norms = np.sqrt(np.vecdot(matrix, matrix))
                if np.isfinite(norms).all() and (norms > 0).all():
                    batch = matrix / norms[:, None]
                    for (key, _, _), vector in zip(rows, batch, strict=True):
                        self._vectors[key] = vector
                        pending.remove(key)
                    self.diagnostics["cached"] += len(rows)
                    return
        # Con datos mixtos o dañados conservar el tratamiento individual anterior.
        for key, dimensions, value in rows:
            vector = np.frombuffer(value, dtype="<f4")
            if len(vector) == dimensions and np.isfinite(vector).all() and vector.any():
                self._vectors[key] = self._normalize(vector)
                pending.remove(key)
                self.diagnostics["cached"] += 1

    def prepare(
        self,
        eligible: list[dict[str, Any]],
        *,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> bool:
        """Reutiliza primero toda la caché autorizada y confirma cada lote nuevo.

        Sin presupuesto completa el corpus, como la preparación explícita por CLI.
        El modo interactivo comparte un único plazo entre todas sus llamadas;
        al agotarlo conserva los vectores y comunica cobertura parcial. El plazo
        se comprueba entre lotes, sin interrumpir una inferencia ONNX a medias.
        """
        with self._lock:
            if self._failed:
                return False
            if self._preparation_budget is not None and self._preparation_deadline is None:
                self._preparation_deadline = time.monotonic() + self._preparation_budget
            try:
                texts = {}
                if self._preparation_budget == 0:
                    # Sin inferencias solo se necesitan las claves. Volver a consultar
                    # SQLite en cada búsqueda, aunque ya conozcamos sus huellas.
                    pending = set(self._document_keys(eligible))
                else:
                    for chunk in eligible:
                        text = _document_text(chunk)
                        texts[_text_key(text)] = text
                    pending = set(texts)
                total = len(pending)
                pending.difference_update(self._vectors)
                if not pending:
                    self._complete(total, progress)
                    return True
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                with closing(sqlite3.connect(
                    self.cache_dir / "embeddings.sqlite", timeout=60
                )) as connection, connection:
                    connection.execute("PRAGMA busy_timeout=15000")
                    connection.execute("PRAGMA journal_mode=WAL")
                    from .retrieval_generation import install_vector_table

                    install_vector_table(connection)
                    # Use the composite primary key instead of loading every saved
                    # vector, including vectors outside the current collection.
                    pending_keys = sorted(pending)
                    for offset in range(0, len(pending_keys), 400):
                        batch = pending_keys[offset : offset + 400]
                        placeholders = ",".join("?" for _ in batch)
                        rows = connection.execute(
                            "SELECT text_key, dimensions, vector FROM embeddings "
                            f"WHERE model_key = ? AND text_key IN ({placeholders})",
                            (self.vector_key, *batch),
                        )
                        self._read_batch(rows.fetchall(), pending)
                        if self._cancelled():
                            self._progress(total, len(pending))
                            self._defer(cancelled=True)
                            self._progress(total, len(pending), progress)
                            return False
                    # Report the real cold-cache workload before the first ONNX batch.
                    # Even a zero budget loads every reusable, authorized vector.
                    self._progress(total, len(pending), progress)
                    if pending and self._preparation_budget == 0:
                        self._defer(cancelled=self._cancelled())
                        self._progress(total, len(pending), progress)
                        return False
                    # El padding de ONNX alcanza el texto más largo del lote.
                    # Agrupar longitudes evita rellenar párrafos breves de DOCX
                    # hasta 512 tokens, sin recortar ni cambiar su contenido.
                    keys = sorted(pending, key=lambda key: (len(texts[key]), key))
                    for offset in range(0, len(keys), self.batch_size):
                        cancelled = self._cancelled()
                        if cancelled or (self._preparation_deadline is not None
                                         and time.monotonic() >= self._preparation_deadline):
                            self._defer(cancelled=cancelled)
                            self._progress(total, len(keys) - offset, progress)
                            return False
                        batch = keys[offset : offset + self.batch_size]
                        vectors = list(
                            self._embedding_model().embed(
                                [f"passage: {texts[key]}" for key in batch],
                                batch_size=self.batch_size,
                            )
                        )
                        if len(vectors) != len(batch):
                            raise ValueError("El modelo no devolvió todos los fragmentos del lote")
                        rows = []
                        for key, vector in zip(batch, vectors, strict=True):
                            stored = self._normalize(vector)
                            # Use the same float32 representation for scoring as a cache
                            # reload. A second normalization can move an exact tie by one ULP.
                            self._vectors[key] = self._normalize(stored)
                            rows.append(
                                (
                                    self.vector_key,
                                    key,
                                    len(stored),
                                    stored.astype("<f4").tobytes(),
                                )
                            )
                        connection.executemany(
                            "INSERT OR REPLACE INTO embeddings VALUES (?, ?, ?, ?)", rows
                        )
                        connection.commit()
                        self.diagnostics["encoded"] += len(batch)
                        self._progress(total, len(keys) - offset - len(batch), progress)
                self._complete(total, progress)
                return True
            except Exception as error:
                self._fail(error)
                return False

    def passage_vectors(self, eligible: list[dict[str, Any]]) -> tuple[Any, Any] | None:
        """Exporta a FAISS solo las filas ya preparadas del ámbito autorizado.

        Los índices son relativos a eligible. Dos citas con el mismo texto
        conservan sus dos posiciones aunque compartan un único vector en caché.
        No inicia preparación ni conserva otra matriz después de la entrega.
        """
        with self._lock:
            if self._failed or self._cancelled() or not eligible or not self._vectors:
                return None
            try:
                import numpy as np

                positions = np.empty(len(eligible), dtype=np.int64)
                vectors = []
                for position, key in enumerate(self._document_keys(eligible)):
                    vector = self._vectors.get(key)
                    if vector is not None:
                        positions[len(vectors)] = position
                        vectors.append(vector)
                if not vectors or self._cancelled():
                    return None
                # prepare ya normalizó cada vector bajo la clave de artefactos.
                # Una sola asignación contigua, sin normalizar de nuevo los empates.
                matrix = np.asarray(vectors, dtype=np.float32, order="C")
                self._passage_dimension = matrix.shape[1]
                self.diagnostics["matrix_builds"] += 1
                return positions[:len(vectors)], matrix
            except Exception as error:
                self._fail(error)
                return None

    def _query_vector(self, query: str) -> Any:
        """Consulta la caché común con el bloqueo adquirido por el llamador."""
        if query not in self._queries:
            vectors = list(self._embedding_model().embed([f"query: {query}"], batch_size=1))
            if len(vectors) != 1:
                raise ValueError("El modelo no devolvió el vector de la consulta")
            self._queries[query] = self._normalize(vectors[0])
            self.diagnostics["queries"] += 1
            if len(self._queries) > 128:
                self._queries.popitem(last=False)
        self._queries.move_to_end(query)
        return self._queries[query]

    def query_vector(self, query: str) -> Any | None:
        """Devuelve una copia normalizada para buscar en el índice de pasajes."""
        with self._lock:
            if self._failed or self._cancelled() or not isinstance(query, str) or not query.strip():
                return None
            try:
                vector = self._query_vector(query)
                if self._passage_dimension is not None and len(vector) != self._passage_dimension:
                    raise ValueError("Las dimensiones de consulta y pasaje no coinciden")
                return vector.copy()
            except Exception as error:
                self._fail(error)
                return None

    def rank(
        self, query: str, eligible: list[dict[str, Any]], limit: int = 60
    ) -> list[dict[str, Any]]:
        return self._rank(query, eligible, limit, cache_matrix=True)

    def rank_many(
        self, queries: list[str], eligible: list[dict[str, Any]], limit: int = 60
    ) -> list[list[dict[str, Any]]]:
        """Rank multiple queries against one authorized scope, reusing matrix and batch embed."""
        with self._lock:
            if not queries:
                return []
            if self._failed or self._cancelled() or not eligible or limit <= 0:
                return [[] for _ in queries]
            non_empty = [q for q in queries if isinstance(q, str) and q.strip()]
            if not non_empty:
                return [[] for _ in queries]
            try:
                resolved = self._resolve_matrix(eligible, cache_matrix=True)
                if resolved is None:
                    return [[] for _ in queries]
                prepared_eligible, matrix = resolved
                missing = list(dict.fromkeys(q for q in non_empty if q not in self._queries))
                query_vectors = {q: self._queries[q] for q in non_empty if q in self._queries}
                if missing:
                    vectors = list(
                        self._embedding_model().embed(
                            [f"query: {q}" for q in missing],
                            batch_size=min(max(1, len(missing)), max(1, self.batch_size)),
                        )
                    )
                    if len(vectors) != len(missing):
                        raise ValueError("El modelo no devolvió todos los vectores de consulta")
                    for q, vector in zip(missing, vectors, strict=True):
                        normalized = self._normalize(vector)
                        query_vectors[q] = normalized
                        self._queries[q] = normalized
                        self.diagnostics["queries"] += 1
                        if len(self._queries) > 128:
                            self._queries.popitem(last=False)
                results: list[list[dict[str, Any]]] = []
                for query in queries:
                    if not isinstance(query, str) or not query.strip():
                        results.append([])
                        continue
                    if query in self._queries:
                        self._queries.move_to_end(query)
                    scores = matrix @ query_vectors[query]
                    positions = _top_positions(scores, prepared_eligible, limit)
                    results.append([
                        {
                            **prepared_eligible[index],
                            "semantic_score": round(float(scores[index]), 8),
                        }
                        for index in positions
                    ])
                return results
            except Exception as error:
                self._fail(error)
                return [[] for _ in queries]

    def rank_passages(
        self, query: str, eligible: list[dict[str, Any]], limit: int = 60
    ) -> list[dict[str, Any]]:
        """Rank prepared document passages without evicting the library matrix.

        The caller supplies the current authorized scope. Missing vectors stay
        missing here: this secondary channel never triggers document encoding.
        """
        return self._rank(query, eligible, limit, cache_matrix=False)

    def _resolve_matrix(
        self, eligible: list[dict[str, Any]], *, cache_matrix: bool
    ) -> tuple[list[dict[str, Any]], Any] | None:
        import numpy as np

        keys = self._document_keys(eligible, cache=cache_matrix)
        if (cache_matrix and not self._preparation_deferred
                and any(key not in self._vectors for key in keys)):
            self.prepare(eligible)
        if self._failed or self._cancelled():
            return None
        # A bounded prepare must not be undone by rank implicitly encoding
        # the rest of the library. Only cached vectors in this call's scope
        # can contribute; metadata and citations still come from eligible.
        if all(key in self._vectors for key in keys):
            prepared_eligible, prepared_keys = eligible, keys
        else:
            prepared = [(chunk, key) for chunk, key in zip(eligible, keys)
                        if key in self._vectors]
            if not prepared:
                return None
            prepared_eligible = [chunk for chunk, _ in prepared]
            prepared_keys = tuple(key for _, key in prepared)
        if (cache_matrix and self._last_matrix is not None
                and prepared_keys is self._last_matrix[0]):
            matrix = self._last_matrix[1]
            if len(self._matrices) > 1:
                self._matrices.move_to_end(prepared_keys)
            self.diagnostics["matrix_hits"] += 1
            return prepared_eligible, matrix
        matrix = self._matrices.get(prepared_keys) if cache_matrix else None
        if matrix is None:
            # Budget the full matrix before allocating it. Evict first,
            # including when this scope is too large to retain, so an old
            # scope does not coexist unnecessarily with the new matrix.
            size = (len(prepared_keys) * self._vectors[prepared_keys[0]].nbytes
                    + sum(len(key) + 64 for key in prepared_keys) + 128)
            while cache_matrix and self._matrices and (
                self.diagnostics["matrix_cache_bytes"] + size > self._matrix_budget
                or len(self._matrices) >= 4
            ):
                old_keys, old_matrix = self._matrices.popitem(last=False)
                if self._last_matrix is not None and self._last_matrix[0] is old_keys:
                    self._last_matrix = None
                self.diagnostics["matrix_cache_bytes"] -= (
                    old_matrix.nbytes + sum(len(key) + 64 for key in old_keys) + 128
                )
                del old_matrix, old_keys
            matrix = np.stack([self._vectors[key] for key in prepared_keys])
            counter = "matrix_builds" if cache_matrix else "passage_matrix_builds"
            self.diagnostics[counter] = self.diagnostics.get(counter, 0) + 1
            if cache_matrix and size <= self._matrix_budget:
                self._matrices[prepared_keys] = matrix
                self._last_matrix = (prepared_keys, matrix)
                self.diagnostics["matrix_cache_bytes"] += size
        else:
            self._matrices.move_to_end(prepared_keys)
            self._last_matrix = (prepared_keys, matrix)
            self.diagnostics["matrix_hits"] += 1
        return prepared_eligible, matrix

    def _rank(
        self, query: str, eligible: list[dict[str, Any]], limit: int, *, cache_matrix: bool
    ) -> list[dict[str, Any]]:
        with self._lock:
            if self._failed or self._cancelled() or not query.strip() or not eligible or limit <= 0:
                return []
            try:
                resolved = self._resolve_matrix(eligible, cache_matrix=cache_matrix)
                if resolved is None:
                    return []
                eligible, matrix = resolved
                # Matrices cache only vectors in eligible order, never metadata.
                # Current identifiers, permissions and citations come from eligible.
                scores = matrix @ self._query_vector(query)
                positions = _top_positions(scores, eligible, limit)
                return [
                    {**eligible[index], "semantic_score": round(float(scores[index]), 8)}
                    for index in positions
                ]
            except Exception as error:
                if cache_matrix:
                    self._fail(error)
                else:
                    # A failure while ranking one document must not disable
                    # the prepared library for every following question.
                    self.diagnostics["passage_rank_errors"] = (
                        self.diagnostics.get("passage_rank_errors", 0) + 1)
                return []


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument(
        "--threads", type=int, default=None, help="Hilos de CPU para la preparación"
    )
    parser.add_argument("--download", action="store_true", help="Instalar el modelo público local")
    parser.add_argument(
        "--chunks", type=Path, help="JSON de fragmentos para preparar el índice local"
    )
    args = parser.parse_args()
    if args.threads is not None and args.threads < 1:
        parser.error("--threads debe ser un entero positivo")
    if args.download:
        print(f"Modelo instalado: {download_model(args.cache_dir)}", flush=True)
    if args.chunks:
        chunks = json.loads(args.chunks.read_text(encoding="utf-8"))
        index = SemanticIndex(args.cache_dir, threads=args.threads)
        last_report = 0.0

        def report_progress(info: dict[str, Any]) -> None:
            nonlocal last_report
            current = time.monotonic()
            if current - last_report >= 10:
                print(json.dumps(info), flush=True)
                last_report = current

        ok = index.prepare(chunks, progress=report_progress)
        print(json.dumps({"ok": ok, "warning": index.warning, **index.diagnostics}), flush=True)
        if not ok:
            raise SystemExit(1)
    if not args.download and not args.chunks:
        parser.print_help()


if __name__ == "__main__":
    main()
