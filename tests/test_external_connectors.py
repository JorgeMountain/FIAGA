"""Pruebas del conector SECOP II y endpoints de verificación externa en FIAGA."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest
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
    "tipodocproveedor": "NIT",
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
    # Hallazgo #02: sin código contractual y con introducción larga (>120 chars) + correo,
    # omite datos personales/fórmulas y conserva entidad, objeto contractual y año.
    long_intro = (
        "Medellín, 21 de diciembre de 2026. Respetados señores Decanatura. "
        "Mi nombre es Ana María Gómez, C.C. 1020304050, correo de notificación "
        "ana.gomez@ejemplo.invalid. En ejercicio del derecho fundamental de petición "
        "consagrado en el artículo 23 y la Ley 1755 de 2015, solicito comedidamente "
        "informar el estado y objeto del convenio interadministrativo con el Ministerio "
        "de Ambiente para restauración ecológica de microcuencas en Bajo Cauca suscrito en 2024."
    )
    suggested = extract_suggested_secop_query(long_intro)
    assert "ana.gomez@ejemplo.invalid" not in suggested.lower()
    assert "1020304050" not in suggested
    assert "restauración" in suggested.lower() or "restauracion" in suggested.lower()
    assert "2024" in suggested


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
    assert "(NIT 890980040)" in item["evidence_text"]

    # Hallazgo #15: persona natural (cédula) o tipo no-NIT jamás se rotula ni expone como NIT.
    natural_row = {
        **_SAMPLE_SECOP_ROW,
        "id_contrato": "CO1.PCCNTR.9999999",
        "proveedor_adjudicado": "MARIA PEREZ",
        "tipodocproveedor": "Cédula de Ciudadanía",
        "documento_proveedor": "1012345678",
    }
    conn_nat = SecopIIConnector(
        http_get=lambda url, *, params, headers, timeout: SimpleNamespace(
            status_code=200, json=lambda: [natural_row]
        )
    )
    nat_item = conn_nat.search("CO1.PCCNTR.9999999")[0]
    assert "1012345678" not in nat_item["evidence_text"]
    assert "NIT 1012345678" not in nat_item["evidence_text"]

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

    published = False

    def fake_get(url, *, params, headers, timeout):
        return SimpleNamespace(
            status_code=200, json=lambda: [_SAMPLE_SECOP_ROW] if published else []
        )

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

        published = True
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

        # Hallazgo #20: re-importar el mismo contrato sin cambios detecta duplicado exacto
        # y un cambio real en SECOP II crea versión 2 bajo el mismo document_id.
        imp_dup = client.post(
            f"/api/cases/{cid}/external/import",
            json={
                "provider": "secop_ii",
                "external_id": "CO1.PCCNTR.5104655",
                "request_id": "P2",
                "reprepare": False,
            },
        )
        assert imp_dup.status_code == 201, imp_dup.text
        assert imp_dup.json()["duplicate"] is True
        assert imp_dup.json()["source_id"] == imp.json()["source_id"]
        assert imp_dup.json()["document_id"] == imp.json()["document_id"]

        # Hallazgo #10: si cambia la vigencia de la fuente de P1 (sin cambiar archivo ni SHA),
        # actualizar P2 NO puede conservar hallazgos obsoletos de P1.
        norm_src = next(s for s in app.state.library.list(cid) if s["title"] == "Norma Base")
        app.state.library.review(
            norm_src["id"],
            validity="current",
            review_note="Confirmada vigente.",
            reviewed_by="QA",
        )
        imp_after_meta = client.post(
            f"/api/cases/{cid}/external/import",
            json={
                "provider": "secop_ii",
                "external_id": "CO1.PCCNTR.5104655",
                "request_id": "P2",
                "reprepare": True,
            },
        )
        assert imp_after_meta.status_code == 201, imp_after_meta.text
        wait_prep(client, cid)
        assert assessor.calls["P1"] == 2


def test_single_request_case_redrafts_on_secop_import_and_versions_updates(tmp_path: Path):
    """Hallazgos #09 y #20: 1 sola petición re-redacta con SECOP II y versiona cambios."""
    import time
    from collections import Counter

    from test_draft_service_api import FakeDraftEngine

    state = {"row": dict(_SAMPLE_SECOP_ROW)}

    def fake_get(url, *, params, headers, timeout):
        return SimpleNamespace(status_code=200, json=lambda: [state["row"]])

    class SingleAssessor:
        def __init__(self):
            self.calls = Counter()

        def assess(self, request, candidates):
            self.calls[request["id"]] += 1
            secop = next((c for c in candidates if "SECOP II" in c["title"]), None)
            chosen = secop or candidates[0]
            return {
                "request_id": request["id"],
                "status": "references_found",
                "summary": "Respaldo encontrado.",
                "supports": [{**chosen, "reason": "Soporte.", "role": "fact"}],
                "missing": [],
                "warnings": [],
            }

    class DistinctDraftEngine(FakeDraftEngine):
        def write(self, request, finding, plan):
            self.visit("write", request)
            titles = ", ".join(s["title"] for s in finding["supports"])
            return {
                "status": "needs_review",
                "paragraphs": [
                    {
                        "text": f"Respuesta generada con: {titles}.",
                        "cited_chunk_ids": [s["chunk_id"] for s in finding["supports"]],
                    }
                ],
                "pending": [],
            }

    assessor = SingleAssessor()
    draft_engine = DistinctDraftEngine()
    connector = SecopIIConnector(http_get=fake_get)
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            api_key="",
            draft_with_advisory_checks=True,
        ),
        extractor=PDFExtractor(),
        identifier=_SecopTestIdentifier(),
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
        case = client.post(
            "/api/cases",
            files={"file": ("peticion_unica.pdf", _petition_pdf(), "application/pdf")},
        ).json()
        cid = case["id"]
        app.state.library.add(
            "borrador_interno.txt",
            "Registro interno preliminar CO1.PCCNTR.5104655.".encode(),
            title="Registro preliminar",
            origin="Repositorio QA",
            category="case_evidence",
            case_id=cid,
        )
        app.state.service.run(cid)
        cur = client.get(f"/api/cases/{cid}").json()
        cur = client.post(f"/api/cases/{cid}/confirm", json={"version": cur["version"]}).json()
        prep1 = client.post(
            f"/api/cases/{cid}/preparation", json={"version": cur["version"]}
        )
        assert prep1.status_code in (200, 202)
        assert wait_prep(client, cid)["status"] == "ready"
        assert assessor.calls["P1"] == 1
        assert draft_engine.calls[("P1", "write")] == 1
        rev1 = client.get(f"/api/cases/{cid}/review").json()["requests"][0]
        first_text = rev1["paragraphs"][0]["text"]
        assert "SECOP II" in first_text
        assert "CO1.PCCNTR.5104655" in first_text

        # El primer borrador ya cita SECOP. Para exigir una nueva redacción,
        # la importación tiene que aportar una versión distinta de esa ficha.
        state["row"] = {**_SAMPLE_SECOP_ROW, "estado_contrato": "En liquidación"}
        imp1 = client.post(
            f"/api/cases/{cid}/external/import",
            json={
                "provider": "secop_ii",
                "external_id": "CO1.PCCNTR.5104655",
                "request_id": "P1",
                "reprepare": True,
            },
        )
        assert imp1.status_code == 201, imp1.text
        assert not imp1.json()["duplicate"] and imp1.json()["version"] == 2
        assert wait_prep(client, cid)["status"] == "ready"
        assert assessor.calls["P1"] == 2
        assert draft_engine.calls[("P1", "write")] == 2
        second_text = client.get(f"/api/cases/{cid}/review").json()["requests"][0]["paragraphs"][0][
            "text"
        ]
        assert "SECOP II" in second_text

        # Otro cambio conserva el document_id de las dos versiones anteriores.
        state["row"] = {**_SAMPLE_SECOP_ROW, "estado_contrato": "liquidado"}
        imp2 = client.post(
            f"/api/cases/{cid}/external/import",
            json={
                "provider": "secop_ii",
                "external_id": "CO1.PCCNTR.5104655",
                "request_id": "P1",
                "reprepare": False,
            },
        )
        assert imp2.status_code == 201, imp2.text
        assert imp2.json()["duplicate"] is False
        assert imp2.json()["document_id"] == imp1.json()["document_id"]
        assert imp2.json()["version"] == 3


@pytest.mark.parametrize("first,second", [("P1", "P2"), ("P2", "P1")])
def test_overlapping_secop_imports_queue_followup_target(tmp_path: Path, first, second):
    """Hallazgo #19: dos incorporaciones solapadas encolan y actualizan ambas peticiones."""
    import threading
    import time
    from collections import Counter

    from test_draft_service_api import FakeDraftEngine

    entered_first = threading.Event()
    release_first = threading.Event()
    row_a = dict(_SAMPLE_SECOP_ROW)
    row_b = {**_SAMPLE_SECOP_ROW, "id_contrato": "CO1.PCCNTR.6528601", "nombre_entidad": "ART"}

    ids = {"P1": row_a["id_contrato"], "P2": row_b["id_contrato"]}
    calls = Counter()

    def fake_get(url, *, params, headers, timeout):
        cid = params.get("id_contrato") or params.get("referencia_del_contrato") or ""
        calls[cid] += 1
        return SimpleNamespace(
            status_code=200,
            json=lambda: [row_b if "6528601" in cid else row_a],
        )

    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text(
            (50, 70),
            "1. Convenio CO1.PCCNTR.5104655.\n2. Convenio CO1.PCCNTR.6528601.",
            fontsize=10,
        )
        pdf_bytes = doc.tobytes()

    class TwoSecopIdentifier:
        def identify(self, pages):
            return Identification(
                subject="Dos convenios SECOP",
                requests=[
                    Request(
                        id="P1",
                        label="1",
                        title="Convenio 5104655",
                        description="Datos del convenio CO1.PCCNTR.5104655.",
                        source_refs=[
                            SourceRef(
                                page=1,
                                line_start=1,
                                line_end=1,
                                quote=source_quote(pages, 1, 1, 1),
                            )
                        ],
                    ),
                    Request(
                        id="P2",
                        label="2",
                        title="Convenio 6528601",
                        description="Datos del convenio CO1.PCCNTR.6528601.",
                        source_refs=[
                            SourceRef(
                                page=1,
                                line_start=2,
                                line_end=2,
                                quote=source_quote(pages, 1, 2, 2),
                            )
                        ],
                    ),
                ],
            )

    class BlockingAssessor:
        def __init__(self):
            self.calls = Counter()

        def assess(self, request, candidates):
            self.calls[request["id"]] += 1
            if request["id"] == first and self.calls[first] == 2:
                entered_first.set()
                assert release_first.wait(10)
            chosen = next((c for c in candidates if "SECOP II" in c["title"]), candidates[0])
            return {
                "request_id": request["id"],
                "status": "references_found",
                "summary": "OK",
                "supports": [{**chosen, "reason": "Soporte.", "role": "fact"}],
                "missing": [],
                "warnings": [],
            }

    assessor = BlockingAssessor()
    draft_engine = FakeDraftEngine()
    app = create_app(
        Settings(data_dir=tmp_path / "data", api_key="", draft_with_advisory_checks=True),
        extractor=PDFExtractor(),
        identifier=TwoSecopIdentifier(),
        source_assessor=assessor,
        draft_engine=draft_engine,
        external_connectors={"secop_ii": SecopIIConnector(http_get=fake_get)},
    )

    def wait_idle(client, cid):
        deadline = time.time() + 25
        while time.time() < deadline:
            job = client.get(f"/api/cases/{cid}/preparation").json()
            if (
                job.get("status") not in {"running", "queued"}
                and cid not in app.state.preparation.active
                and cid not in app.state.preparation.wake_requests
            ):
                return job
            time.sleep(0.1)
        raise AssertionError("Preparation timed out")

    with TestClient(app) as client:
        case = client.post(
            "/api/cases",
            files={"file": ("dos_secop.pdf", pdf_bytes, "application/pdf")},
        ).json()
        cid = case["id"]
        app.state.library.add(
            "base.txt",
            "Registro base de convenios 5104655 y 6528601.".encode(),
            title="Base",
            origin="QA",
            category="case_evidence",
            case_id=cid,
        )
        app.state.service.run(cid)
        cur = client.get(f"/api/cases/{cid}").json()
        cur = client.post(f"/api/cases/{cid}/confirm", json={"version": cur["version"]}).json()
        client.post(f"/api/cases/{cid}/preparation", json={"version": cur["version"]})
        assert wait_idle(client, cid)["status"] == "ready"

        assert calls == Counter(ids.values())
        # Versiones distintas para que la segunda incorporación cambie el catálogo.
        row_a["estado_contrato"] = row_b["estado_contrato"] = "Liquidado"
        # La primera actualización dirigida queda bloqueada en el evaluador.
        imp1 = client.post(
            f"/api/cases/{cid}/external/import",
            json={
                "provider": "secop_ii",
                "external_id": ids[first],
                "request_id": first,
                "reprepare": True,
            },
        )
        assert imp1.status_code == 201
        assert entered_first.wait(10)

        # La segunda llega durante la primera y debe encolarse.
        try:
            imp2 = client.post(
                f"/api/cases/{cid}/external/import",
                json={
                    "provider": "secop_ii",
                    "external_id": ids[second],
                    "request_id": second,
                    "reprepare": True,
                },
            )
            assert imp2.status_code == 201
            assert imp2.json()["preparation_queued"] is True
        finally:
            release_first.set()

        assert wait_idle(client, cid)["status"] == "ready"
        assert assessor.calls[first] >= 2
        assert assessor.calls[second] == 2
        assert calls == {ids[first]: 3, ids[second]: 3}
        assert not app.state.preparation.wake_requests
        assert not app.state.preparation.active
        final_rev = {
            r["request_id"]: r for r in client.get(f"/api/cases/{cid}/review").json()["requests"]
        }
        for rid, cid_expected in ids.items():
            titles = [s["title"] for s in final_rev[rid]["available_supports"]
                      if "SECOP II" in s["title"]]
            assert titles and all(cid_expected in title for title in titles)
