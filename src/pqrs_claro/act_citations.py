"""Cotejo local de un campo del mismo original entre los candidatos del lector."""

from .act_evidence import kind
from .evidence_contract import source_version
from .evidence_partial import _RESTRICTED
from .field_routing import flat
from .independent_records import _act_fields, _independent_checks
from .retrieval_local import _identifiers, _secop_ids
from .source_passages import PassageRange
from .source_scope import source_in_scope, tokenize
from .source_validity import extract_date_intervals, parse_date_text


def _date(text):
    dates = extract_date_intervals(text, mask_norm_citations=False)
    if len(dates) == 1 and dates[0][0] == dates[0][1]:
        return dates[0][0]


def _same_original(source, header, request, project, ids):
    meta = source.get("retrieval_metadata") or {}
    title = _identifiers(" ".join(source.get(k) or "" for k in ("title", "filename")))
    return (
        source_in_scope(request, source) and not source.get("case_id")
        and not source.get("origin_case_id") and not source.get("needs_review")
        and source.get("is_latest") is True and source.get("validity") != "superseded"
        and source.get("extraction_status") == "ready" and source.get("method") == "native"
        and source.get("category") == "historical_attachment" and source.get("page") == 1
        and source.get("collection_id") == header.get("collection_id")
        and source_version(source) == source_version(header)
        and meta.get("coverage_priority") and meta.get("contract_match") == "project_only"
        and not any(meta.get(k) for k in ("identity_conflict", "partial_extract", "review_only",
                                         "mention_only", "origin_case_id", "contradiction"))
        and meta.get("reference_date") == request["reference_date"]
        and title.get("project_code") == project and title.get("secop_id") == ids
        and _identifiers(source["quote"]).get("project_code", project) == project
        and (_secop_ids(source["quote"]) | set(meta.get("contract_refs") or ())) <= ids
    )


def _fields(header, citation, aliases, query):
    for alias, source in aliases.items():
        if source["source_id"] != header["source_id"] or source["page"] != 1:
            continue
        lines = source["quote"].splitlines(True)
        for i, line in enumerate(lines):
            if tokenize(line)[:2] != ["fecha", "suscripcion"]:
                continue
            for n in (1, 2):
                field = "".join(lines[i:i+n])
                if _act_fields(query, [(header, citation), (source, field)], set(), _RESTRICTED):
                    yield alias, i + 1, i + n, field
                    break


def _same_kind(query, aspect):
    """El tipo pertenece al inciso completo. Nunca sustituir un tipo distinto."""
    target = kind(query)
    claim = aspect["claim"]
    if not target:
        return False
    # Una alusión abreviada solo se admite si coinciden ambas descripciones
    # del mismo inciso. El encabezado y el campo aún deben acreditarlo.
    words = flat(claim).split()
    if (words.count("acta") != 1 or "actas" in words
            or any(kind("acta " + token) not in (None, target) for token in words)):
        return False
    if explicit := kind(claim):
        return explicit == target
    pos = words.index("acta") + 1
    if words[pos:pos + 1] == ["de"]:
        return False
    for field in ("aspect", "explanation"):
        description = aspect.get(field) or ""
        if kind(description) != target or any(kind("acta " + token) not in (None, target)
                                             for token in flat(description).split()):
            return False
    return True


def omitted_act_field(request, finding, aliases):
    """Nunca completar un inciso pendiente ni usar la fecha del encabezado como prueba."""
    summary = finding["sufficiency"]
    cutoff = parse_date_text(request.get("reference_date"))
    gaps = finding["missing"]
    if (not cutoff or not request.get("source_refs") or len(gaps) != 1
            or gaps[0].get("reason_code") != "source_identity"
            or gaps[0].get("basis") != "contradiction" or summary.get("uncertainties")
            or len(gaps[0].get("source_versions") or []) != 1
            or len(gaps[0].get("linked_source_ids") or []) != 1
            or len(finding["supports"]) >= 8):
        return
    independent = list(_independent_checks(summary, gaps))
    if len(independent) != 1:
        return
    rid, citations = independent[0]
    indexes = next(c["coverage_indexes"] for c in summary["requirement_checks"]
                   if c["requirement_id"] == rid)
    if len(indexes) != 1 or len(citations) >= 8:
        return
    query = next(r["text"] for r in request["request_requirements"] if r["id"] == rid)
    project = _identifiers(query).get("project_code")
    original = " ".join(r.get("quote") or "" for r in request["source_refs"])
    aspect = summary["coverage"][indexes[0]]
    claim = aspect["claim"]
    ids, date = _secop_ids(claim), _date(claim)
    if (not date or date > cutoff[0] or len(ids) != 1 or not _same_kind(query, aspect)
            or not project or len(project) != 1
            or _identifiers(original).get("project_code") != project
            or _secop_ids(original) or _secop_ids(query)):
        return
    selected = {s["chunk_id"]: s for s in finding["supports"]}
    disputed = gaps[0]["source_versions"][0]
    if (not all(disputed.values()) or gaps[0]["linked_source_ids"] != [disputed["source_id"]]
            or any(source_version(selected[k]) != disputed for k in gaps[0]["linked_chunk_ids"])):
        return
    remaining = [(selected[c["chunk_id"]], c["quote"]) for c in citations
                 if selected[c["chunk_id"]]["source_id"] not in gaps[0]["linked_source_ids"]]
    if len(remaining) != 1:
        return
    header, quote = remaining[0]
    if (header.get("role") != "historical_evidence" or not all(source_version(header).values())
            or _secop_ids(quote) != ids or not _same_original(header, header, request, project, ids)
            or any(disputed.get(k) == header[k] for k in ("source_id", "document_id", "sha256"))):
        return
    fields = list(_fields(header, quote, aliases, query))
    if len(fields) != 1:
        return
    alias, start, end, field = fields[0]
    source = aliases[alias]
    if (source["chunk_id"] in selected or _date(field) != date
            or not _same_original(source, header, request, project, ids)):
        return
    return indexes[0], PassageRange(chunk_id=alias, line_start=start, line_end=end)


def preserves_reading(before, after, index):
    """Solo se admiten una cita, su soporte y el metadato no bloqueante del nuevo bloque."""
    from copy import deepcopy

    copy = deepcopy(after)
    support = copy["supports"].pop()
    citation = copy["sufficiency"]["coverage"][index]["citations"].pop()
    if citation["chunk_id"] != support["chunk_id"]:
        return False
    copy["gap_decisions"] = [
        d for d in copy["gap_decisions"]
        if not (d["decision"] == "non_blocking_metadata"
                and d["original"].get("linked_chunk_ids") == [support["chunk_id"]])
    ]
    return copy == before
