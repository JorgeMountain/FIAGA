"""Los datos verificados llegan al borrador aun si SECOP omite otro campo."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_draft_service_api import FakeDraftEngine
from test_external_connectors import _SAMPLE_SECOP_ROW, _petition_pdf, _SecopTestIdentifier
from test_pool_drafts import engine_and_case  # noqa: F401
from test_pool_secop_initial import Reader, _pool
from test_review_service_api import approve

from pqrs_claro import draft_service
from pqrs_claro.app import create_app
from pqrs_claro.config import Settings
from pqrs_claro.external_connectors import SecopIIConnector
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.pool_drafts import _secop_result
from pqrs_claro.secop_listing import summary_text

CID = _SAMPLE_SECOP_ROW["id_contrato"]


def _connector(record):
    def fake_get(url, *, params, headers, timeout):
        assert params["id_contrato"] == CID
        return SimpleNamespace(status_code=200, json=lambda: [dict(record)])

    return SecopIIConnector(http_get=fake_get)


def _add_local(library, case_id):
    library.add(
        "minuta.txt",
        f"Convenio {CID}. Su objeto se precisa en el anexo contractual.".encode(),
        case_id=case_id,
        title="Minuta del convenio",
        origin="Simulación",
        category="case_evidence",
    )


def _check_paragraphs(paragraphs, sources):
    assert paragraphs and all(p["cited_chunk_ids"] for p in paragraphs)
    text = "\n".join(p["text"] for p in paragraphs)
    assert "liquidado" in text.casefold()
    assert "1.090.387.588" not in text
    by_id = {s["chunk_id"]: s for s in sources}
    for paragraph in paragraphs:
        assert any("Liquidado" in by_id[cid]["quote"] for cid in paragraph["cited_chunk_ids"])


@pytest.mark.parametrize("advisory", [False, True])
def test_partial_in_review_with_blocking_gaps_and_human_edits(tmp_path, advisory):
    record = {**_SAMPLE_SECOP_ROW, "objeto_del_contrato": None, "estado_contrato": "Liquidado"}
    writer = FakeDraftEngine() if advisory else None
    app = create_app(
        Settings(data_dir=tmp_path, api_key="", draft_with_advisory_checks=advisory),
        identifier=_SecopTestIdentifier(),
        extractor=PDFExtractor(),
        source_assessor=Reader(),
        draft_engine=writer,
        external_connectors={"secop_ii": _connector(record)},
    )
    with TestClient(app) as client:
        case_id = client.post(
            "/api/cases", files={"file": ("test.pdf", _petition_pdf(), "application/pdf")}
        ).json()["id"]
        app.state.service.run(case_id)
        path = f"/api/cases/{case_id}"
        version = client.get(path).json()["version"]
        case = client.post(path + "/confirm", json={"version": version}).json()
        _add_local(app.state.library, case_id)

        def prepare():
            step = client.post(path + "/preparation", json={"version": case["version"]})
            assert step.status_code == 202, step.text
            deadline = time.monotonic() + 25
            while case_id in app.state.preparation.active and time.monotonic() < deadline:
                time.sleep(0.05)
            job = client.get(path + "/preparation").json()
            assert job["status"] == "waiting_review", job
            return client.get(path + "/review").json()["requests"][0]

        row = prepare()
        assert writer is None or not writer.calls
        assert "citation_locations" in row
        _check_paragraphs(row["paragraphs"], row["available_supports"])
        assert any(s["filename"] == "minuta.txt" for s in row["available_supports"])
        assert any(
            p.get("blocks_approval", True) and not p["resolution"] and "SECOP" in p["description"]
            for p in row["pending"]
        )
        assert approve(client, case, row).status_code == 409
        assert client.get(path + "/review/approved").status_code == 409
        row["paragraphs"][0]["text"] = "Texto aprobado para estudio por la persona revisora."
        response = client.put(
            path + "/review/requests/P1",
            json={
                "edited_by": "Revisora",
                "revision": row["revision"],
                "paragraphs": row["paragraphs"],
                "pending_resolutions": [],
            },
        )
        assert response.status_code == 200, response.text
        record.update(estado_contrato="Terminado")
        assert prepare()["paragraphs"] == row["paragraphs"]


def test_pool_partial_with_local_evidence_keeps_gap(engine_and_case):  # noqa: F811
    engine, case_id, _ = _pool(
        engine_and_case, f"Confirmar objeto oficial y estado del convenio {CID}."
    )
    _add_local(engine.library, case_id)
    engine.drafts.engine = None
    engine.sources.secop_connector = _connector(
        {**_SAMPLE_SECOP_ROW, "objeto_del_contrato": None, "estado_contrato": "Liquidado"}
    )
    row = engine.initial(case_id)["requests"][0]
    assert "SECOP" in row["gap"]
    assert "enunciado T1" in row["gap"]
    assert row["secop_lookups"][0]["incomplete"]
    _check_paragraphs(row["paragraphs"], row["sources"])


def test_partial_requires_citations_from_verified_record(monkeypatch):
    finding = {
        "secop_pending": True,
        "secop_lookups": [{"source_id": "a", "status": "ambiguous", "listing": {"pages": 1}}],
        "supports": [{"source_id": "a", "chunk_id": "a:1"}],
    }
    monkeypatch.setattr(
        draft_service,
        "partial_answer",
        lambda *_: {"paragraphs": [{"text": "Valor dudoso", "cited_chunk_ids": ["a:1"]}]},
    )
    assert draft_service._secop_partial_state({"id": "P1"}, finding) is None
    assert _secop_result(finding)["secop_lookups"][0]["listing"] == {"pages": 1}
    finding["secop_lookups"][0].update(status="verified", source_id="other")
    assert draft_service._secop_partial_state({"id": "P1"}, finding) is None


def test_listing_uses_only_the_verified_summary_and_retains_the_open_point():
    meta = dict(
        nit="000000000",
        start="2025-01-01",
        end="2025-12-31",
        provisional=False,
        overlap=False,
        scope="contractual",
        count=2,
        scanned=3,
        pages=1,
        complete=False,
        years=[{"year": 2025, "count": 2, "value": "1500"}],
        prior_count=0,
        value="1500",
        xlsx=False,
        inventory_sha256="0" * 64,
    )
    request = {"id": "P1", "description": "¿Cuántos convenios hay y por qué valor en 2025?"}
    finding = {
        "secop_pending": True,
        "missing": [{"description": "Falta verificar la cobertura del listado."}],
        "secop_lookups": [
            {"status": "verified", "source_id": "inventory", "listing": meta},
            {"status": "ambiguous", "candidates": [{"title": "Contrato dudoso de $99.999"}]},
        ],
        "supports": [{"source_id": "inventory", "chunk_id": "item", "quote": summary_text(meta)}],
    }
    partial = draft_service._secop_partial_state(request, finding)["draft"]
    assert partial["pending"] == finding["missing"]
    assert all(p["cited_chunk_ids"] == ["item"] for p in partial["paragraphs"])
    text = " ".join(p["text"] for p in partial["paragraphs"])
    assert "1.500" in text and "99.999" not in text
    assert _secop_result(finding)["secop_lookups"][0]["listing"]["count"] == 2
    meta.update(value="99999")
    assert draft_service._secop_partial_state(request, finding) is None
