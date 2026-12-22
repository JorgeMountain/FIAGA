"""Dos pasos por solicitud: localizar fragmentos y evaluar qué pueden respaldar."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Protocol, TypedDict

from langgraph.graph import END, START, StateGraph

from .directed_search import followup_query, supplement
from .independent_support import assess_with_independent_support
from .performance_metrics import operation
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


def build_source_graph(
    retriever: Callable[..., list[dict]], assessor: SourceAssessor, checkpointer: Any,
    *, prior_config=None, check_scope: Callable[[], None] | None = None,
    independent_ocr_read: bool = True,
    followup=None,
    review_external=None,
    field_preview=None,
    field_filter=None,
):
    """El servicio fija un thread_id por solicitud y versión de sus entradas.

    request conserva la pregunta atómica y el contexto del mismo escrito. Ambos
    nodos reciben ese mismo objeto, sin sustituir la pregunta por sus apartados.

    Un error al evaluar permite reanudar con invoke(None, config), conservando la
    recuperación previa. Los efectos sobre la biblioteca viven fuera de este grafo.
    """

    def retrieve_sources(state: SourceState) -> dict:
        return {"candidates": retriever(state["request"], state["chunks"])}

    def read(request, candidates, *, context=None):
        if context is None and field_preview:
            context = field_preview(request, {"supports": []})
        if context:
            request = {**request, "_field_review": context}
        if independent_ocr_read:
            return assess_with_independent_support(
                request, candidates, assessor.assess, check_scope=check_scope)
        return assessor.assess(request, candidates)

    def assess_sources(state: SourceState) -> dict:
        request, candidates = state["request"], state["candidates"]
        if check_scope is not None:
            check_scope()
        context = field_preview(request, {"supports": []}) if field_preview else {}
        stamp = digest(context) if context else ""
        if (previous and previous.get("field_digest", "") == stamp
                and all(source_in_scope(request, row) for row in candidates)):
            finding = previous.get("finding") or {}
            if (finding.get("request_id") == request["id"] and not finding.get("error")
                    and "analysis_error" not in finding.get("evidence_states", [])
                    and finding.get("status") in _VALID_FINDING_STATUSES
                    and digest([previous.get("request"), previous.get("candidates")])
                    == digest([request, candidates])):
                with operation("sources.read_reused"):
                    return {"finding": finding, "field_digest": stamp}
        return {"finding": read(request, candidates, context=context), "field_digest": stamp}

    def check_sufficiency(state: SourceState) -> dict:
        request, finding = state["request"], state["finding"]
        if check_scope:
            check_scope()
        external = review_external(request, finding) if review_external else []
        if not finding.get("second_search"):
            feedback = field_preview(request, finding) if field_preview else None
            query = (followup_query(request, finding, feedback=feedback)
                     if followup is not None else None)
            if query or external:
                def directed(req, text):
                    rows = followup(req, text)
                    return field_filter(req, feedback, rows) if field_filter else rows

                with operation("sources.second_search", request_id=request["id"]):
                    finding = supplement(
                        request, finding, state["candidates"], query, directed, read,
                        check_scope, external=external)
                if review_external:
                    review_external(request, finding)
        return {"finding": finding}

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
