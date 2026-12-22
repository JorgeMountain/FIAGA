"""El ahorro de lecturas no puede reutilizar permisos, filas ni citas obsoletas."""

import shutil
import sqlite3
from contextlib import closing

from pqrs_claro.field_routing import suggested_rows
from pqrs_claro.unified_retriever import UnifiedRetriever, _stable_files
from tests.test_unified_local_retrieval import corpus as corpus  # noqa: F401


def test_ranked_ids_are_bounded_and_invalidated_on_write(tmp_path):
    master = tmp_path / "corpus_master.sqlite"
    text = tmp_path / "corpus_text.sqlite"
    master.touch()
    with closing(sqlite3.connect(text)) as db, UnifiedRetriever(tmp_path) as engine:
        db.execute("CREATE TABLE blocks(id INTEGER PRIMARY KEY)")
        db.execute("INSERT INTO blocks VALUES (1)")
        db.commit()
        stmt = "SELECT id FROM blocks WHERE id=?"
        stamp = _stable_files(master, text)
        assert stamp is not None
        calls = []
        db.set_trace_callback(calls.append)
        for _ in range(2):
            assert engine._ranked_ids(db, stamp, "a", stmt, [1]) == ((1,),)
        assert len(calls) == 1
        engine._ranked_ids(db, stamp, "b", stmt, [1])
        assert len(calls) == 2
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("DELETE FROM blocks")
        db.commit()
        assert _stable_files(master, text) is None
        assert not engine._ranked_ids(db, stamp, "a", stmt, [1])
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        epoch = _stable_files(master, text)
        assert epoch and epoch != stamp
        for i in range(80):
            assert not engine._ranked_ids(db, epoch, "a", stmt, [i])
        assert len(engine._fts_hits) == 64
    assert not engine._fts_hits


def test_repeated_queries_recheck_scope_and_sources(corpus, tmp_path):  # noqa: F811
    copy = tmp_path / "corpus"
    shutil.copytree(corpus, copy)
    options = dict(
        lanes=("documental",), allowed_collection_ids=["dependencias-ascon"],
        use_ai_planner=False, use_ai_reranker=False,
    )
    with UnifiedRetriever(copy, use_vectors=False) as engine:
        def run(**changes):
            return engine.retrieve("Informe avance proyecto", **(options | changes)).candidates

        original = run()
        assert original and engine._fts_hits
        assert run() == original
        assert not run(allowed_collection_ids=["normativa-z-p1"])
        sha = original[0]["sha256"]
        assert all(hit["sha256"] != sha for hit in run(input_sha=sha))
        with closing(sqlite3.connect(copy / "corpus_master.sqlite")) as db:
            db.execute("UPDATE document_locations SET is_active=0")
            db.commit()
            assert not run()


def test_routing_uses_current_authorization_hash_and_row_contents():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(
            """
            CREATE TABLE documents(doc_id,sha256,lane,sensitivity,extract_status);
            INSERT INTO documents VALUES('a','v1','tabular','control_matrix','ready');
            CREATE TABLE workbook_sheets(
                sheet_id,doc_id,sheet_name,columns_json,row_count,sheet_index
            );
            INSERT INTO workbook_sheets VALUES('s','a','Contratos','["Contratista","Valor"]',1,1);
            CREATE TABLE workbooks(doc_id,filename,sha256);
            INSERT INTO workbooks VALUES('a','Contratos.xlsx','v1');
            CREATE TABLE sheet_rows(sheet_id,excel_row_num,row_text,row_json);
            INSERT INTO sheet_rows VALUES('s',2,'Contratista de servicios y valor ejecutado','{}');
            """
        )
        query = "Listado de contratos de prestación de servicios con contratista y valor pagado"
        initial = suggested_rows(db, db, query, {"a"})
        assert ("s", 2) in initial
        assert initial == suggested_rows(db, db, query, {"a"})
        assert not suggested_rows(db, db, query, set())
        db.execute("UPDATE workbooks SET sha256='v2'")
        assert not suggested_rows(db, db, query, {"a"})
        db.execute("UPDATE documents SET sha256='v2'")
        db.execute("UPDATE sheet_rows SET row_text='-'")
        assert not suggested_rows(db, db, query, {"a"})
