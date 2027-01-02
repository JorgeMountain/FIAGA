"""Pruebas de suficiencia descriptiva, procedencia de biblioteca_sqlite y desacople visual."""

from __future__ import annotations

import hashlib
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace
from unittest.mock import Mock

import pymupdf
import pytest

from pqrs_claro import automatic_provenance
from pqrs_claro.config import Settings
from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_connectors import ingest_biblioteca_sqlite
from pqrs_claro.corpus_master import CorpusCatalog, doc_id_from_sha256
from pqrs_claro.corpus_text import (
    ExtractedPage,
    ExtractionOutcome,
    _save_extraction_outcome,
    extract_corpus_text,
    init_corpus_text,
)
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.models import Page
from pqrs_claro.source_assessment import OpenAISourceAssessor, _SourceSelection
from pqrs_claro.source_context import build_source_requests
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.source_service import SourceService
from pqrs_claro.source_sufficiency import (
    _normative_description_only,
    metadata_check_required,
)
from pqrs_claro.visual_review import prepare_for_reader
from tests.test_corpus_extraction import _make_text_pdf
from tests.test_normative_attribution import normative, proposed
from tests.test_source_sufficiency import materialize, missing, request

CASE = "caso-pruebas-tres-fixes"


def _make_petition_request(intro: str, question: str, *, ancestors=None, truncated=False):
    lines = [intro, question]
    requests = [
        {
            "id": "P1",
            "label": "1",
            "title": question,
            "description": question,
            "parent_id": None,
            "source_refs": [
                {"page": 1, "line_start": 2, "line_end": 2, "quote": question}
            ],
        }
    ]
    case = {
        "id": "peticion-prueba",
        "identification": {"subject": "Consulta normativa", "requests": requests},
        "pages": [
            {"number": 1, "text": "\n".join(lines), "method": "native", "needs_review": False}
        ],
    }
    req = build_source_requests(case)[0]
    if ancestors:
        req["context"]["ancestors"] = ancestors
    if truncated:
        req["context"]["document_context"]["truncated"] = True
    return req


@pytest.mark.parametrize(
    "question",
    [
        (
            "Para describir la reforma de Enfermería en Cuidado al Niño del "
            "Acuerdo Académico 573, ¿de cuántos semestres a cuántos pasó el programa?"
        ),
        (
            "¿Cuál es la oferta anual mínima por unidad académica en el Programa "
            "de Formación Complementaria del Acuerdo Académico 527?"
        ),
        (
            "¿Qué autorizaciones previas distingue el artículo 13 del Acuerdo "
            "Superior 496 de 2025 para comprometer recursos y vigencias futuras?"
        ),
        (
            "En el Estatuto Financiero de 2020, artículo 33, ¿está totalmente "
            "prohibido comprometer vigencias futuras? Precisen las dos salvedades."
        ),
        (
            "En el Acuerdo Académico 463 de 2014, ¿una evaluación integral del "
            "70 % cae en resultado insuficiente? ¿Quiénes evalúan en el artículo 1?"
        ),
        (
            "Comparen los artículos sextos de los acuerdos académicos de marzo de "
            "2000 (166 y 167). ¿Con qué frecuencia se reunía cada comité?"
        ),
        (
            "¿Las resoluciones rectorales 52029 y 52030 fijaron el mismo valor "
            "semestral en salarios mínimos? Indiquen cómo se calcula el mínimo."
        ),
        (
            "¿Qué permisos exige el artículo 24 del Estatuto de Bienes y Seguros "
            "si un bien se usa en otro sitio fuera de Ciudad Universitaria?"
        ),
    ],
)
def test_named_norm_descriptive_questions_waive_only_catalog_validity(question):
    inquiry = request(question)
    assert _normative_description_only(inquiry)
    item = normative()
    result = materialize(inquiry, [item], proposed(item))
    assert result["status"] == "references_found"
    assert result["missing"] == []
    assert result["warnings"]
    assert result["sufficiency"]["normative_description_only"] is True
    # Las brechas materiales (transcripción, identidad o contradicción) nunca se ocultan.
    blocked = materialize(
        inquiry,
        [item],
        proposed(item, missing=[missing("transcription", "unreadable")]),
    )
    assert blocked["status"] == "needs_evidence"
    assert any(m["reason_code"] == "transcription" for m in blocked["missing"])


@pytest.mark.parametrize(
    "question",
    [
        "Me interesa la formación complementaria. Según el Acuerdo Académico 527 de 2017, "
        "¿puedo validar o clasificar esos cursos?",
        "¿Debo cumplir el artículo 24 del Estatuto de Bienes y Seguros?",
        "¿El Acuerdo Superior 496 de 2025 continúa vigente o en vigor?",
        "¿El Acuerdo Académico 463 de 2014 está derogado?",
        "¿Me aplica el artículo 13 del Acuerdo Superior 496 de 2025?",
        "¿Cuál prevalece entre el Acuerdo Académico 491 y el Acuerdo Académico 492?",
        "¿Existe contradicción entre el Acuerdo Académico 166 y el 167?",
        "Determinen si el Acuerdo Académico 463 de 2014 aplica a una evaluación del 70 %.",
        "¿El artículo 24 del Acuerdo Superior 255 produce efectos jurídicos?",
        "¿Es obligatorio el trámite del artículo 20 del Estatuto General de Contratación?",
        "¿Qué acuerdo de 2020 existe sobre el presupuesto universitario?",
        "¿Qué requisitos de inscripción están previstos para 2027?",
    ],
)
def test_named_norm_with_application_validity_or_conflict_keeps_validity_check(question):
    inquiry = request(question)
    assert not _normative_description_only(inquiry)
    item = normative()
    result = materialize(inquiry, [item], proposed(item))
    assert result["status"] == "needs_evidence"
    assert any(m["reason_code"] == "validity" for m in result["missing"])


def test_named_norm_still_respects_parent_shared_mandate_truncation_and_rule_use():
    question = "¿Qué autorizaciones distingue el artículo 13 del Acuerdo Superior 496 de 2025?"
    parent_req = _make_petition_request(
        "Consulta sobre gestión presupuestal.",
        question,
        ancestors=[{"description": "Además, determinen si la regla aplica al caso que planteo."}],
    )
    assert not _normative_description_only(parent_req)
    shared_req = _make_petition_request(
        "Solicito determinar si la regla aplica a mi caso actual.",
        question,
    )
    assert not _normative_description_only(shared_req)
    truncated_req = _make_petition_request("Consulta general.", question, truncated=True)
    assert not _normative_description_only(truncated_req)

    # Con normative_description_only=True y application=not_requested, el uso
    # descriptivo (incluso si el lector eligió use="rule") degrada solo la
    # vigencia de catálogo a advertencia, pero conserva bloqueo si hay
    # aplicación supported/unresolved, ausencia de application, norma derogada
    # o comprobación de procedencia.
    item = normative()
    coverage = {
        "source_uses": {item["source_id"]: ["rule"]},
        "source_applications": {item["source_id"]: ["not_requested"]},
        "normative_description_only": True,
        "attribution_only_allowed": True,
    }
    assert not metadata_check_required(item, coverage, "validity")
    assert metadata_check_required(item, coverage, "provenance")
    assert metadata_check_required(
        {**item, "validity": "repealed"}, coverage, "validity"
    )
    assert metadata_check_required(
        item,
        {
            "source_uses": {item["source_id"]: ["rule"]},
            "normative_description_only": True,
            "attribution_only_allowed": True,
        },
        "validity",
    )
    coverage_app = {
        "source_uses": {item["source_id"]: ["attributed_content"]},
        "source_applications": {item["source_id"]: ["unresolved"]},
        "normative_description_only": True,
        "attribution_only_allowed": True,
    }
    assert metadata_check_required(item, coverage_app, "validity")


def _build_biblioteca_corpus(
    tmp_path: Path, *, relocate: bool = False, unsorted_text: bool = False
):
    origin = tmp_path / "origin"
    local = SourceLibrary(origin, PDFExtractor())
    local.save_collection({"id": "normas"})
    pdf = tmp_path / "acuerdo_496.pdf"
    _make_text_pdf(
        pdf,
        ["ACUERDO SUPERIOR 496 DE 2025\nArtículo 13. Autorizaciones previas del presupuesto."],
    )
    source = local.add(
        pdf.name,
        pdf.read_bytes(),
        title="Acuerdo Superior 496 de 2025",
        category="institutional_norm",
        origin="normativa_ia.zip · Consejo Superior",
        collection_id="normas",
    )
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    master = corpus / "corpus_master.sqlite"
    text_db = corpus / "corpus_text.sqlite"
    with CorpusCatalog(master) as catalog:
        ingest_biblioteca_sqlite(catalog, local.db)
    extract_corpus_text(master, text_db, workers=1)
    sid = doc_id_from_sha256(source["sha256"])

    if unsorted_text:
        with pymupdf.open(origin / "library" / source["id"] / "original.pdf") as doc:
            plain_text = doc[0].get_text("text") or ""
        with closing(sqlite3.connect(text_db)) as tx, tx:
            tx.execute(
                "UPDATE document_pages SET literal_text=? WHERE doc_id=? AND page_no=1",
                (plain_text, sid),
            )

    bib_root = origin
    library_data_dir = None
    if relocate:
        relocated = tmp_path / "relocated"
        origin.rename(relocated)
        bib_root = relocated
        library_data_dir = relocated

    bridge = UnifiedCorpusBridge(corpus, library_data_dir=library_data_dir)
    lib = SourceLibrary(tmp_path / "work", PDFExtractor(), corpus=bridge)
    lib.link_collections(CASE, ["normas"])
    _, chunks = lib.snapshot(CASE, source_ids=[sid])
    pdf_path = bib_root / "library" / source["id"] / "original.pdf"
    return lib, bib_root, pdf_path, chunks[0]


@pytest.mark.parametrize(
    "relocate,unsorted",
    [(False, False), (True, False), (False, True)],
    ids=["direct", "relocated", "unsorted_legacy_text"],
)
def test_biblioteca_sqlite_provenance_receipt_and_cache(tmp_path, monkeypatch, relocate, unsorted):
    lib, _, pdf_path, row = _build_biblioteca_corpus(
        tmp_path, relocate=relocate, unsorted_text=unsorted
    )
    receipt = lib.provenance_receipt(CASE, row)
    assert receipt is not None
    assert receipt["method"] == "native-v1"
    assert receipt["origin"] == "library_catalog"
    assert row["review_status"] == "pending"

    # La caché evita releer el PDF si nada cambió, pero revalida catálogo y SHA-256.
    monkeypatch.setattr(
        automatic_provenance, "_matches_page", lambda *_, **__: pytest.fail("Relectura")
    )
    fresh = SourceLibrary(tmp_path / "work", PDFExtractor(), corpus=lib.corpus)
    assert fresh.provenance_receipt(CASE, row) == receipt

    # Alterar permisos o bytes en disco invalida inmediatamente el recibo cacheado.
    assert fresh.provenance_receipt("otro-caso", row) is None
    pdf_path.write_bytes(b"%PDF-1.4 altered" + b"0" * 64)
    assert fresh.provenance_receipt(CASE, row) is None


@pytest.mark.parametrize(
    "tamper_sql",
    [
        "UPDATE sources SET body=json_set(body,'$.collection_id','otra')",
        "UPDATE sources SET version=2",
        "UPDATE sources SET body=json_set(body,'$.sha256','" + "0" * 64 + "')",
        "UPDATE sources SET body=json_set(body,'$.validity','repealed')",
        "UPDATE sources SET body=json_set(body,'$.validity','superseded')",
        "UPDATE sources SET body=json_set(body,'$.review_status','rejected')",
        "UPDATE sources SET body=json_set(body,'$.is_latest',json('false'))",
        "UPDATE sources SET body=json_set(body,'$.document_status','draft')",
    ],
)
def test_biblioteca_sqlite_provenance_rejects_catalog_tampering(tmp_path, tamper_sql):
    lib, bib_root, _, row = _build_biblioteca_corpus(tmp_path)
    assert lib.provenance_receipt(CASE, row)["origin"] == "library_catalog"
    with closing(sqlite3.connect(bib_root / "biblioteca.sqlite")) as db, db:
        db.execute(tamper_sql)
    assert lib.provenance_receipt(CASE, row) is None


def test_biblioteca_sqlite_relocated_never_masks_tampered_original_or_forged_index(tmp_path):
    lib, relocated, pdf_path, row = _build_biblioteca_corpus(tmp_path, relocate=True)
    assert lib.provenance_receipt(CASE, row)["origin"] == "library_catalog"

    # Si reaparece una copia alterada en la ruta original, nunca se oculta con library_data_dir.
    old_root = tmp_path / "origin"
    old_pdf = old_root / "library" / pdf_path.parent.name / "original.pdf"
    old_pdf.parent.mkdir(parents=True)
    copyfile(relocated / "biblioteca.sqlite", old_root / "biblioteca.sqlite")
    old_pdf.write_bytes(b"copia alterada en ruta original")
    assert lib.provenance_receipt(CASE, row) is None
    old_pdf.unlink()
    assert lib.provenance_receipt(CASE, row)["origin"] == "library_catalog"

    # Un índice falsificado falla incluso cuando el binario conserva el SHA-256 intacto.
    with closing(sqlite3.connect(lib.corpus.text_db)) as tx, tx:
        tx.execute(
            "UPDATE document_pages SET literal_text=replace(literal_text,'496','999')"
        )
    forged = {**row, "quote": row["quote"].replace("496", "999")}
    assert lib.provenance_receipt(CASE, forged) is None


def test_biblioteca_sqlite_ocr_vision_provenance_and_materialization(tmp_path):
    origin = tmp_path / "origin"
    page_text = "ACUERDO ACADEMICO 166 DE 2000\nArtículo 6. Reuniones ordinarias mensuales."
    stub_ocr = SimpleNamespace(
        _read_page=lambda _: Page(number=1, text=page_text, method="ocr", needs_review=True)
    )
    local = SourceLibrary(origin, stub_ocr)
    local.save_collection({"id": "normas"})
    with pymupdf.open() as doc:
        doc.new_page()
        raw = doc.tobytes()
    source = local.add(
        "escaneado.pdf",
        raw,
        title="Acuerdo Escaneado 166 de 2000",
        category="institutional_norm",
        origin="normativa_ia.zip · Consejo Académico",
        collection_id="normas",
    )
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    master = corpus / "corpus_master.sqlite"
    text_db = corpus / "corpus_text.sqlite"
    with CorpusCatalog(master) as catalog:
        ingest_biblioteca_sqlite(catalog, local.db)
        sid = doc_id_from_sha256(source["sha256"])
        with closing(init_corpus_text(text_db)) as tx:
            outcome = ExtractionOutcome(
                doc_id=sid,
                sha256=source["sha256"],
                status="ready",
                text_origin="ocr",
                ocr_quality_tier="review",
                any_page_needs_review=True,
                pages=(
                    ExtractedPage(
                        page_no=1,
                        method="ocr",
                        needs_review=True,
                        literal_text=page_text,
                    ),
                ),
            )
            assert _save_extraction_outcome(catalog.conn, tx, outcome)
            tx.commit()
            catalog.conn.commit()
    bridge = UnifiedCorpusBridge(corpus)
    lib = SourceLibrary(tmp_path / "work", PDFExtractor(), corpus=bridge)
    lib.link_collections(CASE, ["normas"])
    _, chunks = lib.snapshot(CASE, source_ids=[sid])
    ocr_row = chunks[0]

    # Sin verificación Vision, el OCR pendiente nunca recibe constancia automática.
    assert ocr_row["needs_review"] is True
    assert lib.provenance_receipt(CASE, ocr_row) is None

    # Con verificación Vision válida del pasaje exacto, emite ocr-vision-v1 / library_catalog.
    verified = {
        **ocr_row,
        "needs_review": False,
        "ocr_vision_verified": True,
        "ocr_verification": {
            "method": "openai_vision",
            "source_method": "ocr",
            "verified": True,
            "status": "verified",
            "critical_check": "matched",
            "confidence": 0.96,
            "parts_total": 1,
            "parts_verified": 1,
            "mismatches": [],
            "source_id": ocr_row["source_id"],
            "chunk_id": ocr_row["chunk_id"],
            "sha256": ocr_row["sha256"],
            "version": ocr_row["version"],
            "page": ocr_row["page"],
            "line_start": ocr_row["line_start"],
            "line_end": ocr_row["line_end"],
            "extraction_revision": ocr_row["extraction_revision"],
            "quote_sha256": hashlib.sha256(ocr_row["quote"].encode("utf-8")).hexdigest(),
            "cache_key": "k-vision-bib",
        },
    }
    receipt = lib.provenance_receipt(CASE, verified)
    assert receipt is not None
    assert receipt["method"] == "ocr-vision-v1"
    assert receipt["origin"] == "library_catalog"

    # Al materializar, sustituye solo el aviso genérico review_status y preserva autenticación.
    inquiry = {
        "id": "P1",
        "case_id": CASE,
        "allowed_collection_ids": ["normas"],
        "title": "Consulta",
        "description": "¿Está autenticado el Acuerdo Académico 166 de 2000?",
    }
    choice = _SourceSelection.model_validate(
        {
            "status": "needs_evidence",
            "summary": "Pasaje localizado.",
            "supports": [
                {"chunk_id": verified["chunk_id"], "role": "rule", "reason": "Contiene artículo 6."}
            ],
            "warnings": [],
            "missing": [
                {
                    "kind": "clarification",
                    "reason_code": "provenance",
                    "basis": "content_gap",
                    "stage": "evidence",
                    "source_chunk_ids": [verified["chunk_id"]],
                    "description": "Verificar la autenticidad del original escaneado.",
                    "affected_claim": "Autenticidad del ejemplar.",
                    "why_unresolved": "Falta cotejo de firma oficial.",
                }
            ],
        }
    )
    mat = OpenAISourceAssessor._materialize(
        choice, inquiry, [verified], provenance_checker=lib.provenance_receipt
    )
    assert mat["supports"][0]["provenance_receipt"] == receipt
    assert mat["supports"][0]["review_status"] == "pending"
    assert not any(m.get("catalog_check") == "review_status" for m in mat["missing"])
    assert any(
        m["reason_code"] == "provenance" and m["basis"] == "content_gap" for m in mat["missing"]
    )


def test_prepare_for_reader_decouples_visual_context_from_ocr_vision_verify(monkeypatch):
    calls = []

    def fake_prepare_visual_context(search, req, rows):
        calls.append((req["id"], len(rows)))
        return [
            {
                **rows[0],
                "retrieval_metadata": {
                    **(rows[0].get("retrieval_metadata") or {}),
                    "visual_context": {"kind": "article"},
                    "passage_confidence": {"public_norm": True},
                },
            }
        ]

    monkeypatch.setitem(
        sys.modules,
        "pqrs_claro.visual_context",
        SimpleNamespace(prepare_visual_context=fake_prepare_visual_context),
    )
    req = {"id": "P1", "case_id": CASE, "allowed_collection_ids": ["normas"]}
    row = {
        "chunk_id": "doc_a:1:1:2",
        "source_id": "doc_a",
        "case_id": None,
        "collection_id": "normas",
        "document_id": "doc_a",
        "version": 1,
        "sha256": "a" * 64,
        "page": 1,
        "line_start": 1,
        "line_end": 2,
        "quote": "Artículo 6. Reuniones.",
        "extraction_revision": 1,
        "category": "institutional_norm",
        "needs_review": True,
        "retrieval_metadata": {},
    }
    search = SimpleNamespace(retriever=object())
    verifier = Mock()
    verifier.verify_candidates.side_effect = lambda cid, items: [
        {**item, "needs_review": False} for item in items
    ]

    # 1. Por defecto en modo institucional (public=False), Vision NO amplía ventanas.
    out_default = prepare_for_reader(
        search, req, [row], verifier, lambda: None, case_id=CASE, public=False
    )
    assert calls == []
    assert out_default[0]["needs_review"] is False
    assert verifier.verify_candidates.call_count == 1

    # 2. Opt-in explícito (expand_context=True) sí ejecuta prepare_visual_context.
    out_opt_in = prepare_for_reader(
        search,
        req,
        [row],
        verifier,
        lambda: None,
        case_id=CASE,
        public=False,
        expand_context=True,
    )
    assert len(calls) == 1
    assert out_opt_in[0]["retrieval_metadata"]["visual_context"] == {"kind": "article"}

    # 3. Modo public=True conserva prepare_visual_context por defecto (expand_context=None).
    out_public = prepare_for_reader(
        search, req, [row], verifier, lambda: None, case_id=CASE, public=True
    )
    assert len(calls) == 2
    assert out_public[0]["needs_review"] is False


def test_settings_and_reader_policy_for_ocr_vision_expand_context(monkeypatch, tmp_path):
    monkeypatch.delenv("PQRS_CLARO_OCR_VISION_EXPAND_CONTEXT", raising=False)
    default_settings = Settings.load()
    assert default_settings.ocr_vision_expand_context is False

    monkeypatch.setenv("PQRS_CLARO_OCR_VISION_EXPAND_CONTEXT", "1")
    enabled_settings = Settings.load()
    assert enabled_settings.ocr_vision_expand_context is True

    monkeypatch.setenv("PQRS_CLARO_OCR_VISION_EXPAND_CONTEXT", "invalid")
    with pytest.raises(ValueError, match="PQRS_CLARO_OCR_VISION_EXPAND_CONTEXT"):
        Settings.load()

    # reader_policy solo añade ocr_vision_expand_context cuando está activo junto a Vision.
    svc_default = SourceService.__new__(SourceService)
    svc_default.assessor = None
    svc_default.ocr_verifier = None
    svc_default.settings = Settings(data_dir=tmp_path, ocr_vision_verify=True)
    assert "ocr_vision_expand_context" not in svc_default.reader_policy()

    svc_expand = SourceService.__new__(SourceService)
    svc_expand.assessor = None
    svc_expand.ocr_verifier = None
    svc_expand.settings = Settings(
        data_dir=tmp_path, ocr_vision_verify=True, ocr_vision_expand_context=True
    )
    assert svc_expand.reader_policy()["ocr_vision_expand_context"] is True
