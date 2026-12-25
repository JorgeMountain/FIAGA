"""Comparar borradores citados y cobertura sustantiva, con datos de auditoría independientes."""

import argparse
from collections import Counter
from pathlib import Path

from scripts.compare_live_pqrs import compare, real_cases
from scripts.live_pqrs import read, write


def point(review, draft, audit):
    paragraphs = review["paragraphs"]
    pending = review.get("pending", [])
    if (
        review.get("stale")
        or review.get("approval")
        or len(pending) != audit["pending"]
        or len(paragraphs) != audit["paragraphs"]
        or bool(review.get("evidence_partial")) != bool(audit.get("evidence_partial"))
        or any(not p.get("text", "").strip() for p in paragraphs)
    ):
        raise ValueError("La revisión cambió desde la auditoría.")
    cited = bool(paragraphs and audit["cited"] and not audit["without_citations"])
    summary = review.get("sufficiency") or {}
    checks = summary.get("requirement_checks", [])
    expected = {r["id"] for r in summary.get("request_requirements", [])}
    covered = {r["requirement_id"] for r in checks if r["status"] == "supported"}
    # Las pruebas en bandejas nuevas se miden antes de cualquier intervención.
    blockers = [p for p in pending if p.get("blocks_approval", True)]
    complete = bool(
        cited
        and not blockers
        and not pending
        and not review.get("evidence_partial")
        and summary.get("coverage_complete")
        and expected
        and expected == covered
        and len(checks) == len(expected)
        and (draft.get("checks") or {}).get("status") == "passed"
        and (draft.get("draft") or {}).get("paragraphs")
        and not draft.get("error")
    )
    return Counter(
        points=1,
        paragraphs=len(paragraphs),
        cited=int(cited),
        complete=int(complete),
        partial=int(bool(paragraphs) and not complete),
        no_text=int(not paragraphs),
        pending=len(pending),
        blockers=len(blockers),
        provenance=sum(p.get("reason_code") == "provenance" for p in blockers),
        internal_requests=int(bool(review.get("information_request"))),
    )


def score(run, metrics):
    result = {}
    for entry, row in zip(read(run / "plan.json"), metrics, strict=True):
        if entry["kind"] != "real":
            continue
        folder = run / entry["id"]
        review = read(folder / "review.json")
        findings = read(folder / "sources.json")
        drafts = read(folder / "drafts.json")
        if (
            review.get("approved_count")
            or review.get("stale")
            or review["case_id"] != findings["case_id"]
            or read(folder / "elapsed.json")["job"] != row["end_to_end_ms"]
        ):
            raise ValueError("El expediente de medida cambió.")
        by_id = {v["request_id"]: v for v in review["requests"]}
        draft_map = {v["request_id"]: v for v in drafts.get("results", [])}
        case = Counter()
        for f, audit in zip(findings["results"], row["requests"], strict=True):
            key = f["request_id"]
            case.update(point(by_id[key], draft_map.get(key, {}), audit))
            case["verified_passages"] += sum(
                bool(s.get("provenance_receipt")) for s in f["supports"]
            )
            case["additional_searches"] += len((f.get("second_search") or {}).get("rounds", []))
        result[entry["id"]] = dict(case)
    total = Counter()
    for row in result.values():
        total.update(row)
    return dict(cases=result, total=dict(total))


def report(before, after, regression):
    old, new = read(before / "metrics.json"), read(after / "metrics.json")
    a, b = before / "serie", after / "serie"
    left, right = real_cases(a, old), real_cases(b, new)
    if list(left[1]) != list(right[1]):
        raise ValueError("No se respetó el orden de los casos.")
    comparison = compare(left, right)
    local = read(regression)["groups"]["serie"]
    perf = {}
    for side in ("before", "after"):
        val = local[side]
        perf[side] = dict(
            **val["elapsed"],
            negative_false_links=val["negative_false_links"],
            top5=val["tops"]["5"]["localized"],
            top10=val["tops"]["10"]["localized"],
        )
    return dict(
        live=comparison,
        before=score(a, old),
        after=score(b, new),
        retrieval=perf,
        targets=dict(
            mean_at_most_40s=comparison["after"]["ms"] / len(new) <= 40000,
            assessment_at_most_45s=sum(r["assessment_ms"] for r in new) <= 45000,
            five_drafts=comparison["after"]["cited"] >= 5,
            two_complete=score(b, new)["total"]["complete"] >= 2,
            top5=perf["after"]["top5"] >= 93,
            top10=perf["after"]["top10"] >= 95,
            no_false_links=perf["after"]["negative_false_links"] == 0,
        ),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "regression", "output"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    write(args.output, report(args.before, args.after, args.regression))
