"""Complementar solo una lectura inicial de unified_v2 en el ámbito ya autorizado."""

from time import perf_counter

from .component_search import components, merge_components
from .directed_evidence import merge_followup, missing_query
from .evidence_windows import expand_windows
from .page_rescue import recover_pages
from .passage_confidence import assess_passages
from .post_confidence import supplement
from .source_scope import source_in_scope

OPTIONS = frozenset({"components", "windows", "confidence", "followup"})


def refine(session, request, query, rows, limit, anchor_vector):
    options = session.evidence_options
    retriever = session.retriever
    case_id, allowed = session.scope
    auth = dict(case_id=case_id, allowed_collection_ids=allowed, input_sha=session.input_sha)
    trace = {"components": 0, "followups": 0, "component_ms": 0, "followup_ms": 0,
             "windows_ms": 0, "confidence_ms": 0}
    description = (request.get("description") or query).strip()
    parts = components(description) if "components" in options else ()
    if parts and query.endswith(description) and query != description:
        title = query[:-len(description)].strip()
        parts = tuple(f"{title}\n{p}" for p in parts)
    trace["components"] = len(parts)

    def search(text, stage):
        start = perf_counter()
        # No recursión, planificador remoto ni llamadas de reordenamiento por apartado.
        result = retriever.retrieve(
            text, limit=limit, **auth, use_ai_planner=False, use_ai_reranker=False,
            **({"reference_date": request["reference_date"]}
               if request.get("reference_date") else {}),
        )
        vector = getattr(result, "diagnostics", {}).get("vector_search") or {}
        if ((anchor_vector or {}).get("generation") != vector.get("generation")
                or ((anchor_vector or {}).get("status") == "ready"
                    and vector.get("status") != "ready")):
            raise ValueError("Cambió el índice durante la búsqueda complementaria.")
        extra = list(result.candidates)
        if any(not source_in_scope(request, r)
               or (session.input_sha and session.input_sha == r.get("sha256")) for r in extra):
            raise ValueError("El complemento contiene una fuente fuera del ámbito permitido.")
        trace[stage] += (perf_counter() - start) * 1000
        return extra

    def widen(text, batch):
        start = perf_counter()
        expanded = expand_windows(retriever, text, batch, **auth, limit=limit + 3)
        trace["windows_ms"] += (perf_counter() - start) * 1000
        # Al completar una página, no desalojar referencias exigidas ni controles.
        while len(expanded) > limit:
            for i in range(len(expanded) - 1, -1, -1):
                row = expanded[i]
                meta = row.get("retrieval_metadata") or {}
                if (meta.get("window_kind") == "other_page" or not (
                    meta.get("window_anchor") or meta.get("explicit_article")
                    or meta.get("coverage_priority") or meta.get("review_only")
                    or row.get("needs_review") or row.get("case_id")
                )):
                    expanded.pop(i)
                    break
            else:
                return list(batch[:limit])
        return expanded

    def complete(text, batch):
        if "windows" in options:
            batch = widen(text, batch)
        if "followup" in options and (focus := missing_query(text, batch)):
            trace["followups"] += 1
            extra = search(focus, "followup_ms")
            if "windows" in options:
                extra = widen(text, extra)
            batch = merge_followup(text, batch, extra, limit)
        return batch

    if parts:
        groups = [complete(p, search(p, "component_ms")) for p in parts]
        result = merge_components(rows, groups, limit)
    else:
        result = complete(query, rows)
    if "confidence" in options:
        start = perf_counter()
        result = assess_passages(retriever, result, **auth)
        trace["confidence_ms"] = (perf_counter() - start) * 1000
    if {"windows", "confidence", "followup"} <= options:
        start = perf_counter()
        result, added = recover_pages(retriever, parts or (query,), result, limit, **auth)
        trace["rescued_pages"] = added
        if request.get("public_norm_only") is True:
            post = trace["post_confidence"] = {}
            before = perf_counter()
            trace["post_lookup_ms"] = 0
            result = supplement(retriever, query, parts, result, limit, auth,
                                lambda focus: search(focus, "post_lookup_ms"), post)
            post["ms"] = (perf_counter() - before) * 1000
            trace["rescued_pages"] += sum(r["via"] == "page" for r in post["added"])
            trace["followups"] += post["lookups"]
        trace["rescue_ms"] = (perf_counter() - start) * 1000
    session.diagnostics.setdefault("evidence_refinement", {})[request["id"]] = trace
    return result
