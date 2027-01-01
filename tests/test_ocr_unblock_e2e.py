"""Pruebas de extremo a extremo para el desbloqueo seguro de documentos escaneados con OCR."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pymupdf
import pytest

from pqrs_claro.config import Settings
from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_master import CorpusCatalog, SourceRecord, doc_id_from_sha256
from pqrs_claro.corpus_norm_bridge import build_normative_index_from_corpus
from pqrs_claro.corpus_text import (
    ExtractedPage,
    ExtractionOutcome,
    _save_extraction_outcome,
    init_corpus_text,
)
from pqrs_claro.evidence_partial import evidence_partial
from pqrs_claro.ocr_vision_verifier import OcrVisionVerifier, _anchors, _VisionOcrVerdict
from pqrs_claro.passage_confidence import (
    apply_visual_verdict,
    assess_passages,
    diagnostic_eligible,
)
from pqrs_claro.source_assessment import OpenAISourceAssessor, _SourceSelection
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.text_trust import (
    has_trusted_text,
    is_verified_ocr,
    is_vision_verified,
    localized_clean_pages,
    text_trust_level,
)
from pqrs_claro.unified_retriever import UnifiedRetriever
from pqrs_claro.visual_review import prepare_for_reader, reader_verifier

COL = "evidencia-ocr"
CASE = "caso-ocr-e2e"


def _make_pdf(path: Path, page_texts: list[str]) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        for text in page_texts:
            page = doc.new_page()
            if text:
                page.insert_text((40, 70), text, fontsize=10)
        raw = doc.tobytes()
    path.write_bytes(raw)
    return raw


def _build_corpus_doc(
    tmp_path: Path,
    *,
    pdf_pages: list[str],
    extracted_pages: tuple[ExtractedPage, ...],
    extract_status: str = "ready",
    text_origin: str = "native",
    ocr_quality_tier: str = "native",
    any_page_needs_review: bool = True,
    error_code: str | None = None,
    lane: str = "documental",
    family: str = "act",
    title: str = "Resolución Rectoral 0017 del 15 de marzo de 2024",
    build_norm: bool = False,
):
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    root = tmp_path / "archivo"
    raw = _make_pdf(root / "tmp.pdf", pdf_pages)
    sha = hashlib.sha256(raw).hexdigest()
    (root / "tmp.pdf").unlink()
    binary = root / "P3" / sha[:2] / (sha + ".pdf")
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(raw)

    connector, sensitivity = "espejo_z_pg", "institutional_general"
    config: dict = {}
    tags: dict = {"ubicacion": "espejo_z", "origen": "archivo_institucional"}
    if lane == "normative":
        connector, sensitivity = "local_folder", "public_norm"
        config = tags = {"url": "https://www.udea.edu.co/norma-ocr.pdf", "edition": "2024-03-15"}

    master_db = corpus_dir / "corpus_master.sqlite"
    text_db = corpus_dir / "corpus_text.sqlite"
    norm_db = corpus_dir / "normativa_estructurada.sqlite"
    with (
        CorpusCatalog(master_db) as catalog,
        closing(init_corpus_text(text_db)) as tx,
    ):
        catalog.register_root(
            root_id="test_root",
            label="Archivo",
            connector_type=connector,
            base_path=str(root),
            config=config,
        )
        catalog.ensure_collection(COL, default_sensitivity=sensitivity)
        rec = SourceRecord(
            sha256=sha,
            bytes=len(raw),
            ext=".pdf",
            logical_path=binary.name,
            original_filename=binary.name,
            collection_id=COL,
            storage_path=str(binary.relative_to(root)),
            title=title,
            sensitivity=sensitivity,
            lane_hint=lane,
            doc_family_hint=family,
            source_tags=tags,
            doc_date="2024-03-15",
        )
        run = catalog.start_ingest_run("test_root")
        stats = catalog.upsert_records(root_id="test_root", run_id=run, records=[rec])
        catalog.finish_ingest_run(run, "test_root", stats, status="completed")
        sid = doc_id_from_sha256(sha)
        outcome = ExtractionOutcome(
            doc_id=sid,
            sha256=sha,
            status=extract_status,
            text_origin=text_origin,
            ocr_quality_tier=ocr_quality_tier,
            any_page_needs_review=any_page_needs_review,
            pages=extracted_pages,
            error_code=error_code,
        )
        assert _save_extraction_outcome(catalog.conn, tx, outcome)
        tx.commit()
        catalog.conn.commit()
    if build_norm:
        build_normative_index_from_corpus(master_db, text_db, norm_db)
    bridge = UnifiedCorpusBridge(corpus_dir)
    lib = SourceLibrary(tmp_path / "data", None, corpus=bridge)
    lib.link_collections(CASE, [COL])
    return corpus_dir, lib, binary, sid


def _fake_vision(tmp_path: Path, lib: SourceLibrary, *, reading_override: str | None = None):
    calls: list[str] = []

    def parse(**kwargs):
        prompt = kwargs["input"][0]["content"][0]["text"]
        calls.append(prompt)
        text = prompt.split("a verificar:\n", 1)[1]
        anchors = reading_override if reading_override is not None else " ".join(_anchors(text))
        verdict = _VisionOcrVerdict(
            visual_anchors=anchors,
            status="verified",
            confidence=0.97,
            mismatches=[],
            summary="Lectura visual conforme con el original.",
        )
        return SimpleNamespace(output_parsed=verdict)

    verifier = OcrVisionVerifier(
        api_key="test",
        model="gpt-vision-test",
        data_dir=tmp_path / "vision-cache",
        library=lib,
        client=SimpleNamespace(responses=SimpleNamespace(parse=parse)),
    )
    return verifier, calls


def test_mixed_pdf_unblocks_clean_native_page_and_keeps_scanned_page_flagged(tmp_path: Path):
    p1 = (
        "Resolución Rectoral 0017 del 15 de marzo de 2024.\n"
        "Artículo 1. Nombrar a Juana Pérez, identificada con cédula 12345678, "
        "para desempeñar el cargo de Directora de Posgrados."
    )
    p2 = "Firma manuscrita escaneada en la página final de constancia."
    corpus_dir, lib, _, sid = _build_corpus_doc(
        tmp_path,
        pdf_pages=[p1, ""],
        extracted_pages=(
            ExtractedPage(1, "native", False, p1),
            ExtractedPage(2, "ocr", True, p2),
        ),
        extract_status="partial",
        text_origin="native",
        ocr_quality_tier="native",
        any_page_needs_review=True,
    )

    with UnifiedRetriever(corpus_dir, use_vectors=False) as retriever:
        res = retriever.retrieve(
            "Resolución Rectoral 0017 Directora de Posgrados firma manuscrita",
            case_id=CASE,
            allowed_collection_ids=[COL],
            use_ai_planner=False,
            use_ai_reranker=False,
        )
    by_page = {c["page"]: c for c in res.candidates if c["source_id"] == sid}
    assert 1 in by_page and 2 in by_page
    assert by_page[1]["needs_review"] is False
    assert by_page[1]["document_needs_review"] is True
    assert text_trust_level(by_page[1]) == "native_clean"
    assert by_page[2]["needs_review"] is True
    assert text_trust_level(by_page[2]) == "needs_review"

    # corpus_bridge.get y resolve_selected respetan exactamente la misma regla por página.
    doc_view = lib.corpus.get(sid, CASE, [COL])
    assert [p["needs_review"] for p in doc_view["pages"]] == [False, True]
    _, resolved = lib.snapshot(CASE, source_ids=[sid], chunk_ids=[by_page[1]["chunk_id"]])
    assert resolved[0]["needs_review"] is False and resolved[0]["document_needs_review"] is True

    # Procedencia automática aprueba pág. 1 nativa limpia y rechaza pág. 2 OCR sin cotejar.
    receipt_p1 = lib.provenance_receipt(CASE, by_page[1])
    assert receipt_p1 and receipt_p1["method"] == "native-v1"
    assert lib.provenance_receipt(CASE, by_page[2]) is None

    # OpenAI Vision no gasta llamadas en pág. 1 (ya limpia), solo revisa pág. 2.
    verifier, calls = _fake_vision(tmp_path, lib)
    try:
        verified = verifier.verify_candidates(CASE, [by_page[1], by_page[2]])
    finally:
        verifier.close()
    assert len(calls) == 1
    assert verified[0]["needs_review"] is False and "ocr_verification" not in verified[0]

    # SourceAssessor no crea pendiente transcription ni provenance para pág. 1 limpia.
    request = dict(
        id="P1",
        case_id=CASE,
        allowed_collection_ids=[COL],
        title="Nombramiento",
        description="¿Quién fue nombrada Directora de Posgrados en la Resolución 0017?",
    )
    selection = _SourceSelection.model_validate(
        dict(
            status="references_found",
            summary="Consta la designación en la página 1.",
            supports=[
                dict(
                    chunk_id=by_page[1]["chunk_id"],
                    reason="Acredita el nombramiento.",
                    role="historical_evidence",
                )
            ],
            warnings=[],
            missing=[],
        )
    )
    finding = OpenAISourceAssessor._materialize(
        selection, request, [by_page[1]], provenance_checker=lib.provenance_receipt
    )
    assert not any(
        m.get("reason_code") in {"transcription", "provenance"} for m in finding["missing"]
    )
    assert any("Otras páginas" in w for w in finding["warnings"])


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE documents SET error_code='ocr_page_limit'",
        "UPDATE documents SET ocr_quality_tier='auto_tier_b'",
        "UPDATE documents SET text_origin='converted'",
        "UPDATE documents SET page_count=3",
    ],
)
def test_unresolved_document_flags_never_clear_native_page(tmp_path: Path, sql: str):
    p1 = "Resolución Rectoral 0017 del 15 de marzo de 2024 sobre nombramiento."
    p2 = "Anexo escaneado de firma."
    corpus_dir, lib, _, sid = _build_corpus_doc(
        tmp_path,
        pdf_pages=[p1, ""],
        extracted_pages=(
            ExtractedPage(1, "native", False, p1),
            ExtractedPage(2, "ocr", True, p2),
        ),
        extract_status="partial",
    )
    with closing(sqlite3.connect(corpus_dir / "corpus_master.sqlite")) as db:
        db.execute(sql)
        db.commit()
    with UnifiedRetriever(corpus_dir, use_vectors=False) as retriever:
        res = retriever.retrieve(
            "Resolución Rectoral 0017 nombramiento",
            case_id=CASE,
            allowed_collection_ids=[COL],
            use_ai_planner=False,
            use_ai_reranker=False,
        )
    p1_row = next(c for c in res.candidates if c["source_id"] == sid and c["page"] == 1)
    assert p1_row["needs_review"] is True
    assert lib.provenance_receipt(CASE, p1_row) is None


def test_localized_clean_pages_rejects_financial_extract_and_global_doc_flag(tmp_path: Path):
    p1 = "Texto nativo página uno."
    p2 = "Texto escaneado página dos."
    corpus_dir, _, _, sid = _build_corpus_doc(
        tmp_path,
        pdf_pages=[p1, ""],
        extracted_pages=(
            ExtractedPage(1, "native", False, p1),
            ExtractedPage(2, "ocr", True, p2),
        ),
        extract_status="partial",
    )
    with (
        closing(sqlite3.connect(corpus_dir / "corpus_master.sqlite")) as mdb,
        closing(sqlite3.connect(corpus_dir / "corpus_text.sqlite")) as tdb,
    ):
        mdb.row_factory = sqlite3.Row
        tdb.row_factory = sqlite3.Row
        doc = dict(mdb.execute("SELECT * FROM documents WHERE doc_id=?", (sid,)).fetchone())
        assert localized_clean_pages(tdb, {sid: doc}) == {(sid, 1)}
        # financial_extract jamás se limpia automáticamente.
        fin_doc = {**doc, "doc_family": "financial_extract"}
        assert localized_clean_pages(tdb, {sid: fin_doc}) == set()
        # Si ninguna página tiene needs_review=1, la alerta global no está localizada.
        tdb.execute("UPDATE document_pages SET needs_review=0")
        assert localized_clean_pages(tdb, {sid: doc}) == set()


def test_scanned_ocr_with_missing_accents_passes_vision_provenance_and_partial_draft(
    tmp_path: Path,
):
    # Texto OCR típico sin tildes en «días», «hábiles», «más», «únicamente», «después», «sólo».
    ocr_text = (
        "Resolución Rectoral 0017 del 15 de marzo de 2024.\n"
        "Artículo 1. Nombrar a Juana Pérez, quien deberá posesionarse en 10 dias habiles, "
        "mas no despues del 30/04/2024, unicamente solo si presenta acta, para desempeñar "
        "el cargo de Directora de Posgrados."
    )
    # Vision lee fielmente la imagen CON tildes correctas.
    vision_anchors = (
        "0017 15 marzo 2024 1 10 días hábiles más no después 30/04/2024 únicamente sólo si"
    )
    corpus_dir, lib, _, sid = _build_corpus_doc(
        tmp_path,
        pdf_pages=[""],
        extracted_pages=(ExtractedPage(1, "ocr", True, ocr_text),),
        extract_status="ready",
        text_origin="ocr",
        ocr_quality_tier="auto_tier_a",
        any_page_needs_review=True,
        family="institutional_act",
    )
    with UnifiedRetriever(corpus_dir, use_vectors=False) as retriever:
        res = retriever.retrieve(
            "Resolución Rectoral 0017 Directora de Posgrados",
            case_id=CASE,
            allowed_collection_ids=[COL],
            use_ai_planner=False,
            use_ai_reranker=False,
        )
    cand = next(c for c in res.candidates if c["source_id"] == sid)
    assert cand["method"] == "ocr" and cand["needs_review"] is True
    assert not has_trusted_text(cand)
    assert lib.provenance_receipt(CASE, cand) is None

    # Una sola llamada de Vision (sin retry innecesario por tildes) desbloquea el pasaje.
    verifier, calls = _fake_vision(tmp_path, lib, reading_override=vision_anchors)
    try:
        verified, = verifier.verify_candidates(CASE, [cand])
    finally:
        verifier.close()
    assert len(calls) == 1
    assert verified["method"] == "ocr"
    assert verified["needs_review"] is False
    assert verified["ocr_vision_verified"] is True
    assert is_verified_ocr(verified) and has_trusted_text(verified)
    assert text_trust_level(verified) == "ocr_vision_verified"

    # Procedencia automática emite recibo ocr-vision-v1 verificando SHA-256 del PDF en disco.
    receipt = lib.provenance_receipt(CASE, verified)
    assert receipt and receipt["method"] == "ocr-vision-v1" and receipt["origin"] == "archive"

    # Manipular texto o metadatos invalida tanto text_trust como provenance_receipt.
    for tampered in (
        dict(verified, quote=verified["quote"] + " extra"),
        dict(verified, line_end=99),
        dict(verified, needs_review=True),
        dict(verified, ocr_verification={**verified["ocr_verification"], "confidence": 0.5}),
        dict(verified, ocr_verification={**verified["ocr_verification"], "critical_check": "x"}),
    ):
        assert not is_vision_verified(tampered)
        assert lib.provenance_receipt(CASE, tampered) is None

    # evidence_partial acepta el soporte OCR verificado por Vision (mientras rechaza sin cotejo).
    req_item = {"id": "R1", "text": "¿Quién ejerce el cargo de Directora de Posgrados?"}
    request = {
        "id": "P1",
        "case_id": CASE,
        "allowed_collection_ids": [COL],
        "reference_date": "2024-06-01",
        "description": req_item["text"],
        "request_requirements": [req_item],
    }
    pending = [
        {
            "id": "check-1",
            "kind": "fact",
            "stage": "evidence",
            "basis": "content_gap",
            "blocks_approval": True,
            "description": "Confirmar continuidad en el cargo a la fecha.",
            "resolution": {"status": "open"},
        }
    ]
    base_finding = {
        "request_id": "P1",
        "status": "needs_evidence",
        "analysis_diagnostic": {"code": "validated"},
        "evidence_states": ["support_found", "confirmation_pending"],
        "citation_locations": [
            {
                "kind": "coverage",
                "aspect_index": 0,
                "citation_index": 0,
                "chunk_id": verified["chunk_id"],
                "source_id": verified["source_id"],
                "page": verified["page"],
                "chunk_line_start": verified["line_start"],
                "chunk_line_end": verified["line_end"],
                "passage_line_start": 1,
                "passage_line_end": len(verified["quote"].splitlines()),
            }
        ],
        "sufficiency": {
            "request_requirements": [req_item],
            "requirement_checks": [
                {"requirement_id": "R1", "status": "pending", "coverage_indexes": [0]}
            ],
            "coverage": [
                {
                    "use": "attributed_content",
                    "citations": [{"chunk_id": verified["chunk_id"], "quote": verified["quote"]}],
                    "application": {"status": "not_requested"},
                }
            ],
        },
    }
    # Sin verificación Vision: rechazado.
    unverified_finding = {
        **base_finding,
        "supports": [{**cand, "role": "historical_evidence"}],
    }
    assert evidence_partial(request, unverified_finding, pending) is None
    # Con verificación Vision: redacta borrador parcial citado conservando pendientes.
    partial = evidence_partial(
        request,
        {**base_finding, "supports": [{**verified, "role": "historical_evidence"}]},
        pending,
    )
    assert partial is not None
    assert len(partial["draft"]["paragraphs"]) == 1
    assert "0017" in partial["draft"]["paragraphs"][0]["text"]


def test_critical_semantic_changes_still_veto_vision(tmp_path: Path):
    ocr_text = "Si se solicita en 10 dias habiles, no procede cobro del 5 %."
    corpus_dir, lib, _, sid = _build_corpus_doc(
        tmp_path,
        pdf_pages=[""],
        extracted_pages=(ExtractedPage(1, "ocr", True, ocr_text),),
        extract_status="ready",
        text_origin="ocr",
        ocr_quality_tier="auto_tier_a",
    )
    with UnifiedRetriever(corpus_dir, use_vectors=False) as retriever:
        cand = next(
            c
            for c in retriever.retrieve(
                "solicita dias habiles cobro",
                case_id=CASE,
                allowed_collection_ids=[COL],
                use_ai_planner=False,
                use_ai_reranker=False,
            ).candidates
            if c["source_id"] == sid
        )
    for bad_reading in (
        "sí 10 días hábiles no 5 %",        # si vs sí
        "si 20 días hábiles no 5 %",        # cifra distinta
        "si 10 días calendario no 5 %",     # hábiles vs calendario
        "si 10 días hábiles 5 %",           # omite negación «no»
    ):
        verifier, _ = _fake_vision(tmp_path / hashlib.md5(bad_reading.encode()).hexdigest(), lib,
                                   reading_override=bad_reading)
        try:
            checked, = verifier.verify_candidates(CASE, [cand])
        finally:
            verifier.close()
        assert checked["needs_review"] is True
        assert checked["ocr_verification"]["verified"] is False


def test_partial_norm_and_document_review_only_work_with_apply_visual_verdict(tmp_path: Path):
    p1 = (
        "ACUERDO SUPERIOR 50 DE 2024\n"
        "Artículo 1. El plazo ordinario de matrícula es de 15 dias habiles.\n"
    )
    corpus_dir, lib, _, sid = _build_corpus_doc(
        tmp_path,
        pdf_pages=["", ""],
        extracted_pages=(
            ExtractedPage(1, "ocr", True, p1),
            ExtractedPage(2, "native", True, ""),
        ),
        extract_status="partial",
        text_origin="ocr",
        ocr_quality_tier="auto_tier_a",
        any_page_needs_review=True,
        lane="normative",
        family="norm",
        title="Acuerdo Superior 50 de 2024",
        build_norm=True,
    )
    with UnifiedRetriever(corpus_dir, use_vectors=False) as retriever:
        cands = retriever.retrieve(
            "Acuerdo Superior 50 artículo 1 plazo matrícula",
            case_id=CASE,
            allowed_collection_ids=[COL],
            use_ai_planner=False,
            use_ai_reranker=False,
        ).candidates
        norm_row = next(c for c in cands if c["source_id"] == sid)
        assessed, = assess_passages(
            retriever, [norm_row], case_id=CASE, allowed_collection_ids=[COL], input_sha=None
        )
    proof = assessed["retrieval_metadata"]["passage_confidence"]
    assert proof["document_partial"] is True
    assert proof["visual_scope_ok"] is True
    assert not diagnostic_eligible(assessed)

    verifier, calls = _fake_vision(
        tmp_path, lib, reading_override="50 2024 1 15 días hábiles"
    )
    try:
        verified, = verifier.verify_candidates(CASE, [assessed])
    finally:
        verifier.close()
    assert len(calls) == 1
    assert verified["needs_review"] is False
    assert verified["ocr_vision_verified"] is True
    assert verified["retrieval_metadata"]["passage_confidence"]["status"] == "vision_verified"
    assert verified["retrieval_metadata"]["passage_confidence"]["document_partial"] is True
    assert diagnostic_eligible(json.loads(json.dumps(verified)))


def test_apply_visual_verdict_clears_legacy_document_review_only_row(tmp_path: Path):
    p1 = (
        "ACUERDO SUPERIOR 51 DE 2024\n"
        "Artículo 1. Regla general de matrícula nativa sin errores.\n"
    )
    corpus_dir, _, _, sid = _build_corpus_doc(
        tmp_path,
        pdf_pages=[p1, ""],
        extracted_pages=(
            ExtractedPage(1, "native", False, p1),
            ExtractedPage(2, "ocr", True, "Página escaneada pendiente."),
        ),
        extract_status="partial",
        text_origin="native",
        ocr_quality_tier="native",
        any_page_needs_review=True,
        lane="normative",
        family="norm",
        title="Acuerdo Superior 51 de 2024",
        build_norm=True,
    )
    with UnifiedRetriever(corpus_dir, use_vectors=False) as retriever:
        cands = retriever.retrieve(
            "Acuerdo Superior 51 artículo 1 matrícula",
            case_id=CASE,
            allowed_collection_ids=[COL],
            use_ai_planner=False,
            use_ai_reranker=False,
        ).candidates
        norm_row = next(c for c in cands if c["source_id"] == sid)
        # Simula una fila legada con needs_review=True y status=document_review_only.
        legacy_row = {**norm_row, "needs_review": True}
        assessed, = assess_passages(
            retriever, [legacy_row], case_id=CASE, allowed_collection_ids=[COL], input_sha=None
        )
    assert assessed["retrieval_metadata"]["passage_confidence"]["status"] == "document_review_only"
    audit = {
        "source_id": assessed["source_id"],
        "document_id": assessed["document_id"],
        "version": assessed["version"],
        "sha256": assessed["sha256"],
        "extraction_revision": assessed["extraction_revision"],
        "page": assessed["page"],
        "chunk_id": assessed["chunk_id"],
        "line_start": assessed["line_start"],
        "line_end": assessed["line_end"],
        "method": "openai_vision",
        "source_method": assessed["method"],
        "quote_sha256": hashlib.sha256(assessed["quote"].encode("utf-8")).hexdigest(),
        "status": "verified",
        "critical_check": "matched",
        "confidence": 0.99,
        "mismatches": [],
        "parts_verified": 1,
        "parts_total": 1,
        "verified": True,
    }
    cleared = apply_visual_verdict(assessed, audit)
    assert cleared["needs_review"] is False
    assert cleared["ocr_vision_verified"] is True
    assert cleared["retrieval_metadata"]["passage_confidence"]["status"] == "document_review_only"
    assert diagnostic_eligible(cleared)
    from pqrs_claro.literal_ranges import materialize_with_trace, seal_ranges

    sealed = seal_ranges({1: cleared})
    answer = {
        "respuesta": "Regla [1].",
        "estado": "completa",
        "evidencia": [{"n": 1, "inicio": 1, "fin": 1}],
    }
    _, issues, _ = materialize_with_trace(answer, sealed)
    assert not issues


def test_prepare_for_reader_verifies_institutional_case_evidence_and_respects_max_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PQRS_CLARO_OCR_VISION_VERIFY", "1")
    monkeypatch.setenv("PQRS_CLARO_OCR_VISION_MAX_PAGES", "8")
    loaded = Settings.load()
    assert loaded.ocr_vision_verify is True
    assert loaded.ocr_vision_max_pages == 8

    monkeypatch.setenv("PQRS_CLARO_OCR_VISION_MAX_PAGES", "99")
    with pytest.raises(ValueError, match="1 y 24"):
        Settings.load()

    made = Mock()
    monkeypatch.setattr("pqrs_claro.ocr_vision_verifier.OcrVisionVerifier", made)
    svc = SimpleNamespace(
        assessor=None,
        library=None,
        settings=SimpleNamespace(
            ocr_vision_verify=True,
            ocr_vision_max_pages=8,
            api_key="fake",
            resolved_fast_model="test",
            data_dir=tmp_path,
            general_service_tier="default",
            auxiliary_reasoning_effort=None,
        ),
    )
    with reader_verifier(svc):
        pass
    assert made.call_args.kwargs["max_pages_per_request"] == 8

    # En flujo institucional (public=False), también coteja case_evidence escaneado.
    req = {"id": "P1", "case_id": CASE, "allowed_collection_ids": [COL]}
    scanned_case = {
        "source_id": "s1",
        "document_id": "s1",
        "version": 1,
        "sha256": "a" * 64,
        "chunk_id": "s1:1:1:2",
        "case_id": CASE,
        "collection_id": COL,
        "category": "case_evidence",
        "page": 1,
        "line_start": 1,
        "line_end": 2,
        "quote": "Anexo escaneado del expediente.",
        "extraction_revision": 1,
        "needs_review": True,
    }
    verifier = Mock()
    verifier.verify_candidates.return_value = [{**scanned_case, "needs_review": False}]
    out = prepare_for_reader(
        None, req, [scanned_case], verifier, lambda: None, case_id=CASE, public=False
    )
    assert out[0]["needs_review"] is False
    verifier.verify_candidates.assert_called_once_with(CASE, [scanned_case])
