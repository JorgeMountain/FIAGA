"""El piloto debe poder reconstruirse sin consultar el buscador ni sus resultados."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from scripts import prepare_real_retrieval_pilot as pilot
from scripts.retrieval_rubric import validate_split


def test_extracts_question_with_verbatim_page_boundaries():
    (question,) = pilot._points(
        [(1, "Introducción\n 11. ¿Cuál es"), (2, "el valor?\n12. Otra")], [11]
    )
    assert question["description"] == "¿Cuál es el valor?"
    assert question["source_refs"] == [
        {"page": 1, "line_start": 2, "line_end": 2, "quote": " 11. ¿Cuál es"},
        {"page": 2, "line_start": 1, "line_end": 1, "quote": "el valor?"},
    ]


@pytest.mark.parametrize(
    "text",
    ["11. Falta el final", "11. Dos\n11. puntos\n12. Otro", "11. Uno\nBLOQUE C\n12. Otro"],
)
def test_refuses_ambiguous_point(text):
    with pytest.raises(ValueError, match="punto 11"):
        pilot._points([(1, text)], [11])


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    monkeypatch.setattr(pilot, "FIELDS", {11: [(1, 2, "Anexo: SI")]})
    monkeypatch.setattr(pilot, "MATRICES", ["matrix"])
    root = tmp_path / "corpus"
    root.mkdir()
    with closing(sqlite3.connect(root / "corpus_master.sqlite")) as db:
        db.executescript("""
            CREATE TABLE collections(collection_id, enabled_by_default, default_sensitivity);
            CREATE TABLE documents(doc_id, sha256, is_latest, extract_status, needs_review,
                                   case_id, lane, sensitivity);
            CREATE TABLE document_locations(doc_id, root_id, logical_path, collection_id,
                                            is_active, storage_path);
            CREATE TABLE storage_roots(root_id, base_path);
        """)
        db.executemany(
            "INSERT INTO collections VALUES(?,1,?)",
            [
                (pilot.COLLECTION, "public"),
                ("dependencias-apoyo-varios", "public"),
                ("private", "case_private"),
            ],
        )
        db.execute("INSERT INTO storage_roots VALUES(1,?)", (str(root),))
        for sid, logical_path in (("original", pilot.ORIGINAL), ("matrix", "matrix")):
            content = sid.encode()
            (root / sid).write_bytes(content)
            sha = hashlib.sha256(content).hexdigest()
            db.execute(
                "INSERT INTO documents VALUES(?,?,1,'ready',0,NULL,'unified','public')",
                (sid, sha),
            )
            db.execute(
                "INSERT INTO document_locations VALUES(?,1,?,?,1,?)",
                (sid, logical_path, pilot.COLLECTION, sid),
            )
        db.commit()
    with closing(sqlite3.connect(root / "corpus_text.sqlite")) as db:
        db.execute("CREATE TABLE document_pages(doc_id,page_no,literal_text,needs_review,method)")
        db.executemany(
            "INSERT INTO document_pages VALUES('original',?,?,0,'native')",
            [(i, "11. ¿Hay anexo?\n12. Otra" if i == 1 else "") for i in range(1, 19)],
        )
        db.commit()
    with closing(sqlite3.connect(root / "tabular_store.sqlite")) as db:
        db.executescript("""
            CREATE TABLE workbooks(doc_id,sha256);
            CREATE TABLE workbook_sheets(doc_id,sheet_id,sheet_name,sheet_index,columns_json);
            CREATE TABLE sheet_rows(sheet_id,row_text,row_json);
            INSERT INTO workbook_sheets VALUES('matrix',1,'Anexos',2,'["Anexo"]');
            INSERT INTO sheet_rows VALUES(1,'Anexo: SIN DATOS','{"Anexo":"SIN DATOS"}');
            INSERT INTO sheet_rows VALUES(1,'Anexo: SI','{"Anexo":"SI"}');
        """)
        db.execute("INSERT INTO workbooks VALUES('matrix',?)", (sha,))
        db.commit()
    return root


def test_partial_manifest_keeps_original_separate_and_no_overwrite(corpus, tmp_path):
    out = tmp_path / "out"
    manifest = pilot.prepare(corpus, out)
    validate_split(manifest["cases"])
    (entry,) = manifest["cases"]
    assert entry["split"] == "development"
    assert json.loads((out / entry["scope"]).read_text()) == [pilot.COLLECTION]
    reference = json.loads((out / entry["reference"]).read_text(encoding="utf-8"))
    assert reference["insufficient"] == ["P11"]
    (check,) = reference["checks"]
    assert check["accepted_source_ids"] == ["matrix"]
    assert check["page"] == 2 and check["eligible_rows"] == 1
    with pytest.raises(FileExistsError):
        pilot.prepare(corpus, out)
    with pytest.raises(ValueError, match="independiente"):
        pilot.prepare(corpus, corpus / "out")


def test_updated_matrix_and_wrong_sheet_or_value_fail_closed(corpus, tmp_path):
    with closing(sqlite3.connect(corpus / "tabular_store.sqlite")) as db:
        source = ("matrix", hashlib.sha256(b"matrix").hexdigest())
        with pytest.raises(ValueError, match="hoja"):
            pilot._check(db, source, 1, "Anexo: SI")
        with pytest.raises(ValueError, match="fila"):
            pilot._check(db, source, 2, "Anexo: NO")
    (corpus / "matrix").write_text("Otra versión", encoding="utf-8")
    with pytest.raises(ValueError, match="huella"):
        pilot.prepare(corpus, tmp_path / "out")
