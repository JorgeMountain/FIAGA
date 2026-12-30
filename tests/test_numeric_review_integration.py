"""Conexión del piloto numérico al redactor y sus cachés, sin cliente externo."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_claim_grounding as claims
import test_draft_answer_details as details
import test_draft_engine as drafts

from pqrs_claro import config, draft_engine, draft_service
from pqrs_claro.draft_service import DraftService, _GuardedEngine
from pqrs_claro.models import DomainError


def test_numeric_review_is_opt_in(tmp_path, monkeypatch):
    key = "PQRS_CLARO_NUMERIC_REVIEW"
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setenv("PQRS_CLARO_KEY_FILE", str(tmp_path / "unused"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv(key, raising=False)
    assert config.Settings().numeric_review is False
    assert config.Settings.load().numeric_review is False
    (tmp_path / ".env.local").write_text(f"{key}=1\n", encoding="utf8")
    assert config.Settings.load().numeric_review is True
    monkeypatch.setenv(key, "0")
    assert config.Settings.load().numeric_review is False
    monkeypatch.setenv(key, "true")
    assert config.Settings.load().numeric_review is True
    monkeypatch.setenv(key, "uno")
    with pytest.raises(ValueError, match=key):
        config.Settings.load()


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(draft_engine, "OpenAI", lambda **kw: None)
    monkeypatch.setattr(draft_engine, "metrics_http_client", lambda: None)

    def create(*responses, **options):
        engine = draft_engine.OpenAIDraftEngine("", "modelo-de-prueba", **options)
        calls = []
        answers = iter(responses)

        def call(instructions, context, schema):
            calls.append((schema.__name__, deepcopy(context)))
            return schema.model_validate(next(answers)).model_dump()

        engine._call = call
        return engine, calls

    return create


def test_graph_policy_is_explicit_and_isolates_checkpoints(worker):
    default, _ = worker()
    off, _ = worker(numeric_review=False)
    on, _ = worker(numeric_review=True)
    assert default.cache_key == off.cache_key != on.cache_key
    assert _GuardedEngine(default, lambda: None).numeric_review is False
    assert _GuardedEngine(on, lambda: None).numeric_review is True


def test_directed_search_cannot_retain_drafts_across_numeric_policies(tmp_path, monkeypatch):
    # Conservar una petición no afectada exige la misma política además de las mismas fuentes.
    case = dict(version=1, status="ready", identification={"requests": []}, request_count=2)
    sources = dict(id="s", fingerprint="fuentes")
    finding = drafts.finding()
    saved = []
    store = SimpleNamespace(latest=lambda _: None, save=saved.append)
    monkeypatch.setattr(draft_service, "DraftStore", lambda _: store)
    cases = SimpleNamespace(assert_open=lambda _: None)
    service = DraftService(config.Settings(data_dir=tmp_path), cases, None, None, engine=object())
    service.pool.shutdown()
    service.pool = SimpleNamespace(submit=lambda *args: None)
    service.get = lambda _: saved[-1]
    service._inputs = lambda *_: (
        case,
        sources,
        {"P1": finding},
        service._fingerprint(case, sources),
    )

    def begin(enabled):
        service.active.clear()
        service.settings = config.Settings(data_dir=tmp_path, numeric_review=enabled)
        run = service.start("caso", 1)
        run["results"] = [deepcopy(finding)]
        return run

    def retain(previous):
        return service._retained_draft_results(
            case, previous, {"P1": finding}, {"P2"}, {"P2"}, "otra-huella"
        )

    off = begin(False)
    assert "numeric_review_policy" not in off
    assert retain(off) == [finding]
    on = begin(True)
    assert on["numeric_review_policy"]
    assert on["fingerprint"] != off["fingerprint"]
    assert retain(off) == []
    assert retain(on) == [finding]
    begin(False)
    assert retain(on) == []


@pytest.mark.parametrize("enabled", [False, True])
def test_checker_and_repair_use_only_the_authorized_lines(worker, enabled):
    request, finding = drafts.inquiry(), claims.record()
    original = deepcopy(finding)
    engine, calls = worker(
        drafts.proposed_plan(),
        drafts.proposed_draft("Según el oficio, la matrícula exige aval en 2025 y 2026."),
        drafts.proposed_check(claim_checks=[claims.verdict()]),
        {"paragraphs": []},
        numeric_review=enabled,
    )
    plan = engine.plan(request, finding)
    draft = engine.write(request, finding, plan)
    checks = engine.check(request, finding, plan, draft)
    assert checks["status"] == "needs_changes"
    assert any(i["code"] == "number_outside_lines" for i in checks["issues"])
    assert engine.repair(request, finding, plan, draft, checks) == draft
    assert finding == original
    (check_schema, check), (repair_schema, repair) = calls[-2:]
    assert (check_schema, repair_schema) == ("_Checks", "CitationRepair")
    assert "selective_repair" not in check
    assert repair["repair_targets"] == [0]
    assert ("selective_repair" in repair) is enabled
    for context in (check, repair):
        assert ("numeric_review" in context) is enabled
        if enabled:
            assert context["numeric_review"]["items"][0]["values"] == [
                {"literal": "2025", "locations": [["L1", "S1", 1, 1]]},
                {"literal": "2026", "locations": []},
            ]
    if enabled:
        target = repair["selective_repair"]["paragraphs"][0]
        assert target["paragraph_index"] == 0
        assert [s["id"] for s in target["statements"] if s["flagged"]] == ["T1"]


@pytest.mark.parametrize("target", ["unit", "detail"])
@pytest.mark.parametrize("correct_retry", [False, True])
def test_plan_retries_once_for_unauthorized_lines(worker, target, correct_retry):
    request, finding, valid = details.inputs()
    # Las dos líneas son idénticas. La segunda es parte del fragmento, pero no de la cita.
    row = claims.record()
    finding["supports"][0].update(quote=(details.SOURCE + "\n") * 2, line_end=2)
    finding["citation_locations"] = row["citation_locations"]
    finding["sufficiency"] = row["sufficiency"]
    coverage = finding["sufficiency"]["coverage"][0]
    coverage["use"] = "rule"
    coverage["citations"][0]["quote"] = details.SOURCE + "\n"
    invalid = deepcopy(valid)
    unit = invalid["coverage_units"][0]
    if target == "unit":
        unit["citations"] = [dict(chunk_id="S1", line_start=1, line_end=2)]
    else:
        unit["details"][0]["citation"] = dict(chunk_id="S1", line_start=1, line_end=2)
    engine, calls = worker(invalid, valid if correct_retry else invalid, numeric_review=True)
    if correct_retry:
        unit = engine.plan(request, finding)["coverage_units"][0]
        assert unit["citations"][0]["quote"] == details.SOURCE + "\n"
    else:
        with pytest.raises(DomainError):
            engine.plan(request, finding)
    assert len(calls) == 2
    assert calls[0][1]["finding"]["supports"][0]["authorized_ranges"] == [(1, 1)]
    assert "plan_contract_repair" in calls[1][1]
