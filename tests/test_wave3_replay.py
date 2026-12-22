"""El ensayo dirigido usa una copia y no convierte candidatos en afirmaciones."""

from types import SimpleNamespace

import pytest

from scripts import replay_contract_tables as replay


def _req():
    return {
        "id": "P33",
        "label": "33",
        "case_id": "c",
        "reference_date": "2026-11-27",
        "allowed_collection_ids": ["control"],
    }


def _item(**kwargs):
    return dict({"collection_id": "control", "sha256": "new", "quote": "dato privado"}, **kwargs)


@pytest.mark.parametrize(
    "item",
    [
        _item(collection_id="other"),
        _item(case_id="d"),
        _item(origin_case_id="d"),
        _item(sha256="input"),
        _item(sha256="copy"),
    ],
)
def test_reject_outside_scope(item):
    with pytest.raises(ValueError):
        replay._diagnose([item], _req(), {"input", "copy"})


def test_probe_preserves_scope_and_reports_no_content(monkeypatch):
    info = {
        "matrix": {"period_rows": 57},
        "verified_secop": 1,
        "fields": {
            "paid": {"state": "verificar_giros", "label": "privado", "reported_rows": 2, "rows": 57}
        },
    }
    control = {"tabular_result": {"matrix": True}, "status": "needs_evidence"}
    original = {"request_id": "P33"}

    class Prep:
        def __init__(self, lib, secop, receipt, sha):
            assert secop.preview(_req(), original) is original and not secop.staged
            assert sha == "input" and receipt is None

        def preview(self, req, raw):
            assert raw == original
            return info

        def filter_followup(self, req, feedback, candidates):
            assert feedback == info
            return candidates[1:]

        def finish(self, req, raw):
            assert raw == original
            return dict(control, field_review=info)

    def retrieve(query, **kwargs):
        assert query == "TESORERÍA"
        assert kwargs["case_id"] == "c" and kwargs["allowed_collection_ids"] == ["control"]
        assert kwargs["input_sha"] == "input" and kwargs["reference_date"] == "2026-11-27"
        assert not kwargs["use_ai_planner"] and not kwargs["use_ai_reranker"]
        return SimpleNamespace(
            candidates=[_item(), _item(sha256="new2", needs_review=True)],
            diagnostics={"vector_search": {"status": "ready"}},
        )

    monkeypatch.setattr(replay, "FieldPreparation", Prep)
    monkeypatch.setattr(replay, "followup_query", lambda req, raw, feedback: "TESORERÍA")
    monkeypatch.setattr(replay, "_source_result", lambda f: f["status"])
    monkeypatch.setattr(replay, "_draft_result", lambda *args: "respuesta")
    monkeypatch.setattr(replay, "_secop_partial_state", lambda *args: {})
    result = replay._field_probe(
        None, SimpleNamespace(retrieve=retrieve), _req(), original, control, "input", "copy", None
    )
    assert "privado" not in str(result) and "TESORERÍA" not in str(result)
    assert result["retrieved"]["passages"] == 2 and result["admitted"]["passages"] == 1
    assert result["admitted"]["review"] == 1 and result["unchanged"]
    monkeypatch.setattr(
        replay, "_draft_result", lambda req, finding, state: "field_review" in finding
    )
    with pytest.raises(ValueError, match="alteró"):
        replay._field_probe(
            None,
            SimpleNamespace(retrieve=retrieve),
            _req(),
            original,
            control,
            "input",
            "copy",
            None,
        )
