"""Compara dos copias privadas del mismo caso, ya cotejadas con audit_live_pqrs.

Las alertas indican pérdida o necesidad de revisión. Más o menos pendientes
no acreditan por sí solos que el contenido de una respuesta haya mejorado.
"""

from collections import Counter
from pathlib import Path

from pqrs_claro.models import Identification, Page, source_quote, validate_identification
from pqrs_claro.request_requirements import build_requirements
from pqrs_claro.source_assessment import _SourceSelection
from pqrs_claro.source_sufficiency import validated_coverage
from scripts.live_pqrs import read
from scripts.wave8_score import point


def _locations(finding, supports):
    """Los rangos de pasaje se numeran desde 1 dentro del fragmento auditado."""
    citations = {
        ("coverage", i, j): (citation["chunk_id"], citation["quote"])
        for i, row in enumerate(finding["sufficiency"]["coverage"])
        for j, citation in enumerate(row["citations"])
    }
    locations = finding.get("citation_locations", [])
    seen = Counter((x["kind"], x["aspect_index"], x["citation_index"]) for x in locations)
    valid = 0
    for loc in locations:
        key = loc["kind"], loc["aspect_index"], loc["citation_index"]
        source = supports.get(loc["chunk_id"])
        if not source or seen[key] != 1 or type(key[1]) is not int:
            continue
        lines = source["quote"].splitlines(keepends=True)
        start, end = loc["passage_line_start"], loc["passage_line_end"]
        if (type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines)
                or (loc["source_id"], loc["page"], loc["chunk_line_start"], loc["chunk_line_end"])
                != (source["source_id"], source["page"], source["line_start"], source["line_end"])):
            continue
        quote = "".join(lines[start - 1:end])
        if key[0] == "declaration":
            # FIAGA conserva la declaración ampliada al fragmento completo.
            declarations = finding.get("verifications", [])
            if 0 <= key[1] < len(declarations) and key[2] is None:
                check = declarations[key[1]]
                valid += (check["chunk_id"] == source["chunk_id"] and quote.strip() != ""
                          and check["declaration_quote"] == source["quote"])
        elif (type(key[2]) is int and quote.strip()
              and citations.get(key) == (source["chunk_id"], quote)):
            valid += 1
    expected = len(citations) + len(finding.get("verifications", []))
    return expected, valid, valid == expected == len(locations)


def _coverage(request, finding, review):
    """Reaplica las reglas de FIAGA, incluidos los enlaces bidireccionales de incertidumbre."""
    summary = finding["sufficiency"]
    requirements = build_requirements(request)
    if not requirements or requirements != summary["request_requirements"]:
        return False
    # Dentro de una corrida la revisión debe conservar los enlaces del análisis.
    for field in ("coverage_complete", "request_requirements", "requirement_checks",
                  "coverage", "uncertainties"):
        if summary[field] != review["sufficiency"][field]:
            return False
    selection = _SourceSelection(
        status=finding["status"], summary=finding["summary"], supports=[], warnings=[],
        coverage_complete=summary["coverage_complete"], coverage=summary["coverage"],
        requirement_checks=summary["requirement_checks"], missing=summary["evaluated_gaps"],
        uncertainties=[{k: v for k, v in row.items() if k != "passages"}
                       for row in summary["uncertainties"]],
    )
    verified = validated_coverage(
        selection, {**request, "request_requirements": requirements}, finding["supports"],
    )
    return verified["uncertainties"] == summary["uncertainties"]


def _blocks(items):
    return Counter(
        (x.get("stage"), x.get("reason_code"), x.get("basis")) for x in items
        if x.get("blocks_approval", True) is not False
        and (x.get("resolution") or {}).get("status", "open") == "open"
    )


def _point(request, finding, review, draft, job, errors):
    key = request["id"]
    supports = {s["chunk_id"]: s for s in finding["supports"]}
    citations, valid, exact = _locations(finding, supports)
    if not exact:
        errors.add("invalid_lines")
    try:
        if not _coverage(request, finding, review):
            errors.add("invalid_coverage")
    except (ValueError, KeyError, TypeError, IndexError):
        errors.add("invalid_coverage")
    summary = finding["sufficiency"]
    checks = summary["requirement_checks"]
    covered = {r["requirement_id"] for r in checks if r["coverage_indexes"]}
    supported = {r["requirement_id"] for r in checks if r["status"] == "supported"}
    paragraphs = review["paragraphs"]
    cited = {cid for p in paragraphs for cid in p.get("cited_chunk_ids", [])}
    uncited = sum(not p.get("cited_chunk_ids") for p in paragraphs)
    if not cited <= supports.keys() or uncited:
        errors.add("invalid_draft_citations")
    prior = _blocks(finding["checks"])
    blockers = _blocks(review["pending"])
    if (prior - blockers or prior != _blocks(review["source_checks"])
            or review.get("approval") or review["pre_draft"] != (not paragraphs)):
        errors.add("inconsistent_controls")
    audit = dict(
        pending=len(review["pending"]), paragraphs=len(paragraphs), cited=len(cited),
        without_citations=uncited, evidence_partial=review["evidence_partial"],
    )
    complete = point(review, draft, audit)["complete"] if not errors else 0
    counts = Counter(
        requirements=len(build_requirements(request)), checked=len(checks), covered=len(covered),
        supported=len(supported), coverage_complete=int(summary["coverage_complete"]),
        uncertainties=len(summary["uncertainties"]), citations=citations, valid_citations=valid,
        prior_blocks=prior.total(), approval_blocks=blockers.total(),
        blocked_approval=int(bool(blockers)), pre_draft=int(review["pre_draft"]),
        waiting=int(key in job["waiting_request_ids"]),
        partial=int(bool(paragraphs) and not complete),
        complete=complete, **{k: v for k, v in audit.items() if k != "evidence_partial"},
    )
    controls = Counter(
        (rid, u["basis"]) for u in summary["uncertainties"] for rid in u["requirement_ids"]
    )
    return counts, covered, supported, (prior, blockers, controls)


def _case(folder, side, flags):
    identified = read(folder / "identified.json")
    pre, job = read(folder / "preanalysis.json"), read(folder / "job.json")
    identification = identified["identification"]
    requests = identification["requests"]
    prior = pre["checks"]
    pages = []
    try:
        pages = [Page.model_validate(row) for row in identified["pages"]]
        validate_identification(Identification.model_validate(identification), pages)
        for check in prior.values():
            for ref in check["refs"]:
                if ref["quote"] != source_quote(pages, ref["page"], ref["line_start"],
                                                 ref["line_end"]):
                    flags.add(f"{side}.invalid_original")
    except (ValueError, KeyError, TypeError):
        flags.add(f"{side}.invalid_original")
    if pre.get("error") or set(prior) != {"requester", "respect", "integrity"}:
        flags.add(f"{side}.invalid_preanalysis")
    findings = {r["request_id"]: r for r in read(folder / "sources.json")["results"]}
    reviews = {r["request_id"]: r for r in read(folder / "review.json")["requests"]}
    drafts = {r["request_id"]: r for r in read(folder / "drafts.json").get("results", [])}
    total = Counter(requests=len(requests), original_refs=0, errors=0)
    points, split = {}, []
    for i, request in enumerate(requests, 1):
        key, refs = request["id"], request["source_refs"]
        split.append((key, request.get("parent_id"), sorted(
            (r["page"], r["line_start"], r["line_end"]) for r in refs
        )))
        total["original_refs"] += len(refs)
        if findings[key]["status"] == "error" or key in job["draft_error_ids"]:
            total["errors"] += 1
            flags.add(f"{side}.{i}.processing_error")
            continue
        errors = set()
        try:
            points[i] = _point(request, findings[key], reviews[key], drafts.get(key, {}), job,
                               errors)
        except (ValueError, KeyError, TypeError, IndexError):
            # No exponer mensajes de validación que podrían incluir contenido privado.
            total["errors"] += 1
            flags.add(f"{side}.{i}.invalid_point")
            continue
        total.update(points[i][0])
        flags.update(f"{side}.{i}.{error}" for error in errors)
    return dict(total), points, (pages, split, {k: v["state"] for k, v in prior.items()})


def compare_evidence(before: Path, after: Path) -> dict:
    """Los ordinales de alerta son posiciones en la lectura, nunca IDs de expediente."""
    flags = set()
    a, old, original = _case(before, "before", flags)
    b, new, current = _case(after, "after", flags)
    for name, left, right in zip(("document", "request_split", "preanalysis"), original, current):
        if left != right:
            flags.add(f"{name}_changed")
    for i in old.keys() & new.keys():
        left, covered, supported, controls = old[i]
        right, covered_now, supported_now, controls_now = new[i]
        if left["requirements"] != right["requirements"]:
            flags.add(f"{i}.requirements_changed")
        if (covered - covered_now or supported - supported_now
                or left["complete"] > right["complete"]):
            flags.add(f"{i}.coverage_lost")
        if left["valid_citations"] > right["valid_citations"] or left["cited"] > right["cited"]:
            flags.add(f"{i}.fewer_citations")
        for name, x, y in zip(("prior_blocks", "approval_blocks", "uncertainties"),
                              controls, controls_now):
            if x != y:
                flags.add(f"{i}.{name}_changed")
        for name in ("pre_draft", "waiting"):
            if left[name] != right[name]:
                flags.add(f"{i}.{name}_changed")
    return {"before": a, "after": b, "flags": sorted(flags)}
