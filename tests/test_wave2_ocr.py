"""Contratos del procesamiento aislado y reanudable, sin ejecutar modelos de OCR."""

import hashlib
import sqlite3
from contextlib import closing, nullcontext

import pymupdf
import pytest

from pqrs_claro.wave2_ocr import (
    ARCHIVE,
    COLLECTIONS,
    _queue,
    _read,
    _render,
    iter_outcomes,
    retry_ink,
    run,
    status,
)


@pytest.fixture
def snapshot(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    output = tmp_path / "ocr"
    with pymupdf.open() as pdf:
        for n in range(4):
            page = pdf.new_page(width=200, height=200)
            if n != 3:
                page.draw_rect((60, 60, 130, 130), fill=(0, 0, 0))
        pdf.save(root / "fixture.pdf")
    sha = hashlib.sha256((root / "fixture.pdf").read_bytes()).hexdigest()
    with closing(sqlite3.connect(root / "corpus_master.sqlite")) as db:
        db.executescript("""
        CREATE TABLE documents(doc_id,sha256,bytes,title,lane,ext,is_latest,catalog_validity,
                               sensitivity,extract_status,needs_review,error_code);
        CREATE TABLE document_locations(doc_id,collection_id,root_id,loc_id,storage_path,
                                        original_filename,is_active,sensitivity_override);
        CREATE TABLE collections(collection_id,default_sensitivity);
        CREATE TABLE storage_roots(root_id,base_path);
        """)
        db.execute("INSERT INTO storage_roots VALUES(1,?)", (str(root),))
        for c in (*COLLECTIONS, *ARCHIVE):
            db.execute("INSERT INTO collections VALUES(?,'public')", (c,))
        for i, (group, name) in enumerate(
            [
                (COLLECTIONS[0], "first"),
                (COLLECTIONS[1], "pilot"),
                (ARCHIVE[1], "Otro"),
                (ARCHIVE[1], "Contrato"),
                (ARCHIVE[1], "Pago"),
                (ARCHIVE[1], "Liquidación"),
                (ARCHIVE[0], "Oficio"),
                (COLLECTIONS[0], "Privado"),
            ]
        ):
            db.execute(
                """INSERT INTO documents VALUES(?,?,?,?,?,'.pdf',1,'current',
                       'public','partial',1,NULL)""",
                (name, sha, i, name, "normative" if name == "pilot" else "documental"),
            )
            db.execute(
                "INSERT INTO document_locations VALUES(?,?,1,?,'fixture.pdf','f.pdf',1,?)",
                (name, group, i, "restricted_pii" if name == "Privado" else "public"),
            )
        db.commit()
    with closing(sqlite3.connect(root / "corpus_text.sqlite")) as db:
        db.executescript("""
        CREATE TABLE document_pages(doc_id,page_no,method,needs_review,literal_text);
        INSERT INTO document_pages VALUES('pilot',1,'native',0,'Preservar literal');
        INSERT INTO document_pages VALUES('pilot',2,'native',1,'Original breve');
        """)
        db.commit()
    return root, output


def test_mixed_pdf_preserves_native_and_resumes_without_duplicate_reads(snapshot):
    root, out = snapshot
    reads = []

    def factory(model, threads):
        def read(png):
            reads.append(len(png))
            return "Transcripción de prueba"

        return nullcontext(read)

    before = {p: hashlib.sha256(p.read_bytes()).digest() for p in root.iterdir()}
    kwargs = dict(corpus_dir=root, workers=1, reader_factory=factory)
    run(out, ["pilot"], limit=1, **kwargs)
    (result,) = iter_outcomes(out, pilot_only=True)
    assert result.doc_id == "pilot" and result.status == "ready"
    assert [p.method for p in result.pages] == ["native", "ocr", "ocr", "native"]
    assert result.pages[1].literal_text.startswith("Original breve")
    assert all(p.needs_review for p in result.pages if p.method == "ocr")
    assert len(reads) == 2
    run(out, ["pilot"], **kwargs)
    assert len(reads) == 5
    assert [r.doc_id for r in iter_outcomes(out)] == ["pilot", "first"]
    run(out, ["pilot"], **kwargs)
    assert len(reads) == 5
    assert all(hashlib.sha256(p.read_bytes()).digest() == digest for p, digest in before.items())


def test_archive_order_and_no_foreign_collections(snapshot):
    root, _ = snapshot
    with closing(_read(root / "corpus_master.sqlite")) as master:
        assert [r["doc_id"] for r in _queue(master, ARCHIVE, {})] == [
            "Oficio",
            "Liquidación",
            "Pago",
            "Contrato",
            "Otro",
        ]


@pytest.mark.parametrize(
    ("priority", "limit", "expected"),
    [
        (["pilot", "first"], 1, ["pilot"]),
        (["pilot"], None, ["pilot"]),
        (["absent", "first"], 1, []),
        (["Privado", "first"], 1, []),
        (["pilot", "pilot", "first"], 2, ["pilot"]),
        (["first"], 0, []),
        ([], None, []),
    ],
)
def test_priority_only_resume_preserves_the_original_cut(snapshot, priority, limit, expected):
    root, out = snapshot
    options = dict(
        priority=priority,
        priority_only=True,
        limit=limit,
        workers=1,
        corpus_dir=root,
    )
    run(out, reader_factory=lambda *_: nullcontext(lambda png: "Lectura válida"), **options)
    run(out, reader_factory=lambda *_: pytest.fail("No debe ampliar el lote"), **options)
    assert [r.doc_id for r in iter_outcomes(out)] == expected


def test_priority_only_applies_to_retries_too(snapshot):
    root, out = snapshot
    options = dict(
        corpus_dir=root,
        reader_factory=lambda *_: nullcontext(lambda png: "texto recuperado"),
        priority=["pilot", "first"],
        priority_only=True,
        limit=1,
    )
    run(out, workers=1, corpus_dir=root, reader_factory=lambda *_: nullcontext(lambda png: ""))
    assert retry_ink(out, **options) == {"ocr": 2}
    assert not retry_ink(out, **options)
    with closing(sqlite3.connect(out / "results.sqlite")) as db:
        assert db.execute("SELECT DISTINCT doc_id FROM retry_log").fetchall() == [("pilot",)]


def test_priority_only_requires_an_explicit_list(snapshot):
    root, out = snapshot
    with pytest.raises(ValueError, match="lista de prioridad"):
        run(out, corpus_dir=root, priority_only=True)
    assert not out.exists()


def test_failed_pages_retry_once_and_low_ink_is_not_certified_blank(snapshot, monkeypatch):
    root, out = snapshot

    def fail(png):
        raise ValueError("sin texto")

    run(
        out,
        ["pilot"],
        workers=1,
        limit=1,
        corpus_dir=root,
        reader_factory=lambda *_: nullcontext(fail),
    )
    (result,) = iter_outcomes(out)
    assert result.status == "partial"
    densities = iter([0.002, 0.00003])
    monkeypatch.setattr("pqrs_claro.wave2_ocr._ink", lambda *_: next(densities))
    options = dict(
        corpus_dir=root, reader_factory=lambda *_: nullcontext(lambda png: "Segunda lectura")
    )
    assert retry_ink(out, **options) == {"ocr": 1, "low_ink": 1}
    assert not retry_ink(out, **options)
    counts = status(out)
    assert counts["documents"] == 1
    assert counts["pages"] == {"ocr": 1, "blank": 1, "failed": 1}
    assert counts["retries"] == {"ocr": 1, "low_ink": 1}
    (result,) = iter_outcomes(out)
    assert result.status == "partial" and result.error_code == "ocr_no_text"
    assert result.pages[1].literal_text.endswith("Segunda lectura")
    assert result.pages[2].needs_review and not result.pages[2].literal_text


def test_modified_source_is_not_importable(snapshot):
    root, out = snapshot
    (root / "fixture.pdf").write_bytes(b"otro")
    run(out, workers=1, corpus_dir=root, reader_factory=lambda *_: nullcontext(None))
    assert not list(iter_outcomes(out))
    with closing(sqlite3.connect(out / "results.sqlite")) as db:
        assert db.execute("SELECT count(*) FROM outcomes WHERE status='error'").fetchone()[0] == 2


def test_png_fast_path_is_pixel_identical():
    import cv2
    import numpy as np

    with pymupdf.open() as pdf:
        page = pdf.new_page(width=224, height=200)
        page.draw_rect((0, 0, 39, 112), fill=(1, 0.8, 0.3))
        page.insert_text((20, 55), "Acta de ejemplo", color=(0.05, 0.1, 0.4))
        old = page.get_pixmap(matrix=pymupdf.Matrix(160 / 72, 160 / 72), alpha=False).tobytes("png")
        new = _render(pdf, 1, 160, "")
        for flag in (cv2.IMREAD_GRAYSCALE, cv2.IMREAD_COLOR):
            expected = cv2.imdecode(np.frombuffer(old, dtype=np.uint8), flag)
            actual = cv2.imdecode(np.frombuffer(new, dtype=np.uint8), flag)
            assert np.array_equal(expected, actual)


def test_second_coordinator_does_not_repeat_active_jobs(snapshot):
    root, out = snapshot
    out.mkdir()
    with closing(sqlite3.connect(out / "queue.lock")) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        with pytest.raises(RuntimeError, match="coordinador"):
            run(out, corpus_dir=root, reader_factory=lambda *_: pytest.fail("No abrir lector"))
