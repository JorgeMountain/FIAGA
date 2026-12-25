"""Fijar la comparación por radicado y mantener los controles fuera del denominador."""

import hashlib
from copy import deepcopy

import pytest

from scripts.compare_live_pqrs import compare, real_cases
from scripts.live_pqrs import write


@pytest.fixture
def series(tmp_path):
    case = {"id": "QA1", "kind": "real", "question": "Prueba", "date": "2025-01-01"}
    other = {"id": "CT1", "kind": "control"}
    plan = tmp_path / "plan.json"
    write(plan, [case, other])
    write(
        tmp_path / "manifest.json",
        dict(
            plan=hashlib.sha256(plan.read_bytes()).hexdigest(), baseline="muestra", model="ficticio"
        ),
    )
    item = dict(
        id="QA1",
        kind="real",
        end_to_end_ms=2000,
        status="waiting_review",
        analysis_errors=0,
        vector_ready=1,
        rag_calls=1,
        openai=dict(ok=2, attempts=2),
        secop=dict(attempts=0),
        requests=[dict(paragraphs=0, pending=2)],
        sources_ms=1000,
        rag_ms=200,
    )
    return tmp_path, [item, other]


def test_counts_partial_separately_from_open_requirements(series):
    baseline = real_cases(*series)
    current = deepcopy(baseline)
    row = current[1]["QA1"][1]
    row["requests"][0].update(paragraphs=2, cited=1, without_citations=0, evidence_partial=True)
    row["end_to_end_ms"] = 1800
    diff = compare(baseline, current)
    assert diff["faster"] == 1 and diff["change_percent"] == -10
    assert diff["after"]["partial"] == diff["after"]["unresolved"] == 1
    assert diff["after"]["cited"] == diff["after"]["cases"] == 1
    assert not diff["before"]["drafts"]
    row["requests"][0].update(without_citations=1)
    assert compare(baseline, current)["after"]["cited"] == 0


@pytest.mark.parametrize("key", ["original_sha", "date", "question", "criteria"])
def test_rejects_changes_to_test(series, key):
    baseline = real_cases(*series)
    current = deepcopy(baseline)
    current[1]["QA1"][0][key] = "otro"
    with pytest.raises(ValueError, match="preguntas"):
        compare(baseline, current)


@pytest.mark.parametrize(
    "fields",
    [
        dict(analysis_errors=1),
        dict(supplemental=True),
        dict(vector_ready=0),
        dict(openai=dict(ok=0)),
        dict(rag_calls=0, vector_ready=0),
        dict(end_to_end_ms=0),
    ],
)
def test_never_counts_an_incomplete_attempt_or_added_evidence(series, fields):
    series[1][0].update(fields)
    with pytest.raises(ValueError):
        real_cases(*series)
