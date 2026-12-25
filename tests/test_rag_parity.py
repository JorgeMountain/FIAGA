"""Controles de compatibilidad y comparación del recuperador local."""

from copy import deepcopy
from importlib import import_module

import pytest

from scripts import wave3_eval
from scripts.wave5_dashboard import render
from scripts.wave5_eval import check_parity


@pytest.mark.parametrize(
    ("legacy", "canonical"),
    [
        ("wave2_archive", "ingestion.archive"),
        ("wave2_classification", "ingestion.classification"),
        ("wave2_convert", "ingestion.conversion"),
        ("wave2_integrate", "ingestion.integration"),
        ("wave2_ocr", "ingestion.ocr"),
        ("wave3_dossiers", "dossier_links"),
        ("wave3_financial", "ingestion.financial"),
    ],
)
def test_legacy_imports_share_the_same_module(legacy, canonical):
    assert import_module("pqrs_claro." + legacy) is import_module("pqrs_claro." + canonical)


def test_code_signature_includes_nested_modules_and_paths(tmp_path, monkeypatch):
    main = tmp_path / "retriever.py"
    main.write_bytes(b"")
    monkeypatch.setattr(wave3_eval.inspect, "getfile", lambda _: str(main))
    before = wave3_eval._code()
    child = tmp_path / "ingestion"
    child.mkdir()
    (child / main.name).write_bytes(b"")
    nested = wave3_eval._code()
    (child / main.name).write_bytes(b"updated")
    assert len({before, nested, wave3_eval._code()}) == 3


@pytest.fixture
def pair():
    row = dict(
        group="historico",
        id="H00",
        request="p1",
        topic="normas",
        ranks=[1],
        requirements=["ref"],
        reasons=["acierto"],
        elapsed=20,
        vec_ms=3,
        signature="fija",
        literal_hash="literal",
        result_hash="resultado",
        count=1,
        review=1,
        echoes=0,
        posterior=0,
        false_link=0,
        support=[dict(doc="D1", review=True, flags={})],
    )
    a = dict(
        rows=[row],
        protocol="prueba",
        vector={"model": "local", "generation": "A"},
        seal="muestra",
        query_seal="texto",
        code="anterior",
        pair="par",
        preload_ms=50,
        external_calls=0,
        llm_calls=0,
        side="a",
    )
    b = dict(deepcopy(a), side="b", code="nuevo")
    return a, b


def test_compare_same_evidence_records_slowdown(pair):
    a, b = pair
    b["rows"][0].update(elapsed=37, vec_ms=7)
    summary = check_parity(a, b)
    assert summary["identical_traces"] == 1
    assert summary["groups"]["serie"]["delta_ms"]["p95_ms"] == 17


def test_equal_ranks_cannot_hide_changed_evidence(pair):
    a, b = pair
    b["rows"][0]["support"][0]["flags"]["review_only"] = True
    with pytest.raises(ValueError, match="support"):
        check_parity(a, b)


def test_dashboard_uses_independent_reversed_measurements(pair):
    a, b = pair
    previous, current = deepcopy(pair)
    previous.update(side="b", pair="segundo")
    current.update(side="a", pair="segundo")
    previous["rows"][0]["elapsed"] = 41
    current["rows"][0]["elapsed"] = 53
    html = render(a, b, wave=7, reverse=(previous, current))
    assert "OLA 6 → OLA 7" in html and '"a2": 41' in html and '"b2": 53' in html
    with pytest.raises(ValueError):
        render(a, b, wave=7, reverse=(current, previous))
    previous["code"] = "otra versión"
    with pytest.raises(ValueError, match="código"):
        render(a, b, wave=7, reverse=(previous, current))


def test_dashboard_rejects_drift_between_rounds(pair):
    previous, current = deepcopy(pair)
    previous.update(side="b", pair="segundo")
    current.update(side="a", pair="segundo")
    for report in (previous, current):
        report["rows"][0]["literal_hash"] = "otra cita"
    with pytest.raises(ValueError, match="literal_hash"):
        render(*pair, wave=7, reverse=(previous, current))


@pytest.mark.parametrize("change", ["index", "calls", "trace", "unpaired"])
def test_incomparable_measurements_rejected(pair, change):
    a, b = pair
    if change == "index":
        b["vector"]["generation"] = "B"
    elif change == "calls":
        b["llm_calls"] = 1
    elif change == "trace":
        for report in pair:
            report["rows"][0].pop("support")
    else:
        a["pair"] = b["pair"] = None
    with pytest.raises(ValueError):
        check_parity(a, b)
