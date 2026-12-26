"""Compara dos copias privadas del mismo caso, ya cotejadas con audit_live_pqrs.

Las alertas indican pérdida o necesidad de revisión. Más o menos pendientes
no acreditan por sí solos que el contenido de una respuesta haya mejorado.
"""

import re
from collections import Counter, defaultdict
from pathlib import Path

from pqrs_claro.claim_grounding import grounding
from pqrs_claro.models import Identification, Page, source_quote, validate_identification
from pqrs_claro.request_requirements import build_requirements
from pqrs_claro.source_assessment import _SourceSelection
from pqrs_claro.source_sufficiency import validated_coverage
from scripts.live_pqrs import read
from scripts.wave8_score import point


def _checked_locations(finding, supports):
    """Los rangos de pasaje se numeran desde 1 dentro del fragmento auditado."""
    citations = {
        ("coverage", i, j): (citation["chunk_id"], citation["quote"])
        for i, row in enumerate(finding["sufficiency"]["coverage"])
        for j, citation in enumerate(row["citations"])
    }
    locations = finding.get("citation_locations", [])
    seen = Counter((x["kind"], x["aspect_index"], x["citation_index"]) for x in locations)
    passages = defaultdict(list)
    valid = 0
    for loc in locations:
        key = loc["kind"], loc["aspect_index"], loc["citation_index"]
        source = supports.get(loc["chunk_id"])
        if not source or seen[key] != 1 or type(key[1]) is not int:
            continue
        lines = source["quote"].splitlines(keepends=True)
        start, end = loc["passage_line_start"], loc["passage_line_end"]
        if (type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines)
                or any(type(loc[k]) is not int for k in ("page", "chunk_line_start",
                                                         "chunk_line_end"))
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
            passages[source["chunk_id"]].append(quote)
    expected = len(citations) + len(finding.get("verifications", []))
    return expected, valid, valid == expected == len(locations), passages


def _locations(finding, supports):
    return _checked_locations(finding, supports)[:3]


_CLOSING = {"«": "»", "“": "”", '"': '"', "‘": "’", "'": "'"}
_MARKS = re.compile(r"""[«»“”‘"]|(?<!\w)['’]|['’](?!\w)""")
_OMISSION = re.compile(r"\[\s*(?:…|\.\.\.)\s*\]")
_QUOTE_COUNTS = ("draft_quotes", "draft_quotes_in_chunks", "draft_quotes_in_lines")


def _transcriptions(text):
    """Una cita exterior por transcripción. Los apóstrofes internos son literales."""
    closing = None
    for match in _MARKS.finditer(text):
        mark = match.group()
        if closing is None:
            closing = _CLOSING.get(mark)
            start = match.end()
            if not closing:
                yield ()
        elif mark == closing:
            parts = _OMISSION.split(text[start:match.start()])
            yield tuple(" ".join(p.split()) for p in parts if p.strip())
            closing = None
    if closing:
        yield ()


def _contains(text, parts):
    # Cada parte debe seguir a la anterior en el mismo pasaje, incluso si se repite.
    rest = " ".join(text.split())
    for part in parts:
        _, found, rest = rest.partition(part)
        if not found:
            return False
    return True


def _separate_request_quotes(request, finding, review, errors):
    """Contar la transcripción del escrito aparte, sin acreditarla como documental."""
    paragraphs = review["paragraphs"]
    snapshot = review.get("request_snapshot")
    if not snapshot or not any("«" in p["text"] for p in paragraphs):
        return paragraphs, Counter()
    audit = grounding(finding, paragraphs, request=snapshot)
    if not audit or not any(v.code == "request_scope" for v in audit.local.values()):
        return paragraphs, Counter()
    result = [p.copy() for p in paragraphs]
    signatures = Counter()
    # Recorrer de derecha a izquierda para conservar los desplazamientos originales.
    ends = [len(p["text"]) for p in paragraphs]
    for entry in reversed(audit.statements):
        i, text = entry["paragraph_index"], entry["text"]
        start = paragraphs[i]["text"].rindex(text, 0, ends[i])
        ends[i] = start
        origin = audit.local.get(entry["statement_id"])
        if not origin or origin.code != "request_scope" or "«" not in text:
            continue
        if (origin.error or not entry["allowed_passage_ids"]
                or snapshot.get("source_refs") != request.get("source_refs")
                or snapshot.get("case_id") != review.get("case_id")):
            errors.add("invalid_request_quote")
            continue
        signatures[i, text] += 1
        raw = result[i]["text"]
        result[i]["text"] = raw[:start] + " " + raw[start + len(text):]
    return result, signatures


def _draft_quotes(paragraphs, supports, passages, errors):
    """Medir el texto revisado sin depender del veredicto del redactor."""
    counts = Counter(dict.fromkeys(_QUOTE_COUNTS, 0))
    signatures = Counter()
    for paragraph in paragraphs:
        ids = supports.keys() & set(paragraph.get("cited_chunk_ids", []))
        for parts in _transcriptions(paragraph["text"]):
            counts["draft_quotes"] += 1
            if not parts:
                errors.add("malformed_draft_quote")
                continue
            matches = {i for i in ids if _contains(supports[i]["quote"], parts)}
            if not matches:
                errors.add("draft_quote_missing_support")
                continue
            counts["draft_quotes_in_chunks"] += 1
            exact = {i for i in matches if any(_contains(p, parts) for p in passages.get(i, ()))}
            if not exact:
                errors.add("draft_quote_outside_lines")
                continue
            counts["draft_quotes_in_lines"] += 1
            signatures[parts, frozenset(_passage(supports[i]) for i in exact)] += 1
    return counts, signatures


def _coverage(request, finding, review):
    """Reaplica las reglas de FIAGA, incluidos los enlaces bidireccionales de incertidumbre."""
    summary = finding["sufficiency"]
    requirements = build_requirements(request)
    if not requirements or requirements != summary["request_requirements"]:
        return False
    # Dentro de una corrida la revisión debe conservar los enlaces del análisis.
    for field in ("coverage_complete", "request_requirements", "requirement_checks",
                  "coverage", "uncertainties", "evaluated_gaps"):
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


def _passage(source):
    # Las bandejas son distintas. La identidad estable es el original y el
    # fragmento auditado, aunque se cite otra línea válida del mismo fragmento.
    return (source.get("sha256") or source["source_id"], source["page"], source["line_start"],
            source["line_end"], source.get("role"))


def _contracts(finding, supports, cited):
    """Firmas locales para detectar sustituciones ocultas por totales iguales."""
    summary = finding["sufficiency"]
    by_aspect, by_gap = {}, {}
    for check in summary["requirement_checks"]:
        for index in check["coverage_indexes"]:
            by_aspect.setdefault(index, set()).add(check["requirement_id"])
        for index in check["missing_indexes"]:
            by_gap.setdefault(index, set()).add(check["requirement_id"])
    coverage = Counter(
        (frozenset(by_aspect.get(i, ())), row["use"], row["application"]["status"],
         _passage(supports[c["chunk_id"]]))
        for i, row in enumerate(summary["coverage"]) for c in row["citations"]
    )
    gaps, contradictions = Counter(), Counter()
    for i, gap in enumerate(summary["evaluated_gaps"]):
        ids = frozenset(by_gap.get(i, ()))
        gaps[ids, gap.get("basis"), gap.get("reason_code")] += 1
        if gap.get("basis") == "contradiction":
            contradictions["gap", ids] += 1
    contradictions.update(
        ("uncertainty", frozenset(row["requirement_ids"]))
        for row in summary["uncertainties"] if row["basis"] == "contradiction"
    )
    contradictions.update(
        ("independent", frozenset(row["requirement_ids"]),
         frozenset(_passage(c) for c in row["citations"]))
        for row in finding.get("independent_read_conflicts", [])
    )
    checks = Counter(
        ("declaration", _passage(supports[v["chunk_id"]]))
        for v in finding.get("verifications", [])
    )
    for v in finding.get("independent_verifications", []):
        key = (v["requirement_id"], v["hypothesis_index"], v["status"])
        checks[key] += 1
        if v["status"] == "contradicted":
            contradictions[("hypothesis", key)] += 1
    return {
        "requirements": tuple((r["id"], " ".join(r["text"].split()))
                              for r in summary["request_requirements"]),
        "request_intent": finding.get("request_intent"),
        "secop": Counter(row["status"] for row in finding.get("secop_lookups", [])),
        "table": finding.get("tabular_result"),
        "coverage_citations": coverage,
        "draft_citations": Counter(_passage(supports[c]) for c in cited if c in supports),
        "verifications": checks,
        "gaps": gaps,
        "contradictions": contradictions,
        "independent_read": finding.get("independent_read_status"),
    }


def _point(request, finding, review, draft, job, errors):
    key = request["id"]
    supports = {s["chunk_id"]: s for s in finding["supports"]}
    if len(supports) != len(finding["supports"]):
        errors.add("duplicate_support")
    citations, valid, exact, passages = _checked_locations(finding, supports)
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
    if "duplicate_support" in errors or "invalid_coverage" in errors:
        passages = {}
    documentary, request_quotes = _separate_request_quotes(request, finding, review, errors)
    quotes, quote_signatures = _draft_quotes(documentary, supports, passages, errors)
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
    signatures = _contracts(finding, supports, cited)
    counts = Counter(
        **quotes,
        request_quotes=request_quotes.total(),
        requirements=len(build_requirements(request)), checked=len(checks), covered=len(covered),
        supported=len(supported), coverage_complete=int(summary["coverage_complete"]),
        uncertainties=len(summary["uncertainties"]), citations=citations, valid_citations=valid,
        contradictions=signatures["contradictions"].total(),
        verifications=signatures["verifications"].total(),
        verified_facts=sum(c["use"] == "verified_fact" for c in summary["coverage"]),
        fact_confirmations=sum(count for key, count in prior.items()
                               if key[1] == "fact_confirmation"),
        evaluated_gaps=len(summary["evaluated_gaps"]),
        verified_secop=signatures["secop"]["verified"],
        tables=int(bool(signatures["table"])),
        prior_blocks=prior.total(), approval_blocks=blockers.total(),
        blocked_approval=int(bool(blockers)), pre_draft=int(review["pre_draft"]),
        waiting=int(key in job["waiting_request_ids"]),
        partial=int(bool(paragraphs) and not complete),
        complete=complete, **{k: v for k, v in audit.items() if k != "evidence_partial"},
    )
    controls = Counter(
        (rid, u["basis"]) for u in summary["uncertainties"] for rid in u["requirement_ids"]
    )
    return counts, covered, supported, {
        **signatures,
        "draft_quotes": quote_signatures,
        "request_quotes": request_quotes,
        "prior_blocks": prior, "approval_blocks": blockers, "uncertainties": controls,
    }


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
    total = Counter(requests=len(requests), original_refs=0, errors=0,
                    **dict.fromkeys(_QUOTE_COUNTS, 0))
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
    # Mismo estado con otros datos de remitente o líneas distintas exige cotejo.
    prior_checks = {
        k: (v["state"], v.get("name"), v.get("contact"),
            sorted((r["page"], r["line_start"], r["line_end"]) for r in v["refs"]))
        for k, v in prior.items()
    }
    return dict(total), points, (pages, split, prior_checks)


def compare_evidence(before: Path, after: Path) -> dict:
    """Los ordinales de alerta son posiciones en la lectura, nunca IDs de expediente."""
    flags = set()
    a, old, original = _case(before, "before", flags)
    b, new, current = _case(after, "after", flags)
    for name, left, right in zip(("document", "request_split", "preanalysis"), original, current):
        if left != right:
            flags.add(f"{name}_changed")
    points = []
    for i in sorted(old.keys() | new.keys()):
        points.append({"position": i, "before": dict(old[i][0]) if i in old else None,
                       "after": dict(new[i][0]) if i in new else None})
        if i not in old or i not in new:
            flags.add(f"{i}.unpaired_point")
            continue
        left, covered, supported, controls = old[i]
        right, covered_now, supported_now, controls_now = new[i]
        if (covered - covered_now or supported - supported_now
                or left["coverage_complete"] > right["coverage_complete"]
                or left["complete"] > right["complete"]):
            flags.add(f"{i}.coverage_lost")
        if left["valid_citations"] > right["valid_citations"] or left["cited"] > right["cited"]:
            flags.add(f"{i}.fewer_citations")
        if any(left[name] > right[name] for name in _QUOTE_COUNTS):
            flags.add(f"{i}.draft_quotes_lost")
        for name in controls:
            if controls[name] != controls_now[name]:
                flags.add(f"{i}.{name}_changed")
        for name in ("pre_draft", "waiting", "complete", "verified_facts", "fact_confirmations"):
            if left[name] != right[name]:
                flags.add(f"{i}.{name}_changed")
    return {"before": a, "after": b, "points": points, "flags": sorted(flags)}
