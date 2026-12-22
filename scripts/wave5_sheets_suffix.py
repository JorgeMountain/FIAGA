"""Pistas adicionales privadas de un libro que usa '_' después del proyecto."""

import argparse
import csv
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

from lxml import etree

from pqrs_claro.corpus_tabular import _resolve_workbook_sheets, extract_xlsx_file
from pqrs_claro.financial_sheets import _skip_cells
from pqrs_claro.wave3_financial import _readonly
from scripts.wave5_sheets import _hash
from scripts.wave5_sheets_extract import aliases
from scripts.wave5_sheets_keys import _key
from scripts.wave5_sheets_matches import _norm

SHA = "9209797790e470f347fd8108959fbbc5c47759825e0663ef7595435be5a2e73c"
_SUFFIX = re.compile(r"^((?:ASCON|BUPPE|EDNOF)[ _-]?\d{2,4}[ _-]\d{2,7})_", re.I)


def _project(value):
    m = _SUFFIX.match(value)
    return _key("proyecto", m[1]) if m else None


def run(work, archive, targets, directory):
    _, files = aliases(archive, [SHA])
    path = files[SHA][1]
    if _hash(path) != SHA:
        raise ValueError("Original alterado.")
    sources = json.loads(targets.read_text(encoding="utf-8-sig"))
    projects = set(sources["project"])
    payments = set(sources["payment"])
    data = extract_xlsx_file(path, "src", SHA, "book.xlsx", ".xlsx", max_rows_per_sheet=100000)
    sheet = data.sheets[0]
    if sheet.sheet_index != 1 or sheet.truncated:
        raise ValueError("Coordenadas no verificadas.")
    with ZipFile(path) as book:
        xml = etree.fromstring(
            book.read("xl/workbook.xml"), etree.XMLParser(resolve_entities=False, no_network=True)
        )
        if xml.find(".//{*}sheet").get("state", "visible") != "visible":
            raise ValueError("Hoja oculta.")
        hidden, skip = _skip_cells(book, _resolve_workbook_sheets(book)[0][1])
    if (
        hidden & {0, 8, 9}
        or 14 in skip
        or sheet.header_row_num != 14
        or tuple(_norm(sheet.columns[i]) for i in (0, 8, 9))
        != ("proyecto", "tipo de soporte", "numero de soporte")
    ):
        raise ValueError("No se pueden establecer las columnas.")
    points = []
    review = []
    counts = Counter()
    with (
        closing(_readonly(work / "overflow.sqlite")) as keys,
        closing(_readonly(directory / "sap_links.sqlite")) as sap,
    ):
        known = {
            n: v
            for n, v in keys.execute(
                "SELECT rownum,value FROM locators "
                "WHERE kind='payment_doc' AND sha256=? AND sheet=1",
                (SHA,),
            )
        }
        for n, row, _ in sheet.rows:
            if skip.get(n, ()) is None or 0 in skip.get(n, ()):
                continue
            pair = _project(row.get(sheet.columns[0], ""))
            if not pair:
                continue
            points.append((*pair, SHA, 1, n))
            if pair[1] not in projects:
                continue
            counts["target_projects"] += 1
            if n not in known or known[n] not in payments:
                continue
            if (
                known[n] != row.get(sheet.columns[9])
                or _norm(row.get(sheet.columns[8], "")) != "documento de pago"
            ):
                raise ValueError("El soporte cambió de tipo.")
            counts["target_pairs"] += 1
            seen = sap.execute(
                """SELECT 1 FROM links a JOIN links b USING(evidence)
                WHERE a.kind='payment_doc' AND a.ref=? AND b.kind=? AND b.ref=? LIMIT 1""",
                (known[n], *pair),
            ).fetchone()
            if not seen:
                review.append((SHA, 1, n, pair[1], known[n]))
    if _hash(path) != SHA:
        raise ValueError("Cambió la hoja.")
    with closing(sqlite3.connect(work / "overflow-suffix.sqlite")) as db:
        db.execute("""CREATE TABLE locators(kind TEXT,value TEXT,sha256 TEXT,sheet INTEGER,
          rownum INTEGER, PRIMARY KEY(kind,value,sha256,sheet,rownum)) WITHOUT ROWID""")
        db.executemany("INSERT INTO locators VALUES(?,?,?,?,?)", points)
        db.commit()
    with (work / "revision-49.csv").open("x", encoding="utf8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("sha256", "hoja", "fila", "proyecto", "documento_pago"))
        writer.writerows(review)
    counts.update(
        supplement=len(points),
        review=len(review),
        unique_docs=len({r[4] for r in review}),
        unique_projects=len({r[3] for r in review}),
        unique_pairs=len({(r[3], r[4]) for r in review}),
    )
    print(json.dumps(counts))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("work", type=Path)
    p.add_argument("--archive", type=Path, default=Path("D:/fiaga_ola2/archivo.sqlite"))
    p.add_argument("--targets", type=Path, default=Path("D:/fiaga_ola4/targets.json"))
    p.add_argument("--folder", type=Path, default=Path("D:/fiaga_ola5/corpus"))
    args = p.parse_args()
    run(args.work, args.archive, args.targets, args.folder)
