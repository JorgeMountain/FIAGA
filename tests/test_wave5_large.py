import sqlite3

from pqrs_claro.archive_hints import LARGE_BOOKS, NAME, lookup
from pqrs_claro.corpus_vectors import _stamp


def test_supplement_is_counted_once_and_never_escapes_scope(tmp_path):
    stamp = _stamp(tmp_path)
    with sqlite3.connect(tmp_path / NAME) as db:
        db.executescript("""
        CREATE TABLE meta(stamp TEXT);
        CREATE TABLE locators(kind TEXT,value TEXT,sha256 TEXT,derivative TEXT,origin TEXT);
        """)
        db.execute("INSERT INTO meta VALUES(?)", (stamp,))
    with sqlite3.connect(tmp_path / LARGE_BOOKS) as db:
        db.executescript("""
        CREATE TABLE meta(stamp TEXT);
        CREATE TABLE books(sha256 TEXT,derivative TEXT);
        INSERT INTO books VALUES ('origin','partial');
        CREATE TABLE locators(kind TEXT,value TEXT,sha256 TEXT,sheet INTEGER,rownum INTEGER);
        INSERT INTO locators VALUES ('receipt','123456','origin',1,26003);
        INSERT INTO locators VALUES ('payment_doc','123456','origin',1,26003);
        INSERT INTO locators VALUES ('payment_doc','123456','origin',2,26003);
        """)
        db.execute("INSERT INTO meta VALUES(?)", (stamp,))
    scope = ["archivo-z-general"]
    keys = [("payment_doc", "123456"), ("receipt", "123456")]
    assert lookup(tmp_path, scope, None, keys) == {"large_books": 1, "large_rows": 2}
    assert not lookup(tmp_path, scope, None, [("sap_doc", "123456")])
    assert not lookup(tmp_path, [], None, keys)
    for blocked in ("partial", "origin"):
        assert not lookup(tmp_path, scope, blocked, keys)
    (tmp_path / "corpus_master.sqlite-wal").write_bytes(b"changed")
    assert not lookup(tmp_path, scope, None, keys)
