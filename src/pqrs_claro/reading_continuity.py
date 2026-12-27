"""Conservar pasajes literales que siguen autorizados en una relectura del punto."""

import re
from collections import defaultdict
from copy import deepcopy

from .claim_grounding import _matches
from .evidence_contract import normalize_item, source_version
from .independent_support import secondary_source_ids
from .source_library import digest
from .source_scope import source_in_scope
from .source_sufficiency import POLICY_VERSION, coverage_uses


def _usable(request, finding):
    summary = finding.get("sufficiency") or {}
    required = request.get("request_requirements")
    checks = summary.get("requirement_checks") or []
    return bool(
        request.get("case_id") and required and required == summary.get("request_requirements")
        and finding.get("request_id") == request["id"]
        and finding.get("status") in {"needs_evidence", "references_found"}
        and not finding.get("error") and not finding.get("human_decisions")
        and not finding.get("independent_read_conflicts")
        and not summary.get("uncertainties")
        and summary.get("policy_version") == POLICY_VERSION
        and (finding.get("analysis_diagnostic") or {}).get("code")
        in {"validated", "validated_after_repair"}
        and len(checks) == len(required)
        and {c["requirement_id"] for c in checks} == {r["id"] for r in required}
        and not any(
            c.get("basis") == "contradiction" or c.get("reason_code") == "source_identity"
            for group in (finding.get("checks"), finding.get("missing"),
                          summary.get("evaluated_gaps")) for c in group or []
        )
    )


def _eligible(request, row):
    meta = row.get("retrieval_metadata") or {}
    return (
        row.get("category") in {"institutional_norm", "national_norm",
                                "historical_attachment", "case_evidence"}
        and source_in_scope(request, row) and row.get("is_latest") is True
        and not row.get("needs_review") and row.get("method") == "native"
        and row.get("extraction_status") == "ready" and row.get("version")
        and re.fullmatch("[a-f0-9]{64}", row.get("sha256") or "")
        and not row.get("origin_case_id") and not row.get("sheet_name")
        and not row.get("tabular_query") and not row.get("origin_selection")
        and row.get("validity") not in {"superseded", "repealed"}
        and meta.get("catalog_validity") not in {"superseded", "repealed"}
        and meta.get("lane") != "tabular"
        and not any(meta.get(k) for k in ("review_only", "row_example", "partial_extract"))
    )


def _identity(row):
    # No asumir que el mismo chunk_id conserva versión, permisos o extracción.
    return digest({k: v for k, v in row.items() if k not in {
        "reason", "role", "retrieval_score", "semantic_score", "provenance_receipt",
    }})


def _current(row, fresh, request):
    candidate = fresh.get(row["chunk_id"])
    return (candidate is not None and _eligible(request, candidate)
            and _identity(row) == _identity(candidate))


def _control_ref(row):
    location = [row[k] for k in ("page", "line_start", "line_end", "quote")]
    return {**source_version(row), "chunk_id": row["chunk_id"], "role": row["role"],
            "location_digest": digest(location), "candidate_digest": _identity(row)}


def control_passages(request, finding, chunks):
    """Rematerializar para el cotejo humano, sin incorporar citas a la respuesta."""
    for ref in finding.get("control_refs", []):
        key = ref["chunk_id"]
        row = chunks.get(key)
        if not row or not _eligible(request, row):
            continue
        source = dict(row, role=ref["role"])
        # El catálogo rematerializado no contiene la puntuación ni todos los
        # metadatos de recuperación. Cotejar versión, ubicación y texto exactos.
        actual = _control_ref(source)
        if any(actual[k] != ref.get(k) for k in actual if k != "candidate_digest"):
            continue
        checks = [c["check_key"] for c in finding.get("checks", [])
                  if key in c.get("linked_chunk_ids", [])
                  and source_version(row) in c.get("source_versions", [])]
        if checks:
            yield dict(source, origin_selection="automatic", check_only_for=checks)


def keep_open_controls(request, previous, current, candidates):
    """No borrar un cotejo material por omisión del lector en una actualización."""
    if (not previous.get("checks") or not request.get("case_id")
            or any(f.get("request_id") != request["id"] or f.get("error")
                   or (f.get("analysis_diagnostic") or {}).get("code")
                   not in {"validated", "validated_after_repair"} for f in (previous, current))):
        return current
    fresh = {s["chunk_id"]: s for s in candidates}
    if len(fresh) != len(candidates):
        return current
    prior = {s["chunk_id"]: s for s in previous["supports"]}
    for ref in previous.get("control_refs", []):
        row = fresh.get(ref["chunk_id"])
        if row and _control_ref(dict(row, role=ref["role"])) == ref:
            prior.setdefault(row["chunk_id"], dict(row, role=ref["role"]))
    extra = []
    for item in previous["checks"]:
        keys = set(item.get("linked_chunk_ids") or [])
        if (not keys or not keys <= prior.keys() or not item.get("blocks_approval")
                or item.get("stage") != "evidence" or item.get("request_ids") != [request["id"]]
                or item.get("resolution") != {"status": "open"}
                or (item.get("basis") != "contradiction" and item.get("reason_code") not in {
                    "source_identity", "provenance", "transcription", "validity", "issued_version",
                })
                or any(not _current(prior[k], fresh, request) for k in keys)):
            continue
        versions = {fresh[k]["source_id"]: source_version(fresh[k]) for k in keys}
        if item.get("source_versions") != [versions[k] for k in sorted(versions)]:
            continue
        if any(c.get("blocks_approval") and c.get("basis") == item.get("basis")
               and c.get("reason_code") == item.get("reason_code")
               and set(c.get("linked_chunk_ids", [])) == keys
               for c in current.get("checks", [])):
            continue
        check = normalize_item(request, item, [fresh[k] for k in keys])
        if check["check_key"] == item.get("check_key"):
            extra.append(check)
    if not extra:
        return current
    omitted = {k for c in extra for k in c["linked_chunk_ids"]} - {
        s["chunk_id"] for s in current.get("supports", [])
    }
    refs = [_control_ref(prior[k]) for k in sorted(omitted)]
    return {**current, "status": "needs_evidence" if current.get("supports") else "no_matches",
            "checks": [*current.get("checks", []), *extra],
            "missing": [*current.get("missing", []), *extra],
            **({"control_refs": refs} if refs else {}),
            "revalidated_checks": len(extra)}


def _passages(finding):
    summary = finding["sufficiency"]
    groups = defaultdict(list)
    for loc in finding.get("citation_locations", []):
        if loc.get("kind") == "coverage":
            groups[loc["aspect_index"], loc["citation_index"]].append(loc)
    for i, aspect in enumerate(summary["coverage"]):
        reqs = frozenset(c["requirement_id"] for c in summary["requirement_checks"]
                         if i in c["coverage_indexes"])
        if not reqs or (aspect.get("application") or {}).get("status") != "not_requested":
            continue
        for j, citation in enumerate(aspect["citations"]):
            found = groups[i, j]
            if len(found) == 1:
                yield reqs, aspect, citation, found[0]


def _same_rule(row, candidate, current, allowed, group):
    """Solo un artículo de la misma norma revisada, en una petición descriptiva."""
    if (candidate.get("category") not in {"institutional_norm", "national_norm"}
            or row.get("role") != "rule" or candidate.get("review_status") != "reviewed"
            or not current["sufficiency"].get("normative_description_only")
            or candidate.get("validity") != "current"):
        return False
    fields = ("source_id", "document_id", "version", "sha256", "extraction_revision",
              "collection_id", "case_id", "category")
    return any(
        s.get("role") == "rule" and allowed.get(s["chunk_id"]) == {group}
        and all(s.get(k) == candidate.get(k) for k in fields)
        for s in current["supports"]
    )


def preserve_passages(request, previous, current, candidates):
    """Restituir solo citas omitidas, nunca una conclusión, una decisión o su índice.

    La evaluación nueva debe volver a seleccionar la fuente con el mismo rol y
    uso para exactamente los mismos incisos. Se mantienen intactos sus pendientes.
    """
    if (current.get("status") != "needs_evidence" or not current.get("missing")
            or not _usable(request, previous) or not _usable(request, current)):
        return current
    fresh = {s["chunk_id"]: s for s in candidates}
    before = {s["chunk_id"]: s for s in previous["supports"]}
    after = {s["chunk_id"]: s for s in current["supports"]}
    if (len(fresh) != len(candidates) or len(before) != len(previous["supports"])
            or len(after) != len(current["supports"])):
        return current
    excluded = secondary_source_ids(previous) | secondary_source_ids(current)
    allowed = defaultdict(set)
    for reqs, aspect, citation, loc in _passages(current):
        key = citation["chunk_id"]
        if key in after and _matches(loc, after[key], citation):
            allowed[key].add((reqs, aspect["use"]))
    restored, omitted = [], set()
    result = current
    for reqs, aspect, citation, loc in _passages(previous):
        key = citation["chunk_id"]
        use = aspect["use"]
        if (len(aspect["citations"]) != 1 or use not in {"rule", "attributed_content"}
                or key not in before or key not in fresh):
            continue
        source = after.get(key)
        if source is None:
            if (len(result["supports"]) >= 8
                    or not _same_rule(before[key], fresh[key], current, allowed, (reqs, use))):
                row = fresh[key]
                if (_current(before[key], fresh, request) and row["source_id"] not in excluded
                        and _matches(loc, row, citation)
                        and any(source_version(s) == source_version(row) for s in after.values())):
                    omitted.add((row["page"], row["line_start"], row["line_end"]))
                continue
            source = dict(fresh[key], role="rule", reason="Pasaje de la misma norma revisada.")
        elif allowed.get(key) != {(reqs, use)}:
            continue
        if (source["source_id"] in excluded or not _eligible(request, source)
                or before[key].get("role") != source.get("role")
                or use not in coverage_uses(source, source.get("role"))
                or not _identity(before[key]) == _identity(source) == _identity(fresh[key])
                or not _matches(loc, source, citation) or len(citation["quote"]) > 4000):
            continue
        # No mover, ampliar o duplicar un pasaje que el lector acaba de delimitar.
        if any(other["passage_line_start"] <= loc["passage_line_end"]
               and loc["passage_line_start"] <= other["passage_line_end"]
               for other in result["citation_locations"] if other.get("chunk_id") == key):
            continue
        if len(result["sufficiency"]["coverage"]) >= 20:
            break
        if result is current:
            result = deepcopy(current)
        if key not in after:
            result["supports"].append(source)
            after[key] = source
            allowed[key] = {(reqs, use)}
        summary = result["sufficiency"]
        index = len(summary["coverage"])
        summary["coverage"].append(dict(
            aspect="Pasaje complementario de la lectura anterior",
            claim=citation["quote"], use=use, citations=[dict(citation)],
            explanation="Contenido literal cotejado nuevamente en la misma versión de la fuente.",
            application=dict(status="not_requested", explanation="Solo se conserva el texto.",
                             uncertainty_indexes=[]),
        ))
        for check in summary["requirement_checks"]:
            if check["requirement_id"] in reqs:
                check["coverage_indexes"].append(index)
        result["citation_locations"].append(dict(loc, aspect_index=index, citation_index=0))
        restored.append(index)
    if restored:
        result["revalidated_coverage_indexes"] = restored
    if omitted:
        hints = ", ".join(f"p. {p}, líneas {a}–{b}" for p, a, b in sorted(omitted))
        warning = ("La lectura anterior citó otros fragmentos aún disponibles de las fuentes "
                   f"seleccionadas ({hints}). Se conservan como candidatos para cotejo.")
        result = {**result, "warnings": [*result.get("warnings", []), warning]}
    return result
