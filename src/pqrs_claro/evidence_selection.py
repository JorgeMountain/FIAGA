"""Deterministic reading order within one permission-checked set of passages."""

from __future__ import annotations

import re

from .source_documents import available_copy_matches, requested_document
from .source_scope import tokenize

_CODE = re.compile(r"\b\w+(?:[./-]\w+)+\b")


def _anchors(text):
    # Tokenization alone cannot distinguish related codes that share a year or suffix.
    return {s.casefold() for s in _CODE.findall(text) if any(c.isdigit() for c in s)}


def reader_fields(candidate):
    """Keep original evidence and caveats. Ranking scores are not evidence."""
    row = {k: v for k, v in candidate.items() if k not in {
        "related_source_ids", "aliases", "historical_groups", "import_notes",
        "matched_terms", "retrieval_queries", "score", "adjacent_to",
        "retrieval_score", "semantic_score",
    }}
    if isinstance(row.get("retrieval_metadata"), dict):
        row["retrieval_metadata"] = {
            k: v for k, v in row["retrieval_metadata"].items()
            if k not in {"ai_rerank_reason", "fusion", "vector_rank", "rrf_score"}
        }
    return row


def _rank(source, matching, codes, original):
    """Literal identifiers precede topical similarity. No threshold excludes a source."""
    meta = source.get("retrieval_metadata") or {}
    # Use content identity before local IDs and pagination within a document.
    return (
        source.get("category") == "historical_petition",
        source.get("validity") == "superseded" or source.get("is_latest") is False,
        not original,
        -len(codes),
        not (meta.get("explicit_article") and meta.get("direct_norm_match")
             and str(meta.get("article_number")) in matching),
        -sum(word.isdigit() and len(word) >= 3 for word in matching),
        -len(matching),
        bool(source.get("needs_review")) or source.get("method") == "ocr",
        source.get("review_status") != "reviewed",
        source.get("category") not in {"case_evidence", "national_norm", "institutional_norm"},
        str(source.get("sha256") or ""),
        str(source.get("source_id") or ""),
        source["page"], source["line_start"], source["line_end"], source["chunk_id"],
    )


def order_candidates(request, candidates, target):
    """Interleave per-requirement leaders before assigning aliases, without pruning."""
    requirements = request.get("request_requirements")
    if len(candidates) < 2 or not requirements:
        return candidates  # Legacy adapters supply their own fixed alias order.
    originals = {
        s["chunk_id"] for s in candidates
        if target and target.get("identity") and available_copy_matches(request, s)
    }
    # Compute lexical signals once per passage, even for long lists of requirements.
    words = {s["chunk_id"]: set(tokenize(s["quote"])) for s in candidates}
    anchors = {s["chunk_id"]: _anchors(s["quote"]) for s in candidates}
    selected = {}
    best = {}
    for requirement in requirements:
        terms = set(tokenize(requirement["text"]))
        codes = _anchors(requirement["text"])
        copy = len(requirements) == 1 or bool(
            originals and requested_document({"description": requirement["text"]})
        )
        matches = []
        for s in candidates:
            cid = s["chunk_id"]
            matching = terms & words[cid]
            original = copy and cid in originals
            rank = _rank(s, matching, codes & anchors[cid], original)
            best[cid] = min(rank, best.get(cid, rank))
            if matching or original:
                matches.append((rank, s))
        if matches:
            _, leader = min(matches, key=lambda pair: pair[0])
            selected[leader["chunk_id"]] = leader
    for row in sorted(candidates, key=lambda s: best[s["chunk_id"]]):
        selected.setdefault(row["chunk_id"], row)
    return list(selected.values())


def order_selection(selection, request, aliases):
    """Canonicalize only independent lists, before creating location indices.

    Coverage, gap, uncertainty and declaration ordinals are referenced elsewhere.
    Never move them, merge ranges, promote a contextual candidate or change a role.
    """
    rank = {alias: i for i, alias in enumerate(aliases)}
    requirement = {row["id"]: i for i, row in enumerate(request.get("request_requirements") or [])}
    checks = sorted(selection.requirement_checks,
                    key=lambda c: requirement.get(c.requirement_id, len(requirement)))
    aspects = {}
    for i, check in enumerate(checks):
        for index in check.coverage_indexes:
            aspects.setdefault(index, i)
    cited = {}
    coverage = []
    for index, row in enumerate(selection.coverage):
        citations = sorted(row.citations, key=lambda c: (
            rank.get(c.chunk_id, len(rank)), c.line_start, c.line_end,
        ))
        for citation in citations:
            cid = citation.chunk_id
            cited[cid] = min(cited.get(cid, len(checks)), aspects.get(index, len(checks)))
        coverage.append(row.model_copy(update={"citations": citations}))
    supports = sorted(selection.supports, key=lambda s: (
        cited.get(s.chunk_id, len(checks) + 1), rank.get(s.chunk_id, len(rank)),
    ))
    return selection.model_copy(update={
        "coverage": coverage, "supports": supports, "requirement_checks": checks,
    })


def ambiguous_copy(request, candidates, target, sufficiency):
    """Two hashes sharing the requested header need review, even if only one was selected."""
    if not target or not target.get("identity"):
        return None
    originals = [s for s in candidates if available_copy_matches(request, s)]
    if len({str(s["sha256"]).lower() for s in originals}) < 2:
        return None
    gap = dict(
        kind="clarification", reason_code="source_identity", stage="evidence",
        basis="content_gap",
        description="Cotejar los archivos con el mismo encabezado solicitado y determinar "
                    "qué ejemplar corresponde a la petición antes de preparar la copia.",
        affected_claim="Identidad del ejemplar solicitado.",
        why_unresolved="Coinciden los datos de identificación, pero las huellas son distintas. "
                       "La coincidencia del encabezado no acredita equivalencia de contenido.",
        linked_source_ids=sorted({s["source_id"] for s in originals}),
        linked_chunk_ids=sorted(s["chunk_id"] for s in originals),
    )
    # Keep prior citations and all other obligations. missing_indexes refers to
    # evaluated gaps, never to the separately normalized operational checks.
    rows = sufficiency["coverage"]
    affected = [
        check for check in sufficiency["requirement_checks"]
        if check["status"] == "supported"
        and any(rows[i]["use"] == "document_delivery" for i in check["coverage_indexes"])
    ]
    if affected:
        evaluated = sufficiency["evaluated_gaps"]
        index = len(evaluated)
        evaluated.append({k: v for k, v in gap.items() if not k.startswith("linked_")})
        for check in affected:
            check.update(status="pending", explanation=gap["why_unresolved"],
                         missing_indexes=[index])
        sufficiency["coverage_complete"] = False
    return gap
