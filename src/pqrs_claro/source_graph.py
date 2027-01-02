"""Dos pasos por solicitud: localizar fragmentos y evaluar qué pueden respaldar."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph

from .administrative_search import AdministrativeProbe
from .directed_search import _covered, contract_review, followup_query, local_probe, supplement
from .independent_support import assess_with_independent_support
from .initial_coverage import initial_candidates, initial_coverage
from .performance_metrics import operation
from .reading_continuity import keep_open_controls, preserve_passages
from .review_pairs import preserve_review_pairs
from .source_library import digest
from .source_scope import source_in_scope

logger = logging.getLogger(__name__)
_VALID_FINDING_STATUSES = {"references_found", "needs_evidence", "no_matches"}


class SourceAssessor(Protocol):
    def assess(self, request: dict, candidates: list[dict]) -> dict: ...


class SourceState(TypedDict, total=False):
    request: dict[str, Any]
    chunks: list[dict[str, Any]]
    candidates: list[dict[str, Any]]
    finding: dict[str, Any]
    field_digest: str
    added_case_passages: int


def review_saved_sources(review_external, request, finding):
    """Reanudar el contraste externo, sin exponer nuevos soportes de una ronda local."""
    rounds = (finding.get("second_search") or {}).get("rounds", [])
    if not any(r.get("strategy") == "local_literal" and r.get("added_supports") for r in rounds):
        review_external(request, finding)


def build_source_graph(
    retriever: Callable[..., list[dict]], assessor: SourceAssessor, checkpointer: Any,
    *, prior_config=None, recheck_only=False, check_scope: Callable[[], None] | None = None,
    independent_ocr_read: bool = True,
    followup=None,
    local_followup=None,
    review_external=None,
    field_preview=None,
    field_filter=None,
    case_passages=None,
    document_map=None,
):
    """El servicio fija un thread_id por solicitud y versión de sus entradas.

    request conserva la pregunta atómica y el contexto del mismo escrito. Ambos
    nodos reciben ese mismo objeto, sin sustituir la pregunta por sus apartados.

    Un error al evaluar permite reanudar con invoke(None, config), conservando la
    recuperación previa. Los efectos sobre la biblioteca viven fuera de este grafo.
    """

    def retrieve_sources(state: SourceState) -> dict:
        request = state["request"]
        candidates = retriever(request, state["chunks"])
        if case_passages is None:
            return {"candidates": candidates}
        if check_scope:
            check_scope()
        prior = (previous or {}).get("finding") or {}
        protected = {row["chunk_id"] for row in prior.get("supports", [])}
        selected, added = initial_candidates(
            request, candidates, case_passages, document_map, protected=protected,
        )
        return {"candidates": selected, "added_case_passages": added}

    def assess(request, candidates):
        # La preparación de campos y la lectura OCR independiente pueden tardar.
        # Validar también aquí, justo antes de entregar cada lote al lector.
        if check_scope is not None:
            check_scope()
        return assessor.assess(request, candidates)

    def read(request, candidates, *, context=None):
        if context is None and field_preview:
            context = field_preview(request, {"supports": []})
        if context:
            request = {**request, "_field_review": context}
        if independent_ocr_read:
            return assess_with_independent_support(
                request, candidates, assess, check_scope=check_scope)
        return assess(request, candidates)

    def assess_sources(state: SourceState) -> dict:
        request, candidates = state["request"], state["candidates"]
        if check_scope is not None:
            check_scope()
        context = field_preview(request, {"supports": []}) if field_preview else {}
        stamp = digest(context) if context else ""
        prior = None
        if (previous and previous.get("field_digest", "") == stamp
                and digest(previous.get("request")) == digest(request)
                and all(source_in_scope(request, row) for row in candidates)):
            finding = previous.get("finding") or {}
            if (finding.get("request_id") == request["id"] and not finding.get("error")
                    and "analysis_error" not in finding.get("evidence_states", [])
                    and finding.get("status") in _VALID_FINDING_STATUSES):
                if not recheck_only and digest(previous.get("candidates")) == digest(candidates):
                    with operation("sources.read_reused"):
                        return {"finding": finding, "field_digest": stamp}
                if not any(r.get("strategy") == "local_literal"
                           for r in (finding.get("second_search") or {}).get("rounds", [])):
                    prior = finding
        result = read(request, candidates, context=context)
        if prior:
            if check_scope:
                check_scope()
            result = keep_open_controls(request, prior, result, candidates)
            result = preserve_passages(request, prior, result, candidates)
        return {"finding": result, "field_digest": stamp}

    def check_sufficiency(state: SourceState) -> dict:
        request, finding = state["request"], state["finding"]
        if check_scope:
            check_scope()
        if finding.get("second_search"):
            if review_external:
                review_saved_sources(review_external, request, finding)
            return {"finding": finding}
        external = review_external(request, finding) if review_external else []

        # El estado de recuperación inicial se conserva para comparar checkpoints.
        # Cada ronda usa todos los soportes aceptados por la lectura anterior.
        candidates = state["candidates"]
        batches = [candidates]

        def read_round(req, rows):
            result = read(req, rows)
            # El lector puede omitir una cara al seleccionar soportes. El conjunto
            # se limita a las rondas de este punto, no al catálogo ni a otros lotes.
            batches.append(rows)
            return result

        seen = {c["chunk_id"] for c in candidates}
        rounds = []
        queries = set()
        stop = "round_limit"
        local_only = False
        for number in (2, 3):
            feedback = field_preview(request, finding) if field_preview else None
            probe = None
            if not external and not local_only and local_followup is not None:
                probe, reason = contract_review(request, finding, feedback)
                if reason:
                    stop = reason
                    break
            query = (followup_query(request, finding, feedback=feedback)
                     if followup is not None and not local_only and not probe else None)
            if not query and not external and local_followup is not None:
                if not probe:
                    probe, reason = local_probe(
                        request, finding, feedback, document_map=document_map,
                    )
                if not probe:
                    stop = reason
                    break
                # La suplencia y cualquier ronda derivada permanecen en el corpus local.
                local_only = True
                query = probe.query
            fingerprint = frozenset((query or "").casefold().split())
            if fingerprint in queries:
                stop = "repeated_query"
                break
            if not query and (not external or number == 3):
                stop = "no_new_query"
                break
            queries.add(fingerprint)
            stats = {"strategy": "local_literal" if probe else "directed" if query else "external"}

            def directed(req, text, context=feedback):
                administrative = isinstance(probe, AdministrativeProbe)
                if administrative and not probe.references and case_passages is not None:
                    # Una relación temática solo puede cotejarse en el inventario del caso.
                    rows = []
                    stats["inventory_only"] = True
                else:
                    rows = (local_followup if probe else followup)(req, text)
                stats["returned_candidates"] = len(rows)
                if administrative and case_passages:
                    # Los filtros de campo también se aplican al inventario autorizado.
                    rows = [*rows, *case_passages]
                    stats["inventory_candidates"] = len(case_passages)
                if field_filter:
                    rows = field_filter(req, context, rows)
                if probe:
                    rows = probe.select(req, rows, candidates, seen)
                stats["matched_candidates"] = len(rows)
                return rows

            accepted = []
            before = _covered(finding)
            stage = "sources.second_search" if number == 2 else "sources.third_search"
            started = time.monotonic()
            with operation(stage, request_id=request["id"]):
                finding = supplement(
                    request, finding, candidates, query, directed, read_round, check_scope,
                    external=external, accepted=accepted, seen=seen, local=local_only,
                )
            trace = finding["second_search"]
            gained = len(_covered(finding) - before)
            elapsed = round((time.monotonic() - started) * 1000)
            rounds.append(dict(number=number, newly_covered=gained, ms=elapsed, **stats, **trace))
            external = (review_external(request, finding)
                        if review_external and not local_only else [])
            if trace["status"] != "completed":
                stop = trace["status"]
                break
            if not (trace["added_supports"] or gained):
                stop = "no_progress"
                break
            if finding.get("status") != "needs_evidence":
                stop = "not_pending"
                break
            candidates = accepted
            seen.update(c["chunk_id"] for c in accepted)
            if check_scope:
                check_scope()
        if local_followup is not None:
            finding = {**finding, "directed_search": {"attempts": len(rounds), "stop": stop}}
        if rounds:
            finding["second_search"] = {
                "status": rounds[-1]["status"],
                "added_candidates": sum(r["added_candidates"] for r in rounds),
                "added_supports": sum(r["added_supports"] for r in rounds),
                "rounds": rounds,
            }
        if case_passages is not None:
            detail = initial_coverage(
                state["candidates"], state.get("added_case_passages", 0), finding
            )
            finding = {**finding, "initial_coverage": detail}
        return {"finding": preserve_review_pairs(request, finding, batches)}

    graph = StateGraph(SourceState)
    graph.add_node("retrieve_sources", retrieve_sources)
    graph.add_node("assess_sources", assess_sources)
    graph.add_edge(START, "retrieve_sources")
    graph.add_edge("retrieve_sources", "assess_sources")
    graph.add_node("check_sufficiency", check_sufficiency)
    graph.add_edge("assess_sources", "check_sufficiency")
    graph.add_edge("check_sufficiency", END)
    compiled = graph.compile(checkpointer=checkpointer)
    previous = None
    if prior_config:
        # Only the recorded raw evaluation is reused. Catalog and human checks
        # are materialized by the service after this graph finishes.
        try:
            saved = compiled.get_state(prior_config)
            if not saved.next:
                previous = saved.values
        except Exception:
            logger.warning("No se pudo leer el checkpoint anterior; se evaluarán las fuentes.")
    return compiled
