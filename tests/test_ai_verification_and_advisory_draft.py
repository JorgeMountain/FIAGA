"""Pruebas de curaduría de vigencia normativa, cotejo OCR con Vision y redacción con avisos."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pymupdf

from pqrs_claro.config import Settings
from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.corpus_norm_bridge import build_normative_index_from_corpus
from pqrs_claro.corpus_text import extract_corpus_text
from pqrs_claro.corpus_validity import curate_normative_validity
from pqrs_claro.draft_service import DraftService
from pqrs_claro.ocr_vision_verifier import OcrVisionVerifier, _VisionOcrVerdict


def _make_pdf(path: Path, pages: list[str]) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        for text in pages:
            page = doc.new_page()
            page.insert_text((50, 70), text, fontsize=10)
        data = doc.tobytes()
    path.write_bytes(data)
    return data


def test_curate_normative_validity_handles_active_drafts_versions_and_derogations(tmp_path: Path):
    src = tmp_path / "normas"
    pad = (
        "\nDisposición oficial de la Universidad de Antioquia emitida por el órgano competente "
        "para regir la gestión administrativa y académica de la Facultad de Ingeniería."
    )
    _make_pdf(
        src / "Acuerdo Superior 10 de 1994.pdf",
        ["ACUERDO SUPERIOR 10 DE 1994\nArtículo 1. Regla histórica sobre contratos." + pad],
    )
    _make_pdf(
        src / "Acuerdo Superior 20 de 2022.pdf",
        [
            "ACUERDO SUPERIOR 20 DE 2022\n"
            "Artículo 1. Nueva regla contractual para la Universidad de Antioquia.\n"
            "Artículo 2. Deroga el Acuerdo Superior 10 de 1994." + pad
        ],
    )
    _make_pdf(
        src / "Ley 30 de 1992.pdf",
        ["LEY 30 DE 1992\nArtículo 1. Educación superior en la República de Colombia." + pad],
    )
    _make_pdf(
        src / "Acuerdo de pago BORRADOR.pdf",
        ["BORRADOR DE ACUERDO DE PAGO\nDocumento de trabajo sin expedición oficial." + pad],
    )
    _make_pdf(
        src / "ED PR 01 PROCEDIMIENTO V01.pdf",
        ["ED PR 01 PROCEDIMIENTO V01\nVersión inicial del procedimiento de extensión." + pad],
    )
    _make_pdf(
        src / "ED PR 01 PROCEDIMIENTO V05.pdf",
        ["ED PR 01 PROCEDIMIENTO V05\nVersión vigente del procedimiento de extensión." + pad],
    )

    corpus_dir = tmp_path / "corpus"
    master_db = corpus_dir / "corpus_master.sqlite"
    text_db = corpus_dir / "corpus_text.sqlite"
    norm_db = corpus_dir / "normativa_estructurada.sqlite"

    with CorpusCatalog(master_db) as catalog:
        ingest_local_folder(
            catalog,
            src,
            root_id="r_norm",
            label="Normativa",
            collection_id="normativa-z-p1",
            sensitivity="internal_general",
            lane_hint="normative",
        )
    extract_corpus_text(master_db, text_db, workers=1)
    build_normative_index_from_corpus(master_db, text_db, norm_db)

    summary = curate_normative_validity(master_db, text_db, norm_db, dry_run=False)
    assert summary["total_normative"] == 6
    assert summary["marked_current"] == 3  # AS 20/2022, Ley 30/1992, ED PR 01 V05
    assert summary["marked_superseded"] == 1  # ED PR 01 V01
    assert summary["kept_unknown"] == 2  # AS 10/1994 (derogado) + BORRADOR
    assert summary["derogations_detected"] == 1

    m = sqlite3.connect(master_db)
    by_title = dict(
        m.execute("SELECT title, catalog_validity FROM documents WHERE is_latest=1").fetchall()
    )
    audit_count = m.execute("SELECT COUNT(*) FROM validity_audit").fetchone()[0]
    m.close()

    assert by_title["Ley 30 de 1992"] == "current"
    assert by_title["Acuerdo Superior 20 de 2022"] == "current"
    assert by_title["ED PR 01 PROCEDIMIENTO V05"] == "current"
    assert by_title["ED PR 01 PROCEDIMIENTO V01"] == "superseded"
    assert by_title["Acuerdo Superior 10 de 1994"] == "unknown"
    assert by_title["Acuerdo de pago BORRADOR"] == "unknown"
    assert audit_count == 6

    n = sqlite3.connect(norm_db)
    n_vals = dict(n.execute("SELECT titulo_original_bd, catalog_validity FROM norm_documents"))
    n.close()
    assert n_vals.get("Ley 30 de 1992") == "current"


def test_ocr_vision_verifier_clears_verified_and_preserves_mismatched_with_cache(tmp_path: Path):
    pdf_path = tmp_path / "escaneado.pdf"
    _make_pdf(
        pdf_path,
        ["Artículo 92. Análisis financiero de compras internacionales."],
    )
    # SourceLibrary.original devuelve un Path verificado por SHA-256.
    library = SimpleNamespace(original=lambda sid, cid: pdf_path)
    calls: list[str] = []

    class FakeResponses:
        def __init__(self, verdict: _VisionOcrVerdict):
            self.verdict = verdict

        def parse(self, **kwargs):
            calls.append(kwargs["model"])
            return SimpleNamespace(output_parsed=self.verdict)

    good_verdict = _VisionOcrVerdict(
        visual_anchors="92",
        status="verified",
        confidence=0.96,
        mismatches=[],
        summary="La transcripción coincide fielmente con la imagen de la página 1.",
    )
    verifier = OcrVisionVerifier(
        api_key="test",
        model="gpt-vision-test",
        data_dir=tmp_path / "data",
        library=library,
        client=SimpleNamespace(responses=FakeResponses(good_verdict)),
    )
    candidate = {
        "source_id": "doc_ocr_1",
        "sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
        "title": "Estatuto Financiero",
        "location_kind": "page",
        "page": 1,
        "quote": "Artículo 92. Análisis financiero de compras internacionales.",
        "needs_review": True,
    }
    first = verifier.verify_candidates("case-1", [candidate])
    assert first[0]["needs_review"] is False
    assert first[0]["ocr_vision_verified"] is True
    assert len(calls) == 1

    # Segunda llamada sobre el mismo SHA-256 + página + texto debe usar caché SQLite (0 llamadas).
    second = verifier.verify_candidates("case-1", [candidate])
    assert second[0]["needs_review"] is False
    assert len(calls) == 1

    # Si Vision reporta discrepancia o baja legibilidad, conserva needs_review=True.
    bad_verdict = _VisionOcrVerdict(
        status="unreadable_or_mismatch",
        confidence=0.45,
        mismatches=["El porcentaje en la imagen es 15% y el OCR leyó 5%."],
        summary="Discrepancia numérica detectada.",
    )
    bad_verifier = OcrVisionVerifier(
        api_key="test",
        model="gpt-vision-other",
        data_dir=tmp_path / "data",
        library=library,
        client=SimpleNamespace(responses=FakeResponses(bad_verdict)),
    )
    checked = bad_verifier.verify_candidates("case-1", [candidate])
    assert checked[0]["needs_review"] is True
    assert checked[0]["ocr_verification"]["verified"] is False
    assert checked[0]["ocr_verification"]["mismatches"]

    # Un cambio de esfuerzo requiere otra lectura aun con el mismo modelo y documento.
    alternate = OcrVisionVerifier(
        api_key="test", model=verifier.model, reasoning_effort="low",
        data_dir=tmp_path / "data", library=library,
        client=SimpleNamespace(responses=FakeResponses(bad_verdict)),
    )
    item, = alternate.verify_candidates("case-1", [candidate])
    assert item["needs_review"] and item["ocr_verification"]["reasoning_effort"] == "low"
    assert len(calls) == 3
    assert verifier.verify_candidates("case-1", [candidate])[0]["ocr_vision_verified"]
    assert len(calls) == 3


def test_draft_ready_respects_strict_vs_advisory_checks_policy():
    row_validity = {
        "stale": False,
        "paragraphs": [],
        "pending": [
            {
                "id": "p1",
                "kind": "norm",
                "reason_code": "validity",
                "basis": "metadata_only",
                "blocks_approval": True,
                "resolution": None,
            }
        ],
    }
    finding_with_support = {"status": "needs_evidence", "supports": [{"chunk_id": "doc_1:1:1:4"}]}
    finding_empty = {"status": "no_matches", "supports": []}

    # Modo estricto (default): bloquea vigencia sin confirmar (compatible como @staticmethod).
    assert DraftService._ready_for_draft(row_validity, finding_with_support) is False
    # Modo práctico: redacta automáticamente si ya hay fuente y solo queda aviso de vigencia/OCR.
    assert (
        DraftService._ready_for_draft(
            row_validity, finding_with_support, allow_advisory_checks=True
        )
        is True
    )
    # Pero sin soporte encontrado, NUNCA redacta en blanco/alucinado.
    assert (
        DraftService._ready_for_draft(row_validity, finding_empty, allow_advisory_checks=True)
        is False
    )

    # Discrepancias factuales reales (incluyendo resolution.status='open' normalizada) bloquean.
    row_discrepancy = {
        "stale": False,
        "paragraphs": [],
        "pending": [
            {
                "id": "p2",
                "kind": "fact",
                "reason_code": "fact_confirmation",
                "basis": "contradiction",
                "blocks_approval": True,
                "resolution": {"status": "open"},
            }
        ],
    }
    assert (
        DraftService._ready_for_draft(
            row_discrepancy, finding_with_support, allow_advisory_checks=True
        )
        is False
    )

    # Salvaguarda post-redacción (hallazgo #04): incluso con resolution={'status':'open'}
    # normalizada y una decisión humana previa sobre OTRO asunto (p. ej. OCR),
    # retiene el borrador prematuro mientras la discrepancia siga sin decidirse.
    req = {"id": "P8", "label": "8", "title": "ASCON25-726"}
    finding = {"supports": [{"chunk_id": "doc_1:1:1:4"}]}
    contradiction_item = {
        "id": "check-contradiction-1",
        "kind": "fact",
        "reason_code": "fact_confirmation",
        "basis": "contradiction",
        "description": "Confirmar diferencia de 100 frente a 300 pesos.",
        "resolution": {"status": "open"},
    }
    state = {
        "checks": {"status": "passed", "issues": [], "local_checks": []},
        "draft": {
            "status": "needs_review",
            "paragraphs": [
                {
                    "text": "No queda confirmado que corresponda.",
                    "cited_chunk_ids": ["doc_1:1:1:4"],
                }
            ],
            "pending": [contradiction_item],
        },
    }
    held = DraftService._result(req, finding, state, suppress_on_hard_pending=True)
    assert held["draft"]["paragraphs"] == []
    assert held["status"] == "needs_evidence"
    assert len(held["draft"]["pending"]) == 1

    # Decisión humana previa sobre otro pendiente (OCR) NO desactiva el bloqueo de la contradicción.
    unrelated_ocr_finding = {
        **finding,
        "human_decisions": [
            {
                "id": "check-ocr-unrelated",
                "kind": "fact",
                "reason_code": "transcription",
                "description": "Cotejar OCR de otro documento.",
                "resolution": {"action": "resolved", "note": "OCR verificado."},
            }
        ],
    }
    still_held = DraftService._result(
        req, unrelated_ocr_finding, state, suppress_on_hard_pending=True
    )
    assert still_held["draft"]["paragraphs"] == []
    assert still_held["status"] == "needs_evidence"

    # Solo tras confirmación humana explícita de ESE mismo pendiente permite pasar el borrador.
    decided_finding = {
        **finding,
        "human_decisions": [
            {
                **contradiction_item,
                "resolution": {"action": "resolved", "note": "Confirmado 300 pesos."},
            }
        ],
    }
    after_human = DraftService._result(
        req, decided_finding, state, suppress_on_hard_pending=True
    )
    assert len(after_human["draft"]["paragraphs"]) == 1

    # Si el único pendiente es un aviso de catálogo (validity), conserva el borrador.
    advisory_state = {
        "checks": {"status": "passed", "issues": [], "local_checks": []},
        "draft": {
            "status": "needs_review",
            "paragraphs": [{"text": "Según el Acuerdo...", "cited_chunk_ids": ["doc_1:1:1:4"]}],
            "pending": [
                {
                    "kind": "norm",
                    "reason_code": "validity",
                    "basis": "metadata_only",
                    "description": "Comprobar vigencia.",
                    "resolution": {"status": "open"},
                }
            ],
        },
    }
    kept = DraftService._result(req, finding, advisory_state, suppress_on_hard_pending=True)
    assert len(kept["draft"]["paragraphs"]) == 1


def test_suppressed_draft_pending_syncs_to_review_and_rejects_unrelated_support(tmp_path):
    from fastapi.testclient import TestClient
    from test_draft_service_api import FakeDraftEngine, prepared_case

    from pqrs_claro.app import create_app

    class ContradictionDraftEngine(FakeDraftEngine):
        def write(self, request, finding, plan):
            self.visit("write", request)
            return {
                "status": "needs_review",
                "paragraphs": [
                    {
                        "text": "Monto dudoso de 100 vs 300.",
                        "cited_chunk_ids": [s["chunk_id"] for s in finding["supports"]],
                    }
                ],
                "pending": [
                    {
                        "kind": "fact",
                        "reason_code": "fact_confirmation",
                        "basis": "contradiction",
                        "description": "Aclarar discrepancia entre 100 y 300 pesos.",
                        "resolution": {"status": "open"},
                    }
                ],
            }

    engine = ContradictionDraftEngine()
    settings = Settings(
        data_dir=tmp_path / "data",
        model="test-model",
        api_key="",
        draft_with_advisory_checks=True,
    )
    app = create_app(settings, draft_engine=engine)
    with TestClient(app) as client:
        case, _ = prepared_case(app, count=1)
        # Simula inicio previo (etapa 'points' antes de redactar): sin pendientes aún.
        app.state.reviews.start(case["id"], case["version"], before_draft=True)
        before = app.state.reviews.get(case["id"])["requests"][0]
        assert before["paragraphs"] == []
        assert before["pending"] == []

        # Al redactar, DraftService retiene los párrafos por la contradicción abierta
        # y ReviewService.start DEBE sincronizar el pendiente aunque no cambie el fingerprint (#05).
        app.state.drafts.start(case["id"], case["version"], ready_only=True)
        from test_draft_service_api import wait_drafts

        draft_run = wait_drafts(app, client, case)
        assert draft_run["results"][0]["draft"]["paragraphs"] == []
        assert len(draft_run["results"][0]["draft"]["pending"]) == 1

        app.state.reviews.start(case["id"], case["version"], before_draft=True)
        after = app.state.reviews.get(case["id"])["requests"][0]
        assert after["paragraphs"] == []
        assert len(after["pending"]) == 1
        assert "100 y 300" in after["pending"][0]["description"]

        # Hallazgo #06 (API): rechaza confirmar un pendiente vinculado a otro chunk/fuente.
        row = app.state.reviews.store.get(case["id"], "P1")
        row["pending"][0]["linked_source_ids"] = ["fuente-inexistente-B"]
        row["pending"][0]["linked_chunk_ids"] = ["fuente-inexistente-B:1:1:2"]
        app.state.reviews.store.save(row, expected=row["revision"], event="test_link")
        fresh = app.state.reviews.get(case["id"])["requests"][0]
        bad = client.put(
            f"/api/cases/{case['id']}/review/requests/P1",
            json={
                "revision": fresh["revision"],
                "edited_by": "Revisora QA",
                "paragraphs": [],
                "pending_resolutions": [
                    {
                        "pending_id": fresh["pending"][0]["id"],
                        "action": "resolved",
                        "note": "Intentando confirmar con soporte ajeno.",
                        "cited_chunk_ids": [fresh["available_supports"][0]["chunk_id"]],
                        "cited_fact_ids": [],
                    }
                ],
            },
        )
        assert bad.status_code == 422, bad.text


def test_curation_preserves_prior_superseded_validity_decision(tmp_path: Path):
    """Hallazgo #13: la curaduría automática jamás revierte una norma marcada como superseded."""
    from pqrs_claro.corpus_master import open_corpus_master

    src_dir = tmp_path / "normas"
    src_dir.mkdir()
    _make_pdf(
        src_dir / "Acuerdo_Superior_88_de_2010.pdf",
        ["ACUERDO SUPERIOR 88 DE 2010\nArtículo 1. Disposición normativa antigua."],
    )
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    master_db = corpus_dir / "corpus_master.sqlite"
    text_db = corpus_dir / "corpus_text.sqlite"
    with CorpusCatalog(master_db) as catalog:
        ingest_local_folder(
            catalog,
            src_dir,
            root_id="r_norm",
            label="Normas",
            collection_id="normativa-z-p1",
            sensitivity="public_norm",
            lane_hint="normative",
        )
    extract_corpus_text(master_db, text_db, workers=1)
    with open_corpus_master(master_db) as conn:
        conn.execute("UPDATE documents SET catalog_validity = 'superseded'")
        conn.commit()

    curate_normative_validity(master_db, text_db)
    with open_corpus_master(master_db, readonly=True) as conn:
        val = conn.execute("SELECT catalog_validity FROM documents").fetchone()[0]
    assert val == "superseded"


def test_ocr_vision_verifier_checks_full_quote_beyond_4000_chars(tmp_path: Path):
    """Hallazgo #14: un fragmento >4.000 caracteres con error en el sufijo no puede certificarse."""
    pdf_path = tmp_path / "largo.pdf"
    _make_pdf(pdf_path, ["Texto escaneado extenso con cifra final 999."])
    seen_texts: list[str] = []

    class PartAwareClient:
        class _Responses:
            @staticmethod
            def parse(**kwargs):
                prompt_text = kwargs["input"][0]["content"][0]["text"]
                seen_texts.append(prompt_text)
                if "CIFRA_ERRONEA_FINAL" in prompt_text:
                    return SimpleNamespace(
                        output_parsed=_VisionOcrVerdict(
                            status="unreadable_or_mismatch",
                            confidence=0.45,
                            mismatches=["Discrepancia en cifra del sufijo"],
                            summary="Error detectado en la parte final.",
                        )
                    )
                return SimpleNamespace(
                    output_parsed=_VisionOcrVerdict(
                        status="verified",
                        confidence=0.98,
                        mismatches=[],
                        summary="Prefijo correcto.",
                        visual_anchors="1 " * prompt_text.count("Artículo 1."),
                    )
                )

        responses = _Responses()

    class StubLibrary:
        def original(self, source_id, case_id):
            return pdf_path

    long_quote = ("Artículo 1. Disposición verificada de prueba.\n" * 100) + "CIFRA_ERRONEA_FINAL"
    assert len(long_quote) > 4000
    verifier = OcrVisionVerifier(
        api_key="test-key",
        model="gpt-5-mini",
        data_dir=tmp_path / "data",
        library=StubLibrary(),
        client=PartAwareClient(),
    )
    checked = verifier.verify_candidates(
        "case-long",
        [
            {
                "source_id": "doc_long",
                "sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
                "page": 1,
                "location_kind": "page",
                "title": "Norma larga",
                "quote": long_quote,
                "needs_review": True,
            }
        ],
    )
    assert len(seen_texts) >= 2
    assert checked[0]["needs_review"] is True
    assert checked[0].get("ocr_vision_verified") is not True
    assert checked[0]["ocr_verification"]["verified"] is False
