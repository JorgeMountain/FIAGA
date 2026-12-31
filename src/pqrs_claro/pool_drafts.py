"""Prepare a provisional reply before human routing, then revise individual answers."""

import hashlib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from copy import deepcopy
from typing import TypedDict
from uuid import uuid4

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from .claim_totals import for_claims
from .dossier_map import prepare_document_map
from .draft_engine import OpenAIDraftEngine
from .draft_graph import build_draft_graph
from .draft_service import _GuardedEngine, _secop_partial_state
from .evidence_contract import apply_evidence_contract, catalog_audit, normalize_pending
from .evidence_partial import evidence_partial, has_contradiction
from .identification import OpenAIIdentifier
from .models import DomainError, Page
from .performance_metrics import submit_context, track_case
from .pool_integration import OpenAIPoolIntegration, apply_contributions, contribution_inputs
from .pool_progress import discard_search_progress, progress_step, report_requests, report_step
from .pool_text import reply_text
from .preanalysis_engine import CHECK_VERSION, OpenAIPreanalysisEngine, materialize
from .ra_parallel import ParallelSearch
from .ra_titles import search_titles
from .receipt_dates import recorded_receipt
from .request_intent import classify_request_intent
from .secop_listing import confirmed_receipt
from .secop_preparation import AutomaticSecop, _references, is_constancia, request_text
from .source_assessment import OpenAISourceAssessor, assessment_options
from .source_context import build_source_requests
from .source_graph import build_source_graph, review_saved_sources
from .source_library import digest
from .source_search import retrieve
from .source_search_audit import CatalogInventory
from .source_service import (
    SOURCE_ANALYSIS_VERSION,
    IndexGenerationChanged,
    _library_sector_labels_snapshot,
)
from .source_validity import effective_case_reference_date
from .visual_review import prepare_for_reader, reader_verifier
from .workflow import build_graph


def _checkpoint(graph, key, inputs, output):
    config = {"configurable": {"thread_id": key}}
    saved = graph.get_state(config)
    if output == "finding" and saved.values.get("finding", {}).get("status") == "error":
        return graph.invoke(inputs, config)
    if output in saved.values:
        # Identification intentionally pauses at its human gate. A draft can
        # still have a repair queued after its first set of checks.
        if not saved.next or saved.next == ("review_identification",):
            return saved.values
    return graph.invoke(None if saved.values else inputs, config)


class _Result(TypedDict):
    result: dict


def _cached_result(saver, key, compute):
    """A completed check or integration can be read back after an interrupted job."""
    graph = StateGraph(_Result)
    graph.add_node("compute", lambda _: {"result": compute()})
    graph.add_edge(START, "compute")
    graph.add_edge("compute", END)
    return _checkpoint(graph.compile(checkpointer=saver), key, {"result": {}}, "result")["result"]


def _peek_cached_result(saver, key):
    """Return a previously persisted result without invoking compute."""
    graph = StateGraph(_Result)
    graph.add_node("compute", lambda state: state)
    graph.add_edge(START, "compute")
    graph.add_edge("compute", END)
    saved = graph.compile(checkpointer=saver).get_state({"configurable": {"thread_id": key}})
    if "result" in saved.values and not saved.next:
        return saved.values["result"]
    return None


def _provider(stack, injected, settings, factory, **kwargs):
    if injected is not None:
        return injected
    if not settings.api_key:
        raise DomainError("Configura la clave de OpenAI y reintenta el análisis de la solicitud.")
    engine = factory(settings.api_key, settings.model, **kwargs)
    stack.callback(engine.client.close)
    return engine


def _identified_row(request):
    return {
        "id": request["id"], "text": request["description"], "title": request["title"],
        "label": request["label"], "parent_id": request.get("parent_id"),
        "source_refs": request["source_refs"], "sources": [], "source_status": None,
        "source_summary": "", "answer": "", "gaps": [], "gap": "", "paragraphs": [],
    }


def _secop_result(finding):
    """Solo datos de la consulta visible. Los candidatos no son evidencia del oficio."""
    if finding.get("stale") or finding.get("scope_revoked"):
        return {}
    keys = ("status", "query", "attempted", "queried_at", "duration_ms", "message", "reason",
            "source_id", "version", "duplicate", "url", "refined", "incomplete", "listing",
            "review_ms")
    traces = []
    for entry in finding.get("secop_lookups", []):
        trace = {key: entry[key] for key in keys if key in entry}
        trace["candidates"] = [
            {k: row[k] for k in ("external_id", "reference", "title", "url") if k in row}
            for row in entry.get("candidates", [])
        ]
        traces.append(trace)
    return {"secop_lookups": traces} if traces else {}


def _source_result(finding):
    summary = finding.get("summary") or ""
    coverage = finding.get("initial_coverage") or {}
    if coverage.get("notice") and finding["status"] == "no_matches":
        summary = f"{summary} {coverage['notice']}".strip()
    fields = ("source_id", "chunk_id", "title", "filename", "quote", "page", "line_start",
              "line_end", "role", "version", "sha256", "document_id", "needs_review",
              "sheet_name", "location_kind", "excel_row_num", "tabular_query", "sap_citation",
              "dossier_citation")
    return {
        "sources": [{k: src[k] for k in fields if k in src} for src in finding["supports"]],
        "source_status": finding["status"], "source_summary": summary,
        **_secop_result(finding),
        **{k: finding[k] for k in ("field_review", "second_search", "directed_search",
                                    "initial_coverage")
           if finding.get(k)},
        **({"secondary_source_checks": finding["secondary_source_checks"]}
           if finding.get("secondary_source_checks") else {}),
    }


def _draft_result(request, finding, result):
    draft = result["draft"] if result else {"paragraphs": [], "pending": []}
    paragraphs = draft["paragraphs"] if finding["supports"] else []
    answer = "\n\n".join(p["text"] for p in paragraphs).strip()
    gaps = []
    for item in (*finding.get("missing", []), *finding.get("actions", []), *draft["pending"]):
        resolution = item.get("resolution")
        status = resolution.get("status") if isinstance(resolution, dict) else resolution
        if status not in ("resolved", "not_applicable") and item.get("description"):
            gaps.append(item["description"])
    checks = result["checks"] if result else {}
    for issue in checks.get("issues", []):
        gaps.append(issue.get("description") or issue.get("reason") or issue.get("message")
                    or "Revisar la observación de redacción antes de aprobar la respuesta.")
    if not gaps and result and checks.get("status") != "passed":
        gaps.append("Verificar la redacción y sus fuentes para completar esta respuesta.")
    if not gaps and (not answer or finding["status"] in {"no_matches", "needs_evidence"}):
        gaps.append(f"Aportar información que permita responder: {request['description']}")
    gaps = list(dict.fromkeys(gaps))
    return {"answer": answer, "gaps": gaps, "gap": "\n".join(gaps), "paragraphs": paragraphs}


class PoolDrafts:
    def __init__(self, settings, cases, identification, sources_service, drafts_service, *,
                 preanalysis_engine=None, integration_engine=None):
        self.settings = settings
        self.cases = cases
        self.identification = identification
        self.sources = sources_service
        self.library = sources_service.library
        self.drafts = drafts_service
        self.preanalysis_engine = preanalysis_engine
        self.integration_engine = integration_engine

    def _read(self, case, stack):
        settings = self.settings
        with progress_step("reading") as reading:
            path = self.cases.original(case["id"])
            if hashlib.sha256(path.read_bytes()).hexdigest() != case["sha256"]:
                raise DomainError("El PDF original cambió. Revisa el archivo de la solicitud.")
            extractor = self.identification.extractor
            saver = stack.enter_context(SqliteSaver.from_conn_string(str(
                settings.data_dir / "checkpoints.sqlite")))
            identifier = self.identification.identifier
            provider_type = type(identifier) if identifier is not None else OpenAIIdentifier
            key = digest([
                case["sha256"], settings.model, provider_type.__qualname__, CHECK_VERSION
            ])
            thread = f"{case['id']}:pool:{key}"
            config = {"configurable": {"thread_id": thread}}
            graph = build_graph(extractor, identifier, saver)
            projection = graph.get_state(config).values
            if not projection.get("pages"):
                inputs = None if projection else {"case_id": case["id"], "pdf_path": str(path)}
                projection = graph.invoke(inputs, config, interrupt_after=["read_pdf"])
            pages = [Page.model_validate(p) for p in projection["pages"]]
            reading["pages"] = [p.model_dump(exclude={"text"}) for p in pages]
            reading["check_version"] = CHECK_VERSION
        checker = self.preanalysis_engine
        checks = None
        checks_key = None
        if checker is not None or settings.api_key:
            checker_type = type(checker) if checker is not None else OpenAIPreanalysisEngine
            profile = (
                ":adaptive-v1" if getattr(settings, "adaptive_preanalysis", False)
                else ":low-v1" if getattr(settings, "low_preanalysis", False) else ""
            )
            checks_key = thread + ":checks:" + digest(checker_type.__qualname__) + profile
            saved_checks = _peek_cached_result(saver, checks_key)
            if saved_checks is not None:
                with progress_step("checks") as output:
                    checks = saved_checks
                    output.update(checks)

        def _run_identification():
            nonlocal identifier, projection
            with progress_step("identification") as output:
                if "identification" not in projection:
                    identifier = _provider(
                        stack, identifier, settings, OpenAIIdentifier,
                        service_tier=settings.general_service_tier,
                    )
                    projection = _checkpoint(
                        build_graph(extractor, identifier, saver), thread, {}, "identification"
                    )
                ident = projection["identification"]
                output.update(
                    subject=ident["subject"],
                    identification_warnings=ident.get("warnings", []),
                    requests=[_identified_row(r) for r in ident["requests"]],
                )
                report_requests(ident["requests"])
                return ident

        def _run_checks():
            if checks_key is not None:
                report_step("checks", "running")
                try:
                    with ExitStack() as resources:
                        engine = checker
                        if engine is None:
                            engine = OpenAIPreanalysisEngine(settings)
                            resources.callback(engine.close)
                        result = materialize(engine.assess(pages), pages)
                except ValueError:
                    pass  # El fallo recuperable se muestra sin guardar un éxito en caché.
                except Exception:
                    report_step("checks", "error")
                    raise
                else:
                    # El pool guarda el resultado con la revisión del trabajo. Publicarlo
                    # sin esperar a identificación permite verlo mientras ésta sigue activa.
                    report_step("checks", "done", result=result)
                    return _cached_result(saver, checks_key, lambda: result)
            fallback = {key: {"state": "unverified", "refs": [], "summary":
                        "La comprobación automática quedó pendiente. Revisa el PDF original."}
                        for key in ("requester", "respect", "integrity")}
            report_step("checks", "error", result=fallback)
            return fallback

        if checks is None and checks_key is not None and "identification" not in projection:
            # SqliteSaver serializa las escrituras y cada rama usa su propio thread_id.
            # El executor espera el guardado de los controles incluso si falla identificar.
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="fiaga-checks") as pool:
                checks_future = submit_context(pool, _run_checks)
                identification = _run_identification()
                checks = checks_future.result()
        else:
            if checks is None:
                checks = _run_checks()
            identification = _run_identification()
        identified = {**case, "pages": projection["pages"],
                      "reading": reading, "identification": identification}
        return identified, checks, search_titles(identified, projection.get("ra_titles", {}))

    def _require_scope(self, case_id, collection_ids):
        if self.library.scope_revoked(case_id, collection_ids):
            raise DomainError("Cambió el acceso a la biblioteca de este expediente.")

    @track_case("pool_initial", "case_id")
    def initial(self, case_id):
        self.cases.assert_open(case_id)
        with ExitStack() as stack:
            prepared = self._read(self.cases.get(case_id), stack)
            snapshot = self.sources._search_snapshot(case_id, with_catalog=True)
            retrieval = self.sources.retrieval_signature()
            for attempt in range(2):
                try:
                    return self._initial_attempt(
                        case_id, prepared, snapshot, retrieval, retry=bool(attempt))
                except IndexGenerationChanged:
                    discard_search_progress()
                    if attempt:
                        raise
                    # La identificación y el ámbito original permanecen fijos.
                    self.cases.assert_open(case_id)
                    if self.cases.get(case_id)["version"] != prepared[0]["version"]:
                        raise DomainError("Cambió el expediente. Reintenta el borrador.")
                    retrieval = self.sources.replacement_signature(case_id, snapshot[0], retrieval)

    def _initial_attempt(self, case_id, prepared, snapshot, retrieval, *, retry=False):
        case, checks, titles = prepared
        with ExitStack() as stack:
            with progress_step("library") as library_output:
                state, sources, chunks, entry, catalog = snapshot
                with self.library.lock:
                    if self.sources._generation(case_id) != digest(state):
                        raise DomainError("Cambió la biblioteca. Reintenta el borrador.")
                    collections = state["scope"]
                    sector_labels, (labels_digest, has_retrieval_labels) = (
                        _library_sector_labels_snapshot(self.library, case_id)
                    )
                    if catalog is None:
                        catalog = self.sources.catalog(case_id)
                    applications = (self.sources.verifications.active_applications(case, sources)
                                    if self.sources.verifications else [])
                requests = build_source_requests(
                    case,
                    allowed_collection_ids=collections,
                    reference_date=effective_case_reference_date(case, self.cases),
                )
                assessor = _provider(
                    stack, self.sources.assessor, self.settings, OpenAISourceAssessor,
                    service_tier=self.settings.source_service_tier,
                    fast_model=self.settings.resolved_fast_model,
                    auxiliary_reasoning_effort=self.settings.auxiliary_reasoning_effort,
                    **assessment_options(self.sources.settings))
                verifier = stack.enter_context(reader_verifier(self.sources))
                writer = self.drafts.engine
                if writer is None and self.settings.api_key:
                    writer = _provider(stack, writer, self.settings, OpenAIDraftEngine,
                                       procedure_scope_pilot=self.settings.procedure_scope_pilot,
                                       service_tier=self.settings.general_service_tier)
                audit_catalog = [
                    s for s in catalog if s.get("sha256") != case["sha256"] and not is_constancia(s)
                ]
                check_catalog = self.sources.watch_catalog(case_id, state, retrieval=retrieval)

                def check_scope():
                    self._require_scope(case_id, collections)
                    check_catalog()

                check_scope()
                received_date = confirmed_receipt(case, requests)
                secop = AutomaticSecop(
                    self.library, self.sources.secop_connector, case_id, requests,
                    received_date=received_date, assessor=assessor,
                )
                stack.callback(secop.close)
                search = self.sources.prepare_search(
                    case, requests, titles, state, sources, chunks, entry, check_scope,
                )
                if hasattr(search, "close"):
                    stack.callback(search.close)
                chunks, semantic = search.rows, search.semantic
                audit_chunks = [row for row in chunks if not is_constancia(row)]
                audit_view = (
                    CatalogInventory(requests[0], audit_catalog, audit_chunks) if requests else None
                )
                library_output["allowed_collection_ids"] = collections
                document_map = prepare_document_map(case, self.library, audit_catalog)

            for rid, queries in secop.pending().items():
                report_step("secop_pending", queries, rid)

            def locate(request, followup=None, *, local_only=False):
                check_scope()
                selected = retrieve(
                    request, chunks, index=search, semantic=semantic, sector_labels=sector_labels,
                    **({"followup": followup} if followup else {}),
                )
                check_scope()
                # Las constancias históricas del caso pueden pertenecer a otro punto.
                # Solo la consulta de esta preparación puede aportar una ficha al lector.
                selected = [row for row in selected if not is_constancia(row)]
                if local_only:
                    return selected
                secop.discover(request, selected, followup)
                return prepare_for_reader(
                    search, request, selected, verifier, check_scope,
                    case_id=case_id, followup=bool(followup),
                    budget=(verifier is not None and self.sources.assessor is None
                            and self.sources.uses_unified_retrieval),
                )

            def enriched(request, selected):
                check_scope()
                rid = request["id"]
                if secop.requested(rid):
                    report_step("secop_pending", secop.pending()[rid], rid)
                rows = secop.enrich(request, selected)
                check_scope()
                return rows

            batch = ParallelSearch(
                self.sources.search_workers, requests, locate, check_scope=check_scope,
                generation=digest(state),
            )
            read_saver, draft_saver = [stack.enter_context(SqliteSaver.from_conn_string(str(
                self.settings.data_dir / filename)))
                for filename in ("source_checkpoints.sqlite", "draft_checkpoints.sqlite")]
            from .tabular_answers import FieldPreparation

            fields = FieldPreparation(self.library, secop, received_date, case.get("sha256"))
            source_graph = build_source_graph(
                lambda req, rows: enriched(req, batch.get(req, rows)),
                assessor, read_saver, check_scope=check_scope,
                case_passages=audit_view.case_passages if audit_view else (),
                document_map=document_map,
                followup=lambda req, query: enriched(req, batch.followup(req, query)),
                local_followup=lambda req, query: batch.followup(req, query, local_only=True),
                review_external=secop.review, field_preview=fields.preview,
                field_filter=fields.filter_followup,
                independent_ocr_read=self.settings.independent_ocr_read)
            draft_graph = build_draft_graph(writer, draft_saver) if writer is not None else None
            catalog_parts = [
                SOURCE_ANALYSIS_VERSION,
                digest([case["identification"]["requests"], titles]),
                self.sources.reader_policy(),
                sources,
                catalog,
                collections,
                retrieval,
                semantic.warning,
            ]
            if chunks and retrieval["semantic_installed"]:
                catalog_parts.append(semantic.vector_key)
            if has_retrieval_labels:
                catalog_parts.append(labels_digest)
            catalog_key = digest(catalog_parts)
            attempt = uuid4().hex
            if retry:
                catalog_key = digest([catalog_key, attempt])

            def respond(request):
                with progress_step("sources", request["id"]) as source_output:
                    check_scope()
                    request["request_intent"] = classify_request_intent(request)
                    key = f"{case_id}:pool:{request['id']}:{digest([request, catalog_key])}"
                    # Repetir el descubrimiento por referencia incluso si el catálogo
                    # no cambió. Conservar los checkpoints locales de los demás puntos.
                    refresh = secop.requested(request["id"]) or bool(
                        _references(request_text(request))
                    )
                    if refresh:
                        key += ":secop:" + attempt
                    if (chunks or getattr(search, "has_searchable_sources", False)
                            or secop.requested(request["id"])):
                        result = _checkpoint(source_graph, key, {"request": request, "chunks": []},
                                             "finding")
                        finding = result["finding"]
                        if finding.get("status") == "error":
                            raise DomainError(
                                "La búsqueda de fuentes falló. Reintenta el preanálisis.")
                        if not refresh:
                            review_saved_sources(secop.review, request, finding)
                    else:
                        finding = {"request_id": request["id"], "status": "no_matches",
                                   "summary": "La biblioteca vinculada no contiene texto "
                                              "consultable.",
                                   "supports": [], "missing": [], "warnings": []}
                    check_scope()
                    finding = secop.annotate(request, finding)
                    audited = catalog_audit(request, finding, audit_catalog, chunks=audit_chunks,
                                            retrieval_error=semantic.warning, view=audit_view)
                    finding = apply_evidence_contract(audited, finding, applications=applications)
                    finding = fields.finish(request, finding)
                    check_scope()
                    projection = _source_result(finding)
                    deferred = bool(finding.get("secop_lookups"))
                    if not deferred:
                        source_output.update(projection)
                with progress_step("drafting", request["id"]) as draft_output:
                    # Los candidatos sin vínculo documental e identificadores
                    # provisionales solo se muestran en el seguimiento de fuentes.
                    result = _secop_partial_state(request, finding)
                    dispute = has_contradiction(finding)
                    if result is None and (dispute or not finding.get("tabular_result")):
                        pending = (normalize_pending(request, finding, []) if dispute
                                   else finding.get("checks", []))
                        result = evidence_partial(request, finding, pending)
                    if result is not None:
                        result = _GuardedEngine(writer, check_scope).check_partial(
                            self.library, case_id, request, finding, result, staged=secop.staged
                        )
                    finding = for_claims(finding)
                    if result is None and not dispute and not finding.get("secop_pending"):
                        if draft_graph is None:
                            raise DomainError("Configura la clave de OpenAI para redactar.")
                        policy = getattr(writer, "cache_key", type(writer).__qualname__)
                        result = _checkpoint(draft_graph, key + ":" + digest([finding, policy]),
                                             {"request": request, "finding": finding}, "checks")
                    check_scope()
                    draft = _draft_result(request, finding, result)
                    if not deferred:
                        draft_output.update(draft)
                return projection, draft

            limit = min(self.settings.source_concurrency, self.settings.draft_concurrency)
            with batch, ThreadPoolExecutor(max_workers=max(1, limit)) as workers:
                order = sorted(requests, key=lambda r: secop.requested(r["id"]))
                futures = {r["id"]: submit_context(workers, respond, r) for r in order}
                try:
                    answers = [futures[r["id"]].result() for r in requests]
                except Exception:
                    # Otro hilo pudo cancelar este futuro al invalidar el lote.
                    check_scope()
                    raise
            rows = [
                {**_identified_row(request), **projection, **draft}
                for request, (projection, draft) in zip(requests, answers, strict=True)
            ]
            check_scope()
            # The search and drafting can take minutes. Verify that the exact
            # cited originals still belong to the current authorized snapshot.
            cited = {s["source_id"] for row in rows for s in row["sources"]}
            cited_chunks = {
                s["chunk_id"] for row in rows for s in row["sources"] if s.get("chunk_id")
            }
            pending = [item for item in secop.staged if not item.duplicate]
            existing = cited - {item.source["id"] for item in pending}
            if existing:
                has_corpus_ids = getattr(self.library, "corpus", None) is not None and any(
                    isinstance(sid, str) and sid.startswith("doc_") for sid in existing
                )
                if has_corpus_ids:
                    self.library.snapshot(case_id, source_ids=existing, chunk_ids=cited_chunks)
                else:
                    self.library.snapshot(case_id, source_ids=existing)
            if secop.pending():
                # El pool aún no requiere confirmación. Se conserva la versión que
                # inició este preanálisis y el ámbito exacto de su biblioteca.
                with self.library.lock:
                    check_scope()
                    self.cases.assert_open(case_id)
                    current = self.cases.get(case_id)
                    if (current["version"] != case["version"] or current["sha256"] != case["sha256"]
                            or set(self.library.linked_collections(case_id)) != set(collections)):
                        raise DomainError("Cambió el expediente antes de incorporar SECOP II.")
                    if pending:
                        self.library.store_batch(pending)
                for row, (projection, draft) in zip(rows, answers, strict=True):
                    if projection.get("secop_lookups"):
                        report_step("sources", "done", row["id"], result=projection)
                        report_step("drafting", "done", row["id"], result=draft)
                        report_step("secop_pending", [], row["id"])
            receipt, origin = case.get("receipt") or {}, case.get("origin") or {}
            letter = {
                "subject": receipt.get("subject") or case["identification"]["subject"],
                "reference": receipt.get("reference") or origin.get("reported_case_number") or "",
                "requester": checks["requester"].get("name")
                             or case["identification"].get("requester") or "",
            }
            return {"text": reply_text(rows, letter), "requests": rows, "checks": checks,
                    **({"document_map": document_map} if document_map else {}),
                    "reading": case["reading"],
                    "identification_warnings": case["identification"].get("warnings", []),
                    "subject": letter["subject"], "letter": letter,
                    "allowed_collection_ids": collections}

    @track_case("pool_integration", "case_id")
    def integrate(self, case_id, previous_snapshot, tasks):
        self.cases.assert_open(case_id)
        case = self.cases.get(case_id)
        received = recorded_receipt(case, effective_case_reference_date(case, self.cases))
        snapshot = deepcopy(previous_snapshot)
        collections = snapshot.get("allowed_collection_ids", [])
        self._require_scope(case_id, collections)
        # A later version in the library does not change what the previous
        # draft cited. Check the integrity and visibility of those versions.
        cited = {s["source_id"] for row in snapshot["requests"] for s in row.get("sources", [])}
        for source_id in cited:
            self.library.original(source_id, case_id)
        by_request = defaultdict(list)
        for task in tasks:
            by_request[task["request_id"]].extend(contribution_inputs(task))
        rows = snapshot["requests"]
        if set(by_request) - {row["id"] for row in rows}:
            raise DomainError("Hay aportes para una petición ajena a este borrador.")
        affected = [row for row in rows if row["id"] in by_request]
        report_requests(affected)
        with ExitStack() as stack:
            engine = _provider(
                stack, self.integration_engine, self.settings, OpenAIPoolIntegration,
                service_tier=self.settings.general_service_tier,
            )
            saver = stack.enter_context(SqliteSaver.from_conn_string(str(
                self.settings.data_dir / "draft_checkpoints.sqlite")))

            def integrate_row(row, inputs):
                revised = deepcopy(row)
                apply_contributions(engine, revised, inputs, received=received)
                return revised

            # Solo se solapan aportes de peticiones distintas. El hilo coordinador
            # conserva el orden del expediente y es el único que escribe checkpoints.
            limit = min(3, max(1, self.settings.draft_concurrency))
            if not getattr(engine, "parallel_requests", False):
                limit = 1
            with ThreadPoolExecutor(max_workers=limit, thread_name_prefix="fiaga-aporte") as pool:
                for offset in range(0, len(affected), limit):
                    pending = {}
                    for row in affected[offset:offset + limit]:
                        self._require_scope(case_id, collections)
                        inputs = by_request[row["id"]]
                        key = digest(["per-gap-citations-v6", received, self.settings.model,
                                      type(engine).__qualname__, collections, row, inputs])
                        thread = f"{case_id}:pool:integration:{key}"
                        if limit == 1:
                            with progress_step("integration", row["id"]):
                                saved = _cached_result(
                                    saver, thread,
                                    lambda r=row, items=inputs: integrate_row(r, items),
                                )
                                row.clear()
                                row.update(saved)
                            continue
                        saved = _peek_cached_result(saver, thread)
                        if saved is not None:
                            row.clear()
                            row.update(saved)
                            report_step("integration", "done", row["id"])
                            continue
                        report_step("integration", "running", row["id"])
                        pending[submit_context(pool, integrate_row, row, inputs)] = (row, thread)
                    # Si un punto falla, guardar los demás resultados ya solicitados
                    # antes de propagar el error. No se publica una revisión parcial.
                    error = None
                    for future in as_completed(pending):
                        row, thread = pending[future]
                        try:
                            revised = future.result()
                            self._require_scope(case_id, collections)
                            saved = _cached_result(saver, thread, lambda value=revised: value)
                        except Exception as exc:
                            report_step("integration", "error", row["id"])
                            if error is None:
                                error = exc
                        else:
                            row.clear()
                            row.update(saved)
                            report_step("integration", "done", row["id"])
                    if error is not None:
                        raise error
        self._require_scope(case_id, collections)
        current = self.cases.get(case_id)
        latest = effective_case_reference_date(current, self.cases)
        if recorded_receipt(current, latest) != received:
            raise DomainError("Cambió la fecha de recepción. Reintenta la integración.")
        snapshot["text"] = reply_text(rows, snapshot.get("letter"))
        return snapshot
