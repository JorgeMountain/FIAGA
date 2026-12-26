"""Offline admission, fallback and isolation of the optional document reader."""

import json
from dataclasses import replace
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openai import OpenAIError

from pqrs_claro.config import Settings
from pqrs_claro.models import DomainError, Page
from pqrs_claro.performance_metrics import operation, read_metrics
from pqrs_claro.preanalysis import PreanalysisService
from pqrs_claro.preanalysis_engine import (
    INSTRUCTIONS,
    DocumentReview,
    OpenAIPreanalysisEngine,
    materialize,
)
from pqrs_claro.storage import CaseStore

REQUEST = "Solicito copia del acta."
SENDER = "\nSolicitante: Ana Pérez\nCorreo del solicitante: ana@example.invalid"


def page(text=REQUEST, **changes):
    return Page(**dict(dict(number=1, text=text, method="native", needs_review=False), **changes))


def reply(*, sender=False, integrity="pass"):
    refs = [dict(page=1, line_start=n, line_end=n) for n in (2, 3)]
    return SimpleNamespace(
        status="completed",
        output_parsed=DocumentReview(
            requester=dict(
                state="pass" if sender else "attention", summary="Remitente.",
                refs=refs if sender else [], name="Ana Pérez" if sender else None,
                contact="ana@example.invalid" if sender else None,
            ),
            respect=dict(readable=True, passages=[], summary="Lenguaje."),
            integrity=dict(state=integrity, refs=[], summary="Integridad."),
        ),
    )


@pytest.fixture
def settings(tmp_path, monkeypatch):
    constructor = Mock()
    constructor.return_value.responses.parse.return_value = reply()
    monkeypatch.setattr("pqrs_claro.preanalysis_engine.OpenAI", constructor)
    monkeypatch.setattr("pqrs_claro.preanalysis_engine.metrics_http_client", lambda: None)
    return Settings(data_dir=tmp_path, api_key="test", adaptive_preanalysis=True), constructor


@pytest.mark.parametrize("legacy", [True, False])
def test_legacy_profiles_unchanged(settings, legacy):
    config, client = settings
    if legacy:
        with pytest.raises(ValueError):
            OpenAIPreanalysisEngine(replace(config, low_preanalysis=True))
    engine = OpenAIPreanalysisEngine(replace(
        config, adaptive_preanalysis=False, low_preanalysis=legacy,
    ))
    engine.assess([page("Texto no concluyente")])
    params = client.return_value.responses.parse.call_args.kwargs
    assert params.get("reasoning") == ({"effort": "low"} if legacy else None)
    assert params["instructions"] == INSTRUCTIONS
    assert json.loads(params["input"])[0]["lines"] == [
        {"number": 1, "text": "Texto no concluyente"},
    ]


def test_low_preserves_repeated_lines_empty_lines_and_human_attention(settings):
    config, client = settings
    engine = OpenAIPreanalysisEngine(config)
    pages = [page("Solicito copia\n\nliteral\nliteral\ndel acta.")]
    checked = materialize(engine.assess(pages), pages)
    assert checked["requester"]["state"] == "attention"
    parse = client.return_value.responses.parse
    assert parse.call_count == 1
    params = parse.call_args.kwargs
    assert params["reasoning"] == {"effort": "low"}
    assert params["instructions"].startswith(INSTRUCTIONS)
    assert params["text_format"] is DocumentReview
    assert params["store"] is False and params["truncation"] == "disabled"
    assert params["max_output_tokens"] == 4000
    assert json.loads(params["input"])[0]["lines"] == [
        [1, "Solicito copia"], [2, ""], [3, "literal"], [4, "literal"], [5, "del acta."],
    ]


@pytest.mark.parametrize("pages", [
    [page(method="ocr")], [page(needs_review=True)], [page(), page(number=2)],
    [page(REQUEST + " Pido otra copia.")], [page(REQUEST[:-1])],
    [page("Solicito copia y pido datos de responsables.")],
    [page("Solicito la copia y además la certificación.")],
    [page("Solicito copia de [ILEGIBLE].")], [page("Solicito copia del anexo.")],
    [page("Solicito copia de la queja del funcionario.")],
    [page(REQUEST + "\nCorreo: otra@example.invalid")], [page(REQUEST + SENDER + "\nTestigo.")],
    [page("Solicito " + "texto " * 200 + "completo.")],
])
def test_doubt_uses_normal_once_with_full_original(settings, pages):
    config, constructor = settings
    OpenAIPreanalysisEngine(config).assess(pages)
    parse = constructor.return_value.responses.parse
    assert parse.call_count == 1
    params = parse.call_args.kwargs
    assert "reasoning" not in params
    assert params["instructions"] == INSTRUCTIONS
    assert [[line["text"] for line in p["lines"]] for p in json.loads(params["input"])] == [
        p.text.splitlines() for p in pages
    ]


@pytest.mark.parametrize("uncertain", [
    "incomplete", "malformed", "wrong_name", "wrong_line", "wrong_page", "sender", "reported",
    "uncertain", "unverified", "attention", "missing",
])
def test_every_doubt_discards_the_trial_and_rechecks_entire_original(settings, uncertain):
    config, constructor = settings
    trial = reply(sender=True)
    review = trial.output_parsed
    if uncertain == "incomplete":
        trial.status, trial.output_parsed = "incomplete", None
    elif uncertain == "malformed":
        trial.output_parsed = {"partial": "private"}
    elif uncertain == "wrong_name":
        review.requester.name = "Ana"
    elif uncertain == "wrong_line":
        review.requester.refs[0].line_start = 1
    elif uncertain == "wrong_page":
        review.integrity.refs = [review.requester.refs[0].model_copy(update={"page": 2})]
    elif uncertain == "missing":
        trial = reply()
    elif uncertain in {"unverified", "attention"}:
        review.integrity.state = uncertain
    else:
        review.respect = review.respect.model_validate(dict(
            readable=True, summary="Atribución.",
            passages=[dict(page=1, line_start=1, line_end=1, attribution=uncertain)],
        ))
    parse = constructor.return_value.responses.parse
    parse.side_effect = [trial, reply(sender=True, integrity="attention")]
    pages = [page(REQUEST + SENDER)]
    root = config.data_dir
    (root / "files" / "case1").mkdir(parents=True)
    with operation("preanalysis", root=root, case_id="case1"):
        result = OpenAIPreanalysisEngine(config).assess(pages)
    assert result.integrity.state == "attention"
    assert parse.call_count == 2
    low, full = [call.kwargs for call in parse.call_args_list]
    assert low["reasoning"] == {"effort": "low"} and "reasoning" not in full
    assert full["instructions"] == INSTRUCTIONS
    assert [item["text"] for item in json.loads(full["input"])[0]["lines"]] == (
        pages[0].text.splitlines()
    )
    events = read_metrics(root, "case1")["events"]
    assert [e["operation"] for e in events if ".adaptive." in e["operation"]] == [
        "preanalysis.adaptive.fast", "preanalysis.adaptive.escalate",
    ]
    assert "Ana" not in json.dumps(events) and "private" not in json.dumps(events)


def test_failed_escalation_never_publishes_trial(settings):
    config, constructor = settings
    constructor.return_value.responses.parse.side_effect = [
        reply(integrity="unverified"), OpenAIError("private"),
    ]
    with pytest.raises(DomainError):
        OpenAIPreanalysisEngine(config).assess([page()])


def test_fast_provider_failure_does_not_repeat_sdk_retries(settings):
    config, constructor = settings
    parse = constructor.return_value.responses.parse
    parse.side_effect = [OpenAIError("private"), reply()]
    with pytest.raises(DomainError) as exc:
        OpenAIPreanalysisEngine(config).assess([page()])
    assert "private" not in str(exc.value)
    assert parse.call_count == 1
    assert parse.call_args.kwargs["reasoning"] == {"effort": "low"}


def test_service_reuses_only_valid_reading_and_transport(settings):
    config, constructor = settings
    store = CaseStore(config.data_dir)
    first, second = [store.create("test.pdf", name)["id"] for name in (b"first", b"second")]
    extractor = Mock()
    extractor.extract.side_effect = [
        [page(REQUEST + SENDER)], [page()], [page(REQUEST + SENDER)], [page(REQUEST + SENDER)],
    ]
    identification = SimpleNamespace(lock=Lock(), extractor=extractor)
    service = PreanalysisService(config, store, None, identification)
    normal = PreanalysisService(replace(config, adaptive_preanalysis=False), store, None,
                                identification)
    parse = constructor.return_value.responses.parse
    parse.side_effect = [reply(sender=True), reply(), reply(sender=True), reply(sender=True),
                         reply(sender=True)]
    try:
        service.run(first)
        service.run(second)
        service.run(first)
        assert parse.call_count == 3 and extractor.extract.call_count == 2
        assert constructor.call_count == 1
        assert "Ana" not in parse.call_args_list[1].kwargs["input"]
        assert "Ana" not in json.dumps(service.view(second))
        assert "_adaptive_signature" not in service.view(first)
        assert service.view(first)["checks"]["requester"]["name"] == "Ana Pérez"
        original = service.saved(first)
        assert not service._pages(second, original)
        service.save(first, original, pages=[page().model_dump()])
        service.run(first)
        assert extractor.extract.call_count == 3
        normal.run(first)
        assert extractor.extract.call_count == 4
        assert constructor.call_count == 2 and "reasoning" not in parse.call_args.kwargs
        assert not service._pages(first, normal.saved(first))
    finally:
        service.close()
        normal.close()
    assert constructor.return_value.close.call_count == 2
