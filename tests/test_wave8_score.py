from copy import deepcopy

import pytest

from scripts.wave8_score import point


def eligible():
    paragraph = dict(text="Se acreditó el hecho.", cited_chunk_ids=["a"])
    summary = dict(
        coverage_complete=True,
        request_requirements=[{"id": "q"}],
        requirement_checks=[dict(requirement_id="q", status="supported")],
    )
    return (
        dict(paragraphs=[paragraph], pending=[], sufficiency=summary),
        dict(
            draft=dict(status="ready", paragraphs=[deepcopy(paragraph)]),
            checks=dict(status="passed"),
        ),
        dict(pending=0, paragraphs=1, cited=1, without_citations=0),
    )


def test_complete_requires_coverage_and_review():
    review, draft, audit = eligible()
    assert point(review, draft, audit)["complete"] == 1
    draft["checks"]["status"] = "needs_changes"
    assert point(review, draft, audit)["complete"] == 0
    draft["checks"]["status"] = "passed"
    review["sufficiency"]["coverage_complete"] = False
    assert point(review, draft, audit)["complete"] == 0
    review["sufficiency"]["coverage_complete"] = True
    review["sufficiency"]["requirement_checks"][0]["status"] = "pending"
    assert point(review, draft, audit)["complete"] == 0


def test_pending_advisory_is_not_a_completed_delivery():
    review, draft, audit = eligible()
    review["pending"] = [dict(blocks_approval=False, reason_code="document_delivery")]
    audit["pending"] = 1
    actual = point(review, draft, audit)
    assert (actual["complete"], actual["partial"], actual["blockers"]) == (0, 1, 0)
    review["stale"] = True
    with pytest.raises(ValueError):
        point(review, draft, audit)
