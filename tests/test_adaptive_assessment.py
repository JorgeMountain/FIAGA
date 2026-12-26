"""Perfiles del lector con respuestas ficticias y el validador completo."""
from types import SimpleNamespace

import pytest
from test_assessment_guard import point, source
from test_source_passages import assessor_with

from pqrs_claro.config import Settings
from pqrs_claro.models import DomainError
from pqrs_claro.performance_metrics import operation, read_metrics
from pqrs_claro.source_assessment import (
    OpenAISourceAssessor,
    _CompactLocatedSelection,
    _LocatedSourceSelection,
)
from pqrs_claro.source_passages import SourceAnalysisError
from pqrs_claro.source_service import SourceService, _matches_reader
from scripts.assessment_lab import PROFILES


def selection(compact=False, *, line=2, claim=None):
    schema = _CompactLocatedSelection if compact else _LocatedSourceSelection
    check = dict(requirement_id="R1", status="supported", coverage_indexes=[0])
    if not compact:
        check["explanation"] = "Una fecha explícita."
    return schema(
        status="references_found", summary="Lectura del calendario.",
        missing=[], warnings=[], coverage_complete=True, requirement_checks=[check],
        supports=[dict(chunk_id="C1", role="fact", reason="Acredita la fecha.")],
        coverage=[dict(
            aspect="Cierre", use="attributed_content",
            claim=claim or source()["quote"].splitlines()[1],
            citations=[dict(chunk_id="C1", line_start=line, line_end=line)],
            explanation="Fecha indicada en el calendario.",
            application=dict(status="not_requested", explanation="Transcripción literal.",
                             uncertainty_indexes=[]),
        )],
    )


def test_factorial_uses_one_input_with_independent_schema_and_effort():
    inputs = set()
    for compact, low in PROFILES.values():
        reader, calls = assessor_with(selection(compact))
        reader.compact_assessment = compact
        reader.low_reasoning = low
        result = reader.assess(point(), [source()])
        assert result["citation_locations"][0]["passage_line_start"] == 2
        [call] = calls
        assert call["text_format"] is (
            _CompactLocatedSelection if compact else _LocatedSourceSelection
        )
        assert call.get("reasoning") == ({"effort": "low"} if low else None)
        assert call["max_output_tokens"] == 11000 and not call["store"]
        inputs.add(call["input"])
    assert len(inputs) == 1


def test_adaptive_revalidates_cached_selection_and_invalidates_on_change(tmp_path):
    reader, calls = assessor_with(*(selection(True) for _ in range(5)))
    reader.adaptive_assessment = True
    (tmp_path / "files" / "exp").mkdir(parents=True)
    with operation("trial", root=tmp_path, case_id="exp", request_id="p"):
        first = reader.assess(point(), [source()])
        first["supports"].clear()
        assert reader.assess(point(), [source()])["supports"]
        reader.assess(point(), [source(sha256="b" * 64)])
        reader.assess(point(), [source(extraction_revision=2)])
        reader.assess(dict(point(), id="other"), [source()])
        reader.assess(dict(point(), allowed_collection_ids=["another"]), [source()])
        with pytest.raises(DomainError, match="no vinculado"):
            reader.assess(dict(point(), case_id="other"), [source()])
    assert len(calls) == 5
    events = [e["operation"] for e in read_metrics(tmp_path, "exp")["events"]]
    assert events.count("sources.adaptive.cache_hit") == 1
    assert events.count("sources.validate") == 6
    reader.close()
    assert not reader._cache


@pytest.mark.parametrize("changes", [
    {"line": 39}, {"claim": "La fecha de cierre es el 31 de diciembre de 2026."},
])
def test_discard_trial_and_repeat_normal_with_same_candidates(tmp_path, changes):
    reader, calls = assessor_with(selection(True, **changes), selection())
    reader.adaptive_assessment = True
    (tmp_path / "files" / "exp").mkdir(parents=True)
    with operation("trial", root=tmp_path, case_id="exp", request_id="p"):
        result = reader.assess(point(), [source()])
    assert result["sufficiency"]["coverage"][0]["claim"] == source()["quote"].splitlines()[1]
    assert not reader._cache
    assert [c["text_format"] for c in calls] == [_CompactLocatedSelection, _LocatedSourceSelection]
    assert calls[0]["input"] == calls[1]["input"] and "reasoning" not in calls[1]
    events = read_metrics(tmp_path, "exp")["events"]
    assert [e["operation"] for e in events if e["operation"].startswith("sources.adaptive.")] == [
        "sources.adaptive.fast", "sources.adaptive.escalate",
    ]


def test_no_fast_result_after_failed_escalation_or_provider_outage():
    reader, calls = assessor_with(selection(True, line=6), selection(line=6), selection(line=6))
    reader.adaptive_assessment = True
    with pytest.raises(SourceAnalysisError):
        reader.assess(point(), [source()])
    assert len(calls) == 3 and not reader._cache
    from openai import APIConnectionError

    def offline(**kwargs):
        calls.append(kwargs)
        raise APIConnectionError(request=SimpleNamespace())

    reader.client.responses.parse = offline
    with pytest.raises(SourceAnalysisError) as caught:
        reader.assess(point(), [source()])
    assert caught.value.diagnostic["code"] == "provider_connection" and len(calls) == 4


def test_complex_route_goes_directly_to_full():
    reader, calls = assessor_with(selection())
    reader.adaptive_assessment = True
    reader.assess(point(), [source(), source(chunk_id="other")])
    assert len(calls) == 1 and "reasoning" not in calls[0]
    assert calls[0]["text_format"] is _LocatedSourceSelection


def test_profiles_cannot_share_checkpoints_or_activate_from_environment(monkeypatch):
    monkeypatch.setenv("PQRS_CLARO_COMPACT_ASSESSMENT", "true")
    monkeypatch.setenv("PQRS_CLARO_LOW_ASSESSMENT", "true")
    monkeypatch.setenv("PQRS_CLARO_ADAPTIVE_ASSESSMENT", "true")
    monkeypatch.setenv("PQRS_CLARO_ADAPTIVE_PREANALYSIS", "true")
    settings = Settings.load()
    assert not settings.compact_assessment and not settings.low_assessment
    assert not settings.adaptive_assessment and not settings.adaptive_preanalysis
    service = object.__new__(SourceService)
    service.assessor = service.ocr_verifier = None
    service.settings = settings
    normal = service.reader_policy()
    service.settings = Settings(adaptive_assessment=True)
    trial = service.reader_policy()
    assert not _matches_reader({"reader_policy": trial}, normal, viewing_saved=True)
    assert not _matches_reader({"reader_policy": normal}, trial)
    with pytest.raises(ValueError):
        OpenAISourceAssessor("fake", "fake", low_reasoning=True, adaptive_assessment=True)
