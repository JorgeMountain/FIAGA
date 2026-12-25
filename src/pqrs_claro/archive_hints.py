"""Localización por claves institucionales. Las pistas no son pasajes citables."""

import json
import sqlite3
from contextlib import closing

from .corpus_vectors import _stamp
from .financial_access import COLLECTION

NAME = "archive_hints.sqlite"
LARGE_BOOKS = "large_book_refs.sqlite"
KINDS = {
    "order_no",
    "ascon",
    "project",
    "buppe",
    "contract_no",
    "secop_id",
    "process",
    "sap_doc",
    "payment_doc",
    "receipt",
}


def lookup(folder, allowed, input_sha, keys):
    if not folder or COLLECTION not in allowed or not (folder / NAME).is_file():
        return {}
    pairs = sorted({(k, v) for k, v in keys if k in KINDS and v})
    if not pairs:
        return {}
    try:
        with closing(
            sqlite3.connect((folder / NAME).resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            if db.execute("select stamp from meta").fetchone() != (_stamp(folder),):
                return {}
            hits = db.execute(
                """
                WITH wanted AS (SELECT json_extract(value,'$[0]') k,
                    json_extract(value,'$[1]') v FROM json_each(?))
                SELECT l.origin,count(distinct l.sha256),count(distinct l.kind||':'||l.value)
                FROM wanted w CROSS JOIN locators l ON l.kind=w.k AND l.value=w.v
                WHERE l.sha256 != ? AND l.derivative != ? GROUP BY l.origin""",
                (json.dumps(pairs), (input_sha or "-").lower(), (input_sha or "-").lower()),
            )
            result = {}
            for kind, count, matched in hits:
                if kind in {"name", "partial", "locator", "request"}:
                    result[kind] = count
                    result[kind + "_keys"] = matched
            result.update(_large_rows(folder, pairs, input_sha))
            return result
    except (sqlite3.Error, OSError):
        return {}


def _large_rows(folder, pairs, input_sha):
    """Contar coordenadas sin sumar dos veces una fila con varias claves."""
    path = folder / LARGE_BOOKS
    if not path.is_file():
        return {}
    sha = (input_sha or "-").lower()
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            stamp = _stamp(folder)
            if db.execute("SELECT stamp FROM meta").fetchone() != (stamp,):
                return {}
            books, rows = db.execute(
                """
                WITH wanted AS (SELECT json_extract(value,'$[0]') k,
                    json_extract(value,'$[1]') v FROM json_each(?)),
                matched AS (SELECT DISTINCT l.sha256,l.sheet,l.rownum
                  FROM wanted w CROSS JOIN locators l ON l.kind=w.k AND l.value=w.v
                  JOIN books b ON b.sha256=l.sha256
                  WHERE l.sha256!=? AND b.derivative!=?)
                SELECT count(distinct sha256),count(*) FROM matched""",
                (json.dumps(pairs), sha, sha),
            ).fetchone()
            if books and rows and _stamp(folder) == stamp:
                return {"large_books": books, "large_rows": rows}
    except (sqlite3.Error, OSError):
        return {}
    return {}


def dossier_keys(dossier):
    for k, values in dossier.ids.items():
        for v in values:
            if k == "project_code":
                yield ("project" if v.startswith("EDNOF") else v.split("-")[0].lower()), v
            elif k in KINDS:
                yield k, v
