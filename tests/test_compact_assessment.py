import json

import pytest
from test_source_analysis import chunk, request
from test_source_passages import assessor_with, located

from pqrs_claro.config import Settings
from pqrs_claro.models import DomainError
from pqrs_claro.performance_metrics import operation, read_metrics
from pqrs_claro.request_requirements import validate_requirement_checks
from pqrs_claro.source_assessment import (
    _CompactIndependentSelection,
    _CompactLocatedSelection,
    _expand_checks,
)
from pqrs_claro.source_passages import SourceAnalysisError
from pqrs_claro.source_service import SourceService, _matches_reader


def compact(source, *, start=1, links=None, independent=False):
    data = located(source, start=start).model_dump()
    data["requirement_checks"] = [
        dict(requirement_id="R1", status="supported",
             coverage_indexes=links if links is not None else [0])
    ]
    if independent:
        data["hypothesis_verifications"] = [dict(
            requirement_id="R1", hypothesis_index=0, status="confirmed",
            coverage_indexes=[0], explanation="Misma fecha y ámbito.",
        )]
        return _CompactIndependentSelection.model_validate(data)
    return _CompactLocatedSelection.model_validate(data)


def inquiry():
    return request(request_requirements=[dict(id="R1", text=request()["description"])])


@pytest.mark.parametrize("low", [False, True])
def test_compact_repair_repeats_phases_keeps_locations_and_validates_every_link(tmp_path, low):
    source = chunk()
    assessor, calls = assessor_with(compact(source, start=44), compact(source))
    assessor.compact_assessment = True
    if low:
        assessor.low_reasoning = True
    (tmp_path / "files" / "example").mkdir(parents=True)
    with operation("sources", root=tmp_path, case_id="example", request_id="P1"):
        result = assessor.assess(inquiry(), [source])
    events = read_metrics(tmp_path, "example")["events"]
    assert [e["operation"] for e in events[:-1]] == [
        "sources.prepare", "sources.assess", "sources.validate"
    ] * 2
    assert all(e["request_id"] == "P1" and e["seconds"] >= 0 for e in events)
    for event in (events[1], events[4]):
        assert event["api_method"] == "responses.parse"
        assert event["requested_reasoning_effort"] == ("low" if low else None)
        assert event["requested_compact_assessment"] is True
        assert event["visible_output_tokens"] is None
    assert all(c["text_format"] is _CompactLocatedSelection for c in calls)
    assert all("requested_compact_assessment" not in c for c in calls)
    assert all(c.get("reasoning") == ({"effort": "low"} if low else None) for c in calls)
    previous = json.loads(calls[1]["input"])["citation_repair"]["previous_selection"]
    assert "explanation" not in previous["requirement_checks"][0]
    assert result["analysis_diagnostic"]["attempts"] == 2
    assert result["citation_locations"][0]["passage_line_start"] == 1
    sufficient = result["sufficiency"]
    assert sufficient["coverage"][0]["citations"][0]["quote"] == source["quote"].splitlines(True)[0]
    assert sufficient["requirement_checks"][0]["explanation"] == (
        sufficient["coverage"][0]["explanation"]
    )


@pytest.mark.parametrize("indexes", [[], [-1], [0, 99]])
def test_compact_invalid_links_never_accepted(indexes):
    source = chunk()
    invalid = compact(source, links=indexes)
    assessor, calls = assessor_with(invalid, invalid)
    assessor.compact_assessment = True
    with pytest.raises(SourceAnalysisError):
        assessor.assess(inquiry(), [source])
    assert len(calls) == 2


def test_compact_preserves_contradiction_and_independent_checks():
    data = compact(chunk(), independent=True).model_dump()
    data["coverage_complete"] = False
    data["uncertainties"] = [dict(
        requirement_ids=["R1"], coverage_indexes=[0], basis="contradiction",
        affected_claim="Fecha", why_unresolved="Dos fechas distintas.",
        required_check="Verificar el acto final.",
    )]
    data["coverage"][0]["application"].update(status="unresolved", uncertainty_indexes=[0])
    data["requirement_checks"][0].update(status="pending", uncertainty_indexes=[0])
    expanded = _expand_checks(_CompactIndependentSelection.model_validate(data))
    [check] = validate_requirement_checks(inquiry(), expanded)
    assert check["status"] == "pending" and check["uncertainty_indexes"] == [0]
    assert "Dos fechas distintas." in check["explanation"]
    assert expanded.model_dump()["hypothesis_verifications"] == data["hypothesis_verifications"]
    assert expanded.model_dump()["uncertainties"] == data["uncertainties"]
    expanded.requirement_checks[0].status = "supported"
    with pytest.raises(DomainError):
        validate_requirement_checks(inquiry(), expanded)


def test_independent_profiles_cannot_reuse_other_reader_results():
    def policy(compact=False, low=False, adaptive=False):
        service = object.__new__(SourceService)
        service.settings = Settings(compact_assessment=compact, low_assessment=low,
                                    adaptive_assessment=adaptive)
        service.assessor = service.ocr_verifier = None
        return service.reader_policy()

    profiles = [policy(), policy(True), policy(low=True), policy(True, True), policy(adaptive=True)]
    assert "assessment_profile" not in profiles[0]
    assert profiles[3]["assessment_profile"] == "compact-low-v1"
    for i, current in enumerate(profiles):
        for j, previous in enumerate(profiles):
            saved = {"reader_policy": previous, "status": "ready"}
            assert _matches_reader(saved, current) == (i == j)
            assert _matches_reader(saved, current, viewing_saved=True) == (i == j)
    with pytest.raises(ValueError):
        policy(low=True, adaptive=True)
    with pytest.raises(ValueError):
        policy(compact=True, adaptive=True)
