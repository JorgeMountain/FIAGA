"""Auditoría offline con catálogos ficticios sin datos ni servicios externos."""

import json
import sqlite3
from contextlib import closing

import pytest

from scripts import audit_existing_links as links


@pytest.fixture
def corpus(tmp_path):
    docs = [(f"documento-{i}", "huella", 2024 if i < 32 else 2025, None, 1,
             "current", None, "documental") for i in range(33)]
    with closing(sqlite3.connect(tmp_path / "corpus_master.sqlite")) as db:
        db.executescript("""
            CREATE TABLE documents(doc_id TEXT PRIMARY KEY, sha256, year, doc_date, is_latest,
                                   catalog_validity, case_id, lane);
            CREATE TABLE dossiers(dossier_id);
            CREATE TABLE document_dossiers(dossier_id,doc_id,role_in_dossier);
            CREATE TABLE wave3_links(doc_id,sha256,kind,ref,role,trusted);
            INSERT INTO dossiers VALUES('expediente-a'),('expediente-b');
            INSERT INTO document_dossiers VALUES
                ('expediente-a','documento-0','minuta'),
                ('expediente-a','documento-1','soporte'),
                ('expediente-b','documento-0','minuta');
            INSERT INTO wave3_links VALUES
                ('documento-1','huella','secop_id','ref-interna','factura',1),
                ('documento-1','huella','contract_no','ref-interna','factura',1),
                ('documento-2','huella','project_code','ref-interna','minuta',0),
                ('documento-3','obsoleta','secop_id','ref-interna','minuta',1);
        """)
        db.executemany("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?)", docs)
        db.commit()
    stamp = links._stamp(tmp_path)
    with closing(sqlite3.connect(tmp_path / "document_links.sqlite")) as db:
        db.executescript("""
            CREATE TABLE meta(version,stamp);
            CREATE TABLE links(kind,ref,doc,sha,block,literal,PRIMARY KEY(kind,ref,doc));
        """)
        db.execute("INSERT INTO meta VALUES (?,?)", (links.document_links.VERSION, stamp))
        for kind, size in (("code", 33), ("act", 32)):
            db.executemany("INSERT INTO links(kind,ref,doc,sha) VALUES (?,?,?,?)", [
                (kind, "clave-privada", doc[0], doc[1]) for doc in docs[:size]
            ])
        db.commit()
    with closing(sqlite3.connect(tmp_path / "sap_links.sqlite")) as db:
        db.executescript("""
            CREATE TABLE meta(version,generation);
            CREATE TABLE evidence(id INTEGER PRIMARY KEY, doc, lane, review);
            CREATE TABLE links(evidence);
            INSERT INTO evidence VALUES (1,'documento-1','tabular',1);
            INSERT INTO links VALUES (1),(1),(9);
        """)
        db.execute("INSERT INTO meta VALUES (?,?)", (links.sap_index.VERSION, stamp))
        db.commit()
    return tmp_path


def test_exact_limit_aggregates_and_read_only(corpus):
    def snapshot():
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in corpus.iterdir()}

    before = snapshot()
    result = links.audit(corpus)
    assert snapshot() == before
    assert result["dossiers"] == {"total": 2, "multiple_documents": 1}
    assert result["wave3_links"]["multiple_kinds"] == 1
    assert result["sap"]["links"] == 3 and result["sap"]["orphans"] == 1
    docs = result["document_links"]
    assert docs["rows"] == 65 and docs["multiple_kinds"] == 32
    assert set(docs["hubs"]) == {"code"}
    with closing(sqlite3.connect(corpus / "document_links.sqlite")) as db:
        wanted = {(k, "clave-privada"): "explicit" for k in ("code", "act")}
        rows = list(links.document_links._read_links(db, wanted))
        assert len(rows) == 32 and all(row[0][0] == "act" for row in rows)
    hub = docs["totals"]
    assert hub["hubs"] == 1 and hub["rows"] == 33 and hub["dated"] == 0
    assert hub["year_groups_within_limit"] == 2
    assert hub["role_present"] == 2 and hub["role_groups_within_limit"] == 2
    for private in ("clave-privada", "documento-", "expediente-", "ref-interna", "huella"):
        assert private not in json.dumps(result)


def test_unknown_and_ambiguous_roles_remain_candidates(corpus):
    with closing(sqlite3.connect(corpus / "corpus_master.sqlite")) as db:
        db.execute("INSERT INTO document_dossiers VALUES ('expediente-b','documento-1','acta')")
        db.execute("UPDATE documents SET year=NULL WHERE doc_id!='documento-0'")
        db.commit()
    for name, col in [("document_links", "stamp"), ("sap_links", "generation")]:
        with closing(sqlite3.connect(corpus / (name + ".sqlite"))) as db:
            db.execute(f"UPDATE meta SET {col}=?", (links._stamp(corpus),))
            db.commit()
    hub = links.audit(corpus)["document_links"]["totals"]
    for key in ("role", "year"):
        assert hub[key + "_present"] == 1
        assert hub[key + "_groups_within_limit"] == 0  # 1 coincidencia y 32 desconocidos.


@pytest.mark.parametrize("name", ["document_links", "sap_links"])
def test_stale_metadata_fails_closed(corpus, name):
    with closing(sqlite3.connect(corpus / (name + ".sqlite"))) as db:
        db.execute("UPDATE meta SET version=-1")
        db.commit()
    with pytest.raises(ValueError, match="incompatibles"):
        links.audit(corpus)


def test_pending_writes_or_missing_file_are_not_ignored(corpus):
    (corpus / "corpus_master.sqlite-wal").write_bytes(b"pending")
    with pytest.raises(ValueError, match="pendientes"):
        links.audit(corpus)
    with pytest.raises(FileNotFoundError):
        links.audit(corpus / "missing")


def test_changed_generation_discarded(monkeypatch, corpus):
    real = links._hubs

    def changed(db):
        result = real(db)
        (corpus / "corpus_master.sqlite-journal").write_bytes(b"x")
        return result

    monkeypatch.setattr(links, "_hubs", changed)
    with pytest.raises(ValueError, match="pendientes"):
        links.audit(corpus)
