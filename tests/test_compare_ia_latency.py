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


def route(name, status="returned"):
    return dict(operation="sources.adaptive." + name, seconds=3, status=status)


def normal():
    rows = events()
    rows[1].update(requested_reasoning_effort=None)
    return rows


def adaptive(rows, count=1):
    return latency._measured_phase(
        rows, "sources", {"adaptive_assessment": True},
        "low_assessment", "adaptive_assessment", count,
    )


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("low", [False, True])
def test_fixed_pilot_checks_both_profile_dimensions_per_attempt(compact, low):
    settings = dict(compact_assessment=compact, low_assessment=low)
    rows = events() if low else normal()
    rows[1]["requested_compact_assessment"] = compact
    args = "sources", settings, "low_assessment", "adaptive_assessment", 1
    measured = latency._measured_phase(rows, *args)
    assert measured["low_calls"] == int(low)
    rows[1]["requested_compact_assessment"] = not compact
    with pytest.raises(ValueError, match="esquema"):
        latency._measured_phase(rows, *args)
    del rows[1]["requested_compact_assessment"]
    with pytest.raises(ValueError, match="esquema"):
        latency._measured_phase(rows, *args)


def test_historical_compact_pilot_requested_both_options():
    manifest = {"compact_assessment": True}
    args = "sources", manifest, "low_assessment", "adaptive_assessment", 1
    assert latency._measured_phase(events(), *args)["low_calls"] == 1
    with pytest.raises(ValueError, match="perfil"):
        latency._measured_phase(normal(), *args)
    assert "low_assessment" not in manifest


def test_mixed_routes_include_repairs_and_cache_without_billing_or_timing_twice():
    rows = events() + events() + [route("fast")] + normal() + [route("escalate")]
    rows += normal() + [route("full")]
    rows += [normal()[0], route("cache_hit"), normal()[2], route("fast")]
    for row in rows:
        if row["operation"] == "sources.assess":
            row.update(http_attempts=1)
    rows[1].update(http_attempts=2, http_retries=1)
    result = adaptive(rows, count=3)
    assert result["calls"] == 4 and result["repairs"] == 1
    assert result["low_calls"] == result["normal_calls"] == 2
    assert result["full"] == result["escalate"] == result["cache_hit"] == 1
    assert result["fast"] == 2
    assert result["assess_s"] == 12 and result["prepare_s"] == 0.5
    assert result["output_tokens"] == 120
    assert result["http_attempts"] == 5 and result["http_retries"] == 1


def test_preanalysis_falls_back_after_a_provider_error_with_unknown_usage():
    rows = events()[:2]
    rows[1].update(status="error", input_tokens=None)
    rows += [route("fast", "raised")] + normal() + [route("escalate")]
    for row in rows:
        row["operation"] = row["operation"].replace("sources", "preanalysis")
    result = latency._measured_phase(
        rows, "preanalysis", {"adaptive_preanalysis": True},
        "low_preanalysis", "adaptive_preanalysis", 1,
    )
    assert result["calls"] == 2 and result["repairs"] == 0
    assert result["provider_errors"] == result["escalate"] == 1
    assert result["input_tokens"] is None and result["assess_s"] == 6


@pytest.mark.parametrize("rows", [
    normal() + [route("fast")],
    events() + [route("full")],
    events() + [route("fast", "raised")],
    events() + [route("fast"), route("escalate")],
    normal() + [route("escalate")],
    normal() + [route("full"), route("cache_hit")],
    [normal()[0], route("cache_hit"), normal()[2], route("full")],
    [dict(r, request_id="P1") for r in normal()] + [dict(route("full"), request_id="P2")],
    normal() + [dict(route("full"), seconds=float("nan"))],
])
def test_incomplete_or_inconsistent_routing_cannot_demonstrate_an_improvement(rows):
    with pytest.raises(ValueError):
        adaptive(rows)


def test_fast_invalid_output_can_only_be_replaced_with_a_normal_read():
    rows = events()
    rows[1].update(status="incomplete", requested_reasoning_effort="low")
    rows[2].update(status="raised")
    rows.append(route("fast", "raised"))
    result = adaptive(rows + normal() + [route("escalate")])
    assert result["provider_errors"] == 1
    with pytest.raises(ValueError):
        adaptive(rows + events() + [route("escalate")])
    with pytest.raises(ValueError):
        adaptive(normal() + [route("full")], count=2)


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
    assert report["after"]["p50_s"] == report["after"]["p95_s"] == 32
    assert report["after"]["assessment_p95_s"] == 12
    assert "AR1" not in json.dumps(report)
    assert report["after"]["wait_pct"] == 25
    with pytest.raises(ValueError, match="dos series"):
        latency.compare(left, left, None)
    manifest["adaptive_assessment"] = True
    with pytest.raises(ValueError, match="referencia convencional"):
        latency.compare(left, right, None)
