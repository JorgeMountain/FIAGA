import json
from threading import Barrier, Lock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pqrs_claro.config import Settings
from pqrs_claro.models import Page
from pqrs_claro.performance_metrics import read_metrics
from pqrs_claro.preanalysis import PreanalysisService
from pqrs_claro.preanalysis_engine import DocumentReview
from pqrs_claro.storage import CaseStore


@pytest.fixture
def preanalysis(tmp_path, monkeypatch):
    store = CaseStore(tmp_path)
    case_id = store.create("prueba.pdf", b"pdf")["id"]
    page = Page(
        number=1, method="native", needs_review=False,
        text="Texto privado\n\nSolicito copia del acta.",
    )
    identification = SimpleNamespace(
        lock=Lock(), extractor=SimpleNamespace(extract=lambda path: [page]),
    )
    client = Mock()
    monkeypatch.setattr("pqrs_claro.preanalysis_engine.OpenAI", lambda **kwargs: client)
    monkeypatch.setattr("pqrs_claro.preanalysis_engine.metrics_http_client", lambda: None)
    service = PreanalysisService(
        Settings(data_dir=tmp_path, api_key="test"), store, None, identification,
    )
    with service.pool:
        yield service, case_id, client.responses.parse


def test_preanalysis_distinguishes_phases_and_preserves_line_numbers(preanalysis, tmp_path):
    service, case_id, parse = preanalysis
    parse.return_value = SimpleNamespace(
        status="completed",
        usage={
            "input_tokens": 100, "input_tokens_details": {"cached_tokens": 90},
            "output_tokens": 24, "output_tokens_details": {"reasoning_tokens": 16},
        },
        output_parsed=DocumentReview(
            requester=dict(
                state="attention", name=None, contact=None, summary="Sin datos", refs=[],
            ),
            respect=dict(readable=True, summary="Resumen privado", passages=[]),
            integrity=dict(
                state="attention", summary="Revisar página",
                refs=[dict(page=2, line_start=1, line_end=1)],
            ),
        ),
    )
    service.run(case_id)
    assert json.loads(parse.call_args.kwargs["input"])[0]["lines"] == [
        {"number": 1, "text": "Texto privado"},
        {"number": 2, "text": ""},
        {"number": 3, "text": "Solicito copia del acta."},
    ]
    checks = service.view(case_id)["checks"]
    assert checks["integrity"]["state"] == "unverified"
    assert not checks["integrity"]["refs"]
    events = read_metrics(tmp_path, case_id)["events"]
    assert [e["operation"] for e in events] == [
        "preanalysis.document", "preanalysis.prepare", "preanalysis.assess",
        "preanalysis.validate", "preanalysis.ground", "preanalysis",
    ]
    assert all(e["stage"] == "preanalysis" and e["seconds"] >= 0 for e in events)
    assert len({e["run_id"] for e in events}) == 1
    assert events[2]["kind"] == "provider"
    assert events[2]["cached_input_tokens"] == 90
    assert events[2]["reasoning_tokens"] == 16
    assert "privado" not in json.dumps(events)


def test_preanalysis_incomplete_response_stops_before_grounding(preanalysis, tmp_path):
    service, case_id, parse = preanalysis
    parse.return_value = SimpleNamespace(status="incomplete", output_parsed=None)
    service.run(case_id)
    record = service.view(case_id)
    assert record["error"]
    assert all(check["state"] == "unverified" for check in record["checks"].values())
    events = read_metrics(tmp_path, case_id)["events"]
    status = {e["operation"]: e["status"] for e in events}
    assert status["preanalysis.assess"] == "incomplete"
    assert status["preanalysis.validate"] == "raised"
    assert "preanalysis.ground" not in status


@pytest.mark.parametrize("readable", [True, False])
def test_only_client_setup_overlaps_extraction(preanalysis, monkeypatch, readable):
    service, case_id, parse = preanalysis
    barrier = Barrier(2, timeout=5)
    engine = Mock()
    events = []
    extract = service.identification.extractor.extract

    def prepare(settings):
        barrier.wait()
        return engine

    def read(path):
        barrier.wait()
        if not readable:
            raise ValueError("PDF inválido")
        events.append("read")
        return extract(path)

    def assess(pages):
        assert pages
        events.append("assess")
        raise ValueError("Respuesta simulada.")

    monkeypatch.setattr("pqrs_claro.preanalysis.OpenAIPreanalysisEngine", prepare)
    service.identification.extractor.extract = read
    engine.assess.side_effect = assess
    service.run(case_id)
    assert events == (["read", "assess"] if readable else [])
    assert service.view(case_id)["error"] == ("Respuesta simulada." if readable else "PDF inválido")
    engine.close.assert_called_once_with()
    parse.assert_not_called()
