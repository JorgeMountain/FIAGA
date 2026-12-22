"""Pruebas de integración Fase 4: corpus unificado + UnifiedRetriever dentro de FIAGA."""

from __future__ import annotations

import sqlite3
import time
import zipfile
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from pqrs_claro.app import create_app
from pqrs_claro.config import Settings
from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.corpus_norm_bridge import build_normative_index_from_corpus
from pqrs_claro.corpus_tabular import extract_corpus_tabular
from pqrs_claro.corpus_text import extract_corpus_text
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.models import DomainError, Identification, Request, SourceRef, source_quote


def _make_pdf(path: Path, pages: list[str]) -> None:
    with pymupdf.open() as doc:
        for text in pages:
            page = doc.new_page()
            page.insert_text((50, 70), text, fontsize=10)
        doc.save(path)


def _make_xlsx(path: Path) -> None:
    wb = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Contratos_2025" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>"
        '<row r="1">'
        '<c r="A1" t="inlineStr"><is><t>Pedido</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>Proyecto</t></is></c>'
        '<c r="C1" t="inlineStr"><is><t>Contratista</t></is></c>'
        '<c r="D1" t="inlineStr"><is><t>Valor</t></is></c>'
        "</row>"
        '<row r="2">'
        '<c r="A2" t="inlineStr"><is><t>4500134128</t></is></c>'
        '<c r="B2" t="inlineStr"><is><t>ASCON25-734</t></is></c>'
        '<c r="C2" t="inlineStr"><is><t>Laboratorio Hidrologia SAS</t></is></c>'
        '<c r="D2"><v>125000000</v></c>'
        "</row>"
        '<row r="3">'
        '<c r="A3" t="inlineStr"><is><t>4500134199</t></is></c>'
        '<c r="B3" t="inlineStr"><is><t>ASCON25-734</t></is></c>'
        '<c r="C3" t="inlineStr"><is><t>Servicios Geotecnicos Ltda</t></is></c>'
        '<c r="D3"><v>84500000</v></c>'
        "</row>"
        "</sheetData>"
        "</worksheet>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/workbook.xml", wb.encode("utf-8"))
        zf.writestr("xl/_rels/workbook.xml.rels", rels.encode("utf-8"))
        zf.writestr("xl/worksheets/sheet1.xml", sheet.encode("utf-8"))


def _build_corpus(tmp_path: Path) -> tuple[Path, str]:
    """Construye un corpus unificado sintético (normativo + contractual + tabular + PII)."""
    src = tmp_path / "fuentes_d"
    norm_dir = src / "normativa"
    ascon_dir = src / "ascon"
    tab_dir = src / "matrices"
    pii_dir = src / "PERSONAL" / "CONTRATOS"
    for d in (norm_dir, ascon_dir, tab_dir, pii_dir):
        d.mkdir(parents=True)

    _make_pdf(
        norm_dir / "Acuerdo_Superior_10_de_1994.pdf",
        [
            "UNIVERSIDAD DE ANTIOQUIA\n"
            "ACUERDO SUPERIOR 10 DE 1994\n"
            "Por el cual se adopta el Estatuto de Contratacion Institucional.\n"
            "ARTICULO 1. Objeto. El presente estatuto regula los contratos y prorrogas.\n"
            "ARTICULO 2. Prorrogas. Toda prorroga contractual debe constar por escrito\n"
            "antes del vencimiento del plazo pactado y contar con disponibilidad presupuestal."
        ],
    )
    _make_pdf(
        ascon_dir / "ASCON25-734_Prorroga_4500134128.pdf",
        [
            "OTROSI DE PRORROGA No. 1 AL PEDIDO 4500134128\n"
            "Proyecto ASCON25-734 Facultad de Ingenieria.\n"
            "Se amplia el plazo de ejecucion del contrato hasta el 30 de noviembre de 2025."
        ],
    )
    _make_xlsx(tab_dir / "Matriz_Contratos_2025.xlsx")
    _make_pdf(
        pii_dir / "PS_2025_Confidencial_4500134128.pdf",
        ["PAGO PERSONAL CONFIDENCIAL CEDULA 999999999 PEDIDO 4500134128 ASCON25-734"],
    )

    corpus_dir = tmp_path / "fiaga_corpus"
    corpus_dir.mkdir()
    master_db = corpus_dir / "corpus_master.sqlite"
    text_db = corpus_dir / "corpus_text.sqlite"
    tabular_db = corpus_dir / "tabular_store.sqlite"
    norm_db = corpus_dir / "normativa_estructurada.sqlite"

    with CorpusCatalog(master_db) as catalog:
        ingest_local_folder(
            catalog,
            norm_dir,
            root_id="r_norm",
            label="Normativa P1",
            collection_id="normativa-z-p1",
            sensitivity="public_norm",
            lane_hint="normative",
        )
        ingest_local_folder(
            catalog,
            ascon_dir,
            root_id="r_ascon",
            label="Dependencias ASCON",
            collection_id="dependencias-ascon",
            sensitivity="internal_admin",
            lane_hint="documental",
        )
        ingest_local_folder(
            catalog,
            tab_dir,
            root_id="r_tab",
            label="Matrices de Control",
            collection_id="matrices-y-controles",
            sensitivity="internal_admin",
            lane_hint="tabular",
        )
        ingest_local_folder(
            catalog,
            pii_dir,
            root_id="r_pii",
            label="Restringido PII",
            collection_id="restringido-pii",
            sensitivity="restricted_pii",
            lane_hint="excluded",
        )

    extract_corpus_text(master_db, text_db, workers=1)
    extract_corpus_tabular(master_db, tabular_db)
    build_normative_index_from_corpus(master_db, text_db, norm_db)

    conn = sqlite3.connect(master_db)
    pii_doc_id = conn.execute(
        "SELECT doc_id FROM documents WHERE sensitivity = 'restricted_pii' LIMIT 1"
    ).fetchone()[0]
    conn.close()
    return corpus_dir, pii_doc_id


def _petition_pdf_bytes() -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text(
            (50, 70),
            "Solicito informacion sobre prorroga del pedido 4500134128 del proyecto ASCON25-734\n"
            "y el valor registrado en la matriz contractual segun el Acuerdo Superior 10 de 1994.",
            fontsize=10,
        )
        return doc.tobytes()


class UnifiedTestIdentifier:
    def identify(self, pages):
        quote = source_quote(pages, 1, 1, 1)
        return Identification(
            subject="Consulta contractual ASCON25-734 y normativa de prórrogas",
            requests=[
                Request(
                    id="P1",
                    label="1",
                    title="Regla de prórrogas Acuerdo Superior 10 de 1994",
                    description=(
                        "Indicar los requisitos de prórroga en el Acuerdo Superior 10 de 1994."
                    ),
                    source_refs=[SourceRef(page=1, line_start=1, line_end=1, quote=quote)],
                ),
                Request(
                    id="P2",
                    label="2",
                    title="Prórroga y valor del pedido 4500134128 ASCON25-734",
                    description=(
                        "Informar el plazo prorrogado y el valor en la matriz "
                        "del pedido 4500134128 del proyecto ASCON25-734."
                    ),
                    source_refs=[SourceRef(page=1, line_start=1, line_end=1, quote=quote)],
                ),
            ],
        )


class CapturingAssessor:
    """Captura candidatos exactos recibidos por FIAGA y selecciona citas reales."""

    def __init__(self):
        self.seen: dict[str, list[dict]] = {}

    def assess(self, request, candidates):
        self.seen[request["id"]] = list(candidates)
        supports = []
        picked_channels = set()
        for cand in candidates:
            ch = cand.get("retrieval_channel")
            if ch in picked_channels and len(supports) >= 2:
                continue
            picked_channels.add(ch)
            supports.append(
                {
                    **cand,
                    "reason": f"Soporte verificado en canal {ch}.",
                    "role": "rule" if cand["category"].endswith("norm") else "historical_evidence",
                }
            )
            if len(supports) >= 3:
                break
        return {
            "request_id": request["id"],
            "status": "references_found" if supports else "no_matches",
            "summary": "Evaluación de prueba sobre el corpus unificado.",
            "supports": supports,
            "missing": [],
            "warnings": [],
        }


def _wait_ready(client: TestClient, case_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(f"/api/cases/{case_id}/sources").json()
        if res["status"] != "running":
            return res
        time.sleep(0.05)
    raise AssertionError("La búsqueda no terminó dentro del tiempo esperado.")


def test_settings_retrieval_mode_auto_and_rollback(tmp_path: Path):
    corpus_dir, _ = _build_corpus(tmp_path)
    s_no_corpus = Settings(data_dir=tmp_path / "d1")
    assert s_no_corpus.effective_retrieval_mode == "legacy_ra"

    s_auto = Settings(data_dir=tmp_path / "d2", corpus_dir=corpus_dir, retrieval_mode="auto")
    assert s_auto.effective_retrieval_mode == "unified_v2"

    s_rollback = Settings(
        data_dir=tmp_path / "d3", corpus_dir=corpus_dir, retrieval_mode="legacy_ra"
    )
    assert s_rollback.effective_retrieval_mode == "legacy_ra"

    with pytest.raises(DomainError, match="unified_v2"):
        create_app(
            Settings(
                data_dir=tmp_path / "d4",
                corpus_dir=tmp_path / "inexistente",
                retrieval_mode="unified_v2",
            ),
            extractor=PDFExtractor(),
            identifier=UnifiedTestIdentifier(),
        )


def test_end_to_end_fiaga_unified_corpus_search_view_draft_reconcile_and_scope(tmp_path: Path):
    corpus_dir, pii_doc_id = _build_corpus(tmp_path)
    assessor = CapturingAssessor()
    settings = Settings(
        data_dir=tmp_path / "app_data",
        corpus_dir=corpus_dir,
        retrieval_mode="auto",
        unified_ai_planner=False,
        unified_ai_reranker=False,
    )
    app = create_app(
        settings,
        extractor=PDFExtractor(),
        identifier=UnifiedTestIdentifier(),
        source_assessor=assessor,
        source_extractor=PDFExtractor(),
    )

    with TestClient(app) as client:
        # 1. Config y estado del corpus.
        cfg = client.get("/api/config").json()
        assert cfg["retrieval_mode"] == "unified_v2"
        assert cfg["unified_corpus_ready"] is True

        st = client.get("/api/corpus/status").json()
        assert st["ready"] is True
        assert st["mode"] == "unified_v2"
        col_ids = {c["id"] for c in st["collections"]}
        assert col_ids == {"normativa-z-p1", "dependencias-ascon", "matrices-y-controles"}
        assert "restringido-pii" not in col_ids

        # 2. Subir expediente, identificar y confirmar (biblioteca local completamente vacía!).
        up = client.post(
            "/api/cases",
            files={"file": ("peticion_ascon.pdf", _petition_pdf_bytes(), "application/pdf")},
        )
        assert up.status_code == 201, up.text
        case_id = up.json()["id"]

        cols = client.get(f"/api/source-collections?case_id={case_id}").json()
        assert set(cols["linked_collection_ids"]) == col_ids
        assert "restringido-pii" not in cols["linked_collection_ids"]

        app.state.service.run(case_id)
        detail = client.get(f"/api/cases/{case_id}").json()
        conf = client.post(f"/api/cases/{case_id}/confirm", json={"version": detail["version"]})
        assert conf.status_code == 200, conf.text
        confirmed_version = conf.json()["version"]

        # 3. Ejecutar búsqueda de fuentes sin documentos en biblioteca.sqlite (100 % en disco).
        started = client.post(
            f"/api/cases/{case_id}/sources/search", json={"version": confirmed_version}
        )
        assert started.status_code == 202, started.text
        mapping = _wait_ready(client, case_id)
        assert mapping["status"] == "ready", mapping
        assert mapping["retrieval_engine"] == "unified_v2"
        assert mapping["source_count"] == 3

        # Verifica canales recuperados (N_v2, H_v2/D_v2 y T_v2) y 0 fugas PII.
        all_candidates = [*assessor.seen["P1"], *assessor.seen["P2"]]
        channels = {c["retrieval_channel"] for c in all_candidates}
        assert "N_v2" in channels
        assert channels & {"D_v2", "H_v2"}
        assert "T_v2" in channels
        assert all(c["source_id"] != pii_doc_id for c in all_candidates)
        assert all("CONFIDENCIAL" not in c["quote"] for c in all_candidates)

        # 4. Consultar ficha, original y visor de página para un documento del corpus.
        norm_support = next(
            s for r in mapping["results"] for s in r["supports"]
            if s["retrieval_channel"] == "N_v2"
        )
        norm_id = norm_support["source_id"]
        src_detail = client.get(f"/api/sources/{norm_id}?case_id={case_id}")
        assert src_detail.status_code == 200, src_detail.text
        assert src_detail.json()["source"]["id"] == norm_id
        assert len(src_detail.json()["pages"]) == 1

        orig_resp = client.get(f"/api/sources/{norm_id}/original?case_id={case_id}")
        assert orig_resp.status_code == 200
        assert orig_resp.content.startswith(b"%PDF-")

        view_resp = client.get(
            f"/api/cases/{case_id}/source-versions/{norm_id}/pages/1/view"
        )
        assert view_resp.status_code == 200, view_resp.text
        assert "ARTICULO 2" in view_resp.json()["text"]

        # Bloqueo estricto de PII por API directa.
        assert client.get(f"/api/sources/{pii_doc_id}?case_id={case_id}").status_code == 404
        orig_pii = client.get(f"/api/sources/{pii_doc_id}/original?case_id={case_id}")
        assert orig_pii.status_code == 404

        # Hallazgo #16: una fuente `doc_*` de solo lectura rechaza escritura de revisión
        # en lugar de devolver éxito falso sin persistir.
        rev_ro = client.put(
            f"/api/sources/{norm_id}/review",
            json={
                "validity": "current",
                "review_note": "Intento sobre corpus de solo lectura.",
                "reviewed_by": "QA",
            },
        )
        assert rev_ro.status_code in (400, 409, 422), rev_ro.text
        after_ro = client.get(f"/api/sources/{norm_id}?case_id={case_id}").json()
        assert after_ro["source"]["validity"] == "unknown"

        # 5. DraftService reconcilia citas normativas, documentales y tabulares sin error.
        _, _, reconciled, _, by_chunk = app.state.drafts._inputs_with_chunks(
            case_id, confirmed_version
        )
        assert len(reconciled) == 2
        assert reconciled["P1"]["supports"]
        assert reconciled["P2"]["supports"]
        assert any(
            s["chunk_id"] in by_chunk and ":s1:r" in s["chunk_id"]
            for s in reconciled["P2"]["supports"]
        )

        # 6. Consulta analítica tabular respetando permisos del expediente.
        tab_cand = next(c for c in assessor.seen["P2"] if c["retrieval_channel"] == "T_v2")
        sheet_id = tab_cand["retrieval_metadata"]["sheet_id"]
        tab_resp = client.post(
            "/api/corpus/tabular-query",
            json={"sheet_id": sheet_id, "case_id": case_id, "sum_column": "Valor"},
        )
        assert tab_resp.status_code == 200, tab_resp.text
        assert tab_resp.json()["sum_total"] == 209_500_000.0

        # 7. Revocación de alcance: al desvincular colecciones, el mapa queda stale/revocado
        # y tanto tabular-query como /api/sources bloquean acceso.
        revoke = client.put(
            f"/api/cases/{case_id}/source-collections",
            json={"collection_ids": ["normativa-z-p1"]},
        )
        assert revoke.status_code == 200
        assert revoke.json()["scope_reduced"] is True

        stale_map = client.get(f"/api/cases/{case_id}/sources").json()
        assert stale_map["stale"] is True
        assert stale_map["scope_revoked"] is True
        assert stale_map["results"] == []

        denied_tab = client.post(
            "/api/corpus/tabular-query",
            json={"sheet_id": sheet_id, "case_id": case_id, "sum_column": "Valor"},
        )
        assert denied_tab.status_code == 403

        ascon_support = next(
            s for r in mapping["results"] for s in r["supports"]
            if s["collection_id"] == "dependencias-ascon"
        )
        assert (
            client.get(f"/api/sources/{ascon_support['source_id']}?case_id={case_id}").status_code
            == 404
        )


def test_unified_corpus_coexists_with_private_case_evidence(tmp_path: Path):
    corpus_dir, _ = _build_corpus(tmp_path)
    assessor = CapturingAssessor()
    app = create_app(
        Settings(
            data_dir=tmp_path / "app_data",
            corpus_dir=corpus_dir,
            retrieval_mode="unified_v2",
            unified_ai_planner=False,
            unified_ai_reranker=False,
        ),
        extractor=PDFExtractor(),
        identifier=UnifiedTestIdentifier(),
        source_assessor=assessor,
        source_extractor=PDFExtractor(),
    )

    with TestClient(app) as client:
        case_id = client.post(
            "/api/cases",
            files={"file": ("peticion.pdf", _petition_pdf_bytes(), "application/pdf")},
        ).json()["id"]
        app.state.service.run(case_id)
        version = client.get(f"/api/cases/{case_id}").json()["version"]
        version = client.post(
            f"/api/cases/{case_id}/confirm", json={"version": version}
        ).json()["version"]

        # Sube un soporte privado específico del expediente a biblioteca.sqlite.
        ev_pdf = tmp_path / "soporte_caso.pdf"
        _make_pdf(
            ev_pdf,
            [
                "CERTIFICACION INTERNA DEL CASO\n"
                "El pedido 4500134128 del proyecto ASCON25-734 tiene acta de recibo final."
            ],
        )
        up_ev = client.post(
            "/api/sources",
            data={
                "title": "Certificación privada del expediente",
                "category": "case_evidence",
                "origin": "Interventoría",
                "case_id": case_id,
            },
            files={"file": ("soporte_caso.pdf", ev_pdf.read_bytes(), "application/pdf")},
        )
        assert up_ev.status_code == 201, up_ev.text
        ev_id = up_ev.json()["id"]

        client.post(f"/api/cases/{case_id}/sources/search", json={"version": version})
        mapping = _wait_ready(client, case_id)
        assert mapping["status"] == "ready"
        assert mapping["source_count"] == 4  # 1 soporte privado + 3 del corpus unificado

        p2_ids = [c["source_id"] for c in assessor.seen["P2"]]
        # El soporte privado del caso aparece priorizado junto a los documentos del corpus.
        assert p2_ids[0] == ev_id
        assert any(sid.startswith("doc_") for sid in p2_ids)


def test_norm_v2_categories_translate_to_fiaga_allowed_roles_and_verifications_support_corpus(
    tmp_path: Path,
):
    from pqrs_claro.source_assessment import _allowed_roles
    from pqrs_claro.unified_retriever import _normalize_norm_category

    assert _normalize_norm_category("norma_nacional", "Ley 30 de 1992") == "national_norm"
    assert (
        _normalize_norm_category("norma_institucional", "Acuerdo Superior 253 de 2003")
        == "institutional_norm"
    )
    assert _allowed_roles("national_norm", None)
    assert _allowed_roles("institutional_norm", None)

    corpus_dir, _ = _build_corpus(tmp_path)
    assessor = CapturingAssessor()
    app = create_app(
        Settings(
            data_dir=tmp_path / "app_data",
            corpus_dir=corpus_dir,
            retrieval_mode="unified_v2",
            unified_ai_planner=False,
            unified_ai_reranker=False,
        ),
        extractor=PDFExtractor(),
        identifier=UnifiedTestIdentifier(),
        source_assessor=assessor,
        source_extractor=PDFExtractor(),
    )

    with TestClient(app) as client:
        case_id = client.post(
            "/api/cases",
            files={"file": ("peticion.pdf", _petition_pdf_bytes(), "application/pdf")},
        ).json()["id"]
        app.state.service.run(case_id)
        version = client.get(f"/api/cases/{case_id}").json()["version"]
        version = client.post(
            f"/api/cases/{case_id}/confirm", json={"version": version}
        ).json()["version"]

        client.post(f"/api/cases/{case_id}/sources/search", json={"version": version})
        mapping = _wait_ready(client, case_id)
        assert mapping["status"] == "ready"

        # Todo candidato norm_v2 debe llegar con categoría FIAGA válida y roles permitidos.
        n_v2_candidates = [
            c for c in assessor.seen["P1"] if c.get("retrieval_channel") == "N_v2"
        ]
        assert n_v2_candidates
        for cand in n_v2_candidates:
            assert cand["category"] in {"institutional_norm", "national_norm"}
            assert _allowed_roles(cand["category"], None), cand

        # SourceVerificationStore acepta fuentes doc_* del corpus unificado y verifica el pasaje.
        sample = n_v2_candidates[0]
        passage = {
            "chunk_id": sample["chunk_id"],
            "page": sample["page"],
            "line_start": sample["line_start"],
            "line_end": sample["line_end"],
            "quote": sample["quote"],
        }
        record = app.state.verifications.record_human(
            case_id,
            version,
            fact="La vigencia del Acuerdo Superior 10 de 1994 fue verificada en normativa vigente.",
            source_id=sample["source_id"],
            passage=passage,
            basis="Contrastado con el archivo oficial del corpus institucional.",
            recorded_by="Administrador",
            request_ids=["P1"],
        )
        listed = app.state.verifications.list(case_id)
        assert any(r["id"] == record["id"] and r["active"] for r in listed["records"])

        applied = app.state.verifications.apply(
            case_id,
            record["id"],
            version,
            request_ids=["P1"],
            check_key="check-" + "b" * 24,
            basis="Aplica directamente a la petición 1 sobre prórrogas.",
            recorded_by="Administrador",
            check_reason="validity",
        )
        active = app.state.verifications.active_applications(case_id)
        assert any(a["id"] == applied["id"] for a in active)


def test_fiaga_admin_review_quick_confirm_resolves_pending_and_triggers_draft(tmp_path: Path):
    """Un clic en FIAGA (admin_review) cierra el pendiente y dispara la redacción automática."""
    from test_draft_service_api import FakeDraftEngine
    from test_initial_review import FakeIntake, decision, wait_intake

    corpus_dir, _ = _build_corpus(tmp_path)

    class ValidityPendingAssessor(CapturingAssessor):
        def assess(self, request, candidates):
            result = super().assess(request, candidates)
            if request["id"] == "P1" and result["supports"]:
                title = result["supports"][0]["title"]
                result["missing"] = [
                    {
                        "kind": "norm",
                        "reason_code": "validity",
                        "description": f"Comprobar la vigencia aplicable de «{title}».",
                        "linked_source_ids": [result["supports"][0]["source_id"]],
                    }
                ]
            return result

    assessor = ValidityPendingAssessor()
    app = create_app(
        Settings(
            data_dir=tmp_path / "app_data",
            api_key="test-not-real",
            model="fake",
            corpus_dir=corpus_dir,
            retrieval_mode="unified_v2",
            unified_ai_planner=False,
            unified_ai_reranker=False,
            initial_review_enabled=True,
        ),
        extractor=PDFExtractor(),
        identifier=UnifiedTestIdentifier(),
        source_assessor=assessor,
        source_extractor=PDFExtractor(),
        draft_engine=FakeDraftEngine(),
        intake_engine=FakeIntake(),
    )

    with TestClient(app) as client:
        admin = {"X-Fiaga-Actor": "admin"}
        case = client.post(
            "/api/cases",
            data={"workflow": "fiaga"},
            files={"file": ("peticion.pdf", _petition_pdf_bytes(), "application/pdf")},
        ).json()
        case_id = case["id"]
        app.state.service.run(case_id)
        case = client.get(f"/api/cases/{case_id}").json()
        automatic = wait_intake(app, client, case)
        analyze = client.post(
            f"/api/cases/{case_id}/initial-review/analyze",
            json={"version": case["version"], "revision": automatic["revision"]},
            headers=admin,
        )
        assert analyze.status_code == 202, analyze.text
        report = wait_intake(app, client, case)
        body = decision(report)
        for item in body["requests"]:
            item["petition_type"] = "information"
        approved = client.put(
            f"/api/cases/{case_id}/initial-review/decision", json=body, headers=admin
        )
        assert approved.status_code == 200, approved.text
        version = client.get(f"/api/cases/{case_id}").json()["version"]

        assert (
            client.post(
                f"/api/cases/{case_id}/preparation",
                json={"version": version},
                headers=admin,
            ).status_code
            == 202
        )
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            job = client.get(f"/api/cases/{case_id}/preparation").json()
            if job["status"] in {"waiting_review", "ready", "error"}:
                break
            time.sleep(0.05)
        assert job["status"] == "waiting_review", job

        review = client.get(f"/api/cases/{case_id}/review").json()
        p1 = next(r for r in review["requests"] if r["request_id"] == "P1")
        assert p1["pre_draft"] is True and not p1["paragraphs"]
        validity_item = next(p for p in p1["pending"] if p["reason_code"] == "validity")
        support = p1["available_supports"][0]

        saved = client.put(
            f"/api/cases/{case_id}/review/requests/P1",
            headers=admin,
            json={
                "revision": p1["revision"],
                "edited_by": "Administrador",
                "paragraphs": p1["paragraphs"],
                "pending_resolutions": [
                    {
                        "pending_id": validity_item["id"],
                        "action": "resolved",
                        "note": (
                            "Confirmo tras revisión que esta norma se encuentra vigente "
                            "y es aplicable a la petición."
                        ),
                        "cited_chunk_ids": [support["chunk_id"]],
                        "cited_fact_ids": [],
                    }
                ],
            },
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["pending"][0]["resolution"]["action"] == "resolved"

        # PreparationService.decision_saved debe despertar y redactar P1 automáticamente.
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            review_after = client.get(f"/api/cases/{case_id}/review").json()
            p1_after = next(r for r in review_after["requests"] if r["request_id"] == "P1")
            if p1_after["paragraphs"]:
                break
            time.sleep(0.05)
        assert p1_after["paragraphs"], "Al confirmar el pendiente debe redactarse P1."
