"""Índice auxiliar local de relaciones por fila o bloque. No altera el corpus vectorial."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

from .corpus_vectors import _stamp
from .sap_types import Entry
from .wave3_dossiers import _ELIGIBLE, _eligible_location

VERSION = "sap-2"
FILENAME = "sap_links.sqlite"
PROJECTS = frozenset({"ascon", "buppe", "project"})
KEYS = PROJECTS | {
    "secop_id",
    "process",
    "contract_no",
    "order_no",
    "sap_doc",
    "sap_ref",
    "finance_doc",
    "matrix_row",
    "payment_doc",
    "crp",
    "service_contract",
}
_SCHEMA = """
CREATE TABLE meta(version TEXT, generation TEXT);
CREATE TABLE evidence(id INTEGER PRIMARY KEY,doc TEXT,source_sha TEXT,lane TEXT,locator TEXT,
                   refs TEXT,receipt TEXT,paid_on TEXT,amount TEXT,paid INTEGER,review INTEGER);
CREATE TABLE links(kind TEXT, ref TEXT, evidence INTEGER REFERENCES evidence(id));
"""


def _read(folder, file):
    return sqlite3.connect((folder / file).resolve().as_uri() + "?mode=ro", uri=True)


def _eligible(master, lane):
    sql = _ELIGIBLE.replace("'documental'", "?")
    return dict(
        master.execute(
            "SELECT d.doc_id,d.sha256 FROM documents d WHERE "
            + sql
            + " AND "
            + _eligible_location(),
            (lane,),
        )
    )


def _insert(db, records, sources, lane, stats):
    for e in records:
        pairs = sorted(set(e.refs))
        if e.doc_id not in sources or not e.locator:
            raise ValueError("Procedencia SAP inválida.")
        keys = [(k, v) for k, v in pairs if k in KEYS and v]
        if not keys:
            stats["unlinked"] += 1
            continue
        if len(keys) > 32 or any(len(v) > 96 for _, v in pairs):
            raise ValueError("Demasiadas referencias en la misma evidencia.")
        n = db.execute(
            "INSERT INTO evidence VALUES(NULL,?,?,?,?,?,?,?,?,?,?)",
            (
                e.doc_id,
                sources[e.doc_id],
                lane,
                e.locator,
                json.dumps(e.refs, separators=(",", ":")),
                e.receipt,
                e.paid_on,
                e.amount,
                e.paid,
                e.review,
            ),
        ).lastrowid
        db.executemany("INSERT INTO links VALUES(?,?,?)", [(k, v, n) for k, v in keys])
        stats["indexed"] += 1
        stats["references"] += len(keys)
        stats["receipt_rows"] += int(bool(e.receipt))
        stats["payment_rows"] += int(bool(e.paid))


def build(folder: Path):
    from .sap_tables import iter_tables
    from .sap_text import iter_text

    folder = folder.resolve()
    before = _stamp(folder)
    result = {}
    with tempfile.TemporaryDirectory(dir=folder, prefix=".sap-") as tmp:
        path = Path(tmp) / FILENAME
        with (
            closing(_read(folder, "corpus_master.sqlite")) as master,
            closing(sqlite3.connect(path)) as db,
        ):
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(_SCHEMA)
            db.execute("INSERT INTO meta VALUES (?,?)", (VERSION, before))
            for lane, extract in (("tabular", iter_tables), ("documental", iter_text)):
                sources = _eligible(master, lane)
                stats = Counter(documents=len(sources))
                _insert(db, extract(folder, set(sources), stats), sources, lane, stats)
                result[lane] = dict(stats)
                print(json.dumps({lane: result[lane]}), flush=True)
            db.execute("CREATE INDEX by_reference ON links(kind,ref,evidence)")
            db.execute("CREATE INDEX by_source ON evidence(doc)")
            db.commit()
            if (
                db.execute("PRAGMA integrity_check").fetchone() != ("ok",)
                or db.execute("PRAGMA foreign_key_check").fetchone()
            ):
                raise ValueError("No se pudo verificar el índice de SAP.")
        if before != _stamp(folder):
            raise ValueError("Cambió el corpus mientras se leían los identificadores.")
        os.replace(path, folder / FILENAME)
    return result


def check(db, folder):
    if db.execute("SELECT version,generation FROM meta").fetchone() != (VERSION, _stamp(folder)):
        raise ValueError("Actualizar el índice SAP para el corpus vigente.")


def candidates(db, keys):
    """El índice es un localizador. El llamador valida permisos y vuelve a leer la evidencia."""
    if not keys:
        return
    db.execute("CREATE TEMP TABLE IF NOT EXISTS wanted(kind,ref,PRIMARY KEY(kind,ref))")
    db.execute("DELETE FROM wanted")
    db.executemany("INSERT OR IGNORE INTO wanted VALUES(?,?)", keys)
    for (
        row
    ) in db.execute("""SELECT doc,source_sha,lane,locator,refs,receipt,paid_on,amount,paid,review
        FROM evidence WHERE id IN (SELECT l.evidence FROM wanted w CROSS JOIN links l
        ON l.kind=w.kind AND l.ref=w.ref) ORDER BY id"""):
        doc, sha, lane, loc, refs, receipt, dt, amount, paid, review = row
        yield (
            lane,
            sha,
            Entry(
                doc,
                loc,
                tuple(tuple(r) for r in json.loads(refs)),
                receipt,
                dt,
                amount,
                bool(paid),
                bool(review),
            ),
        )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    build(cli.parse_args().folder)
