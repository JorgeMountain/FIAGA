"""Borradores por solicitud con fuentes vigentes, avance durable y revisión humana."""

import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from copy import deepcopy
from time import perf_counter
from uuid import uuid4

from langgraph.checkpoint.sqlite import SqliteSaver

from .answer_coverage import DETAIL_POLICY_HASH
from .claim_grounding import LINE_POLICY, grounding
from .claim_totals import for_claims
from .draft_repair import has_repair_targets
from .draft_store import DraftStore
from .evidence_contract import normalize_pending, pending_identity, source_version
from .evidence_partial import evidence_partial, has_contradiction
from .intake_drafting import drafting_context
from .models import DomainError
from .performance_metrics import operation, submit_context, track_case
from .procedure_scope import PROCEDURE_SCOPE_POLICY_HASH
from .secop_partial import partial_answer
from .selective_repair import REVIEW_POLICY
from .service import user_error
from .source_context import build_source_requests
from .source_library import SourceScopeError, digest
from .source_scope import source_in_scope
from .source_service import (
    _library_legacy_labels_digest,
    _library_retrieval_labels_digest,
)
from .source_validity import case_reference_date, effective_case_reference_date
from .storage import Conflict, now
from .text_trust import is_vision_verified

DRAFT_VERSION = 30
PILOT_DRAFT_VERSION = 31


def _act_limits(chunk, support, scope, limits):
    """Recuperar el rol del acta solo al cotejar su original. El proyecto no acredita identidad."""
    from .act_evidence import kind

    meta = support.get("retrieval_metadata") or {}
    live = chunk.get("retrieval_metadata") or {}
    # En la misma lectura puede haber un modificatorio. Conservar sus límites
    # y referencias en el cotejo, sin convertirlo en un acta ni en prueba de identidad.
    for key in ("identity_conflict", "mention_only", "review_only", "partial_extract",
                "row_example", "contradiction", "is_external_case_antecedent", "origin_case_id"):
        if meta.get(key) or live.get(key):
            limits[key] = meta.get(key) or live[key]
    if meta.get("contract_refs"):
        limits["contract_refs"] = list(dict.fromkeys([
            *meta["contract_refs"], *(live.get("contract_refs") or []),
        ]))
    if "unverified" in (meta.get("contract_match"), live.get("contract_match")):
        limits["contract_match"] = "unverified"
        return
    if (meta.get("doc_family") != "act" or chunk.get("doc_family") != "act"
            or support.get("doc_family", "act") != "act" or meta.get("lane") != "documental"):
        return
    target = kind(chunk["quote"])
    if (not target or kind(chunk.get("title") or "") != target
            or support.get("title") != chunk.get("title")
            or meta.get("dossier_role") != "acta_" + target
            or meta.get("contract_match") != "project_only"
            or any(live.get(k, meta[k]) != meta[k] for k in
                   ("doc_family", "dossier_role", "contract_match"))
            or any(limits.get(k) for k in limits if k != "contract_refs")
            or not all(source_version(chunk).values()) or len(str(chunk.get("sha256"))) != 64
            or source_version(chunk) != source_version(support)
            or chunk.get("collection_id") != support.get("collection_id")
            or any(not source_in_scope(scope, s) or s.get("case_id") or s.get("origin_case_id")
                   or s.get("category") != "historical_attachment" or not s.get("is_latest")
                   or s.get("validity") in ("superseded", "repealed") or s.get("needs_review")
                   or s.get("method") != "native" or s.get("extraction_status") != "ready"
                   for s in (chunk, support))):
        return
    limits.update(dossier_role=meta["dossier_role"], contract_match="project_only")


def _secop_partial_state(request, finding):
    """Permitir un borrador parcial únicamente con citas verificadas de esta petición."""
    logs = finding.get("secop_lookups", [])
    if (not request or not finding.get("supports") or finding.get("status") == "error"
            or has_contradiction(finding)):
        return None
    from .tabular_answers import table_paragraphs

    tables = table_paragraphs(finding)
    if not tables and (not logs or not (
        finding.get("secop_pending") or any(t.get("incomplete") for t in logs)
    )):
        return None
    draft = (
        partial_answer(request, {**finding, "secop_pending": True}, with_matrix=True)
        if tables else partial_answer(request, finding)
    )
    if tables:
        draft = draft or {"paragraphs": [], "pending": list(finding.get("missing", [])),
                          "status": "needs_evidence"}
        draft["paragraphs"].extend(tables)
    if draft is None:
        return None
    verified = {
        entry["source_id"] for entry in logs
        if entry.get("status") == "verified" and entry.get("source_id")
    }
    if tables:
        verified.update(s["source_id"] for s in finding["supports"] if s.get("tabular_query"))
    supports = {s["chunk_id"]: s["source_id"] for s in finding["supports"]}
    if not draft.get("paragraphs"):
        return None
    for paragraph in draft["paragraphs"]:
        cited = set(paragraph.get("cited_chunk_ids") or [])
        if (not paragraph.get("text", "").strip() or not cited <= supports.keys()
                or not any(supports[cid] in verified for cid in cited)):
            return None
    reason = next(
        (p["description"] for p in draft.get("pending", []) if p.get("description")),
        "Completar la verificación de SECOP II antes de aprobar la respuesta.",
    )
    return {
        "draft": draft,
        "checks": {
            "status": "needs_changes",
            "issues": [{"code": "tabular_pending" if tables else "secop_pending",
                        "description": reason, "paragraph_index": None}],
            "local_checks": [],
        },
    }


def _recheck_tables(library, case_id, finding, partial, *, staged=()):
    """Un total se contrasta con la consulta entera, nunca con una fila de ejemplo."""
    from .tabular_answers import report_for_attachment

    paragraphs = partial["draft"]["paragraphs"]
    cited = {cid for p in paragraphs for cid in p["cited_chunk_ids"]}
    for support in finding["supports"]:
        if support["chunk_id"] in cited and support.get("tabular_query"):
            report_for_attachment(library, case_id, support, staged=staged)
            partial["checks"]["local_checks"].append({
                "code": "tabular_report_verified", "passed": True,
                "description": "Se reprodujo el informe completo y se cotejaron sus totales. "
                               "La fila de referencia por sí sola no acredita el agregado.",
            })


class _InputsChanged(Exception):
    """Las entradas dejaron de corresponder al borrador que se está preparando."""


class _GuardedEngine:
    def __init__(self, engine, check):
        self.engine, self.check_inputs = engine, check
        self.timings = {}

    def _call(self, method, args):
        self.check_inputs()
        started = perf_counter()
        try:
            return getattr(self.engine, method)(*args)
        finally:
            timing = self.timings.setdefault(method, {"calls": 0, "seconds": 0.0})
            timing["calls"] += 1
            timing["seconds"] = round(timing["seconds"] + perf_counter() - started, 3)

    def plan(self, *args):
        return self._call("plan", args)

    def write(self, *args):
        return self._call("write", args)

    def check(self, *args):
        return self._call("check", args)

    @property
    def numeric_review(self):
        return getattr(self.engine, "numeric_review", False)

    @property
    def can_repair(self):
        return callable(getattr(self.engine, "repair", None))

    def repair(self, *args):
        return self._call("repair", args)

    def check_partial(self, library, case_id, request, finding, partial, *, staged=()):
        """Mismos controles en la bandeja y en la preparación por lotes."""
        contrast = None
        if has_contradiction(finding):
            # Regenerar el contraste desde las líneas y las comprobaciones originales.
            # Ni un texto editado ni el cierre de un control pueden heredar esta vía.
            draft = partial["draft"]
            pending = draft.get("pending", [])
            contrast = evidence_partial(request, finding, pending)
            if (not contrast or contrast["draft"] != draft
                    or partial["checks"]["status"] != "needs_changes"
                    or not DraftService._same_controls(request, finding, draft)):
                raise ValueError("No se pudo reproducir la discrepancia y sus controles.")
            partial = contrast
            partial["checks"]["local_checks"].append({
                "code": "contrasting_passages_verified", "passed": True,
                "description": "Se reprodujeron las versiones atribuidas. El cotejo sigue abierto.",
            })
        _recheck_tables(library, case_id, finding, partial, staged=staged)
        if (finding.get("tabular_result") or {}).get("mode") in {"grouped", "records"}:
            # Los agregados proceden de la reproducción completa realizada arriba.
            # La fila de anclaje por sí sola nunca acredita el texto ni las cifras.
            from .tabular_answers import scoped_plan, table_paragraphs

            plan = scoped_plan(request)
            anchors = [r for r in finding["supports"] if r.get("tabular_query")]
            allowed = request.get("allowed_collection_ids", [])
            expected = table_paragraphs(finding)
            paragraphs = partial["draft"]["paragraphs"]
            if (not plan or len(anchors) != 1 or not expected
                    or finding.get("request_id") != request.get("id")
                    or request.get("case_id") != case_id
                    or anchors[0].get("collection_id") not in allowed
                    or paragraphs[:len(expected)] != expected
                    or (contrast is None and paragraphs != expected)
                    or (contrast is not None and (plan["mode"] != "records"
                                                   or len(paragraphs) <= len(expected)))
                    or partial["draft"]["status"] != "needs_evidence"
                    or not partial["draft"].get("pending")):
                raise ValueError("No se pudo verificar la respuesta contra la matriz.")
            saved = anchors[0]["tabular_query"]["plan"]
            if not saved.get("sheet_id") or saved != {**plan, "sheet_id": saved["sheet_id"]}:
                raise ValueError("La consulta de la matriz no corresponde a la petición actual.")
            partial["checks"]["local_checks"].append({
                "code": "matrix_statements_verified", "passed": True,
                "description": "Se reprodujeron los filtros, las cifras y el texto de cada "
                               "párrafo con la matriz autorizada.",
            })
            return partial
        if contrast is not None:
            return partial
        # Un parcial sin localización no puede heredar el trato de un lector antiguo.
        finding = for_claims(finding)
        draft = partial["draft"]
        finding.setdefault("citation_locations", [])
        audit = grounding(finding, draft["paragraphs"], request=request)
        if (not audit.validate()[1]
                and callable(getattr(self.engine, "check_partial", None))):
            local, issues = self._call("check_partial", (request, finding, draft))
        else:
            local, issues = audit.validate([])
        partial["checks"]["local_checks"].extend(local)
        partial["checks"]["issues"].extend(issues)
        return partial


class DraftService:
    def __init__(self, settings, cases, library, sources_service, engine=None):
        self.settings, self.cases, self.library = settings, cases, library
        self.sources_service, self.engine = sources_service, engine
        self.store = DraftStore(settings.data_dir)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="drafts")
        self.lock = threading.RLock()
        self.active = set()
        self.reviews = None
        self._validation_cache = {}

    def _case_snapshot(self, case_id):
        case = self.cases.get(case_id)
        received = effective_case_reference_date(case, self.cases)
        if received != case_reference_date(case):
            case["corrected_reference_date"] = received
        return case

    def _review_policy(self):
        if getattr(self.settings, "numeric_review", False):
            return {"numeric_review_policy": REVIEW_POLICY}
        return {}

    def _fingerprint(self, case, source_run):
        intake = getattr(self, "initial_review", None)
        initial_inputs = {}
        if intake and intake.required(case):
            initial = intake.saved(case["id"])
            initial_inputs = {
                "initial_review_revision": initial["revision"],
                "initial_review_status": initial["status"],
            }
        # Una comprobación de la misma ficha en otra hora no cambia las citas.
        # Los estados, versiones, pendientes y documentos siguen formando parte
        # de la huella. El historial de envíos queda en el mapa de fuentes.
        findings = []
        for result in source_run.get("results", []):
            if result.get("secop_lookups"):
                result = {**result, "secop_lookups": [
                    {k: v for k, v in trace.items() if k not in {
                        "operation_id", "queried_at", "duration_ms", "attempts", "duplicate"
                    }} for trace in result["secop_lookups"]
                ]}
            findings.append(result)
        return digest(
            {
                **initial_inputs,
                "identification": case["identification"],
                "case_version": case["version"],
                "case_status": case["status"],
                **({"corrected_reference_date": case["corrected_reference_date"]}
                   if "corrected_reference_date" in case else {}),
                "source_run_id": source_run.get("evidence_run_id", source_run.get("id")),
                "source_results": findings,
                **({"secop_partial_version": 2}
                   if any(f.get("secop_pending") for f in findings) else {}),
                "source_fingerprint": source_run.get("fingerprint"),
                "model": self.settings.model,
                "draft_version": (PILOT_DRAFT_VERSION
                                  if self.settings.procedure_scope_pilot else DRAFT_VERSION),
                "detail_policy": DETAIL_POLICY_HASH,
                **self._review_policy(),
                **({"procedure_scope_policy": PROCEDURE_SCOPE_POLICY_HASH}
                   if self.settings.procedure_scope_pilot else {}),
            }
        )

    def _validation_key(self, case_id):
        intake = getattr(self, "initial_review", None)
        case = self._case_snapshot(case_id)
        source_run = self.library.latest_run(case_id, compact=True)
        labels_digest, has_retrieval_labels = _library_retrieval_labels_digest(
            self.library, case_id
        )
        legacy_key = {}
        if (
            source_run
            and "sector_labels_digest" in source_run
            and source_run["sector_labels_digest"] != labels_digest
        ):
            legacy_key["legacy_sector_labels_digest"] = _library_legacy_labels_digest(
                self.library, case_id
            )
        return digest({
            "case": case,
            "catalog_revision": self.library.catalog_revision(),
            **({"sector_labels_digest": labels_digest} if has_retrieval_labels else {}),
            **legacy_key,
            "source_run": source_run,
            "current_index_generation": (
                self.library.retrieval_generation(case_id)
                if source_run and source_run.get("index_generation") else None
            ),
            "verifications": self.sources_service.verification_fingerprint(case_id, None),
            "initial_review": intake.saved(case_id) if intake and intake.required(case) else None,
            "management": self.cases.management.get(case_id) if self.cases.management else None,
            "model": self.settings.model,
            "retrieval": self.sources_service.retrieval_signature(),
            "reader_policy": self.sources_service.reader_policy(),
            **self._review_policy(),
        })

    def _current(self, case_id):
        with self.library.lock:
            key = self._validation_key(case_id)
            cached = self._validation_cache.get(case_id)
            if cached and cached[0] == key:
                return deepcopy(cached[1])
            case = self._case_snapshot(case_id)
            catalog = self.sources_service.catalog(case_id)
            source_run = self.sources_service.get(case_id, compact=True, _catalog=catalog)
            current = (
                case["status"] == "confirmed"
                and source_run["status"] in {"ready", "error"}
                and not source_run.get("stale")
            )
            if getattr(self, "initial_review", None) and self.initial_review.required(case):
                current = current and self.initial_review.get(
                    case_id, _catalog=catalog, include_plan=False)["can_prepare"]
            result = case, source_run, self._fingerprint(case, source_run), current
            # A separate process may update the library while we read it. Only
            # reuse a validation whose inputs remained identical throughout.
            if self._validation_key(case_id) == key:
                if len(self._validation_cache) >= 8 and case_id not in self._validation_cache:
                    self._validation_cache.pop(next(iter(self._validation_cache)))
                self._validation_cache[case_id] = key, deepcopy(result)
            return result

    def progress(self, case_id):
        """Estado ligero para sondeo; un resultado terminal siempre valida vigencia y originales."""
        run = self.store.latest(case_id)
        if not run or run["status"] != "running":
            return self.get(case_id)
        if self.library.run_scope_revoked(case_id, run.get("source_run_id")):
            return {
                **run,
                "status": "stale",
                "stale": True,
                "results": [],
                "completed_count": 0,
                "error": "Cambió el permiso de consulta. Actualiza las fuentes del expediente.",
            }
        return {**run, "stale": False, "freshness_checked": False}

    def get(self, case_id):
        run = self.store.latest(case_id)
        if not run:
            case = self.cases.get(case_id)
            return dict(
                id=None,
                case_id=case_id,
                status="idle",
                stale=False,
                results=[],
                completed_count=0,
                total_count=case["request_count"],
                current_request_id=None,
                current_step=None,
                error=None,
                requires_human_review=True,
            )
        case, _, fingerprint, current = self._current(case_id)
        stale = run.get("stale", False) or not current or run["fingerprint"] != fingerprint
        ids = {s["source_id"] for result in run["results"] for s in result.get("supports", [])}
        if self.library.run_scope_revoked(case_id, run.get("source_run_id")) or (
            stale and self.library.visible_source_ids(case_id, ids) != ids
        ):
            # Plans, checks and prose can repeat a passage even without a citation ID.
            return {**run, "status": "stale", "stale": True, "results": [], "completed_count": 0,
                    "error": "Cambió el permiso de consulta. Actualiza las fuentes del expediente."}
        if not stale:
            try:
                self.cases.original(case_id)
                for source_id in {
                    support["source_id"]
                    for result in run["results"]
                    for support in result.get("supports", [])
                }:
                    self.library.original(source_id, case_id)
            except (ValueError, KeyError):
                stale = True
        return {**run, "status": "stale" if stale else run["status"], "stale": stale}

    def _inputs(self, case_id, version):
        case, run, findings, fingerprint, _ = self._inputs_with_chunks(case_id, version)
        return case, run, findings, fingerprint

    def _inputs_with_chunks(self, case_id, version):
        """Expose the reconciled passages to this same review synchronization only."""
        with self.library.lock:
            case, source_run, fingerprint, current = self._current(case_id)
            if case["status"] != "confirmed":
                raise Conflict("Confirma primero las solicitudes identificadas.")
            if case["version"] != version:
                raise Conflict("El expediente cambió. Recarga antes de preparar borradores.")
            if not current:
                raise Conflict(
                    "Actualiza y completa el mapa de fuentes antes de preparar borradores."
                )
            self.cases.original(case_id)
            findings = source_run.get("results", [])
            # _current valida todo el catálogo. Para cotejar citas materializamos
            # únicamente los originales usados por el mapa, no la biblioteca entera.
            selected = {source["source_id"] for finding in findings
                        for source in [*finding.get("supports", []),
                                       *finding.get("control_refs", []),
                                       *finding.get("candidate_documents", [])]}
            selected_chunks = {
                s["chunk_id"]
                for finding in findings
                for s in [*finding.get("supports", []), *finding.get("control_refs", [])]
                if s.get("chunk_id")
            } | {
                frag["chunk_id"]
                for finding in findings
                for doc in finding.get("candidate_documents", [])
                for frag in doc.get("chunks", [])
                if frag.get("chunk_id")
            }
            try:
                has_corpus_ids = getattr(self.library, "corpus", None) is not None and any(
                    isinstance(sid, str) and sid.startswith("doc_") for sid in selected
                )
                if has_corpus_ids:
                    _, chunks = self.library.snapshot(
                        case_id, source_ids=selected, chunk_ids=selected_chunks
                    )
                else:
                    _, chunks = self.library.snapshot(case_id, source_ids=selected)
            except SourceScopeError as exc:
                raise Conflict(str(exc)) from exc
            by_chunk = {chunk["chunk_id"]: chunk for chunk in chunks}
            request_ids = [request["id"] for request in case["identification"]["requests"]]
            if len(findings) != len(request_ids) or {
                finding.get("request_id") for finding in findings
            } != set(request_ids):
                raise Conflict("El mapa no contiene una evaluación completa de cada solicitud.")
            scope = dict(case_id=case_id,
                         allowed_collection_ids=self.library.linked_collections(case_id))
            reconciled = {}
            for finding in findings:
                if finding.get("status") == "error":
                    continue
                supports, seen = [], set()
                has_act = any((s.get("retrieval_metadata") or {}).get("doc_family") == "act"
                              for s in finding.get("supports", []))
                for support in finding.get("supports", []):
                    chunk_id = support.get("chunk_id")
                    chunk = by_chunk.get(chunk_id)
                    fields = (
                        "source_id",
                        "quote",
                        "page",
                        "line_start",
                        "line_end",
                        "version",
                        "sha256",
                    )
                    if (
                        not chunk
                        or chunk_id in seen
                        or any(support.get(field) != chunk.get(field) for field in fields)
                    ):
                        raise Conflict(
                            "Una cita del mapa dejó de corresponder a las fuentes permitidas."
                        )
                    seen.add(chunk_id)
                    extra = {"reason": support.get("reason", ""), "role": support.get("role")}
                    # Al rematerializar las líneas no perder las restricciones que
                    # llegaron con la unidad normativa o el ejemplo seleccionado.
                    metadata = support.get("retrieval_metadata") or {}
                    limits = {k: metadata[k] for k in (
                        "review_only", "partial_extract", "row_example", "article_status",
                        "article_number", "inferred_doc_status",
                    ) if k in metadata}
                    if (has_act and chunk.get("lane") == "documental"
                            and chunk.get("doc_family") in {"act", "contract_record"}
                            and support.get("role") == "historical_evidence"):
                        _act_limits(chunk, support, scope, limits)
                    if (chunk.get("lane") == "tabular" and metadata.get("lane") == "tabular"
                            and metadata.get("contract_match") == "exact"):
                        # El contraste vuelve a comprobar el ID sobre la fila íntegra.
                        limits["contract_match"] = "exact"
                    if limits:
                        extra["retrieval_metadata"] = {**(chunk.get("retrieval_metadata") or {}),
                                                       **limits}
                    if receipt := support.get("provenance_receipt"):
                        if self.library.provenance_receipt(case_id, support) != receipt:
                            raise Conflict(
                                "Cambió la procedencia de una cita. Actualiza las fuentes."
                            )
                        extra["provenance_receipt"] = receipt
                        # El cotejo local necesita esta señal después de volver a leer
                        # el pasaje. La comprobación sigue exigiendo ambos objetos,
                        # contraparte y referencia exactas antes de redactar.
                        if (chunk.get("lane") == "documental"
                                and metadata.get("matrix_period_check") is True):
                            extra.setdefault("retrieval_metadata", {})["matrix_period_check"] = True
                    if support.get("tabular_query") and chunk.get("lane") == "tabular":
                        extra["tabular_query"] = support["tabular_query"]
                    if support.get("sap_citation") and chunk.get("lane") == "tabular":
                        extra["sap_citation"] = support["sap_citation"]
                    if support.get("dossier_citation") and chunk.get("lane") == "documental":
                        extra["dossier_citation"] = support["dossier_citation"]
                    if support.get("ocr_vision_verified") and support.get("ocr_verification"):
                        candidate = {
                            **chunk,
                            "needs_review": False,
                            "ocr_vision_verified": True,
                            "ocr_verification": support["ocr_verification"],
                        }
                        if is_vision_verified(candidate):
                            extra["needs_review"] = False
                            extra["ocr_vision_verified"] = True
                            extra["ocr_verification"] = support["ocr_verification"]
                    supports.append({**chunk, **extra})
                documents, document_ids = [], set()
                selected_ids = {support["source_id"] for support in supports}
                for document in finding.get("candidate_documents", []):
                    source_id = document.get("source_id")
                    if source_id in document_ids or not document.get("chunks"):
                        raise Conflict("El inventario de candidatos requiere actualizar su mapa.")
                    document_ids.add(source_id)
                    verified_chunks, chunk_ids = [], set()
                    original = None
                    for fragment in document["chunks"]:
                        chunk_id = fragment.get("chunk_id")
                        original = by_chunk.get(chunk_id)
                        if (
                            not original
                            or chunk_id in chunk_ids
                            or any(
                                document.get(key) != original.get(key)
                                for key in ("source_id", "document_id", "version")
                            )
                            or any(
                                fragment.get(key) != original.get(key)
                                for key in (
                                    "quote",
                                    "page",
                                    "line_start",
                                    "line_end",
                                    "location_kind",
                                )
                            )
                        ):
                            raise Conflict(
                                "Un candidato no corresponde a las fuentes permitidas del mapa."
                            )
                        chunk_ids.add(chunk_id)
                        verified_chunks.append(
                            {
                                key: original.get(key)
                                for key in (
                                    "chunk_id",
                                    "page",
                                    "line_start",
                                    "line_end",
                                    "quote",
                                    "location_kind",
                                )
                            }
                        )
                    documents.append(
                        {
                            **{
                                key: original.get(key)
                                for key in (
                                    "source_id",
                                    "document_id",
                                    "version",
                                    "title",
                                    "filename",
                                    "category",
                                )
                            },
                            "location_status": "candidate_located",
                            "selected_as_support": source_id in selected_ids,
                            "chunks": verified_chunks,
                        }
                    )
                reconciled[finding["request_id"]] = {
                    **finding,
                    "supports": supports,
                    "candidate_documents": documents,
                }
                # El mapa y los adaptadores de evaluación no proporcionan borradores.
                reconciled[finding["request_id"]].pop("_checked_partial", None)
                if finding.get("secop_lookups"):
                    # Solo el generador local necesita identificar las fichas
                    # verificadas. Los candidatos se conservan en el mapa original.
                    reconciled[finding["request_id"]]["secop_lookups"] = [
                        {k: entry[k] for k in ("source_id", "status", "query", "incomplete",
                                              "listing", "version") if k in entry}
                        for entry in finding["secop_lookups"]
                        if entry.get("status") == "verified"
                        and entry.get("source_id") in selected_ids
                    ]
                current = reconciled[finding["request_id"]]
                external = current.get("secop_lookups") or any(
                    s.get("tabular_query") for s in supports
                )
                if external and current.get("citation_locations") is None:
                    # Un informe reproducible o una ficha identificada no sustituyen
                    # las líneas que faltan al revisar prosa libre de un parcial.
                    current["citation_locations"] = []
            case["allowed_collection_ids"] = scope["allowed_collection_ids"]
            return case, source_run, reconciled, fingerprint, by_chunk

    @staticmethod
    def _support_signature(supports):
        return [
            (s.get("chunk_id"), s.get("source_id"), s.get("version"), s.get("sha256"))
            for s in (supports or [])
        ]

    @staticmethod
    def _same_controls(request, finding, draft):
        def controls(items):
            return [
                {k: v for k, v in item.items() if k not in {"resolution", "origins"}}
                for item in items
            ]

        pending = normalize_pending(request, finding, [])
        return (controls(pending) == controls(draft.get("pending", []))
                and all(DraftService._is_open_pending(p) for p in draft.get("pending", [])))

    @staticmethod
    def _same_partial(request, finding, draft):
        """Reproducir sin IA el texto y los controles antes de cambiar de mapa."""
        if not DraftService._same_controls(request, finding, draft):
            return False
        refreshed = evidence_partial(request, finding, draft.get("pending", []))
        return bool(refreshed and refreshed["draft"]["paragraphs"] == draft.get("paragraphs"))

    def _retained_draft_results(
        self, case, previous, all_findings, active_ids, target_set, fingerprint
    ):
        if not previous:
            return []
        policy = self._review_policy().get("numeric_review_policy")
        if previous.get("numeric_review_policy") != policy:
            return []
        if previous["fingerprint"] == fingerprint:
            return [
                deepcopy(r)
                for r in previous.get("results", [])
                if r["request_id"] not in active_ids
            ]
        if (
            target_set
            and previous.get("case_version") == case["version"]
            and previous.get("model") == self.settings.model
        ):
            retained = []
            requests = None
            for r in previous.get("results", []):
                rid = r.get("request_id")
                if rid in active_ids or rid in target_set:
                    continue
                cur = all_findings.get(rid)
                if (cur and self._support_signature(r.get("supports"))
                        == self._support_signature(cur.get("supports"))
                        and r.get("citation_locations") == cur.get("citation_locations")
                        and r.get("sufficiency", {}) == cur.get("sufficiency", {})):
                    if (r.get("draft") or {}).get("evidence_partial"):
                        if requests is None:
                            requests = {p["id"]: p for p in build_source_requests(
                                case, reference_date=case.get("corrected_reference_date")
                            )}
                        if rid not in requests or not self._same_partial(
                            requests[rid], cur, r["draft"]
                        ):
                            continue
                    retained.append(deepcopy(r))
            return retained
        return []

    def rebind_retained(self, case_id, version, *, target_request_ids):
        """Conserva borradores previos de peticiones no afectadas tras una búsqueda dirigida."""
        target_set = set(target_request_ids or [])
        if not target_set:
            return self.get(case_id)
        with self.lock:
            self.cases.assert_open(case_id)
            if case_id in self.active:
                return self.get(case_id)
            case, source_run, all_findings, fingerprint = self._inputs(case_id, version)
            previous = self.store.latest(case_id)
            if not previous or previous["fingerprint"] == fingerprint:
                return self.get(case_id)
            retained = self._retained_draft_results(
                case, previous, all_findings, set(), target_set, fingerprint
            )
            if not retained:
                return self.get(case_id)
            run = dict(
                id=uuid4().hex,
                case_id=case_id,
                status="ready" if len(retained) == case["request_count"] else "partial",
                stale=False,
                fingerprint=fingerprint,
                source_run_id=source_run["id"],
                source_fingerprint=source_run["fingerprint"],
                case_version=case["version"],
                model=self.settings.model,
                **self._review_policy(),
                draft_version=(
                    PILOT_DRAFT_VERSION if self.settings.procedure_scope_pilot else DRAFT_VERSION
                ),
                results=retained,
                completed_count=len(retained),
                total_count=case["request_count"],
                selected_request_ids=[],
                review_snapshots={},
                current_request_id=None,
                current_step=None,
                error=None,
                started_at=now(),
                finished_at=now(),
                requires_human_review=True,
            )
            self.store.save(run)
            return self.get(case_id)

    def start(
        self,
        case_id,
        version,
        *,
        ready_only=False,
        target_request_ids=None,
        force_redraft_targets=False,
    ):
        with self.lock:
            self.cases.assert_open(case_id)
            if getattr(self, "initial_review", None):
                self.initial_review.assert_allowed(case_id)
            if case_id in self.active:
                raise Conflict("Los borradores de este expediente ya se están preparando.")
            case, source_run, all_findings, fingerprint = self._inputs(case_id, version)
            findings = all_findings
            target_set = set(target_request_ids or [])
            if isinstance(force_redraft_targets, bool):
                force_set = set(target_set) if force_redraft_targets else set()
            else:
                force_set = {rid for rid in (force_redraft_targets or []) if rid}
            if not findings and not ready_only:
                raise Conflict(
                    "No hay solicitudes con un análisis de fuentes válido para redactar."
                )
            review_snapshots = {}
            if ready_only:
                rows = {r["request_id"]: r for r in self.reviews.get(case_id)["requests"]}
                allow_advisory = getattr(self.settings, "draft_with_advisory_checks", False)
                findings = {}
                for rid, finding in all_findings.items():
                    if rid not in rows or (target_set and rid not in target_set):
                        continue
                    option = self._draft_option(
                        rows[rid],
                        finding,
                        allow_advisory_checks=allow_advisory,
                        force_redraft=rid in force_set,
                    )
                    if option:
                        findings[rid] = self._reviewed_finding(finding, rows[rid])
                        if isinstance(option, dict):
                            findings[rid]["_checked_partial"] = option
                review_snapshots = {rid: self._review_input(rows[rid]) for rid in findings}
                if not findings:
                    return self.get(case_id)
            if not self.settings.api_key and self.engine is None and any(
                not findings[request["id"]].get("_checked_partial")
                and _secop_partial_state(request, findings[request["id"]]) is None
                for request in case["identification"]["requests"] if request["id"] in findings
            ):
                raise ValueError("Falta configurar OpenAI para preparar los borradores.")
            previous = self.store.latest(case_id)
            if (
                not ready_only
                and not target_set
                and not force_set
                and previous
                and previous["fingerprint"] == fingerprint
                and previous["status"] in {"ready", "partial"}
                and not previous.get("stale")
                and not any(result["status"] == "error" for result in previous["results"])
            ):
                return self.get(case_id)
            retained_results = (
                self._retained_draft_results(
                    case, previous, all_findings, set(findings), target_set | force_set, fingerprint
                )
                if ready_only
                else []
            )
            run = dict(
                id=uuid4().hex,
                case_id=case_id,
                status="running",
                stale=False,
                fingerprint=fingerprint,
                source_run_id=source_run["id"],
                source_fingerprint=source_run["fingerprint"],
                case_version=case["version"],
                model=self.settings.model,
                **self._review_policy(),
                draft_version=(PILOT_DRAFT_VERSION
                               if self.settings.procedure_scope_pilot else DRAFT_VERSION),
                results=retained_results,
                completed_count=0,
                total_count=case["request_count"],
                selected_request_ids=list(findings),
                review_snapshots=review_snapshots,
                current_request_id=None,
                current_step=None,
                error=None,
                started_at=now(),
                finished_at=None,
                requires_human_review=True,
            )
            run["completed_count"] = len(run["results"])
            self.store.save(run)
            self.active.add(case_id)
            try:
                self.pool.submit(self.run, case, findings, run)
            except Exception:
                self.active.discard(case_id)
                raise
            return self.get(case_id)

    @staticmethod
    def _review_input(row):
        return digest(
            {key: row.get(key) for key in ("pending", "facts", "paragraphs", "base_fingerprint")}
        )

    _ADVISORY_DRAFT_REASONS = frozenset({
        "validity",
        "transcription",
        "provenance",
        "issued_version",
        "applicability",
    })

    @staticmethod
    def _is_open_pending(item) -> bool:
        res = item.get("resolution")
        if not res:
            return True
        if res.get("status") == "open" or res.get("action") == "open":
            return True
        return not res.get("action") and res.get("status") != "resolved"

    @staticmethod
    def _ready_for_draft(row, finding, *, allow_advisory_checks=False, force_redraft=False):
        return bool(DraftService._draft_option(
            row, finding, allow_advisory_checks=allow_advisory_checks, force_redraft=force_redraft
        ))

    @staticmethod
    def _draft_option(row, finding, *, allow_advisory_checks=False, force_redraft=False):
        """Un parcial ya cotejado no habilita el paso al redactor de texto libre."""
        if (
            row.get("stale")
            or (row.get("paragraphs") and not (force_redraft and not row.get("edited_by")))
            or row.get("status") == "approved"
            or finding.get("status") == "error"
            or "analysis_error" in finding.get("evidence_states", [])
        ):
            return False
        if any(p.get("basis") == "contradiction" and DraftService._is_open_pending(p)
               for p in row.get("pending", [])):
            if (row.get("edited_by") or not has_contradiction(finding)
                    or any(not DraftService._is_open_pending(p) for p in row["pending"])):
                return False
            return evidence_partial(row.get("request_snapshot"), finding, row["pending"]) or False
        allow_advisory = bool(allow_advisory_checks and finding.get("supports"))
        # Si la vigencia en el cargo sigue abierta, redactar solo los hechos de
        # designación/posesión ya verificados. No gastar otra lectura para afirmar
        # una continuidad que la prueba no cubre.
        if (
            allow_advisory and not row.get("edited_by")
            and all(DraftService._is_open_pending(p) for p in row.get("pending", []))
            and any(p.get("reason_code") == "applicability" and p.get("basis") == "content_gap"
                    for p in row.get("pending", []))
            and any((s.get("provenance_receipt") or {}).get("origin") == "institutional_extract"
                    for s in finding.get("supports", []))
        ):
            limited = evidence_partial(row.get("request_snapshot"), finding, row["pending"])
            if limited:
                return limited
        for item in row.get("pending", []):
            if not item.get("blocks_approval", True):
                continue
            if not DraftService._is_open_pending(item):
                continue
            if (
                allow_advisory
                and item.get("reason_code") in DraftService._ADVISORY_DRAFT_REASONS
                and item.get("basis") != "contradiction"
                and item.get("kind") != "document"
            ):
                continue
            request = row.get("request_snapshot")
            if _secop_partial_state(request, finding) is not None:
                return True
            if row.get("edited_by") or any(
                not DraftService._is_open_pending(p) for p in row["pending"]
            ):
                return False
            return evidence_partial(request, finding, row["pending"]) or False
        return True

    @staticmethod
    def _reviewed_finding(finding, row):
        value = deepcopy(finding)
        opened, decisions = [], []
        for pending in row.get("pending", []):
            resolution = pending.get("resolution")
            if resolution and resolution.get("action") != "open":
                decisions.append(deepcopy(pending))
            else:
                opened.append({**deepcopy(pending), "resolution": {"status": "open"}})
        # Keep decisions and their attribution as inputs, never as final approval.
        closed_checks = [
            {
                **p,
                "resolution": {
                    "status": "resolved",
                    "kind": "human_decision",
                    "decision": deepcopy(p["resolution"]),
                },
            }
            for p in decisions
        ]
        value.update(missing=opened, actions=[], checks=closed_checks, human_decisions=decisions)
        selected = {s["chunk_id"]: s for s in value["supports"]}
        cited = {cid for p in decisions for cid in p["resolution"].get("cited_chunk_ids", [])}
        for source in row["available_supports"]:
            if source["chunk_id"] in cited and not source.get("check_only_for"):
                selected[source["chunk_id"]] = deepcopy(source)
        value["supports"] = list(selected.values())
        return value

    def _ensure_current(self, case_id, fingerprint, finding=None, *, full=False):
        # _current already checks the initial decision and its exact inputs.
        self.cases.assert_open(case_id)
        case, source_run, current_fingerprint, current = self._current(case_id)
        if not current or current_fingerprint != fingerprint:
            raise _InputsChanged()
        try:
            self.cases.original(case_id)
            if full:
                # Reconcile every selected citation/candidate and hash its original.
                # Rebuilding chunks for unrelated documents cannot validate a draft.
                _, _, _, final_fingerprint = self._inputs(case_id, case["version"])
                if final_fingerprint != fingerprint:
                    raise _InputsChanged()
            else:
                source_ids = {s["source_id"] for s in (finding or {}).get("supports", [])}
                source_ids.update(
                    document["source_id"]
                    for document in (finding or {}).get("candidate_documents", [])
                )
                self.library.verify_selection(case_id, source_ids)
        except (ValueError, KeyError):
            raise _InputsChanged() from None

    @staticmethod
    def _result(request, finding, state, *, suppress_on_hard_pending=False):
        checks = state.get("checks") or {
            "status": "needs_changes",
            "issues": [],
            "local_checks": [],
        }
        draft = deepcopy(
            state.get("draft") or {"status": "needs_evidence", "paragraphs": [], "pending": []}
        )
        # En modo de redacción con avisos, si el propio redactor detecta una incongruencia
        # o brecha material bloqueante no resuelta para ese pendiente concreto,
        # no publica una respuesta prematura: conserva el pendiente para validación humana.
        if suppress_on_hard_pending and draft.get("paragraphs"):
            resolved_ids = set()
            for decision in finding.get("human_decisions", []):
                if not DraftService._is_open_pending(decision):
                    if decision.get("id"):
                        resolved_ids.add(decision["id"])
                    if decision.get("check_key"):
                        resolved_ids.add(decision["check_key"])
                    try:
                        resolved_ids.add(pending_identity(decision))
                    except Exception:
                        pass

            def _decided_by_human(item) -> bool:
                if item.get("id") in resolved_ids or item.get("check_key") in resolved_ids:
                    return True
                try:
                    return pending_identity(item) in resolved_ids
                except Exception:
                    return False

            hard_pending = any(
                item.get("blocks_approval", True) is not False
                and item.get("stage", "evidence") != "fulfillment"
                and DraftService._is_open_pending(item)
                and not _decided_by_human(item)
                and (
                    item.get("reason_code") not in DraftService._ADVISORY_DRAFT_REASONS
                    or item.get("basis") == "contradiction"
                    or item.get("kind") == "document"
                )
                for item in draft.get("pending", [])
            )
            if hard_pending:
                draft["paragraphs"] = []
                draft["status"] = "needs_evidence"
        status = "needs_evidence" if checks["status"] != "passed" else draft["status"]
        return dict(
            request_id=request["id"],
            label=request["label"],
            title=request["title"],
            status=status,
            plan=state.get("plan"),
            draft={**draft, "status": status},
            checks=checks,
            repair=deepcopy(state.get("repair")),
            supports=finding["supports"],
            request_intent=finding.get("request_intent"),
            evidence_states=deepcopy(finding.get("evidence_states", [])),
            source_checks=deepcopy(finding.get("checks", [])),
            verifications=deepcopy(finding.get("verifications", [])),
            sufficiency=deepcopy(finding.get("sufficiency", {})),
            citation_locations=deepcopy(finding.get("citation_locations")),
            error=None,
        )

    @track_case("draft", "case")
    def run(self, case, findings, run):
        owned_engine = None
        try:
            from .draft_engine import OpenAIDraftEngine
            from .draft_graph import build_draft_graph

            engine = self.engine
            if engine is None and self.settings.api_key:
                owned_engine = engine = OpenAIDraftEngine(
                    self.settings.api_key, self.settings.model,
                    procedure_scope_pilot=self.settings.procedure_scope_pilot,
                    numeric_review=getattr(self.settings, "numeric_review", False),
                    service_tier=self.settings.general_service_tier,
                )
            with SqliteSaver.from_conn_string(
                str(self.settings.data_dir / "draft_checkpoints.sqlite")
            ) as warmup:
                warmup.get_tuple({"configurable": {"thread_id": "__schema_initialization__"}})
            requests = [
                r
                for r in build_source_requests(
                    case, allowed_collection_ids=case["allowed_collection_ids"],
                    reference_date=case.get("corrected_reference_date"),
                )
                if r["id"] in findings
            ]
            intake = getattr(self, "initial_review", None)
            if intake and intake.required(case) and not intake.pilot_bypassed(case["id"]):
                initial_review = intake.saved(case["id"])
                requests = [
                    {**request, "initial_review": drafting_context(
                        initial_review, request["id"], request
                    )}
                    for request in requests
                ]
            order = {r["id"]: i for i, r in enumerate(case["identification"]["requests"])}
            concurrency = min(6, max(1, self.settings.draft_concurrency))
            run.update(
                concurrency=concurrency, request_states={r["id"]: "queued" for r in requests}
            )
            progress_lock = threading.RLock()

            def progress(request_id, step):
                with progress_lock:
                    run["request_states"][request_id] = step or "completed"
                    run.update(current_request_id=request_id, current_step=step)
                    self.store.save(run)

            def evaluate(request):
                with operation("draft.request", request_id=request["id"]):
                    return evaluate_request(request)

            def evaluate_request(request):
                started = perf_counter()
                validation_seconds = 0.0
                validation_calls = 0
                finding = deepcopy(findings[request["id"]])
                # Absent and empty decisions have identical meaning in both draft modes.
                finding.setdefault("human_decisions", [])
                state = {}
                partial = None

                def validate_inputs():
                    self._ensure_current(case["id"], run["fingerprint"], finding)
                    expected = run.get("review_snapshots", {}).get(request["id"])
                    if (
                        expected
                        and self._review_input(self.reviews.store.get(case["id"], request["id"]))
                        != expected
                    ):
                        raise DomainError(
                            "Los puntos de esta solicitud cambiaron durante la redacción. "
                            "Se conserva el avance; vuelve a prepararla."
                        )

                def check_inputs():
                    nonlocal validation_seconds, validation_calls
                    before = perf_counter()
                    try:
                        validate_inputs()
                    finally:
                        validation_seconds += perf_counter() - before
                        validation_calls += 1

                guarded = _GuardedEngine(engine, check_inputs)

                def result_with_timings():
                    result = self._result(
                        request,
                        finding,
                        state,
                        suppress_on_hard_pending=partial is None and getattr(
                            self.settings, "draft_with_advisory_checks", False
                        ),
                    )
                    result["timings"] = {
                        "total_seconds": round(perf_counter() - started, 3),
                        "validation_seconds": round(validation_seconds, 3),
                        "validation_calls": validation_calls,
                        "engine": deepcopy(guarded.timings),
                    }
                    return result

                try:
                    check_inputs()
                    partial = finding.pop("_checked_partial", None) or _secop_partial_state(
                        request, finding
                    )
                    if partial is not None:
                        state = guarded.check_partial(
                            self.library, case["id"], request, finding, partial
                        )
                        check_inputs()
                        return result_with_timings()
                    # El cotejo local necesita la traza de identidad de SECOP. El
                    # redactor de texto libre y su caché nunca reciben candidatos.
                    finding = for_claims(finding)
                    with SqliteSaver.from_conn_string(
                        str(self.settings.data_dir / "draft_checkpoints.sqlite")
                    ) as saver:
                        graph = build_draft_graph(guarded, saver)
                        key = digest(
                            {
                                "request": request,
                                "finding": finding,
                                "model": self.settings.model,
                                "version": (PILOT_DRAFT_VERSION
                                            if self.settings.procedure_scope_pilot
                                            else DRAFT_VERSION),
                                "engine_policy": getattr(engine, "cache_key", None),
                                "line_policy": LINE_POLICY,
                                "original": case["sha256"],
                            }
                        )
                        config = {
                            "configurable": {"thread_id": f"{case['id']}:{request['id']}:{key}"}
                        }
                        progress(request["id"], "planificar")
                        checkpoint = graph.get_state(config)
                        state = deepcopy(checkpoint.values)
                        if not state.get("checks") or checkpoint.next:
                            initial = None if state else {"request": request, "finding": finding}
                            for update in graph.stream(initial, config, stream_mode="updates"):
                                for node, values in update.items():
                                    state.update(values)
                                    step = {
                                        "planificar": "redactar",
                                        "redactar": "comprobar",
                                        "comprobar": None,
                                        "ajustar_citas": (
                                            "recomprobar" if (state.get("repair") or {}).get(
                                                "changed"
                                            ) else None
                                        ),
                                        "recomprobar": None,
                                    }.get(node)
                                    if (
                                        node == "comprobar"
                                        and guarded.can_repair
                                        and has_repair_targets(
                                            state["checks"], state["draft"], state["plan"])
                                    ):
                                        step = "ajustar_citas"
                                    progress(request["id"], step)
                                check_inputs()
                        check_inputs()
                        return result_with_timings()
                except _InputsChanged:
                    # Retain any text already produced; the run is marked stale below.
                    return result_with_timings()
                except Exception as exc:
                    error = user_error(
                        exc
                        if not isinstance(exc, ValueError) or isinstance(exc, DomainError)
                        else RuntimeError()
                    )
                    result = result_with_timings()
                    result.update(status="error", error=error)
                    return result

            with ThreadPoolExecutor(
                max_workers=concurrency, thread_name_prefix="draft-request"
            ) as workers:
                pending = {}
                remaining = iter(requests)

                def fill_slots():
                    while len(pending) < concurrency:
                        request = next(remaining, None)
                        if request is None:
                            break
                        pending[submit_context(workers, evaluate, request)] = request

                fill_slots()
                while pending:
                    finished, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for future in finished:
                        request = pending.pop(future)
                        result = future.result()
                        with progress_lock:
                            run["results"].append(result)
                            run["results"].sort(key=lambda item: order[item["request_id"]])
                            run["request_states"][request["id"]] = (
                                "error" if result["status"] == "error" else "completed"
                            )
                            run["completed_count"] = len(run["results"])
                            self.store.save(run)
                    fill_slots()
            self._ensure_current(case["id"], run["fingerprint"], full=True)
            errors = sum(result["status"] == "error" for result in run["results"])
            pending = len(run["results"]) < run["total_count"] or any(
                result["status"] != "needs_review" for result in run["results"]
            )
            run.update(
                status="failed"
                if errors == run["total_count"]
                else "partial"
                if pending
                else "ready",
                error=f"No se pudieron preparar {errors} solicitudes. "
                "Reintenta para recuperar el avance."
                if errors
                else None,
            )
        except _InputsChanged:
            run.update(
                status="stale",
                stale=True,
                error="Las solicitudes o sus fuentes cambiaron. "
                "Actualiza el mapa y los borradores.",
            )
        except Exception as exc:
            run.update(
                status="failed",
                error=user_error(exc if not isinstance(exc, ValueError) else RuntimeError()),
            )
        finally:
            try:
                run.update(current_request_id=None, current_step=None, finished_at=now())
                self.store.save(run)
            finally:
                try:
                    if owned_engine is not None:
                        owned_engine.close()
                finally:
                    with self.lock:
                        self.active.discard(case["id"])

    def recover(self):
        self.store.recover()

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)
