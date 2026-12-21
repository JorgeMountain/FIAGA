"""Pruebas de curaduría de vigencia normativa, cotejo OCR con Vision y redacción con avisos."""

from __future__ import annotations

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
        "sha256": "abc123",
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


def test_draft_ready_respects_strict_vs_advisory_checks_policy():
    strict_svc = SimpleNamespace(settings=Settings(draft_with_advisory_checks=False))
    advisory_svc = SimpleNamespace(settings=Settings(draft_with_advisory_checks=True))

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

    # Modo estricto (default): bloquea vigencia sin confirmar.
    assert DraftService._ready_for_draft(strict_svc, row_validity, finding_with_support) is False
    # Modo práctico: redacta automáticamente si ya hay fuente y solo queda aviso de vigencia/OCR.
    assert DraftService._ready_for_draft(advisory_svc, row_validity, finding_with_support) is True
    # Pero sin soporte encontrado, NUNCA redacta en blanco/alucinado.
    assert DraftService._ready_for_draft(advisory_svc, row_validity, finding_empty) is False

    # Discrepancias factuales reales (ej. P8) y documentos faltantes siguen bloqueando redacción.
    row_discrepancy = {
        "stale": False,
        "paragraphs": [],
        "pending": [
            {
                "id": "p2",
                "kind": "fact",
                "reason_code": "fact_confirmation",
                "basis": "content_gap",
                "blocks_approval": True,
                "resolution": None,
            }
        ],
    }
    assert (
        DraftService._ready_for_draft(advisory_svc, row_discrepancy, finding_with_support) is False
    )

    # Salvaguarda post-redacción: si DraftEngine emite una incongruencia dura no resuelta
    # sin decisión humana previa, retiene la respuesta prematura hasta validación humana.
    req = {"id": "P8", "label": "8", "title": "ASCON25-726"}
    finding = {"supports": [{"chunk_id": "doc_1:1:1:4"}]}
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
            "pending": [
                {
                    "kind": "fact",
                    "reason_code": "fact_confirmation",
                    "basis": "contradiction",
                    "description": "Confirmar código IP-2026-075-042 vs IP-2026-064-041.",
                }
            ],
        },
    }
    held = DraftService._result(req, finding, state, suppress_on_hard_pending=True)
    assert held["draft"]["paragraphs"] == []
    assert held["status"] == "needs_evidence"
    assert len(held["draft"]["pending"]) == 1

    # Tras confirmación humana explícita, no re-bloquea indefinidamente el borrador.
    decided_finding = {
        **finding,
        "human_decisions": [{"id": "p2", "resolution": {"action": "confirmed"}}],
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
                }
            ],
        },
    }
    kept = DraftService._result(req, finding, advisory_state, suppress_on_hard_pending=True)
    assert len(kept["draft"]["paragraphs"]) == 1
