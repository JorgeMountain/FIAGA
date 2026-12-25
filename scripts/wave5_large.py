"""Publica solo coordenadas de filas con claves institucionales en hojas extensas."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pqrs_claro.archive_hints import KINDS, LARGE_BOOKS
from pqrs_claro.corpus_vectors import _stamp
from pqrs_claro.financial_recovery import _digest
from pqrs_claro.wave3_financial import _stage


def build(folder, source):
    master = _stage(folder)
    dest = folder / LARGE_BOOKS
    stage = dest.with_suffix(".tmp")
    if dest.exists() or stage.exists():
        raise FileExistsError("Usar una carpeta de preparación sin índice de filas adicionales.")
    stamp = _stamp(folder)
    fingerprint = _digest(source)
    with closing(sqlite3.connect(stage.resolve().as_uri() + "?mode=rwc", uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS m", (master.resolve().as_uri() + "?mode=ro",))
        db.execute("ATTACH DATABASE ? AS input", (source.resolve().as_uri() + "?mode=ro",))
        db.executescript("""
            CREATE TABLE meta(stamp TEXT,source_hash TEXT);
            CREATE TABLE books(sha256 TEXT PRIMARY KEY,derivative TEXT NOT NULL);
            CREATE TABLE locators(kind TEXT NOT NULL,value TEXT NOT NULL,sha256 TEXT NOT NULL,
                sheet INTEGER NOT NULL,rownum INTEGER NOT NULL,
                PRIMARY KEY(kind,value,sha256,sheet,rownum)) WITHOUT ROWID;
        """)
        db.execute("""INSERT INTO books SELECT DISTINCT d.sha256,coalesce(f.extract_sha,'')
            FROM m.documents d JOIN m.document_locations l USING(doc_id)
            JOIN m.financial_extracts f ON f.source_id=d.doc_id AND f.source_sha=d.sha256
            WHERE d.sha256 IN (SELECT DISTINCT sha256 FROM input.locators)
              AND d.case_id IS NULL AND d.is_latest=1 AND d.catalog_validity!='superseded'
              AND l.is_active=1 AND l.collection_id='archivo-z-general'
              AND json_extract(l.source_tags_json,'$.pilot')='archivo_5_tablas'
              AND d.sensitivity='restricted_pii' AND d.extract_status='excluded_pii'
              AND d.ext IN ('.xlsx','.xls')""")
        if db.execute(
            """SELECT 1 FROM input.locators x LEFT JOIN books b USING(sha256)
            WHERE b.sha256 IS NULL OR x.kind NOT IN (SELECT value FROM json_each(?))
            OR x.value IS NULL OR length(x.value) NOT BETWEEN 4 AND 64
            OR x.value GLOB '*[^0-9A-Za-z_./-]*'
            OR x.sheet<1 OR x.rownum<1 OR x.rownum>1048576 LIMIT 1""",
            (json.dumps(sorted(KINDS)),),
        ).fetchone():
            raise ValueError("Coordenadas fuera del lote o identificadores inválidos.")
        db.execute("""INSERT INTO locators
            SELECT DISTINCT kind,value,sha256,sheet,rownum FROM input.locators""")
        db.execute("INSERT INTO meta VALUES(?,?)", (stamp, fingerprint))
        db.commit()
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",) or stamp != _stamp(folder):
            raise ValueError("Índice auxiliar inconsistente.")
        counts = db.execute("""SELECT count(distinct sha256),count(*) FROM
            (SELECT DISTINCT sha256,sheet,rownum FROM locators)""").fetchone()
    if _digest(source) != fingerprint:
        raise ValueError("La extracción aumentó mientras se procesaba.")
    stage.rename(dest)
    return dict(books=counts[0], rows=counts[1], stamp=stamp, index_sha=_digest(dest))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("source", type=Path)
    args = cli.parse_args()
    result = build(args.folder.resolve(), args.source)
    print(json.dumps(result))
    (args.folder.resolve().parent / "large-5.json").write_text(json.dumps(result), encoding="utf8")
