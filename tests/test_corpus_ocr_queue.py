"""Cola de OCR del corpus. Los PDF y las dos bases se crean en directorios temporales."""

from __future__ import annotations

import json
from contextlib import closing, contextmanager
from pathlib import Path

import pymupdf
import pytest

from pqrs_claro import local_ocr
from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog, open_corpus_master
from pqrs_claro.corpus_text import (
    CorpusTextVerificationError,
    extract_corpus_text,
    main,
    open_corpus_text,
    run_ai_ocr_queue,
    verify_corpus_text,
)


def _pdf(path: Path, pages: list[str | None]):
    with pymupdf.open() as doc:
        for i, text in enumerate(pages):
            page = doc.new_page(width=180 + i, height=100)
            if text is not None:
                page.insert_text((5, 15), text, fontsize=7)
            if text is None or text == "Sello":
                pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 30), False)
                pix.clear_with(205)
                page.insert_image(pymupdf.Rect(5, 30, 25, 60), pixmap=pix)
        doc.save(path)


def _catalog(tmp_path: Path, *documents: list[str | None]) -> tuple[Path, Path]:
    folder = tmp_path / "escaneados"
    folder.mkdir()
    for i, pages in enumerate(documents):
        _pdf(folder / f"anexo{i}.pdf", pages)
    master, text = tmp_path / "master.sqlite", tmp_path / "text.sqlite"
    with CorpusCatalog(master) as catalog:
        ingest_local_folder(
            catalog,
            folder,
            root_id="scan_root",
            label="Normas escaneadas",
            collection_id="normativa-z-p1",
            sensitivity="public_norm",
            lane_hint="normative",
        )
    extract_corpus_text(master, text, workers=1)
    return master, text


def _pages(db: Path):
    with closing(open_corpus_text(db, readonly=True)) as conn:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT page_no, method, needs_review, literal_text "
                "FROM document_pages ORDER BY page_no"
            )
        ]


@pytest.mark.parametrize("bad", [None, 42, "", " \r\n", "…!!!", "[ILEGIBLE]", "[PÁGINA EN BLANCO]"])
def test_no_searchable_text_stays_pending_without_fts_or_false_tier(tmp_path, bad):
    master, text = _catalog(tmp_path, [None])
    result = run_ai_ocr_queue(master, text, ocr_fn=lambda _: bad)
    assert result["needs_ocr"] == result["pages_failed"] == 1
    assert result["ready"] == result["pages_ocr"] == 0
    with closing(open_corpus_master(master, readonly=True)) as conn:
        assert tuple(
            conn.execute(
                "SELECT extract_status, ocr_quality_tier, needs_review, error_code FROM documents"
            ).fetchone()
        ) == ("needs_ocr", "needs_ocr", 1, "ocr_no_text")
    report = verify_corpus_text(master, text)
    assert report["docs_indexed"] == report["pages_indexed"] == report["blocks_indexed"] == 0


def test_empty_first_batch_does_not_starve_following_pages_or_repeat_success(tmp_path):
    master, text = _catalog(tmp_path, [None, None, None])
    calls = []

    def reader(png):
        calls.append(pymupdf.Pixmap(png).width)
        if len(calls) == 1:
            raise RuntimeError("Fallo temporal con datos privados del proveedor")
        return f"Página de prueba {calls[-1]}"

    for status in ("needs_ocr", "partial", "partial", "ready"):
        result = run_ai_ocr_queue(master, text, ocr_fn=reader, max_pages_per_doc=1, dpi=72)
        assert result[status] == result["processed"] == 1
        assert result["pages_ocr"] + result["pages_failed"] == 1
        if status == "partial":
            with closing(open_corpus_text(text, readonly=True)) as conn:
                meta = conn.execute("SELECT ocr_quality_tier FROM document_text_meta").fetchone()
                assert meta[0] == "needs_ocr"
                assert not conn.execute("SELECT 1 FROM blocks_fts WHERE page_no = 1").fetchone()
    assert calls == [180, 181, 182, 180]
    assert _pages(text) == [(n, "ocr", 1, f"Página de prueba {179 + n}") for n in (1, 2, 3)]
    with closing(open_corpus_master(master, readonly=True)) as conn:
        assert tuple(
            conn.execute(
                "SELECT extract_status, ocr_quality_tier, needs_review, error_code FROM documents"
            ).fetchone()
        ) == ("ready", "auto_tier_c", 1, None)
    assert verify_corpus_text(master, text)["literal_blocks_verified"] == 3
    assert run_ai_ocr_queue(master, text, ocr_fn=reader)["processed"] == 0


def test_mixed_preserves_native_text_and_retries_only_the_failed_page(tmp_path):
    master, text = _catalog(tmp_path, ["Texto nativo del documento", None, "Sello"])
    first, _, third = _pages(text)
    assert first[1:3] == ("native", 0)
    answers = iter(["[ILEGIBLE]", "Sello\r\nValidación del anexo"])
    result = run_ai_ocr_queue(master, text, ocr_fn=lambda _: next(answers))
    assert result["partial"] == result["pages_ocr"] == result["pages_failed"] == 1
    expected_third = (3, "ocr", 1, third[-1] + "\n\nValidación del anexo")
    assert _pages(text) == [first, (2, "native", 1, ""), expected_third]
    result = run_ai_ocr_queue(master, text, ocr_fn=lambda _: "Copia\r\nde la solicitud")
    assert result["ready"] == result["pages_ocr"] == 1
    assert _pages(text) == [first, (2, "ocr", 1, "Copia\nde la solicitud"), expected_third]
    assert verify_corpus_text(master, text)["literal_blocks_verified"] == 3


def test_failed_document_does_not_block_rest_of_queue(tmp_path):
    master, text = _catalog(tmp_path, [None], [None, None])
    failed = run_ai_ocr_queue(master, text, ocr_fn=lambda _: "", limit=1)
    assert failed["pages_failed"] == failed["needs_ocr"] == 1
    good = "El reglamento establece el plazo de entrega para la solicitud. " * 10
    resumed = run_ai_ocr_queue(master, text, ocr_fn=lambda _: good, limit=1)
    assert resumed["ready"] == 1 and resumed["pages_ocr"] == 2
    with closing(open_corpus_text(text, readonly=True)) as conn:
        assert conn.execute("SELECT ocr_quality_tier FROM document_text_meta").fetchone()[0] == (
            "auto_tier_a"
        )


def test_never_reads_restricted_documents_or_sends_changed_bytes(tmp_path):
    master, text = _catalog(tmp_path, [None], [None, None])
    with closing(open_corpus_master(master)) as conn:
        conn.execute("UPDATE documents SET sensitivity='restricted_pii' WHERE title='anexo1'")
        conn.commit()
    _pdf(tmp_path / "escaneados" / "anexo0.pdf", ["Archivo modificado después del catálogo"])
    result = run_ai_ocr_queue(master, text, ocr_fn=lambda _: pytest.fail("OCR no autorizado"))
    assert result["error"] == result["processed"] == 1
    assert verify_corpus_text(master, text)["docs_indexed"] == 0


def test_verify_and_repair_empty_legacy_ocr_without_replacing_good_pages(tmp_path):
    master, text = _catalog(tmp_path, [None, None])
    run_ai_ocr_queue(master, text, ocr_fn=lambda _: "Lectura original")
    with closing(open_corpus_text(text)) as conn:
        conn.execute("UPDATE document_pages SET literal_text = '[ILEGIBLE]' WHERE page_no = 2")
        conn.commit()
    with pytest.raises(CorpusTextVerificationError, match="ocr --retry-empty"):
        verify_corpus_text(master, text)
    assert run_ai_ocr_queue(master, text, ocr_fn=lambda _: "Otra")["processed"] == 0
    stats = run_ai_ocr_queue(master, text, ocr_fn=lambda _: "Segunda lectura", retry_empty=True)
    assert stats["ready"] == stats["pages_ocr"] == 1
    assert _pages(text) == [
        (1, "ocr", 1, "Lectura original"),
        (2, "ocr", 1, "Segunda lectura"),
    ]
    assert verify_corpus_text(master, text)["literal_blocks_verified"] == 2
    assert run_ai_ocr_queue(master, text, ocr_fn=lambda _: "", retry_empty=True)["processed"] == 0


@pytest.mark.parametrize("status", ["ready", "partial"])
def test_unreadable_legacy_artifacts_do_not_survive_in_fts(tmp_path, status):
    master, text = _catalog(tmp_path, [None])
    run_ai_ocr_queue(master, text, ocr_fn=lambda _: "Contenido obsoleto")
    with closing(open_corpus_master(master)) as conn:
        conn.execute("UPDATE documents SET extract_status = ?", (status,))
        conn.commit()
    with closing(open_corpus_text(text)) as conn:
        conn.execute("UPDATE document_pages SET literal_text = ''")
        conn.commit()
    result = run_ai_ocr_queue(master, text, ocr_fn=lambda _: None, retry_empty=status == "ready")
    assert result["needs_ocr"] == result["pages_failed"] == 1
    report = verify_corpus_text(master, text)
    assert report["docs_indexed"] == report["pages_indexed"] == report["blocks_indexed"] == 0


@pytest.mark.parametrize("keep_valid", [True, False])
def test_unavailable_original_cannot_keep_invalid_legacy_ocr_ready(tmp_path, keep_valid):
    master, text = _catalog(tmp_path, [None, None])
    run_ai_ocr_queue(master, text, ocr_fn=lambda _: "Lectura conservada")
    with closing(open_corpus_text(text)) as conn:
        conn.execute(
            "UPDATE document_pages SET literal_text = '[SIN TEXTO]' WHERE page_no >= ?",
            (2 if keep_valid else 1,),
        )
        conn.commit()
    source = tmp_path / "escaneados" / "anexo0.pdf"
    original = source.read_bytes()
    if keep_valid:
        source.write_bytes(b"PDF diferente")
    else:
        source.unlink()
    result = run_ai_ocr_queue(
        master, text, ocr_fn=lambda _: pytest.fail("No debe transcribir"), retry_empty=True
    )
    assert result["error"] == 1 and result["ready"] == 0
    with closing(open_corpus_master(master, readonly=True)) as conn:
        status, error = conn.execute("SELECT extract_status, error_code FROM documents").fetchone()
        assert status == ("partial" if keep_valid else "needs_ocr")
        assert error == "ocr_source_error"
    report = verify_corpus_text(master, text)
    assert report["blocks_indexed"] == report["docs_indexed"] == int(keep_valid)
    source.write_bytes(original)
    result = run_ai_ocr_queue(master, text, ocr_fn=lambda _: "Texto recuperado")
    assert result["ready"] == 1 and result["pages_ocr"] == (1 if keep_valid else 2)
    if keep_valid:
        assert _pages(text)[0][-1] == "Lectura conservada"


@pytest.mark.parametrize("engine", [None, "paddle"])
def test_local_ocr_command_selects_engine_and_respects_limits(
    tmp_path, monkeypatch, capsys, engine
):
    master, text = _catalog(tmp_path, [None, None])
    calls = []

    @contextmanager
    def provider(name):
        calls.append(name)
        yield lambda _: "Lectura local"
        calls.append("closed")

    monkeypatch.setattr(local_ocr, "create_local_ocr", provider)
    args = ["--master-db", str(master), "--text-db", str(text), "ocr", "--max-pages-per-doc", "1"]
    if engine:
        args.extend(["--engine", engine])
    assert main([*args, "--collection", "otra"]) == 0
    assert json.loads(capsys.readouterr().out)["processed"] == 0
    assert main([*args, "--collection", "normativa-z-p1"]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["partial"] == stats["pages_ocr"] == 1
    assert calls == [engine or "indra", "closed"] * 2


def _pdf_with_white_pages(path: Path, specs: list[str]) -> None:
    """Crea un PDF con páginas 'scan' (imagen gris), 'blank' (imagen blanca) o texto nativo."""
    with pymupdf.open() as doc:
        for i, spec in enumerate(specs):
            page = doc.new_page(width=180 + i, height=100)
            if spec == "scan":
                pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 30), False)
                pix.clear_with(205)
                page.insert_image(pymupdf.Rect(5, 30, 25, 60), pixmap=pix)
            elif spec == "blank":
                pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 30), False)
                pix.clear_with(255)
                page.insert_image(pymupdf.Rect(5, 30, 25, 60), pixmap=pix)
            else:
                page.insert_text((5, 15), spec, fontsize=7)
        doc.save(path)


def test_blank_white_duplex_page_does_not_block_ready_or_call_ocr(tmp_path):
    folder = tmp_path / "duplex"
    folder.mkdir()
    _pdf_with_white_pages(folder / "acuerdo_duplex.pdf", ["scan", "blank", "scan"])
    _pdf_with_white_pages(folder / "todo_blanco.pdf", ["blank"])
    _pdf_with_white_pages(
        folder / "nativo_con_blanco.pdf",
        ["Resolución administrativa vigente con texto nativo suficiente.", "blank"],
    )
    master, text = tmp_path / "master.sqlite", tmp_path / "text.sqlite"
    with CorpusCatalog(master) as catalog:
        ingest_local_folder(
            catalog,
            folder,
            root_id="scan_root",
            label="Normas",
            collection_id="normativa-z-p1",
            sensitivity="public_norm",
            lane_hint="normative",
        )
    extract_corpus_text(master, text, workers=1)

    calls = []

    def reader(png):
        calls.append(pymupdf.Pixmap(png).width)
        return f"Artículo {len(calls)} del acuerdo vigente para la facultad."

    res = run_ai_ocr_queue(master, text, ocr_fn=reader, limit=10, dpi=72)
    assert res["ready"] == 2
    assert res["needs_ocr"] == 1
    assert res["pages_ocr"] == 2
    assert res["pages_blank"] == 3
    assert res["pages_failed"] == 0
    assert calls == [180, 182]

    with closing(open_corpus_master(master, readonly=True)) as conn:
        rows = {
            r["title"]: (
                r["extract_status"],
                r["text_origin"],
                r["ocr_quality_tier"],
                r["needs_review"],
            )
            for r in conn.execute(
                "SELECT title, extract_status, text_origin, ocr_quality_tier, needs_review "
                "FROM documents"
            )
        }
    assert rows["acuerdo_duplex"][0:2] == ("ready", "ocr")
    assert rows["acuerdo_duplex"][3] == 1
    assert rows["nativo_con_blanco"] == ("ready", "native", "native", 0)
    assert rows["todo_blanco"][0] == "needs_ocr"
    assert verify_corpus_text(master, text)["docs_indexed"] == 2

