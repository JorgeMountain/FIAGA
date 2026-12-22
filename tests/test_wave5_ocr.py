"""Datos inventados para OCR y rescate OOXML sin dependencia de modelos ni PostgreSQL."""

import hashlib
import io
import time
import zipfile

import pymupdf
import pytest

from scripts import wave5_ocr as w


def sid(n):
    return hashlib.sha256(str(n).encode()).hexdigest()


def data(n, family="contrato"):
    return (f"{n}.pdf", "pdf", 100, family, 80, "")


def test_sha_and_root_checked_before_use(tmp_path):
    archive = tmp_path / "arc"
    folder = archive / "sin_prioridad"
    folder.mkdir(parents=True)
    f = folder / (sid(1) + ".pdf")
    f.write_bytes(b"1")
    assert w.content((f, "pdf", 1), sid(1), archive) == b"1"
    f.write_bytes(b"2")
    with pytest.raises(ValueError, match="huella"):
        w.content((f, "pdf", 1), sid(1), archive)
    outside = tmp_path / f.name
    outside.write_bytes(b"1")
    with pytest.raises(ValueError, match="Identidad"):
        w.content((outside, "pdf", 1), sid(1), archive)


def test_repair_only_broken_container_with_complete_body():
    buf = io.BytesIO()
    xml = b"""<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
       <w:body><w:p><w:r><w:t>Convenio de prueba</w:t></w:r></w:p></w:body>
       </w:document>"""
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", xml)
    package = buf.getvalue()
    assert w.repair(package) == ("contenedor_valido", None)
    broken = package.split(b"PK\x01\x02")[0]
    status, pages = w.repair(broken)
    assert status == "recuperado"
    assert pages[0]["literal_text"] == "Convenio de prueba" and pages[0]["needs_review"]
    assert w.repair(broken[:-2]) == ("no_verificado", None)
    assert w.repair(b"\xd0\xcf\x11\xe0") == ("conversion", None)


def test_grayscale_keeps_text_and_skips_blank_pages():
    with pymupdf.open() as doc:
        doc.new_page().insert_text((20, 40), "Texto para validacion")
        doc.new_page()
        assert w.grayscale(doc, 2) is None
        rendered = pymupdf.Pixmap(w.grayscale(doc, 1))
        assert rendered.n == 1 and not rendered.is_unicolor
        assert max(rendered.width, rendered.height) <= 3200


def test_mixed_native_pages_are_not_processed():
    with pymupdf.open() as doc:
        doc.new_page().insert_text((48, 48), "Pagina nativa del convenio con texto suficiente")
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 6, 6), 0)
        pix.clear_with(110)
        doc.new_page().insert_image(pymupdf.Rect(0, 0, 30, 30), pixmap=pix)
        binary = doc.tobytes()
    assert w.inspect_pdf(binary, 1) == ("long", None)
    status, plan = w.inspect_pdf(binary, 2)
    assert status == "mixed" and plan["required_pages"] == [2] and plan["good_pages"] == 1


def test_detection_restarts_at_checkpoint(monkeypatch, tmp_path):
    files = {sid(1): data(1), sid(2): data(2)}
    seen = []

    def get(row, sha):
        seen.append(sha)
        return b"binary"

    def plan(_, limit):
        if len(seen) == 1:
            (tmp_path / "STOP-ocr").touch()
        return "scan", dict(required_pages=[1], good_pages=0, total_pages=1, error=False)

    monkeypatch.setattr(w, "content", get)
    monkeypatch.setattr(w, "inspect_pdf", plan)
    result = w.detect(files, tmp_path)
    assert result["inspected"] == 1
    (tmp_path / "STOP-ocr").rename(tmp_path / "retired")
    result = w.detect(files, tmp_path)
    assert result["inspected"] == 2 and len(set(seen)) == 2 and len(seen) == 2
    assert len(list(w.jobs(tmp_path, files, time.monotonic() + 1))) == 2


def test_short_documents_first_and_done_documents_not_repeated(tmp_path):
    files = {sid(1): data(1, "convenio"), sid(2): data(2), sid(3): data(3, "acta")}
    plans = tmp_path / "ocr-plans"
    plans.mkdir()
    out = tmp_path / "ocr"
    out.mkdir()
    for n, pages in [(1, 8), (2, 1), (3, 1)]:
        record = {"good_pages": 0, "required_pages": list(range(1, pages + 1))}
        w.save(plans / f"part-{n:05d}.json", {"queue": {sid(n): record}})
    w.save(plans / "done.json", {})
    w.save(out / (sid(3) + ".json"), {})
    order = [s for s, q in w.jobs(tmp_path, files, time.monotonic() + 1)]
    assert order == [sid(2), sid(1)]
    with pytest.raises(ValueError):
        w.transcribe(files, tmp_path, workers=4)


def test_missing_page_and_unmarked_transcription_rejected():
    row = dict(
        sha256=sid(1),
        error=False,
        total_pages=2,
        required_pages=[1, 2],
        blank_pages=[],
        failed_pages=[2],
        pages=[dict(page_no=1, method="ocr", needs_review=True, literal_text="Prueba")],
    )
    w.validate_result(row, sid(1))
    with pytest.raises(ValueError):
        w.validate_result({**row, "failed_pages": []}, sid(1))
    row["pages"][0]["needs_review"] = False
    with pytest.raises(ValueError):
        w.validate_result(row, sid(1))
