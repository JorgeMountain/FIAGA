"""Pruebas del conector SECOP II y endpoints de verificación externa en FIAGA."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pymupdf
from fastapi.testclient import TestClient

from pqrs_claro.app import create_app
from pqrs_claro.config import Settings
from pqrs_claro.external_connectors import SecopIIConnector, extract_suggested_secop_query
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.models import Identification, Request, SourceRef, source_quote

_SAMPLE_SECOP_ROW = {
    "id_contrato": "CO1.PCCNTR.5104655",
    "referencia_del_contrato": "CO1.PCCNTR.5104655",
    "proceso_de_compra": "CO1.BDOS.4590682",
    "nombre_entidad": "UPME",
    "nit_entidad": "830000282",
    "proveedor_adjudicado": "UNIVERSIDAD DE ANTIOQUIA",
    "documento_proveedor": "890980040",
    "estado_contrato": "terminado",
    "tipo_de_contrato": "Otro",
    "modalidad_de_contratacion": "Contratación régimen especial",
    "objeto_del_contrato": "Aunar esfuerzos técnicos para factores de emisión FECOC+.",
    "duraci_n_del_contrato": "190 Dia(s)",
    "valor_del_contrato": "1090387588",
    "fecha_de_firma": "2023-06-21T16:46:09.296",
    "fecha_de_inicio_del_contrato": "2023-07-11T08:00:00.000",
    "fecha_de_fin_del_contrato": "2023-12-31T17:00:00.000",
    "fecha_fin_liquidacion": "2024-11-22T17:00:00.000",
    "ultima_actualizacion": "2025-08-12T16:43:15.109",
    "urlproceso": {"url": "https://community.secop.gov.co/Public/Tendering/OpportunityDetail/Index?noticeUID=CO1.NTC.4600344"},
    # Cédulas personales que jamás deben aparecer en la evidencia generada:
    "n_mero_de_documento_supervisor": "93385859",
    "n_mero_de_documento_ordenador_del_gasto": "18520058",
    "nombre_supervisor": "Persona Natural Prueba",
}


def _petition_pdf() -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text(
            (50, 70),
            "Solicito confirmar el objeto oficial y estado del convenio CO1.PCCNTR.5104655.",
            fontsize=10,
        )
        return doc.tobytes()


class _SecopTestIdentifier:
    def identify(self, pages):
        q = source_quote(pages, 1, 1, 1)
        return Identification(
            subject="Consulta convenio CO1.PCCNTR.5104655",
            requests=[
                Request(
                    id="P1",
                    label="1",
                    title="Convenio CO1.PCCNTR.5104655",
                    description=(
                        "Confirmar objeto oficial y estado del convenio CO1.PCCNTR.5104655."
                    ),
                    source_refs=[SourceRef(page=1, line_start=1, line_end=1, quote=q)],
                )
            ],
        )


def test_extract_suggested_secop_query_prioritizes_secop_and_contract_codes():
    assert (
        extract_suggested_secop_query("Aclarar convenio CO1.PCCNTR.5104655 de 2023 en UPME")
        == "CO1.PCCNTR.5104655"
    )
    assert (
        extract_suggested_secop_query("Matriz registra CO1.PCCNTR5104655 sin punto")
        == "CO1.PCCNTR.5104655"
    )
    assert (
        extract_suggested_secop_query("Revisar informe del proyecto ASCON25-726") == "ASCON25-726"
    )
    assert (
        extract_suggested_secop_query("Acta de cierre convenio 21340003-0007-2022")
        == "21340003-0007-2022"
    )


def test_secop_connector_normalizes_public_fields_and_strips_personal_ids():
    seen_params: list[dict] = []

    def fake_get(url, *, params, headers, timeout):
        seen_params.append(params)
        return SimpleNamespace(status_code=200, json=lambda: [_SAMPLE_SECOP_ROW])

    conn = SecopIIConnector(http_get=fake_get)
    results = conn.search("CO1.PCCNTR.5104655")
    assert len(results) == 1
    assert seen_params[0]["id_contrato"] == "CO1.PCCNTR.5104655"

    item = results[0]
    assert item["external_id"] == "CO1.PCCNTR.5104655"
    assert item["fields"]["entity"] == "UPME"
    assert item["fields"]["value"] == "$1.090.387.588 COP"
    assert item["fields"]["start_at"] == "2023-07-11"
    assert "93385859" not in item["evidence_text"]
    assert "18520058" not in item["evidence_text"]
    assert "Persona Natural Prueba" not in item["evidence_text"]
    assert "FECOC+" in item["evidence_text"]

    # Variante sin punto normaliza a CO1.PCCNTR.<num> y búsquedas abiertas siempre acotan a UdeA.
    seen_fallback: list[dict] = []

    def empty_get(url, *, params, headers, timeout):
        seen_fallback.append(params)
        return SimpleNamespace(status_code=200, json=lambda: [])

    conn_empty = SecopIIConnector(http_get=empty_get)
    assert conn_empty.search("ASCON25-726") == []
    assert any("890980040" in p.get("$where", "") for p in seen_fallback)
    assert all(
        "890980040" in p["$where"] for p in seen_fallback if "$where" in p
    )


def test_external_api_search_and_import_respects_fiaga_access_and_saves_evidence(tmp_path: Path):
    def fake_get(url, *, params, headers, timeout):
        return SimpleNamespace(status_code=200, json=lambda: [_SAMPLE_SECOP_ROW])

    connector = SecopIIConnector(http_get=fake_get)
    app = create_app(
        Settings(data_dir=tmp_path / "data", api_key=""),
        extractor=PDFExtractor(),
        identifier=_SecopTestIdentifier(),
        external_connectors={"secop_ii": connector},
    )

    with TestClient(app) as client:
        providers = client.get("/api/external/providers")
        assert providers.status_code == 200
        assert providers.json()["providers"][0]["id"] == "secop_ii"

        admin = {"X-Fiaga-Actor": "admin"}
        case = client.post(
            "/api/cases",
            data={"workflow": "fiaga"},
            files={"file": ("peticion.pdf", _petition_pdf(), "application/pdf")},
        ).json()
        cid = case["id"]
        app.state.service.run(cid)

        # Sin X-Fiaga-Actor: admin debe bloquearse en etapa admin_review de FIAGA.
        denied = client.post(
            f"/api/cases/{cid}/external/search",
            json={"provider": "secop_ii", "request_id": "P1"},
        )
        assert denied.status_code == 409

        # Con perfil admin extrae automáticamente CO1.PCCNTR.5104655 de la petición.
        found = client.post(
            f"/api/cases/{cid}/external/search",
            headers=admin,
            json={"provider": "secop_ii", "request_id": "P1"},
        )
        assert found.status_code == 200, found.text
        body = found.json()
        assert body["query_used"] == "CO1.PCCNTR.5104655"
        assert len(body["results"]) == 1
        assert "evidence_text" not in body["results"][0]

        # Importar guarda el respaldo trazable del expediente en SourceLibrary.
        imp = client.post(
            f"/api/cases/{cid}/external/import",
            headers=admin,
            json={"provider": "secop_ii", "external_id": "CO1.PCCNTR.5104655", "reprepare": False},
        )
        assert imp.status_code == 201, imp.text
        imported = imp.json()
        assert imported["external_id"] == "CO1.PCCNTR.5104655"
        detail = app.state.library.get(imported["source_id"], cid)
        assert detail["source"]["category"] == "case_evidence"
        assert detail["source"]["case_id"] == cid
        page_text = detail["pages"][0]["text"]
        assert "CO1.PCCNTR.5104655" in page_text
        assert "93385859" not in page_text


def test_external_import_reprepares_only_targeted_request_without_redrafting_others(tmp_path: Path):
    import time
    from collections import Counter

    from test_draft_service_api import FakeDraftEngine

    def fake_get(url, *, params, headers, timeout):
        return SimpleNamespace(status_code=200, json=lambda: [_SAMPLE_SECOP_ROW])

    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text(
            (50, 70),
            "1. Informar norma general.\n2. Confirmar convenio CO1.PCCNTR.5104655.",
            fontsize=10,
        )
        pdf_bytes = doc.tobytes()

    class TwoReqIdentifier:
        def identify(self, pages):
            q1 = source_quote(pages, 1, 1, 1)
            q2 = source_quote(pages, 1, 2, 2)
            return Identification(
                subject="Norma y convenio SECOP",
                requests=[
                    Request(
                        id="P1",
                        label="1",
                        title="Norma general",
                        description="Informar la norma general vigente.",
                        source_refs=[SourceRef(page=1, line_start=1, line_end=1, quote=q1)],
                    ),
                    Request(
                        id="P2",
                        label="2",
                        title="Convenio CO1.PCCNTR.5104655",
                        description="Confirmar objeto oficial del convenio CO1.PCCNTR.5104655.",
                        source_refs=[SourceRef(page=1, line_start=2, line_end=2, quote=q2)],
                    ),
                ],
            )

    class TargetedAssessor:
        def __init__(self):
            self.calls = Counter()

        def assess(self, request, candidates):
            self.calls[request["id"]] += 1
            if request["id"] == "P1":
                norm = next(c for c in candidates if "Norma Base" in c["title"])
                return {
                    "request_id": request["id"],
                    "status": "references_found",
                    "summary": "Respaldo normativo ubicado.",
                    "supports": [{**norm, "reason": "Regla vigente.", "role": "rule"}],
                    "missing": [],
                    "warnings": [],
                }
            secop = next((c for c in candidates if "SECOP II" in c["title"]), None)
            if secop is not None:
                return {
                    "request_id": request["id"],
                    "status": "references_found",
                    "summary": "Respaldo oficial de SECOP II ubicado.",
                    "supports": [
                        {**secop, "reason": "Registro oficial SECOP II.", "role": "fact"}
                    ],
                    "missing": [],
                    "warnings": [],
                }
            base = candidates[0]
            return {
                "request_id": request["id"],
                "status": "needs_evidence",
                "summary": "Incongruencia contractual por confirmar.",
                "supports": [{**base, "reason": "Registro interno.", "role": "fact"}],
                "missing": [
                    {
                        "kind": "fact",
                        "reason_code": "fact_confirmation",
                        "basis": "contradiction",
                        "description": "Confirmar código del convenio CO1.PCCNTR.5104655.",
                    }
                ],
                "warnings": [],
            }

    assessor = TargetedAssessor()
    draft_engine = FakeDraftEngine()
    connector = SecopIIConnector(http_get=fake_get)
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            api_key="",
            draft_with_advisory_checks=True,
        ),
        extractor=PDFExtractor(),
        identifier=TwoReqIdentifier(),
        source_assessor=assessor,
        draft_engine=draft_engine,
        external_connectors={"secop_ii": connector},
    )

    def wait_prep(client, cid):
        deadline = time.time() + 20
        while time.time() < deadline:
            job = client.get(f"/api/cases/{cid}/preparation").json()
            if job.get("status") not in {"running", "queued"}:
                return job
            time.sleep(0.1)
        raise AssertionError("Preparation timed out")

    with TestClient(app) as client:
        # Carga norma base y registro interno para que la búsqueda inicial evalúe P1 y P2.
        app.state.library.add(
            "norma_base.txt",
            "Norma Base vigente: requisitos generales de información institucional.".encode(),
            title="Norma Base",
            origin="Repositorio QA",
            category="institutional_norm",
        )

        case = client.post(
            "/api/cases",
            files={"file": ("peticion_dos.pdf", pdf_bytes, "application/pdf")},
        ).json()
        cid = case["id"]
        app.state.library.add(
            "registro_convenio.txt",
            "Registro interno proyecto convenio CO1.PCCNTR5104655 sin punto.".encode(),
            title="Registro interno convenio",
            origin="Repositorio QA",
            category="case_evidence",
            case_id=cid,
        )
        app.state.service.run(cid)
        cur = client.get(f"/api/cases/{cid}").json()
        conf = client.post(f"/api/cases/{cid}/confirm", json={"version": cur["version"]})
        assert conf.status_code == 200, conf.text
        cur = conf.json()

        # Preparación inicial: P1 queda redactada; P2 queda pausada por incongruencia.
        prep = client.post(f"/api/cases/{cid}/preparation", json={"version": cur["version"]})
        assert prep.status_code in (200, 202), prep.text
        job = wait_prep(client, cid)
        assert job["status"] == "waiting_review", job
        assert assessor.calls == {"P1": 1, "P2": 1}
        assert draft_engine.calls[("P1", "write")] == 1
        assert draft_engine.calls[("P2", "write")] == 0

        rev_before = {
            r["request_id"]: r for r in client.get(f"/api/cases/{cid}/review").json()["requests"]
        }
        assert len(rev_before["P1"]["paragraphs"]) == 1
        assert rev_before["P2"]["paragraphs"] == []
        p1_text_before = rev_before["P1"]["paragraphs"][0]["text"]

        # Incorpora respaldo SECOP II SOLO para P2: NO debe re-evaluar ni re-redactar P1.
        imp = client.post(
            f"/api/cases/{cid}/external/import",
            json={
                "provider": "secop_ii",
                "external_id": "CO1.PCCNTR.5104655",
                "request_id": "P2",
                "reprepare": True,
            },
        )
        assert imp.status_code == 201, imp.text
        assert imp.json()["preparation_started"] is True
        assert imp.json()["target_request_id"] == "P2"

        job2 = wait_prep(client, cid)
        assert job2["status"] == "ready", job2
        assert assessor.calls["P1"] == 1
        assert assessor.calls["P2"] == 2
        assert draft_engine.calls[("P1", "write")] == 1
        assert draft_engine.calls[("P2", "write")] == 1

        drafts_after = client.get(f"/api/cases/{cid}/drafts").json()
        assert drafts_after["stale"] is False
        assert len(drafts_after["results"]) == 2

        rev_after = {
            r["request_id"]: r for r in client.get(f"/api/cases/{cid}/review").json()["requests"]
        }
        assert rev_after["P1"]["paragraphs"][0]["text"] == p1_text_before
        assert rev_after["P1"]["stale"] is False
        assert len(rev_after["P2"]["paragraphs"]) == 1
        assert rev_after["P2"]["pending"] == []
        assert rev_after["P2"]["stale"] is False
