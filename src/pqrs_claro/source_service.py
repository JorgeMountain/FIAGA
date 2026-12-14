"""Coordina búsquedas por solicitud sin modificar la identificación confirmada."""

import logging
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from copy import deepcopy
from dataclasses import dataclass
from uuid import uuid4

from langgraph.checkpoint.sqlite import SqliteSaver

from .config import MAX_SOURCE_CONCURRENCY, Settings
from .evidence_contract import apply_evidence_contract, catalog_audit, group_checks
from .performance_metrics import operation, submit_context, track_case
from .ra_titles import search_titles
from .request_intent import classify_request_intent
from .service import user_error
from .source_assessment import OpenAISourceAssessor
from .source_context import CONTEXT_VERSION, build_source_requests
from .source_graph import build_source_graph
from .source_library import (
    EMPTY_SECTOR_LABELS_DIGEST,
    digest,
    sector_labels_legacy_signature,
    sector_labels_retrieval_signature,
)
from .source_passages import PASSAGE_SELECTION_VERSION, diagnostic
from .source_ra import RAIndex
from .source_search import SearchSession, authorized_rows, retrieve
from .source_semantic import (
    MODEL_FILE,
    MODEL_KEY,
    MODEL_REVISION,
    ResidentSemanticModel,
    SemanticIndex,
)
from .source_validity import effective_case_reference_date
from .storage import Conflict, now

SOURCE_ANALYSIS_VERSION = 31
# Version the prompt, schema and validation policy used by a reader checkpoint.
SOURCE_READER_POLICY_VERSION = 15
# Only searches whose catalog includes a bounded edition depend on this policy.
VALIDITY_PERIOD_POLICY_VERSION = 2
INTERACTIVE_SEMANTIC_BUDGET_SECONDS = 15
logger = logging.getLogger(__name__)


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
        if (viewing_saved and policy["reader_version"] == 15
                and run.get("status") in {"ready", "error"}):
            if saved == {**{k: v for k, v in policy.items() if k != "independent_ocr_read"},
                         "reader_version": 10}:
                return True
            return saved in ({**policy, "reader_version": 12}, {**policy, "reader_version": 14})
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


@dataclass(frozen=True)
class PreparedCorpus:
    """One authorized corpus. Readers, question vectors and rankings remain per search."""

    generation: str
    revision: tuple
    sources: list
    chunks: list
    terms: dict
    pending_term_sources: frozenset[str]
    vectors: dict | None
    input_sha: str
    compiled: RAIndex


class SourceService:
    def __init__(self, settings, cases, library, *, assessor=None, verifications=None):
        self.settings, self.cases, self.library = settings, cases, library
        self.assessor = assessor
        self.verifications = verifications
        self.semantic_preparation = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sources")
        self.semantic_model = ResidentSemanticModel()
        self.lock = threading.RLock()
        self.active = set()
        self.retrieval_lock = threading.Lock()
        self._index_entry: PreparedCorpus | None = None

    def _generation(self, case_id):
        return digest(self.library.retrieval_generation(case_id))

    def _search_snapshot(self, case_id):
        # Retain a reference while checking the originals, so that UI reads and
        # permission updates can continue during the (potentially long) file I/O.
        with self.library.lock:
            index_state = self.library.retrieval_generation(case_id, verify_model=True)
            entry = self._index_entry
            if entry is not None and entry.generation != digest(index_state):
                self._index_entry = entry = None
        if entry is None:
            sources, chunks = self.library.snapshot(case_id)
        else:
            try:
                self.library.verify_originals(entry.sources)
            except Exception:
                with self.library.lock:
                    if self._index_entry is entry:
                        self._index_entry = None
                raise
            sources, chunks = entry.sources, entry.chunks
        return index_state, sources, chunks, entry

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
        return {"provider": provider, "reader": key, "model": self.settings.model,
                "reader_version": SOURCE_READER_POLICY_VERSION,
                "independent_ocr_read": getattr(self.settings, "independent_ocr_read",
                                                Settings.independent_ocr_read),
                "passage_version": PASSAGE_SELECTION_VERSION}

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
            "retrieval": retrieval_signature(self.settings.data_dir),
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

    def progress(self, case_id):
        """Estado para sondeo; un resultado terminal siempre valida su vigencia."""
        with self.library.lock:
            case = self.cases.get(case_id)
            run = self.library.latest_run(case_id, compact=True)
            if run and run["status"] == "running" and not self._scope_revoked(case_id, run):
                # Partial findings have the same permission boundary as final citations.
                # Polling a modern run only checks its collection links.
                return {**run, "stale": None, "freshness_checked": False}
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
            return self._checked_map(case, run, _catalog)

    def _checked_map(self, case, run, _catalog=None):
        case_id = case["id"]
        # A caller already holding library.lock may share this exact read within
        # one validation. Nothing is cached across requests or changes of scope.
        catalog = self.catalog(case_id) if _catalog is None else _catalog
        # Es el mismo alcance de scoped(evidence_only=True), sin decodificar
        # dos veces los metadatos del catálogo para una sola validación.
        sources = [source for source in catalog
                   if source.get("category") != "archive_only"
                   and ("extraction_status" not in source
                        or source["extraction_status"] in {"ready", "partial"})]
        collections = self.library.linked_collections(case_id)
        if run and self._scope_revoked(case_id, run, current=collections):
            # Free-text findings, pending actions and catalog audits may all quote
            # the withdrawn source. Only publish process state from this old run.
            return dict(
                id=run["id"], case_id=case_id,
                status="running" if run["status"] == "running" else "stale",
                stale=True, scope_revoked=True, results=[], shared_checks=[],
                source_count=len(sources), searched_at=run.get("searched_at"),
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
        if not run:
            return dict(
                status="idle",
                results=[],
                source_count=len(sources),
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
        return {
            **run,
            "status": "stale" if stale and run["status"] != "running" else run["status"],
            "stale": stale,
            "source_count": len(sources),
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

    def start(self, case_id, version, *, retry_analysis=False, retry_failed_only=False):
        with self.lock:
            self.cases.assert_open(case_id)
            if getattr(self, "initial_review", None):
                self.initial_review.assert_allowed(case_id)
            index_state, sources, chunks, entry = self._search_snapshot(case_id)
            generation = digest(index_state)
            # Every input that can contribute text to a finding belongs to this
            # same permission snapshot, including catalog-only documents and checks.
            with self.library.lock:
                if generation != self._generation(case_id):
                    raise Conflict("La Biblioteca o sus permisos cambiaron. Actualiza la búsqueda.")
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
            if not self.settings.api_key and self.assessor is None:
                raise ValueError(
                    "Falta configurar OpenAI para evaluar la pertinencia de las fuentes."
                )
            if not sources:
                raise ValueError(
                    "Carga al menos una norma o un soporte de este caso antes de buscar."
                )
            previous = self.library.latest_run(case_id)
            reader_policy = self.reader_policy()
            if retry_analysis and retry_failed_only:
                raise Conflict("Elige reintentar los errores o actualizar todo el análisis.")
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
            if (
                previous
                and not retry_analysis
                and not retry_failed_only
                and matches_previous
                and _matches_reader(previous, reader_policy)
                and previous["status"] == "ready"
                and not retry_semantic
            ):
                return self.get(case_id)
            retrieval_attempt = ""
            if previous and matches_previous:
                retrieval_attempt = previous.get("retrieval_attempt", "")
            if retry_semantic or retry_analysis or retry_failed_only or generation_changed:
                retrieval_attempt = uuid4().hex
            # La aplicación de una comprobación humana cambia el resultado, pero
            # no exige repetir recuperación/IA de fuentes idénticas.
            analysis_payload = {
                "analysis_version": SOURCE_ANALYSIS_VERSION,
                "reader_policy": reader_policy,
                "original": case["sha256"], "pages": case.get("pages"),
                "document_context": document_context_signature(case),
                "metadata": {k: v for k, v in case["identification"].items()
                             if k != "requests"}, "sources": sources,
                "catalog": catalog, "model": self.settings.model,
                "retrieval": retrieval_signature(self.settings.data_dir),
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
            reader_inputs_digest = digest(analysis_payload)
            analysis_fingerprint = digest([
                reader_inputs_digest, case["identification"]["requests"], titles,
            ])
            retained = ([deepcopy(r) for r in previous["results"] if r["status"] != "error"]
                        if retry_failed_only else [])
            retry_ids = ([r["request_id"] for r in previous["results"] if r["status"] == "error"]
                         if retry_failed_only else [])
            prior_read = None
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
                    and (reader_policy["reader"]
                         or previous.get("reader_inputs_digest") == reader_inputs_digest)
                    and previous.get("reader_policy") == reader_policy
                    and previous.get("analysis_version") == SOURCE_ANALYSIS_VERSION
                    and previous.get("validity_period_policy")
                    == base_inputs.get("validity_period_policy")
                    and previous.get("analysis_fingerprint")
                    and previous["analysis_fingerprint"] != analysis_fingerprint
                    and same_labels
                    and not (retry_analysis or retry_failed_only or retry_semantic)):
                prior_read = (previous["analysis_fingerprint"], previous.get("retrieval_attempt"))
            run = dict(
                **temporal_inputs,
                id=uuid4().hex,
                index_generation=generation,
                analysis_fingerprint=analysis_fingerprint,
                reader_inputs_digest=reader_inputs_digest,
                sector_labels_digest=labels_digest,
                analysis_version=SOURCE_ANALYSIS_VERSION,
                retrieval_engine="RA",
                reader_policy=reader_policy,
                case_id=case_id,
                status="running",
                fingerprint=fingerprint,
                results=retained,
                source_count=len(sources),
                source_snapshot=sources,
                allowed_collection_ids=case["allowed_collection_ids"],
                searched_at=now(),
                error=None,
                completed_count=len(retained),
                total_count=len(case["identification"]["requests"]),
                stale=False,
                retrieval_attempt=retrieval_attempt,
                retry_request_ids=retry_ids,
                retry_of_run_id=previous["id"] if retry_failed_only else None,
                passage_selection_version=PASSAGE_SELECTION_VERSION,
                shared_checks=group_checks(retained),
            )
            self.library.save_run(run)
            self.active.add(case_id)
            try:
                self.pool.submit(
                    self.run,
                    case,
                    chunks,
                    run,
                    entry=entry,
                    vector_key=index_state.get("vector_cache_key"),
                    titles=titles,
                    catalog=catalog,
                    applications=applications,
                    prior_read=prior_read,
                    sector_labels=sector_labels,
                )
            except Exception:
                self.active.discard(case_id)
                raise
            return self.progress(case_id)

    @track_case("sources", "case")
    def run(
        self, case, chunks, run, *, catalog, applications, prior_read=None, sector_labels=None,
        entry=None, vector_key=None, titles=None,
    ):
        owned_assessor = None
        case_id = case["id"]

        def check_scope():
            if self._scope_revoked(case_id, run):
                raise Conflict("Cambió el permiso de las fuentes. Actualiza la búsqueda.")

        def save_progress():
            with self.library.lock:
                check_scope()
                self.library.save_run_progress(run)

        try:
            assessor = self.assessor
            if assessor is None:
                owned_assessor = assessor = OpenAISourceAssessor(
                    self.settings.api_key, self.settings.model,
                    service_tier=self.settings.source_service_tier,
                )
            check_scope()
            material_revision = self.library.retrieval_cache_revision()
            if entry is not None and (
                entry.revision != material_revision or entry.input_sha != case["sha256"]
            ):
                entry = None
            catalog = [s for s in catalog if s.get("sha256") != case["sha256"]]
            snapshot_chunks = chunks
            if entry is None:
                chunks = authorized_rows(
                    chunks, case_id, run.get("allowed_collection_ids", []), case["sha256"]
                )
                terms, pending_term_sources = self.library.prepared_terms_for_sources(
                    {chunk["source_id"] for chunk in chunks}
                )
            else:
                chunks = entry.compiled.rows
                terms, pending_term_sources = entry.terms, entry.pending_term_sources
                if pending_term_sources:
                    additions, pending_term_sources = self.library.prepared_terms_for_sources(
                        pending_term_sources
                    )
                    if additions:
                        terms = terms | additions
            # No bloquear la primera consulta hasta indexar toda la biblioteca.
            # La recuperación léxica mantiene su alcance completo y el canal
            # semántico declara su cobertura real; el resto se prepara aparte.
            semantic = SemanticIndex(
                self.settings.data_dir / "semantic",
                model_factory=self.semantic_model,
                vector_key=vector_key,
                matrix_cache_bytes=self.settings.semantic_matrix_cache_mb * 1024 * 1024,
                preparation_budget_seconds=INTERACTIVE_SEMANTIC_BUDGET_SECONDS,
            )
            last_progress_save = 0.0

            def index_progress(progress):
                nonlocal last_progress_save
                run["retrieval_progress"] = {"phase": "indexing", **progress}
                if time.monotonic() - last_progress_save >= 2:
                    save_progress()
                    last_progress_save = time.monotonic()

            with operation("library.semantic_prepare"):
                vectors = entry.vectors if entry is not None else None
                if vectors is not None:
                    semantic.use_document_vectors(vectors)
                else:
                    semantic.prepare(chunks, progress=index_progress)
                    if semantic.diagnostics.get("complete") and not semantic.warning:
                        vectors = semantic.prepared_document_vectors()
            requests = build_source_requests(
                case,
                allowed_collection_ids=run.get("allowed_collection_ids", []),
                reference_date=(run["reference_date"] if "reference_date" in run
                                else self._case_reference_date(case)),
            )
            with self.retrieval_lock, operation("library.ra_prepare"):
                check_scope()
                compiled = entry.compiled if entry and terms is entry.terms else None
                search = SearchSession(
                    chunks, requests, semantic, titles=titles, prepared_terms=terms,
                    compiled=compiled,
                )
                check_scope()
            # Los vectores incompletos se vuelven a preparar en la siguiente ejecución.
            with self.library.lock:
                if (material_revision is not None
                        and run["index_generation"] == self._generation(case_id)
                        and material_revision == self.library.retrieval_cache_revision()):
                    self._index_entry = PreparedCorpus(
                        run["index_generation"], material_revision, run["source_snapshot"],
                        snapshot_chunks, terms, pending_term_sources, vectors,
                        case["sha256"], search.compiled,
                    )
            run["retrieval_warning"] = semantic.warning
            run["retrieval_progress"] = {"phase": "searching", **semantic.diagnostics}
            if (semantic.diagnostics.get("budget_exhausted") and self.semantic_preparation
                    and retrieval_signature(self.settings.data_dir)["semantic_installed"]):
                try:
                    self.semantic_preparation.enqueue(run["source_snapshot"])
                except Exception:
                    # Una cola auxiliar no debe perder pasajes recuperables ni
                    # convertir una limitación de cobertura en un fallo del caso.
                    logger.warning("No se pudo encolar la preparación semántica pendiente.")
            order = {request["id"]: i for i, request in enumerate(requests)}
            concurrency = self.request_concurrency
            run["concurrency"] = concurrency
            retained_ids = {r["request_id"] for r in run["results"]}
            run["request_states"] = {r["id"]: "completed" if r["id"] in retained_ids else "queued"
                                     for r in requests}
            # Initialize SQLite/WAL once before concurrent connections open it.
            checkpoint_path = str(self.settings.data_dir / "source_checkpoints.sqlite")
            with SqliteSaver.from_conn_string(checkpoint_path) as warmup:
                warmup.get_tuple({"configurable": {"thread_id": "__schema_initialization__"}})

            if sector_labels is None:
                sector_labels = self.library.sector_labels(case["id"])

            def locate(request, _):
                with self.retrieval_lock:
                    check_scope()
                    with operation("library.retrieve", request_id=request["id"]):
                        selected = retrieve(
                            request,
                            chunks,
                            index=search,
                            semantic=semantic,
                            sector_labels=sector_labels,
                        )
                        check_scope()
                        return selected

            def evaluate(request):
                with operation("sources.request", request_id=request["id"]):
                    return evaluate_request(request)

            def evaluate_request(request):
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
                    graph = build_source_graph(
                        locate, assessor, saver, prior_config=prior_config, check_scope=check_scope,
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
                        scoped_request = catalog_audit(request, finding, catalog, chunks=chunks,
                                                       retrieval_error=semantic.warning)
                        finding = apply_evidence_contract(scoped_request, finding,
                                                          applications=applications)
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
                    except Exception as exc:
                        return failed_finding(request["id"], exc)

            with ThreadPoolExecutor(
                max_workers=concurrency, thread_name_prefix="source-request"
            ) as workers:
                pending = {}
                remaining = iter(r for r in requests if r["id"] not in retained_ids)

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
                        except Exception as exc:
                            finding = failed_finding(request["id"], exc)
                        run["results"].append(finding)
                        run["results"].sort(key=lambda item: order[item["request_id"]])
                        run["request_states"][request["id"]] = (
                            "error" if finding["status"] == "error" else "completed")
                    run["shared_checks"] = group_checks(run["results"])
                    run["completed_count"] = len(run["results"])
                    run["retrieval_warning"] = semantic.warning
                    run["retrieval_progress"] = {"phase": "searching", **semantic.diagnostics}
                    fill_slots()
            errors = sum(f["status"] == "error" for f in run["results"])
            run.update(
                status="error" if errors else "ready",
                error=f"No se pudieron evaluar {errors} solicitudes. "
                "Reintenta para recuperar el avance."
                if errors
                else None,
            )
            run["retrieval_progress"]["phase"] = "completed"
        except Exception as exc:
            run.update(status="error", error=user_error(exc))
        finally:
            try:
                with self.library.lock:
                    if self._scope_revoked(case_id, run):
                        run.update(status="error", error="Cambió el permiso de las fuentes.",
                                   results=[], shared_checks=[], completed_count=0)
                        if (self._index_entry is not None
                                and self._index_entry.generation == run["index_generation"]):
                            self._index_entry = None
                    self.library.save_run(run)
            finally:
                try:
                    if owned_assessor is not None:
                        owned_assessor.close()
                finally:
                    with self.lock:
                        self.active.discard(case["id"])

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.semantic_model.clear()
        self._index_entry = None
