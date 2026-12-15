"""Sesión de recuperación de un escrito. Única vía de búsqueda de la aplicación."""

from threading import RLock

from .periods import extract_periods
from .ra_completion import complete_requirements
from .source_ra import RAIndex, dense_bytes, query_text
from .source_scope import _EVIDENCE_CATEGORIES, source_in_scope


def authorized_rows(chunks, case_id, collections, input_sha):
    """Filtrar antes de construir vocabulario, apoyo del escrito o índices vectoriales."""
    scope = {"case_id": case_id, "allowed_collection_ids": frozenset(collections)}
    seen = set()
    result = []
    for row in chunks:
        if (
            not source_in_scope(scope, row)
            or row.get("category") not in _EVIDENCE_CATEGORIES
            or row.get("validity") == "superseded"
            or row.get("extraction_status", "ready") not in ("ready", "partial")
            or not row.get("is_latest", True)
            or (input_sha and row.get("sha256") == input_sha)
            or not (row.get("quote") or "").strip()
        ):
            continue
        if row["chunk_id"] in seen:
            raise ValueError("Identificador de pasaje repetido en la biblioteca.")
        seen.add(row["chunk_id"])
        result.append(row)
    # Igual orden físico que las particiones de RA, incluso al deshacer un empate.
    result.sort(
        key=lambda r: (
            r.get("case_id") or "",
            r.get("collection_id") or "",
            r["source_id"],
            r["page"],
            r["line_start"],
            r["line_end"],
        )
    )
    return result


def _scope(request):
    return request.get("case_id"), frozenset(request.get("allowed_collection_ids", ()))


class DenseCache:
    """Una única matriz FAISS para la misma proyección y modelo verificados.

    El servicio cambia esta caché cuando varía la revisión de vectores. Nunca se
    retienen en ella consultas, resultados o matrices de cobertura parcial.
    """

    def __init__(self):
        self.lock = RLock()
        self.compiled = self.engine = self.key = None
        self.size = 0

    def clear(self):
        with self.lock:
            self.compiled = self.engine = self.key = None
            self.size = 0


class SearchSession:
    """Las consultas, sus permisos y el contexto nunca se comparten entre escritos."""

    def __init__(
        self, rows, requests, semantic, *, titles=None, prepared_terms=None, compiled=None,
        dense_cache=None,
    ):
        self.rows = rows
        self.semantic = semantic
        self.titles = titles or {}
        if not requests:
            raise ValueError("El escrito no tiene solicitudes para buscar.")
        self.scope = _scope(requests[0])
        case_id, allowed = self.scope
        scope = {"case_id": case_id, "allowed_collection_ids": allowed}
        if any(not source_in_scope(scope, row) for row in rows):
            raise ValueError("El índice contiene una fuente fuera del ámbito permitido.")
        self.texts = {q["id"]: query_text(q, self.titles.get(q["id"])) for q in requests}
        self.parents = {q["id"]: q.get("parent_id") for q in requests}
        if len(self.texts) != len(requests) or any(_scope(q) != self.scope for q in requests):
            raise ValueError("Solicitudes repetidas o con permisos diferentes.")
        if compiled is not None and compiled.rows is not rows:
            raise ValueError("No se puede reutilizar el índice de otro conjunto de pasajes.")
        self.compiled = compiled or RAIndex(rows, prepared_terms=prepared_terms)
        self.diagnostics = {**self.compiled.lexical.diagnostics, "engine": "RA"}
        self.prepared = self.compiled.prepare(
            self.texts.values(),
            descriptions=[q.get("description", "") for q in requests],
        )
        self.dense_cache = dense_cache or DenseCache()
        self._active = None
        self._semantic_enabled = semantic is not None and bool(semantic.diagnostics.get("prepared"))
        if semantic is not None:
            semantic.diagnostics["engine"] = "RA"

    def _select(self, text):
        with self.dense_cache.lock:
            engine = self._resolve_engine()
            if engine.dense and self._active is None:
                # Sin presupuesto, terminar y soltar la matriz temporal antes de
                # permitir otra construcción. No multiplicar la memoria por seis.
                return engine.search(text, self.prepared, self.semantic.query_vector(text))
        vector = self.semantic.query_vector(text) if engine.dense else None
        return engine.search(text, self.prepared, vector)

    def _resolve_engine(self):
        if not self._semantic_enabled:
            return self.compiled
        diagnostics = self.semantic.diagnostics
        if self._active is not None:
            diagnostics["matrix_hits"] += 1
            return self._active
        cache = self.dense_cache
        budget = diagnostics["matrix_cache_budget_bytes"]
        key = self.semantic.vector_key if diagnostics.get("complete") else None
        if (key and cache.compiled is self.compiled and cache.key == key
                and cache.size <= budget):
            self._active = cache.engine
            diagnostics["matrix_hits"] += 1
            diagnostics["matrix_cache_bytes"] = cache.size
            diagnostics["matrix_reused"] = True
            return self._active
        part = self.semantic.passage_vectors(self.rows)
        if part is None:
            self._semantic_enabled = False
            return self.compiled
        positions, matrix = part
        engine = self.compiled.with_vectors(positions, matrix)
        # Solo FAISS retiene las coordenadas. Un presupuesto cero impide su reutilización.
        size = dense_bytes(len(self.rows), matrix.shape[1] * matrix.itemsize, len(positions))
        if size <= budget:
            self._active = engine
            diagnostics["matrix_cache_bytes"] = size
            if key and len(positions) == len(self.rows):
                cache.compiled, cache.key = self.compiled, key
                cache.engine, cache.size = engine, size
        return engine

    def find(self, request):
        text = query_text(request, self.titles.get(request["id"]))
        parent = self.parents.get(request["id"])
        if (
            _scope(request) != self.scope
            or self.texts.get(request["id"]) != text
            or request.get("parent_id") != parent
        ):
            raise ValueError("La solicitud o el ámbito de búsqueda cambió durante el análisis.")
        attempted_dense = self._semantic_enabled
        try:
            selected = self._select(text)
        except (MemoryError, RuntimeError) as error:
            if not attempted_dense:
                raise
            with self.dense_cache.lock:
                self.dense_cache.clear()
                self._active = None
                self._semantic_enabled = False
                self.semantic.diagnostics["matrix_cache_bytes"] = 0
                self.semantic.warning = (
                    f"FAISS no está disponible ({type(error).__name__}). "
                    "Se mantiene la búsqueda léxica de RA."
                )
            selected = self.compiled.search(text, self.prepared)
        # Sin candidatos propios (por ejemplo, sin E5 para «confirmar su nombre»),
        # recuperar solo por el padre explícito de esta misma sesión. El lector
        # conserva la pregunta hija y debe evaluar cada cita por separado.
        if not selected and parent and parent in self.texts:
            selected = self.compiled.search(self.texts[parent], self.prepared)
            for row in selected:
                row["retrieval_channel"] += "_parent"
        if any(not source_in_scope(request, row) for row in selected):
            raise ValueError("La búsqueda produjo una fuente fuera del ámbito permitido.")
        return selected


def _period_ties(request, selected, labels):
    """Desempatar ediciones con idéntico texto y título. El período no avala vigencia."""
    periods = extract_periods(query_text(request))
    if not labels or len(periods) != 1:
        return
    copies = {}
    for i, row in enumerate(selected):
        key = (row["retrieval_channel"], row["category"], row.get("title"), row["quote"])
        copies.setdefault(key, []).append(i)

    def matches(row):
        label = labels.get(row["source_id"]) or {}
        return extract_periods(label.get("period")) == periods

    for positions in copies.values():
        if len(positions) > 1:
            ranked = sorted((selected[i] for i in positions), key=matches, reverse=True)
            for i, row in zip(positions, ranked, strict=True):
                selected[i] = row


def retrieve(request, chunks, limit=24, *, index, semantic=None, sector_labels=None):
    """Los permisos se comprueban otra vez al entregar las citas al lector."""
    if chunks is not index.rows or semantic is not index.semantic:
        raise ValueError("Los pasajes o el modelo no corresponden a la sesión de búsqueda.")
    if limit <= 0:
        return []
    selected = index.find(request)
    selected = complete_requirements(
        request, selected, index.compiled, expanded=bool(index.titles.get(request["id"])),
    )
    selected = index.compiled.references.supplement(request, selected)
    selected = index.compiled.editions.supplement(request, selected, sector_labels)
    if any(not source_in_scope(request, row) for row in selected):
        raise ValueError("La búsqueda produjo una fuente fuera del ámbito permitido.")
    _period_ties(request, selected, sector_labels)
    return selected[:limit]
