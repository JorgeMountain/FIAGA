import json

import pytest

from scripts import compare_ia_latency as latency


def events():
    return [
        dict(operation="sources.prepare", seconds=0.1, status="returned"),
        dict(operation="sources.assess", seconds=3, status="completed",
             api_method="responses.parse", requested_reasoning_effort="low",
             input_tokens=50, cached_input_tokens=10, output_tokens=30,
             reasoning_tokens=10, visible_output_tokens=20, http_retries=0),
        dict(operation="sources.validate", seconds=0.2, status="returned"),
    ]


def test_repairs_are_counted_and_missing_usage_is_not_zero():
    first, repeated = events(), events()
    del repeated[1]["cached_input_tokens"]
    result = latency.phase(first + repeated, "sources", True)
    assert result["calls"] == 2
    assert result["assess_s"] == 6 and result["validate_s"] == 0.4
    assert result["prepare_s"] == 0.2
    assert result["output_tokens"] == 60 and result["visible_output_tokens"] == 40
    assert result["cached_input_tokens"] is None
    total = latency.totals([result, latency.phase(first, "sources", True)])
    assert total["cached_input_tokens"] is None


def test_rejects_lost_phase_and_wrong_profile():
    with pytest.raises(ValueError, match="incompleta"):
        latency.phase(events()[:2], "sources", True)
    with pytest.raises(ValueError, match="perfil"):
        latency.phase(events(), "sources", False)


def test_speed_cannot_hide_a_lost_citation(monkeypatch, tmp_path):
    manifest = dict(index="i", model="m", retriever="r", baseline="b", plan="p", snapshot="s")
    left, right = tmp_path / "a", tmp_path / "b"
    monkeypatch.setattr(latency, "audit", lambda run, settings: [])
    monkeypatch.setattr(latency, "real_cases", lambda run, rows: (manifest, {"AR1": ({}, {})}))
    monkeypatch.setattr(latency, "intake", lambda folder: "unchanged")
    monkeypatch.setattr(latency, "compare_evidence", lambda a, b: {
        "before": {"valid_citations": 4}, "after": {"valid_citations": 2},
        "flags": ["1.fewer_citations"],
    })

    def measured(folder, row, manifest):
        usage = {k: 1 for k in latency.TOKENS}
        return dict(job_s=55 if folder.parent == left else 32, intake_s=12, wait_s=3,
                    assessment_s=12, secop_requests=0, secop_ok=0, sources=usage,
                    openai_requests=3, openai_ok=3, preanalysis=usage)

    monkeypatch.setattr(latency, "measure", measured)
    report = latency.compare(left, right, None)
    assert report["timing_targets_met"] and report["review_required"]
    assert "AR1" not in json.dumps(report)
    assert report["after"]["wait_pct"] == 25
    with pytest.raises(ValueError, match="dos series"):
        latency.compare(left, left, None)
