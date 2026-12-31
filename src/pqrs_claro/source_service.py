"""Coordina búsquedas por solicitud sin modificar la identificación confirmada."""

import logging
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from copy import deepcopy
from uuid import uuid4

from langgraph.checkpoint.sqlite import SqliteSaver

from .config import MAX_SOURCE_CONCURRENCY, Settings
from .dossier_map import prepare_document_map
from .evidence_contract import apply_evidence_contract, catalog_audit, group_checks
from .performance_metrics import operation, submit_context, track_case
from .ra_parallel import MAX_PARALLEL_SEARCHES, ParallelSearch
from .ra_titles import search_titles
from .reading_budget import choose
from .request_intent import classify_request_intent
from .secop_listing import confirmed_receipt
from .secop_preparation import (
    AutomaticSecop,
    contract_ids,
    is_constancia,
    needs_external,
    request_text,
)
from .service import user_error
from .source_assessment import OpenAISourceAssessor, assessment_options, assessment_profile
from .source_compiled_cache import load_compiled, save_compiled, touch_compiled
from .source_context import CONTEXT_VERSION, build_source_requests
from .source_graph import build_source_graph
from .source_library import (
    EMPTY_SECTOR_LABELS_DIGEST,
    digest,
    sector_labels_legacy_signature,
    sector_labels_retrieval_signature,
)
from .source_passages import PASSAGE_SELECTION_VERSION, diagnostic
from .source_ra import RAIndex, dense_bytes
from .source_resident_cache import (
    PreparedCorpus,
    ResidentIndexes,
    corpus_key,
    estimate_text_bytes,
)
from .source_search import (
    DenseCache,
    SearchSession,
    UnifiedSearchSession,
    authorized_rows,
    retrieve,
)
from .source_search_audit import CatalogInventory
from .source_semantic import (
    MODEL_FILE,
    MODEL_KEY,
    MODEL_REVISION,
    ResidentSemanticModel,
    SemanticIndex,
)
from .source_validity import effective_case_reference_date
from .storage import Conflict, now

SOURCE_ANALYSIS_VERSION = 43
# Version the prompt, schema and validation policy used by a reader checkpoint.
SOURCE_READER_POLICY_VERSION = 37
# Compatibilidad solo para visualizar resultados terminados. Una política
# futura debe confirmar expresamente que conserva el contrato de lectura.
_SAVED_READER_POLICIES = (
    17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37,
)
# Only searches whose catalog includes a bounded edition depend on this policy.
VALIDITY_PERIOD_POLICY_VERSION = 2
INTERACTIVE_SEMANTIC_BUDGET_SECONDS = 15
PRELOAD_MIN_SOURCES = 1000
BACKGROUND_MIN_PASSAGES = 4096
logger = logging.getLogger(__name__)


class IndexGenerationChanged(Conflict):
    """Se sustituyó el índice de disco, independientemente de los permisos locales."""

    def __init__(self):
        super().__init__("Cambió el índice del corpus. Actualiza la búsqueda.")


def _same_generation(previous, retrieval):
    if retrieval.get("mode") != "unified_v2":
        return previous.get("retrieval_engine") != "unified_v2"
    return (
        previous.get("corpus_fingerprint") == retrieval["corpus"]
        and previous.get("vector_index") == retrieval["vector_index"]
    )


def _analysis_keys(payload, requests, titles):
    inputs = digest(payload)
    return {
        "reader_inputs_digest": inputs,
        "analysis_fingerprint": digest([inputs, requests, titles]),
    }


def failed_finding(request_id, exc):
    return dict(request_id=request_id, status="error", evidence_states=["analysis_error"],
                summary=user_error(exc), supports=[], missing=[], warnings=[],
                analysis_diagnostic=getattr(exc, "diagnostic", None) or diagnostic(
                    "evidence_contract_error" if isinstance(exc, ValueError) else "internal_error"))


def retrieval_signature(data_dir):
    return {
        "version": SOURCE_ANALYSIS_VERSION,
        "semantic_model": MODEL_KEY,
        "semantic_installed": (
            data_dir / "semantic" / "models" / MODEL_REVISION / MODEL_FILE
        ).is_file(),
    }


def document_context_signature(case):
    return digest({"version": CONTEXT_VERSION, "original": case.get("sha256"),
                   "pages": case.get("pages", [])})


def _request_checkpoint(case_id, request, context, attempt):
    key = digest({"context": context, "request": request,
                  "request_cache_version": SOURCE_READER_POLICY_VERSION})
    thread_id = f"{case_id}:{request['id']}:{key}"
    if attempt:
        thread_id += f":{attempt}"
    return {"configurable": {"thread_id": thread_id}}


def _matches_reader(run, policy, *, viewing_saved=False):
    if "reader_policy" in run:
        saved = run["reader_policy"]
        if saved == policy:
            return True
        # Older terminal runs keep their original evidence and open checks.
        # Only an exact policy match can supply a checkpoint for a new search.
        if (viewing_saved and policy["reader_version"] in _SAVED_READER_POLICIES
                and run.get("status") in {"ready", "error"}):
            if saved == {**{k: v for k, v in policy.items() if k != "independent_ocr_read"},
                         "reader_version": 10}:
                return True
            return any(saved == {**policy, "reader_version": v}
                       for v in (12, 14, 15, 16, *_SAVED_READER_POLICIES)
                       if v < policy["reader_version"])
        return False
    # A previously completed result remains available under the original reader
    # policy. It cannot supply a raw reading for a new catalog snapshot.
    return (policy["reader_version"] == 1
            and run.get("passage_selection_version", 1) == policy["passage_version"]
            and (policy["provider"] == "openai" or policy["reader"] is None))


_sector_labels_signature = sector_labels_retrieval_signature
_legacy_sector_labels_signature = sector_labels_legacy_signature


def _retrieval_labels_digest_from_map(labels: dict | None) -> tuple[str, bool]:
    ret_sig = _sector_labels_signature(labels)
    return (
        digest(ret_sig) if ret_sig else EMPTY_SECTOR_LABELS_DIGEST,
        bool(ret_sig),
    )


def _legacy_labels_digest_from_map(labels: dict | None) -> str:
    leg_sig = _legacy_sector_labels_signature(labels)
    return digest(leg_sig) if leg_sig else EMPTY_SECTOR_LABELS_DIGEST


def _library_retrieval_labels_digest(library, case_id) -> tuple[str, bool]:
    if hasattr(library, "sector_labels_retrieval_digest"):
        return library.sector_labels_retrieval_digest(case_id)
    return _retrieval_labels_digest_from_map(library.sector_labels(case_id))


def _library_legacy_labels_digest(library, case_id, *, sector_labels=None) -> str:
    if sector_labels is not None:
        return _legacy_labels_digest_from_map(sector_labels)
    if hasattr(library, "sector_labels_legacy_digest"):
        return library.sector_labels_legacy_digest(case_id)
    return _legacy_labels_digest_from_map(library.sector_labels(case_id))


def _library_sector_labels_snapshot(library, case_id) -> tuple[dict, tuple[str, bool]]:
    if hasattr(library, "sector_labels_snapshot"):
        return library.sector_labels_snapshot(case_id)
    labels = library.sector_labels(case_id)
    return labels, _retrieval_labels_digest_from_map(labels)


def _fingerprint_with_labels(
    base_inputs: dict, labels_digest: str, has_retrieval_labels: bool
) -> str:
    payload = dict(base_inputs)
    if has_retrieval_labels:
        payload["sector_labels_digest"] = labels_digest
    return digest(payload)


def _eligible_catalog(catalog):
    """Mismos filtros que scoped(evidence_only=True), para un catálogo ya autorizado."""
    return [source for source in catalog
            if source.get("category") != "archive_only"
            and ("extraction_status" not in source
                 or source["extraction_status"] in {"ready", "partial"})]


class SourceService:
    def __init__(self, settings, cases, library, *, assessor=None, verifications=None,
                 ocr_verifier=None):
        self.settings, self.cases, self.library = settings, cases, library
        self.assessor = assessor
        self.secop_connector = None
        self.verifications = verifications
        self.ocr_verifier = ocr_verifier
        self.semantic_preparation = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sources")
        self.semantic_model = ResidentSemanticModel()
        self.lock = threading.RLock()
        self.active = set()
        self.search_workers = ThreadPoolExecutor(
            max_workers=MAX_PARALLEL_SEARCHES, thread_name_prefix="ra-search"
        )
        self._build_lock = threading.Lock()
        self._closing = threading.Event()
        self._preload_state = {"status": "idle"}
        self._indexes = ResidentIndexes()

    @property
    def _index_entry(self):
        return self._indexes.latest

    @_index_entry.setter
    def _index_entry(self, value):
        if value is not None:
            raise ValueError("El material RA solo se publica tras validar el ámbito.")
        self._indexes.clear()

    def _generation(self, case_id):
        return digest(self.library.retrieval_generation(case_id))

    def watch_catalog(self, case_id, state, *, retrieval=None):
        """Vigilar los permisos locales y la publicación independiente del corpus."""
        revision = None
        captured = set(state["scope"])
        if retrieval is None:
            retrieval = self.retrieval_signature()
        unified = retrieval.get("mode") == "unified_v2"
        if unified:
            expected = retrieval["corpus"], retrieval["vector_index"]
            changed = threading.Event()

        def check():
            nonlocal revision
            current = self.library.catalog_revision()
            if current != revision:
                # Si se agregan colecciones, la lectura en curso conserva el
                # ámbito capturado. No incorporar ni auditar las fuentes nuevas.
                live = self.library.retrieval_generation(case_id)
                tokens = [row for row in live["sources"] if not row[1] or row[1] in captured]
                if (not captured.issubset(live["scope"]) or tokens != state["sources"]
                        or live["namespace"] != state["namespace"]):
                    raise Conflict("La biblioteca cambió. Actualiza la búsqueda.")
                revision = current
            # Un futuro anticipado puede haber terminado antes de la publicación.
            # Si un hilo observa el cambio, se descarta el intento completo.
            if unified:
                if (changed.is_set() or not self.uses_unified_retrieval
                        or self._unified_generation() != expected):
                    changed.set()
                    raise IndexGenerationChanged()

        return check

    def replacement_signature(self, case_id, state, retrieval):
        """Autorizar una sesión nueva, sin ampliar el ámbito ni degradar los vectores."""
        with self.library.lock:
            if self._generation(case_id) != digest(state):
                raise Conflict("La biblioteca o sus permisos cambiaron. Actualiza la búsqueda.")
            current = self.retrieval_signature()
        if current.get("mode") != "unified_v2":
            raise Conflict("El índice del corpus no está disponible. Actualiza la búsqueda.")
        vectors = current["vector_index"]
        if vectors != retrieval["vector_index"] and not (
            vectors.get("status") == "ready" and vectors.get("generation")
        ):
            raise Conflict("El nuevo índice vectorial no está listo. Actualiza la búsqueda.")
        return current

    def _search_snapshot(self, case_id, *, with_catalog=False):
        # Retain a reference while checking the originals, so that UI reads and
        # permission updates can continue during the (potentially long) file I/O.
        catalog = None
        with self.library.lock:
            index_state = self.library.retrieval_generation(case_id, verify_model=True)
            current = self._indexes.latest
            entry = self._indexes.match(index_state, snapshot=True)
            previous = (current.chunks if current is not None
                        and current.namespace == index_state["namespace"] else None)
            if entry is not None and entry.generation != digest(index_state):
                # Una biblioteca migrada puede tener soportes privados anteriores a
                # los tokens de revisión. Confirmar el catálogo al cambiar de caso.
                catalog = self.catalog(case_id)
                if _eligible_catalog(catalog) != entry.sources:
                    entry = None
        if entry is None:
            sources, chunks = self.library.snapshot(case_id, for_search=True, previous=previous)
        else:
            try:
                with operation("library.verify_originals"):
                    self.library.verify_originals(entry.sources)
            except Exception:
                with self.library.lock:
                    self._indexes.discard(entry.generation)
                raise
            sources, chunks = entry.sources, entry.chunks
        snapshot = index_state, sources, chunks, entry
        # El consumidor comprueba la generación bajo bloqueo después del cotejo SHA.
        return (*snapshot, catalog) if with_catalog else snapshot

    def _read_terms(self, batch):
        terms, _ = self.library.prepared_terms_for_sources({row["source_id"] for row in batch})
        return terms

    @property
    def uses_unified_retrieval(self) -> bool:
        mode = getattr(self.settings, "effective_retrieval_mode", "legacy_ra")
        corpus = getattr(self.library, "corpus", None)
        return mode == "unified_v2" and corpus is not None and corpus.is_ready()

    def _require_unified_if_forced(self) -> None:
        if getattr(self.settings, "retrieval_mode", "auto") == "unified_v2":
            corpus = getattr(self.library, "corpus", None)
            if corpus is None or not corpus.is_ready():
                raise ValueError(
                    "El modo unified_v2 requiere corpus_master.sqlite y corpus_text.sqlite "
                    "en el directorio del corpus configurado."
                )

    def _unified_generation(self):
        from .corpus_vectors import index_signature

        corpus = self.library.corpus
        vectors = (
            index_signature(corpus.corpus_dir, self.settings.data_dir / "semantic")
            if getattr(self.settings, "unified_vectors", True) else {"status": "disabled"}
        )
        return corpus.fingerprint(), vectors

    def retrieval_signature(self):
        base = retrieval_signature(self.settings.data_dir)
        if not self.uses_unified_retrieval:
            return base
        from .unified_retriever import UNIFIED_RETRIEVER_VERSION

        corpus, vectors = self._unified_generation()
        planner = bool(getattr(self.settings, "unified_ai_planner", True) and self.settings.api_key)
        reranker = bool(
            getattr(self.settings, "unified_ai_reranker", True) and self.settings.api_key
        )
        return {
            **base,
            "mode": "unified_v2",
            "retriever": UNIFIED_RETRIEVER_VERSION,
            **({"evidence_refinement": 1}
               if getattr(self.settings, "unified_evidence_refinement", False) else {}),
            "vector_index": vectors,
            "corpus": corpus,
            "ai_planner": planner,
            "ai_reranker": reranker,
            **(self.settings.auxiliary_profile if planner or reranker else {}),
        }

    def _corpus_eligible_count(self, case_id, collections) -> int:
        if not self.uses_unified_retrieval:
            return 0
        return self.library.corpus.eligible_doc_count(case_id, collections)

    def prepare_search(
        self, case, requests, titles, state, sources, chunks, entry, check_scope, *, progress=None,
        preload=False,
    ):
        """Reutilizar únicamente el corpus. Cada consulta se liga al escrito actual."""
        self._require_unified_if_forced()
        case_id = case["id"]
        state = state or self.library.retrieval_generation(case_id, verify_model=True)
        excluded = case["sha256"] if any(
            s.get("sha256") == case["sha256"] for s in sources
        ) else None
        if self.uses_unified_retrieval:
            if preload:
                return {"status": "ready", "mode": "unified_v2", "from_disk": True}
            check_scope()
            rows = authorized_rows(chunks, case_id, state["scope"], excluded)
            local_session = None
            if rows:
                local_compiled = RAIndex(rows, prepared_terms=self._read_terms)
                local_semantic = SemanticIndex(
                    self.settings.data_dir / "semantic",
                    model_factory=self.semantic_model,
                    vector_key=state.get("vector_cache_key"),
                    matrix_cache_bytes=0,
                    preparation_budget_seconds=0,
                )
                local_session = SearchSession(
                    rows, requests, local_semantic, titles=titles, compiled=local_compiled,
                )
            from .unified_retriever import OpenAIQueryPlanner, OpenAIReranker, UnifiedRetriever

            use_planner = bool(
                getattr(self.settings, "unified_ai_planner", True) and self.settings.api_key
            )
            use_reranker = bool(
                getattr(self.settings, "unified_ai_reranker", True) and self.settings.api_key
            )
            model = self.settings.resolved_fast_model
            options = dict(service_tier=self.settings.general_service_tier,
                           reasoning_effort=self.settings.auxiliary_reasoning_effort)
            planner = (
                OpenAIQueryPlanner(self.settings.api_key, model, **options)
                if use_planner
                else None
            )
            reranker = (
                OpenAIReranker(self.settings.api_key, model, **options)
                if use_reranker
                else None
            )
            retriever = UnifiedRetriever(
                self.library.corpus.corpus_dir,
                planner=planner,
                reranker=reranker,
                use_vectors=getattr(self.settings, "unified_vectors", True),
                vector_cache_dir=self.settings.data_dir / "semantic",
                parallel_fts=getattr(self.settings, "unified_parallel_fts", True),
                parallel_vectors=getattr(self.settings, "unified_parallel_vectors", True),
            )
            corpus_count = self._corpus_eligible_count(case_id, state["scope"])
            check_scope()
            return UnifiedSearchSession(
                rows,
                requests,
                retriever,
                corpus_eligible_count=corpus_count,
                input_sha=case.get("sha256"),
                titles=titles,
                local_session=local_session,
                evidence_refinement=getattr(self.settings, "unified_evidence_refinement", False),
                use_ai_planner=use_planner,
                use_ai_reranker=use_reranker,
            )
        generation = digest(state)
        check_scope()
        with self._build_lock:
            revision = self.library.retrieval_cache_revision()
            current = self._indexes.latest
            cached = self._indexes.match(state, exclusion=excluded)
            if cached is not None and (cached.sources is sources or cached.sources == sources):
                entry = cached
            if entry is not None and (
                not entry.compatible(state) or entry.excluded != excluded
                or revision is None or entry.revision[0] != revision[0]
            ):
                entry = None
            disk = self.settings.data_dir / "ra-index"
            shared = not any(s.get("case_id") for s in sources)
            persist = shared and revision is not None
            key = corpus_key(state)
            disk_key = digest([key, excluded, revision[0]]) if persist else None
            restored = False
            with operation("library.ra_prepare"):
                if entry is not None:
                    compiled = entry.compiled
                    rows = compiled.rows
                else:
                    rows = authorized_rows(chunks, case_id, state["scope"], excluded)
                    # El índice incremental solo retiene filas idénticas autorizadas hoy.
                    seed = current.compiled if (
                        current is not None and revision is not None
                        and (current.revision[0] == revision[0] or not current.compatible(state))
                    ) else None
                    compiled = load_compiled(disk, disk_key, rows) if persist else None
                    restored = compiled is not None
                    if not restored:
                        # BM25 pide lotes únicamente para los pasajes nuevos o editados.
                        compiled = RAIndex(rows, prepared_terms=self._read_terms, previous=seed)
                check_scope()
            full = entry is not None and entry.revision == revision
            dense = entry.dense if full else DenseCache()
            vectors = entry.vectors if full else None
            # Con un índice grande y el trabajador activo, las inferencias pendientes
            # corresponden a la cola. Consultar primero todos los vectores listos.
            background = getattr(self.semantic_preparation, "thread", None)
            deferred = preload or (
                len(rows) >= BACKGROUND_MIN_PASSAGES and background and background.is_alive()
            )
            semantic = SemanticIndex(
                self.settings.data_dir / "semantic",
                model_factory=self.semantic_model,
                vector_key=state.get("vector_cache_key"),
                matrix_cache_bytes=self.settings.semantic_matrix_cache_mb * 1024 * 1024,
                preparation_budget_seconds=0 if deferred else INTERACTIVE_SEMANTIC_BUDGET_SECONDS,
                document_keys=entry.partial_keys if full and deferred else None,
            )
            with operation("library.semantic_prepare"):
                if vectors is not None:
                    semantic.use_document_vectors(vectors)
                elif rows:
                    semantic.prepare(rows, progress=progress)
                    if semantic.diagnostics.get("complete") and not semantic.warning:
                        vectors = semantic.prepared_document_vectors()
            check_scope()
            if preload and vectors and semantic.diagnostics["matrix_cache_budget_bytes"]:
                # Preparar FAISS sin inventar preguntas ni iniciar llamadas al lector.
                part = semantic.passage_vectors(rows)
                if part is not None:
                    ids, matrix = part
                    size = dense_bytes(len(rows), matrix.shape[1] * matrix.itemsize, len(ids))
                    if (len(ids) == len(rows)
                            and size <= semantic.diagnostics["matrix_cache_budget_bytes"]):
                        dense.engine = compiled.with_vectors(ids, matrix)
                        dense.compiled, dense.key, dense.size = compiled, semantic.vector_key, size
            text_bytes = (entry.text_bytes if entry is not None
                          else estimate_text_bytes(sources, chunks, compiled))
            published = False
            with self.library.lock:
                check_scope()
                if (revision is not None and generation == self._generation(case_id)
                        and revision == self.library.retrieval_cache_revision()
                        and not self._closing.is_set()):
                    prepared = PreparedCorpus(
                        generation, key, state["namespace"], revision, sources, chunks,
                        excluded, compiled,
                        vectors, dense, shared, getattr(semantic, "partial_keys", None),
                        tuple(state["scope"]), text_bytes,
                    )
                    self._indexes.publish(
                        prepared, self.settings.semantic_matrix_cache_mb * 1024**2,
                    )
                    published = True
            if published and persist and not restored:
                if entry is not None:
                    touch_compiled(disk, disk_key)
                else:
                    with operation("library.ra_save"):
                        if not save_compiled(disk, disk_key, compiled, multiple=True):
                            logger.warning("No se guardó el índice RA en disco.")
        if preload:
            return {"status": "ready" if published else "skipped", "from_disk": restored}
        check_scope()
        with operation("library.ra_context"):
            search = SearchSession(
                rows, requests, semantic, titles=titles, compiled=compiled, dense_cache=dense,
            )
        if entry is not None:
            search.diagnostics.update(computed=0, prepared_hits=0, reused=len(rows))
        semantic.diagnostics["ra_cache_hit"] = entry is not None
        semantic.diagnostics["ra_disk_hit"] = restored
        semantic.diagnostics["ra_reused_rows"] = search.diagnostics.get("reused", 0)
        check_scope()
        return search

    def preload(self):
        """Anticipar el último ámbito grande en segundo plano al arrancar."""
        if self.uses_unified_retrieval:
            if getattr(self.settings, "unified_vectors", True):
                self._preload_state = {"status": "pending", "mode": "unified_v2"}
                return self.pool.submit(self._preload_vectors)
            self._preload_state = {"status": "ready", "mode": "unified_v2", "seconds": 0.0}
            return None
        self._preload_state = {"status": "pending"}
        return self.pool.submit(self._preload)

    def _preload_vectors(self):
        from .corpus_vectors import preload_index

        started = time.monotonic()
        self._preload_state = {"status": "loading", "mode": "unified_v2"}
        try:
            status = preload_index(
                self.library.corpus.corpus_dir, self.settings.data_dir / "semantic"
            )
        except Exception as exc:
            logger.info("Precarga vectorial omitida (%s).", type(exc).__name__)
            status = "unavailable"
        self._preload_state = {
            "status": "ready", "mode": "unified_v2", "corpus_vectors": status,
            "seconds": round(time.monotonic() - started, 3),
        }

    def cache_status(self):
        # Nunca exponer a la bandeja el alcance, preguntas ni documentos de otro caso.
        return {
            "mode": "unified_v2" if self.uses_unified_retrieval else "legacy_ra",
            "workers": MAX_PARALLEL_SEARCHES,
            "resident": self._index_entry is not None,
            "preload": dict(self._preload_state),
        }

    def _preload(self):
        started = time.monotonic()
        self._preload_state = {"status": "loading"}
        outcome = {"status": "skipped"}
        try:
            with self.library.connect() as conn:
                row = conn.execute(
                    "SELECT case_id,json_extract(body,'$.source_count') "
                    "FROM source_runs ORDER BY rowid DESC LIMIT 1"
                ).fetchone()
            if not row or (row[1] or 0) < PRELOAD_MIN_SOURCES or self._closing.is_set():
                return
            case_id = row[0]
            self.cases.assert_open(case_id)
            case = self.cases.get(case_id)
            state, sources, chunks, entry = self._search_snapshot(case_id)

            def check_scope():
                if (self._closing.is_set() or self.library.scope_revoked(case_id, state["scope"])
                        or digest(state) != self._generation(case_id)):
                    raise Conflict("El ámbito cambió durante la preparación en segundo plano.")

            if not self.active and not entry:
                outcome = self.prepare_search(
                    case, [], {}, state, sources, chunks, None, check_scope, preload=True,
                )
        except Exception as exc:
            outcome = {"status": "unavailable"}
            logger.info("Preparación anticipada omitida (%s).", type(exc).__name__)
        finally:
            self._preload_state = {**outcome, "seconds": round(time.monotonic() - started, 3)}

    @property
    def request_concurrency(self):
        configured = getattr(self.settings, "source_concurrency", Settings.source_concurrency)
        return min(MAX_SOURCE_CONCURRENCY, max(1, configured))

    def catalog(self, case_id):
        return self.library.scoped(case_id)

    def reader_policy(self):
        provider, key = "openai", "sources"
        if self.assessor is not None:
            cls = type(self.assessor)
            provider = f"{cls.__module__}.{cls.__qualname__}"
            key = getattr(self.assessor, "reader_cache_key", None)
        policy = {"provider": provider, "reader": key, "model": self.settings.model,
                  "reader_version": SOURCE_READER_POLICY_VERSION,
                  "independent_ocr_read": getattr(self.settings, "independent_ocr_read",
                                                  Settings.independent_ocr_read),
                  "passage_version": PASSAGE_SELECTION_VERSION}
        if self.assessor is None:
            profile = assessment_profile(**assessment_options(self.settings))
            if profile:
                policy["assessment_profile"] = profile
        if getattr(self.settings, "ocr_vision_verify", False) or self.ocr_verifier is not None:
            policy["ocr_vision_verify"] = True
        if self.assessor is None or policy.get("ocr_vision_verify"):
            policy.update(getattr(self.settings, "auxiliary_profile", {}))
        return policy

    def verification_fingerprint(self, case_id, sources):
        return self.verifications.fingerprint(case_id, sources) if self.verifications else None

    def _case_reference_date(self, case):
        return effective_case_reference_date(case, self.cases)

    def _search_titles(self, case):
        read = getattr(self.cases, "ra_titles", None)
        return search_titles(case, read(case["id"])) if read else {}

    def _fingerprint_base_inputs(self, case, catalog, sources, collections):
        payload = {
            "identification": case["identification"],
            "document_context": document_context_signature(case),
            "catalog": catalog,
            "verifications": self.verification_fingerprint(case["id"], sources),
            "sources": sources,
            "model": self.settings.model,
            "analysis_version": SOURCE_ANALYSIS_VERSION,
            "retrieval": self.retrieval_signature(),
            "collections": collections,
        }
        titles = self._search_titles(case)
        if titles:
            payload["ra_titles_digest"] = digest(titles)
        if any(source.get("validity_from") or source.get("validity_until") for source in sources):
            payload["reference_date"] = self._case_reference_date(case)
            payload["validity_period_policy"] = VALIDITY_PERIOD_POLICY_VERSION
        return payload

    def _matches_fingerprint(
        self,
        run,
        fingerprint,
        base_inputs,
        case_id,
        *,
        sector_labels=None,
    ):
        if not run:
            return False
        if run.get("fingerprint") == fingerprint:
            return True
        # Backwards compatibility for runs saved under PR #15 whose fingerprint
        # embedded the full topics+issuer+period map and stored its digest:
        # - Pre-PR #15 runs (no sector_labels_digest, no issuer/period labels) remain
        #   valid when only topics are added because fingerprint omits sector_labels.
        # - PR #15 runs remain valid while labels stay unchanged; editing even topics
        #   alone marks a PR #15 run stale and re-runs the reader once (matching master),
        #   because the stored legacy digest cannot separate topics from issuer/period.
        # - Modern PR #18 runs hash only issuer+period, so topics-only edits stay fresh.
        saved_labels_digest = run.get("sector_labels_digest")
        if saved_labels_digest:
            legacy_digest = _library_legacy_labels_digest(
                self.library, case_id, sector_labels=sector_labels
            )
            if saved_labels_digest == legacy_digest:
                labels = (
                    self.library.sector_labels(case_id)
                    if sector_labels is None
                    else sector_labels
                )
                legacy_sig = _legacy_sector_labels_signature(labels)
                legacy_inputs = dict(base_inputs)
                if legacy_sig:
                    legacy_inputs["sector_labels"] = legacy_sig
                return run.get("fingerprint") == digest(legacy_inputs)
        return False

    def _inputs_bundle(self, case_id, *, _catalog=None, _sector_labels=None, _retrieval_info=None,
                       _snapshot=None):
        with self.library.lock:
            case = self.cases.get(case_id)
            case["allowed_collection_ids"] = self.library.linked_collections(case_id)
            sources, chunks = self.library.snapshot(case_id) if _snapshot is None else _snapshot
            catalog = self.catalog(case_id) if _catalog is None else _catalog
            if _retrieval_info is not None:
                labels_digest, has_retrieval_labels = _retrieval_info
            elif _sector_labels is not None:
                labels_digest, has_retrieval_labels = _retrieval_labels_digest_from_map(
                    _sector_labels
                )
            else:
                labels_digest, has_retrieval_labels = _library_retrieval_labels_digest(
                    self.library, case_id
                )
            base_inputs = self._fingerprint_base_inputs(
                case, catalog, sources, case["allowed_collection_ids"]
            )
            fingerprint = _fingerprint_with_labels(
                base_inputs, labels_digest, has_retrieval_labels
            )
        return (
            case,
            sources,
            chunks,
            fingerprint,
            base_inputs,
            (labels_digest, has_retrieval_labels),
        )

    def inputs(self, case_id, *, _catalog=None, _sector_labels=None):
        case, sources, chunks, fingerprint, _, _ = self._inputs_bundle(
            case_id, _catalog=_catalog, _sector_labels=_sector_labels
        )
        return case, sources, chunks, fingerprint

    def is_running(self, case_id):
        """Consulta interna de cola. No entrega textos, resultados ni decisiones."""
        with self.library.lock:
            run = self.library.latest_run(case_id, compact=True)
            return bool(run and run["status"] == "running")

    def progress(self, case_id):
        """Estado para sondeo; un resultado terminal siempre valida su vigencia."""
        with self.library.lock:
            case = self.cases.get(case_id)
            run = self.library.latest_run(case_id, compact=True)
            if run and run["status"] == "running" and not self._scope_revoked(case_id, run):
                # Partial findings have the same permission boundary as final citations.
                # Polling a modern run only checks its collection links.
                return {**run, "stale": None, "freshness_checked": False}
            with operation("sources.validate_progress"):
                return self._checked_map(case, run)

    def _scope_revoked(self, case_id, run, *, current=None):
        if "allowed_collection_ids" in run:
            return self.library.scope_revoked(
                case_id, run["allowed_collection_ids"], current=current)
        return self.library.run_scope_revoked(case_id, run["id"])

    def get(self, case_id, *, compact=False, _catalog=None):
        with self.library.lock:
            case = self.cases.get(case_id)
            run = self.library.latest_run(case_id, compact=compact)
            return self._checked_map(case, run, _catalog, include_document_map=not compact)

    def _checked_map(self, case, run, _catalog=None, *, include_document_map=True):
        case_id = case["id"]
        # A caller already holding library.lock may share this exact read within
        # one validation. Nothing is cached across requests or changes of scope.
        catalog = self.catalog(case_id) if _catalog is None else _catalog
        sources = _eligible_catalog(catalog)
        collections = self.library.linked_collections(case_id)
        corpus_eligible = self._corpus_eligible_count(case_id, collections)
        total_sources = len(sources) + corpus_eligible
        if run and self._scope_revoked(case_id, run, current=collections):
            # Free-text findings, pending actions and catalog audits may all quote
            # the withdrawn source. Only publish process state from this old run.
            return dict(
                id=run["id"], case_id=case_id,
                status="running" if run["status"] == "running" else "stale",
                stale=True, scope_revoked=True, results=[], shared_checks=[],
                source_count=total_sources, searched_at=run.get("searched_at"),
                error=None, completed_count=0, total_count=case["request_count"],
            )
        labels_digest, has_retrieval_labels = _library_retrieval_labels_digest(
            self.library, case_id
        )
        base_inputs = self._fingerprint_base_inputs(case, catalog, sources, collections)
        fingerprint_inputs = dict(base_inputs)
        if has_retrieval_labels:
            fingerprint_inputs["sector_labels_digest"] = labels_digest
        fingerprint = digest(fingerprint_inputs)
        secop_eligible = case.get("status") == "confirmed" and self.requires_external(case, run)
        if not run:
            return dict(
                secop_eligible=secop_eligible,
                status="idle",
                results=[],
                source_count=total_sources,
                searched_at=None,
                error=None,
                completed_count=0,
                total_count=case["request_count"],
                stale=False,
            )
        stale = not self._matches_fingerprint(
            run,
            fingerprint,
            base_inputs,
            case_id,
        )
        # Compatibilidad hacia atrás cuando un resultado válido de una versión previa
        # de análisis ya encontró respaldos completos sin errores bajo las mismas entradas.
        if (stale and SOURCE_ANALYSIS_VERSION in {15, 16, 17, 18, 19, 20}
                and run.get("status") == "ready" and not run.get("error")):
            results = run.get("results", [])
            compatible = len(results) == case["request_count"] and all(
                r.get("status") == "references_found"
                and not r.get("error")
                and not any(v.get("extraction_error") for v in r.get("verifications", []))
                and "analysis_error" not in r.get("evidence_states", [])
                and not any(m.get("state") == "analysis_error" for m in r.get("missing", []))
                for r in results
            )
            if compatible:
                for previous_version in range(14, SOURCE_ANALYSIS_VERSION):
                    previous = {
                        **fingerprint_inputs, "analysis_version": previous_version,
                        "retrieval": {
                            **fingerprint_inputs["retrieval"], "version": previous_version},
                    }
                    if run["fingerprint"] == digest(previous):
                        stale = False
                        break
        if not stale and run.get("index_generation"):
            stale = run["index_generation"] != self._generation(case_id)
        stale = stale or not _matches_reader(run, self.reader_policy(), viewing_saved=True)
        # La revisión de adjuntos también funciona para lecturas vigentes guardadas antes
        # de incorporar el mapa. No se inyecta en la ejecución ni se envía al lector.
        document_map = None
        if include_document_map and not stale and run["status"] == "ready":
            document_map = prepare_document_map(case, self.library, catalog)
        return {
            **run,
            **({"document_map": document_map} if document_map else {}),
            "secop_eligible": secop_eligible,
            "status": "stale" if stale and run["status"] != "running" else run["status"],
            "stale": stale,
            "source_count": total_sources,
        }

    def validate_failed_retry(self, case_id, version):
        case, _, _, fingerprint, base_inputs, _ = self._inputs_bundle(case_id)
        previous = self.library.latest_run(case_id)
        if case["version"] != version or case["status"] != "confirmed":
            raise Conflict("El expediente cambió. Revisa las solicitudes antes de continuar.")
        if (not previous
                or not self._matches_fingerprint(
                    previous,
                    fingerprint,
                    base_inputs,
                    case_id,
                )
                or (previous.get("index_generation")
                    and previous["index_generation"] != self._generation(case_id))
                or not _matches_reader(previous, self.reader_policy())
                or previous["status"] == "running"):
            raise Conflict("Las fuentes o el expediente cambiaron. Actualiza la búsqueda completa.")
        ids = {r["id"] for r in case["identification"]["requests"]}
        results = previous.get("results", [])
        if (len(results) != len(ids) or {r["request_id"] for r in results} != ids
                or not any(r["status"] == "error" for r in results)):
            raise Conflict("No hay un análisis completo con solicitudes fallidas para reintentar.")
        return previous

    _RETAIN_SOURCE_META_FIELDS = (
        "version",
        "sha256",
        "validity",
        "review_status",
        "document_status",
        "verification_status",
        "validity_from",
        "validity_until",
        "collection_id",
        "category",
        "extraction_status",
        "title",
        "origin",
    )

    def _retain_untargeted_findings(
        self,
        case_id,
        case,
        previous,
        target_set,
        sources,
        base_inputs,
        reader_policy,
        *,
        labels_digest=None,
    ):
        """Conserva hallazgos previos de otras peticiones al actualizar un subconjunto."""
        if not previous or previous.get("status") not in {"ready", "error"}:
            return []
        prev_results = previous.get("results") or []
        if not prev_results:
            return []
        if self._scope_revoked(case_id, previous, current=case["allowed_collection_ids"]):
            return []
        if previous.get("analysis_version") != SOURCE_ANALYSIS_VERSION:
            return []
        if not _matches_reader(previous, reader_policy):
            return []
        expected_engine = "unified_v2" if self.uses_unified_retrieval else "RA"
        if previous.get("retrieval_engine", "RA") != expected_engine:
            return []
        if previous.get("validity_period_policy") != base_inputs.get("validity_period_policy"):
            return []
        if previous.get("reference_date") != base_inputs.get("reference_date"):
            return []
        if previous.get("case_version") is not None and previous["case_version"] != case["version"]:
            return []
        if (
            labels_digest is not None
            and previous.get("sector_labels_digest", EMPTY_SECTOR_LABELS_DIGEST) != labels_digest
        ):
            return []
        if (
            "verifications_fingerprint" in previous
            and previous["verifications_fingerprint"] != base_inputs.get("verifications")
        ):
            return []
        if not _same_generation(previous, base_inputs["retrieval"]):
            return []
        req_ids = {r["id"] for r in case["identification"]["requests"]}
        prev_ids = {r.get("request_id") for r in prev_results}
        if prev_ids != req_ids or not target_set.issubset(req_ids):
            return []

        local_by_id = {(s.get("id") or s.get("source_id")): s for s in sources}
        prev_local_by_id = {
            (s.get("id") or s.get("source_id")): s for s in (previous.get("source_snapshot") or [])
        }
        corpus_ids: set[str] = set()
        corpus_expected_validity: dict[str, str] = {}
        retained = []

        def _local_meta_unchanged(sid: str, ref: dict | None = None) -> bool:
            cur = local_by_id.get(sid)
            if not cur:
                return False
            if ref is not None:
                if "version" in ref and cur.get("version") != ref.get("version"):
                    return False
                if "sha256" in ref and cur.get("sha256") != ref.get("sha256"):
                    return False
                if "validity" in ref and cur.get("validity") != ref.get("validity"):
                    return False
            prev_src = prev_local_by_id.get(sid)
            if prev_src is None:
                return False
            return all(
                cur.get(field) == prev_src.get(field) for field in self._RETAIN_SOURCE_META_FIELDS
            )

        for finding in prev_results:
            if finding["request_id"] in target_set:
                continue
            for support in finding.get("supports", []):
                sid = support.get("source_id")
                if isinstance(sid, str) and sid.startswith("doc_"):
                    corpus_ids.add(sid)
                    if support.get("validity") is not None:
                        corpus_expected_validity[sid] = support["validity"]
                elif not _local_meta_unchanged(sid, support):
                    return []
            for doc in finding.get("candidate_documents", []):
                sid = doc.get("source_id")
                if isinstance(sid, str) and sid.startswith("doc_"):
                    corpus_ids.add(sid)
                elif not _local_meta_unchanged(sid, doc):
                    return []
            for item in (*finding.get("checks", []), *finding.get("missing", [])):
                for sid in item.get("linked_source_ids", []) or []:
                    if isinstance(sid, str) and sid.startswith("doc_"):
                        corpus_ids.add(sid)
                    elif sid in local_by_id or sid in prev_local_by_id:
                        if not _local_meta_unchanged(sid):
                            return []
            retained.append(deepcopy(finding))
        if corpus_ids:
            if self.library.visible_source_ids(case_id, corpus_ids) != corpus_ids:
                return []
            corpus = getattr(self.library, "corpus", None)
            if corpus is not None and corpus_expected_validity:
                for sid, exp_val in corpus_expected_validity.items():
                    meta = corpus.get_source(sid, case_id)
                    if not meta or meta.get("validity") != exp_val:
                        return []
        return retained

    @staticmethod
    def requires_external(case, mapping):
        requests = (case.get("identification") or {}).get("requests", [])
        if needs_external(requests, mapping):
            return True
        if not requests:
            return False
        # Un listado puede heredar del encabezado el periodo o la entidad.
        return needs_external(build_source_requests(case))

    def start(
        self,
        case_id,
        version,
        *,
        retry_analysis=False,
        retry_failed_only=False,
        target_request_ids=None,
        external_targets=None,
    ):
        started = time.monotonic()
        with self.lock:
            self.cases.assert_open(case_id)
            if getattr(self, "initial_review", None):
                self.initial_review.assert_allowed(case_id)
            index_state, sources, chunks, entry, catalog = self._search_snapshot(
                case_id, with_catalog=True,
            )
            generation = digest(index_state)
            # Every input that can contribute text to a finding belongs to this
            # same permission snapshot, including catalog-only documents and checks.
            with self.library.lock:
                if generation != self._generation(case_id):
                    raise Conflict("La Biblioteca o sus permisos cambiaron. Actualiza la búsqueda.")
                if catalog is None:
                    catalog = self.catalog(case_id)
                sector_labels, retrieval_info = _library_sector_labels_snapshot(
                    self.library, case_id
                )
                case, sources, chunks, fingerprint, base_inputs, _ = self._inputs_bundle(
                    case_id, _catalog=catalog, _retrieval_info=retrieval_info,
                    _snapshot=(sources, chunks)
                )
                applications = (self.verifications.active_applications(case, sources)
                                if self.verifications else [])
            labels_digest, has_retrieval_labels = retrieval_info
            if case["status"] != "confirmed":
                raise Conflict("Confirma primero las solicitudes identificadas.")
            if case["version"] != version:
                raise Conflict("El expediente cambió. Recarga antes de buscar fuentes.")
            if case_id in self.active:
                raise Conflict("La búsqueda de este expediente ya está en curso.")
            self._require_unified_if_forced()
            if not self.settings.api_key and self.assessor is None:
                raise ValueError(
                    "Falta configurar OpenAI para evaluar la pertinencia de las fuentes."
                )
            corpus_eligible = self._corpus_eligible_count(case_id, case["allowed_collection_ids"])
            if (not sources and corpus_eligible == 0
                    and not self.requires_external(case, None)):
                raise ValueError(
                    "Carga al menos una norma o un soporte de este caso antes de buscar."
                )
            previous = self.library.latest_run(case_id)
            reader_policy = self.reader_policy()
            targets = [rid for rid in dict.fromkeys(target_request_ids or []) if rid]
            if retry_analysis and retry_failed_only:
                raise Conflict("Elige reintentar los errores o actualizar todo el análisis.")
            if targets and (retry_analysis or retry_failed_only):
                raise Conflict("No se puede combinar actualización dirigida con reintento general.")
            if targets:
                valid_ids = {r["id"] for r in case["identification"]["requests"]}
                targets = [rid for rid in targets if rid in valid_ids]
                if not targets:
                    raise Conflict("La petición seleccionada ya no existe.")
            if retry_failed_only:
                previous = self.validate_failed_retry(case_id, version)
            matches_previous = self._matches_fingerprint(
                previous,
                fingerprint,
                base_inputs,
                case_id,
                sector_labels=sector_labels,
            )
            previous_generation = (previous or {}).get("index_generation")
            generation_changed = bool(previous_generation and previous_generation != generation)
            if generation_changed:
                matches_previous = False
            if retry_failed_only and not matches_previous:
                raise Conflict("Las fuentes cambiaron. Actualiza la búsqueda completa.")
            retry_semantic = (
                previous and previous.get("retrieval_warning")
                and retrieval_signature(self.settings.data_dir)["semantic_installed"]
            )
            refresh_external = self.requires_external(case, previous)
            if (
                previous
                and not retry_analysis
                and not retry_failed_only
                and not targets
                and matches_previous
                and _matches_reader(previous, reader_policy)
                and previous["status"] == "ready"
                and not refresh_external
                and not retry_semantic
            ):
                return self.get(case_id)
            retrieval_attempt = ""
            if previous and matches_previous:
                retrieval_attempt = previous.get("retrieval_attempt", "")
            if (
                retry_semantic
                or retry_analysis
                or retry_failed_only
                or targets
                or generation_changed or refresh_external
            ):
                retrieval_attempt = uuid4().hex
            # La aplicación de una comprobación humana cambia el resultado, pero
            # no exige repetir recuperación/IA de fuentes idénticas.
            retrieval = base_inputs["retrieval"]
            analysis_payload = {
                "analysis_version": SOURCE_ANALYSIS_VERSION,
                "reader_policy": reader_policy,
                "original": case["sha256"], "pages": case.get("pages"),
                "document_context": document_context_signature(case),
                "metadata": {k: v for k, v in case["identification"].items()
                             if k != "requests"}, "sources": sources,
                "catalog": catalog, "model": self.settings.model,
                "retrieval": retrieval,
                "collections": case["allowed_collection_ids"],
            }
            temporal_inputs = {
                key: base_inputs[key] for key in ("reference_date", "validity_period_policy")
                if key in base_inputs
            }
            # El apoyo documental de RA depende de todas las consultas del escrito.
            titles = self._search_titles(case)
            if (digest(titles) if titles else None) != base_inputs.get("ra_titles_digest"):
                raise Conflict("Cambió la identificación. Actualiza la búsqueda.")
            analysis_payload.update(temporal_inputs)
            if has_retrieval_labels:
                analysis_payload["sector_labels_digest"] = labels_digest
            # Si solo cambian otras peticiones, RA vuelve a localizar los pasajes.
            # El grafo exige la misma solicitud y la misma lista ordenada de candidatos
            # para reutilizar la lectura, incluso cuando el catálogo queda intacto.
            keys = _analysis_keys(analysis_payload, case["identification"]["requests"], titles)
            if retry_failed_only:
                retained = [deepcopy(r) for r in previous["results"] if r["status"] != "error"]
                retry_ids = [r["request_id"] for r in previous["results"] if r["status"] == "error"]
            elif targets:
                retained = self._retain_untargeted_findings(
                    case_id,
                    case,
                    previous,
                    set(targets),
                    sources,
                    base_inputs,
                    reader_policy,
                    labels_digest=labels_digest,
                )
                retry_ids = list(targets) if retained else []
            else:
                retained = []
                retry_ids = []
            prior_read = None
            recheck_only = False
            saved_labels_digest = (
                previous.get("sector_labels_digest", EMPTY_SECTOR_LABELS_DIGEST)
                if previous
                else None
            )
            same_labels = bool(
                previous
                and (
                    saved_labels_digest == labels_digest
                    or (
                        "sector_labels_digest" in previous
                        and saved_labels_digest
                        == _library_legacy_labels_digest(
                            self.library, case_id, sector_labels=sector_labels
                        )
                    )
                )
            )
            if (previous and previous.get("status") == "ready"
                    and _same_generation(previous, retrieval)
                    and (reader_policy["reader"]
                         or previous.get("reader_inputs_digest") == keys["reader_inputs_digest"])
                    and previous.get("reader_policy") == reader_policy
                    and previous.get("analysis_version") == SOURCE_ANALYSIS_VERSION
                    and previous.get("validity_period_policy")
                    == base_inputs.get("validity_period_policy")
                    and previous.get("analysis_fingerprint")
                    and same_labels and not (retry_failed_only or retry_semantic)):
                # Una actualización explícita o externa sí debe evaluar de nuevo.
                # El checkpoint anterior solo orienta el cotejo de pasajes vigentes.
                recheck_only = bool(retry_analysis or targets or refresh_external)
                if recheck_only or previous["analysis_fingerprint"] != keys["analysis_fingerprint"]:
                    prior_read = (
                        previous["analysis_fingerprint"], previous.get("retrieval_attempt"),
                    )
            run = dict(
                **temporal_inputs,
                id=uuid4().hex,
                index_generation=generation,
                **keys,
                sector_labels_digest=labels_digest,
                analysis_version=SOURCE_ANALYSIS_VERSION,
                retrieval_engine=retrieval.get("mode", "RA"),
                reader_policy=reader_policy,
                case_id=case_id,
                case_version=case["version"],
                status="running",
                fingerprint=fingerprint,
                results=retained,
                source_count=len(sources) + corpus_eligible,
                source_snapshot=sources,
                allowed_collection_ids=case["allowed_collection_ids"],
                searched_at=now(),
                error=None,
                completed_count=len(retained),
                total_count=len(case["identification"]["requests"]),
                stale=False,
                retrieval_attempt=retrieval_attempt,
                retry_request_ids=retry_ids,
                target_request_ids=list(targets),
                external_targets=(external_targets if external_targets is not None
                                  else targets or retry_ids),
                retained_untargeted=bool(retained),
                verifications_fingerprint=base_inputs.get("verifications"),
                corpus_fingerprint=retrieval.get("corpus"),
                vector_index=retrieval.get("vector_index"),
                retry_of_run_id=(
                    previous["id"] if (retry_failed_only or (targets and retained)) else None
                ),
                passage_selection_version=PASSAGE_SELECTION_VERSION,
                shared_checks=group_checks(retained),
            )
            reusable = {}
            if (refresh_external and previous and matches_previous and not targets
                    and not retry_analysis and not retry_failed_only
                    and not retry_semantic and _matches_reader(previous, reader_policy)
                    and previous["status"] == "ready"):
                run["evidence_run_id"] = previous.get("evidence_run_id", previous["id"])
                reusable = {r["request_id"]: r for r in previous["results"]}
            self.library.save_run(run)
            self.active.add(case_id)
            try:
                self.pool.submit(
                    self.run,
                    case,
                    chunks,
                    run,
                    base_inputs=base_inputs,
                    analysis_payload=analysis_payload,
                    has_retrieval_labels=has_retrieval_labels,
                    entry=entry,
                    index_state=index_state,
                    titles=titles,
                    catalog=catalog,
                    applications=applications,
                    prior_read=prior_read,
                    recheck_only=recheck_only,
                    sector_labels=sector_labels,
                    started=started,
                    reusable=reusable,
                )
            except Exception:
                self.active.discard(case_id)
                raise
            return self.progress(case_id)

    def _publish_secop(self, case, run, secop, check_scope):
        """Una lectura cerrada puede dar paso a una nueva instantánea, nunca mutarla."""
        staged = [item for item in secop.staged if not item.duplicate]
        if not staged:
            return
        case_id = case["id"]
        with self.library.lock:
            check_scope()
            self.cases.assert_open(case_id)
            current = self.cases.get(case_id)
            if current["status"] != "confirmed" or current["version"] != case["version"]:
                raise Conflict("El expediente cambió antes de incorporar SECOP II.")
            if getattr(self, "initial_review", None):
                self.initial_review.assert_allowed(case_id)
            if set(self.library.linked_collections(case_id)) != set(run["allowed_collection_ids"]):
                raise Conflict("El ámbito de consulta cambió antes de incorporar SECOP II.")
            self.library.store_batch(staged)
            run.pop("evidence_run_id", None)
            new_ids = {s.source["id"] for s in staged}
            run["secop_changed_request_ids"] = [
                r["request_id"] for r in run["results"]
                if any(log.get("source_id") in new_ids for log in r.get("secop_lookups", []))
            ]
            catalog = self.catalog(case_id)
            sources = _eligible_catalog(catalog)
            _, _, _, fingerprint, base, _ = self._inputs_bundle(
                case_id, _catalog=catalog, _snapshot=(sources, []),
            )
            # SECOP ya modificó el catálogo local. No repetir esa escritura ni
            # atribuir a otra generación los hallazgos obtenidos antes del lote.
            if not _same_generation(run, base["retrieval"]):
                raise Conflict("Cambió el índice al incorporar SECOP II. Actualiza la búsqueda.")
            # El historial del catálogo original conserva su propia identidad.
            # No enlazar citas nuevas a la instantánea que precedió a la consulta.
            run.update(
                id=uuid4().hex, secop_parent_run_id=run["id"], source_snapshot=sources,
                index_generation=self._generation(case_id), fingerprint=fingerprint,
                verifications_fingerprint=base.get("verifications"),
                analysis_fingerprint=digest([run["analysis_fingerprint"], fingerprint]),
                source_count=len(sources) + self._corpus_eligible_count(
                    case_id, case["allowed_collection_ids"]),
            )

    @track_case("sources", "case")
    def run(
        self, case, chunks, run, *, base_inputs, analysis_payload, has_retrieval_labels,
        index_state, titles, **options,
    ):
        case_id = case["id"]
        retrieval = base_inputs["retrieval"]
        try:
            for attempt in range(2):
                try:
                    self._run_attempt(
                        case, chunks, run, index_state=index_state, titles=titles,
                        retrieval=retrieval, **options,
                    )
                    break
                except IndexGenerationChanged:
                    # Los futuros y la sesión ya se cerraron. No arrastrar hallazgos,
                    # controles compartidos ni checkpoints de la generación anterior.
                    run.update(results=[], shared_checks=[], completed_count=0, request_states={},
                               secop_pending={}, retained_untargeted=False, retry_request_ids=[],
                               retry_of_run_id=None)
                    for key in ("evidence_run_id", "first_local_ms", "retrieval_progress",
                                "retrieval_warning"):
                        run.pop(key, None)
                    if attempt:
                        raise
                    self.cases.assert_open(case_id)
                    if self.cases.get(case_id)["version"] != case["version"]:
                        raise Conflict("El expediente cambió. Actualiza la búsqueda.")
                    retrieval = self.replacement_signature(case_id, index_state, retrieval)
                    run.update(
                        **_analysis_keys({**analysis_payload, "retrieval": retrieval},
                                         case["identification"]["requests"], titles),
                        fingerprint=_fingerprint_with_labels(
                            {**base_inputs, "retrieval": retrieval}, run["sector_labels_digest"],
                            has_retrieval_labels,
                        ),
                        source_count=len(run["source_snapshot"]) + self._corpus_eligible_count(
                            case_id, index_state["scope"]),
                        corpus_fingerprint=retrieval["corpus"],
                        vector_index=retrieval["vector_index"],
                        retrieval_attempt=uuid4().hex, generation_retries=1,
                    )
                    options.update(prior_read=None, reusable=None, recheck_only=False)
                    with self.library.lock:
                        self.library.save_run(run)
        except Exception as exc:
            run.update(status="error", error=user_error(exc))
        finally:
            try:
                with self.library.lock:
                    if self._scope_revoked(case_id, run):
                        run.update(status="error", error="Cambió el permiso de las fuentes.",
                                   results=[], shared_checks=[], completed_count=0)
                        self._indexes.discard(run["index_generation"])
                    self.library.save_run(run)
            finally:
                with self.lock:
                    self.active.discard(case_id)

    def _run_attempt(
        self, case, chunks, run, *, catalog, applications, prior_read=None, recheck_only=False,
        sector_labels=None, retrieval, entry=None, index_state, titles, started=None, reusable=None,
    ):
        started = started or time.monotonic()
        owned_assessor = None
        owned_ocr_verifier = None
        search = None
        secop = None
        case_id = case["id"]
        check_catalog = self.watch_catalog(case_id, index_state, retrieval=retrieval)

        def check_access():
            if self._scope_revoked(case_id, run):
                raise Conflict("Cambió el permiso de las fuentes. Actualiza la búsqueda.")

        def check_scope():
            check_access()
            check_catalog()

        def save_progress():
            with self.library.lock:
                # Una edición marca el análisis como desactualizado. Conservar el
                # estado de cada solicitud, sin entregar más pasajes al lector.
                check_access()
                progress = run
                if secop is not None:
                    # No entregar al navegador un ID provisional antes del lote.
                    progress = {**run, "secop_pending": secop.pending()}
                    if secop.staged:
                        visible = [r for r in run["results"] if not r.get("secop_lookups")]
                        progress.update(results=visible, shared_checks=group_checks(visible))
                self.library.save_run_progress(progress)

        try:
            assessor = self.assessor
            if assessor is None:
                owned_assessor = assessor = OpenAISourceAssessor(
                    self.settings.api_key, self.settings.model,
                    service_tier=self.settings.source_service_tier,
                    fast_model=self.settings.resolved_fast_model,
                    auxiliary_reasoning_effort=self.settings.auxiliary_reasoning_effort,
                    provenance_checker=getattr(self.library, "provenance_receipt", None),
                    **assessment_options(self.settings),
                )
            ocr_verifier = self.ocr_verifier
            if (
                ocr_verifier is None
                and getattr(self.settings, "ocr_vision_verify", False)
                and self.settings.api_key
                and self.assessor is None
            ):
                from .ocr_vision_verifier import OcrVisionVerifier

                owned_ocr_verifier = ocr_verifier = OcrVisionVerifier(
                    self.settings.api_key,
                    self.settings.resolved_fast_model,
                    self.settings.data_dir,
                    self.library,
                    service_tier=self.settings.general_service_tier,
                    reasoning_effort=self.settings.auxiliary_reasoning_effort,
                )
            check_scope()
            catalog = [s for s in catalog
                       if s.get("sha256") != case["sha256"] and not is_constancia(s)]
            last_progress_save = 0.0

            def index_progress(progress):
                nonlocal last_progress_save
                run["retrieval_progress"] = {"phase": "indexing", **progress}
                if time.monotonic() - last_progress_save >= 2:
                    save_progress()
                    last_progress_save = time.monotonic()

            requests = build_source_requests(
                case,
                allowed_collection_ids=run.get("allowed_collection_ids", []),
                reference_date=(run["reference_date"] if "reference_date" in run
                                else self._case_reference_date(case)),
            )
            targets = set(run.get("external_targets") or ())
            retained_ids = {r["request_id"] for r in run["results"]}
            outstanding = [r for r in requests if r["id"] not in retained_ids]
            received_date = confirmed_receipt(case, requests)
            secop = AutomaticSecop(
                self.library, self.secop_connector, case_id,
                [r for r in outstanding if not targets or r["id"] in targets],
                received_date=received_date, assessor=assessor,
            )
            if secop.pending():
                save_progress()
            search = self.prepare_search(
                case, requests, titles, index_state, run["source_snapshot"], chunks, entry,
                check_scope, progress=index_progress,
            )
            chunks, semantic = search.rows, search.semantic
            with operation("library.audit_inventory"):
                audit_chunks = ([row for row in chunks if not is_constancia(row)]
                                if any(is_constancia(s) for s in run["source_snapshot"])
                                else chunks)
                audit_view = (CatalogInventory(requests[0], catalog, audit_chunks)
                              if requests else None)
                # Un solo cotejo por expediente. Las pistas se usan únicamente para
                # localizar pasajes del inventario autorizado de esta generación.
                document_map = (prepare_document_map(case, self.library, catalog)
                                if audit_view and audit_view.case_passages else None)
                check_scope()
            run["retrieval_warning"] = semantic.warning
            run["retrieval_progress"] = {"phase": "searching", **semantic.diagnostics}
            if (semantic.diagnostics.get("budget_exhausted") and self.semantic_preparation
                    and retrieval_signature(self.settings.data_dir)["semantic_installed"]):
                try:
                    with operation("library.queue_vectors"):
                        self.semantic_preparation.enqueue(run["source_snapshot"])
                except Exception:
                    # Una cola auxiliar no debe perder pasajes recuperables ni
                    # convertir una limitación de cobertura en un fallo del caso.
                    logger.warning("No se pudo encolar la preparación semántica pendiente.")
            order = {request["id"]: i for i, request in enumerate(requests)}
            concurrency = self.request_concurrency
            run["concurrency"] = concurrency
            run["request_states"] = {r["id"]: "completed" if r["id"] in retained_ids else "queued"
                                     for r in requests}
            # Initialize SQLite/WAL once before concurrent connections open it.
            checkpoint_path = str(self.settings.data_dir / "source_checkpoints.sqlite")
            with SqliteSaver.from_conn_string(checkpoint_path) as warmup:
                warmup.get_tuple({"configurable": {"thread_id": "__schema_initialization__"}})

            if sector_labels is None:
                sector_labels = self.library.sector_labels(case["id"])

            def locate(request, followup=None, *, local_only=False):
                check_scope()
                with operation("library.retrieve", request_id=request["id"]):
                    selected = retrieve(
                        request, chunks, index=search, semantic=semantic,
                        sector_labels=sector_labels,
                        **({"followup": followup} if followup else {}),
                    )
                check_scope()
                if local_only:
                    return [row for row in selected if not is_constancia(row)]
                ids = set(contract_ids(request_text(request)))
                selected = [row for row in selected if not is_constancia(row)
                            or ids.intersection(contract_ids(row.get("title", "")))]
                # La detección se apoya en todos los indicios cotejables y solapa la red
                # con la lectura visual. Un hallazgo ambiguo no acredita el contrato.
                secop.discover(request, selected, followup)
                if owned_assessor is not None and self.uses_unified_retrieval:
                    selected = choose(request, selected, followup=bool(followup))
                if ocr_verifier is not None and any(c.get("needs_review") for c in selected):
                    with operation("sources.ocr_vision_verify", request_id=request["id"]):
                        selected = ocr_verifier.verify_candidates(case_id, selected)
                    check_scope()
                if not followup:
                    run.setdefault("first_local_ms", round((time.monotonic() - started) * 1000))
                return selected

            def enriched(request, selected):
                check_scope()
                rows = secop.enrich(request, selected)
                check_scope()
                return rows

            def evaluate(request):
                with operation("sources.request", request_id=request["id"]):
                    return evaluate_request(request)

            def evaluate_request(request):
                prior = (reusable or {}).get(request["id"])
                if prior:
                    check_scope()
                    unchanged = secop.refresh_unchanged(request, prior)
                    if unchanged:
                        check_scope()
                        return unchanged
                    if not prior.get("secop_lookups") and not secop.requested(request["id"]):
                        return prior
                with SqliteSaver.from_conn_string(
                    str(self.settings.data_dir / "source_checkpoints.sqlite")
                ) as saver:
                    request["request_intent"] = classify_request_intent(request)
                    config = _request_checkpoint(
                        case["id"], request, run.get("analysis_fingerprint", run["fingerprint"]),
                        run.get("retrieval_attempt"),
                    )
                    prior_config = (_request_checkpoint(case["id"], request, *prior_read)
                                    if prior_read else None)
                    from .tabular_answers import FieldPreparation

                    fields = FieldPreparation(
                        self.library, secop, received_date, case.get("sha256"))
                    graph = build_source_graph(
                        lambda req, chunks: enriched(req, batch.get(req, chunks)),
                        assessor, saver, prior_config=prior_config, recheck_only=recheck_only,
                        case_passages=audit_view.case_passages,
                        document_map=document_map,
                        followup=lambda req, query: enriched(req, batch.followup(req, query)),
                        local_followup=lambda req, q: batch.followup(req, q, local_only=True),
                        review_external=secop.review, field_preview=fields.preview,
                        field_filter=fields.filter_followup,
                        check_scope=check_scope,
                        independent_ocr_read=run["reader_policy"]["independent_ocr_read"])
                    try:
                        check_scope()
                        snapshot = graph.get_state(config)
                        if snapshot.values.get("finding") and not snapshot.next:
                            finding = snapshot.values["finding"]
                        else:
                            initial = (
                                None if snapshot.values else {"request": request, "chunks": []}
                            )
                            finding = graph.invoke(initial, config)["finding"]
                        check_scope()
                        finding = secop.annotate(request, finding)
                        scoped_request = catalog_audit(
                            request, finding, catalog, chunks=audit_chunks, view=audit_view,
                            retrieval_error=semantic.warning,
                        )
                        finding = apply_evidence_contract(scoped_request, finding,
                                                          applications=applications)
                        finding = fields.finish(request, finding)
                        check_scope()
                        if self.verifications:
                            records = []
                            for declaration in finding.get("verifications", []):
                                source = next(s for s in finding["supports"]
                                              if s["source_id"] == declaration["source_id"])
                                records.append(self.verifications.record_antecedent(
                                    case, source, declaration["passage"], declaration["fact"],
                                    declaration["basis"], declaration.get("attributed_to"),
                                    request_ids=[request["id"]]))
                            finding["verifications"] = records
                        if semantic.warning:
                            finding = {**finding, "warnings": list(dict.fromkeys(
                                [*finding.get("warnings", []), semantic.warning]
                            ))}
                        return finding
                    except IndexGenerationChanged:
                        raise
                    except Exception as exc:
                        return secop.annotate(request, failed_finding(request["id"], exc))

            # Los lectores locales no deben quedar en cola tras una espera de red.
            outstanding.sort(key=lambda r: secop.requested(r["id"]))
            with (
                ParallelSearch(
                    self.search_workers, outstanding, locate, check_scope=check_scope,
                    generation=run["index_generation"],
                ) as batch,
                ThreadPoolExecutor(
                    max_workers=concurrency, thread_name_prefix="source-request"
                ) as workers,
            ):
                pending = {}
                remaining = iter(outstanding)

                def fill_slots():
                    while len(pending) < concurrency:
                        request = next(remaining, None)
                        if request is None:
                            break
                        run["request_states"][request["id"]] = "searching"
                        pending[submit_context(workers, evaluate, request)] = request
                    save_progress()

                fill_slots()
                while pending:
                    finished, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for future in finished:
                        request = pending.pop(future)
                        try:
                            finding = future.result()
                        except IndexGenerationChanged:
                            raise
                        except Exception as exc:
                            finding = failed_finding(request["id"], exc)
                        if run["retrieval_engine"] == "unified_v2":
                            # Un lector puede devolver un fallo ordinario o una cancelación
                            # cuando otro hilo ya invalidó el lote.
                            check_scope()
                        run["results"].append(finding)
                        run["results"].sort(key=lambda item: order[item["request_id"]])
                        run["request_states"][request["id"]] = (
                            "error" if finding["status"] == "error" else "completed")
                    run["shared_checks"] = group_checks(run["results"])
                    run["completed_count"] = len(run["results"])
                    run["retrieval_warning"] = semantic.warning
                    run["retrieval_progress"] = {"phase": "searching", **semantic.diagnostics}
                    fill_slots()
            if run["retrieval_engine"] == "unified_v2":
                check_scope()
            self._publish_secop(case, run, secop, check_scope)
            run["secop_pending"] = {}
            errors = sum(f["status"] == "error" for f in run["results"])
            run.update(
                status="error" if errors else "ready",
                error=f"No se pudieron evaluar {errors} solicitudes. "
                "Reintenta para recuperar el avance."
                if errors
                else None,
            )
            run["retrieval_progress"]["phase"] = "completed"
        except Exception:
            if secop is not None and secop.staged:
                run.update(results=[], shared_checks=[], completed_count=0, secop_pending={})
            raise
        finally:
            if secop is not None:
                secop.close()
            if search is not None and hasattr(search, "close"):
                search.close()
            if owned_ocr_verifier is not None:
                owned_ocr_verifier.close()
            if owned_assessor is not None:
                owned_assessor.close()

    def close(self):
        self._closing.set()
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.search_workers.shutdown(wait=True, cancel_futures=True)
        self.semantic_model.clear()
        self._indexes.clear()
