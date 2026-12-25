"""Índice auxiliar de coordenadas de claves institucionales de hojas omitidas."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

from lxml import etree

from pqrs_claro.corpus_tabular import (
    MAX_COLS_PER_SHEET,
    MAX_ROWS_PER_SHEET,
    _detect_header_index,
    _load_shared_strings,
    _resolve_workbook_sheets,
)
from pqrs_claro.wave2_convert import converted_path
from pqrs_claro.wave3_financial import _flat
from scripts.wave5_sheets import _hash
from scripts.wave5_sheets_extract import aliases
from scripts.wave5_sheets_overflow import _COLUMN, _col

_PROJECT = re.compile(r"^(ASCON|BUPPE|EDNOF)[ _-]?(\d{2,4})[ _-](\d{2,7})(?=$|\s)")
_SECOP = re.compile(r"^CO1\.(PCCNTR|REQ)\.\d{4,14}$")
_SAP = {
    "documento referencia sap",
    "referencia sap",
    "documento sap",
    "documento de referencia sap",
}
_ORDER = {
    "pedido",
    "orden pedido",
    "orden de pedido",
    "numero pedido",
    "orden de compra",
    "pedido sap",
}
_CONTRACT = {
    "contrato",
    "contrato prestacion servicios",
    "convenio",
    "numero de contrato",
    "n contrato",
}
_PROJ = {"proyecto", "codigo de proyecto", "codigo proyecto", "codigo del proyecto", "elemento pep"}
_HEADER = (
    _SAP
    | _ORDER
    | _CONTRACT
    | _PROJ
    | {
        "secop ii",
        "secop",
        "tipo de soporte",
        "numero de soporte",
        "documento pago",
        "comprobante tesoreria",
    }
)


@lru_cache(maxsize=16384)
def _key(label, raw):
    value = raw.upper().strip()
    if label in _PROJ:
        m = _PROJECT.match(value)
        if m:
            if m[1] == "EDNOF":
                return "project", m[1] + m[2] + "-" + m[3]
            return m[1].lower(), "-".join(m.groups())
        if re.fullmatch(r"(?:PI|LAB)\d{2,4}-\d{2,7}|[A-Z]\d{2}-\d{3,4}", value):
            return "project", value
    if label in _CONTRACT | {"secop ii", "secop"}:
        m = _SECOP.fullmatch(value)
        if m:
            return ("secop_id" if m[1] == "PCCNTR" else "process"), value
    if label in _CONTRACT | _ORDER and re.fullmatch(r"(?:45|80)\d{8}", value):
        return "order_no", value
    if label in _CONTRACT and re.fullmatch(
        r"(?:(?:[A-Z]{1,6}-){0,4}\d{1,8}|\d{8}-\d{3,6})-(?:19|20)\d{2}", value
    ):
        return "contract_no", value
    if label in _SAP and re.fullmatch(r"\d{6,10}(?:-20\d{2})?", value) and value.strip("0"):
        return "sap_doc", value
    if (
        label in {"documento pago", "documento de pago"}
        and re.fullmatch(r"\d{6,10}", value)
        and value.strip("0")
    ):
        return "payment_doc", value
    if (
        label in {"comprobante tesoreria", "comprobante de tesoreria", "comprobante de egreso"}
        and re.fullmatch(r"\d{5,10}", value)
        and value.strip("0")
    ):
        return "receipt", value
    return None


def _row_keys(labels, fields):
    support = next(
        (_flat(fields.get(i, "")).strip() for i, k in labels.items() if k == "tipo de soporte"), ""
    )
    keys = set()
    for i, label in labels.items():
        if label == "numero de soporte":
            label = support
        if i in fields and (key := _key(label, fields[i])):
            keys.add(key)
    return keys


def _scan(stream, shared):
    hidden = set()
    rows = 0
    probe = []
    labels = {}
    output = []
    for _, row in etree.iterparse(
        stream, events=("end",), tag=("{*}col", "{*}row"), resolve_entities=False, no_network=True
    ):
        if row.tag.endswith("col"):
            if row.get("hidden") in {"1", "true"}:
                hidden.update(
                    range(int(row.get("min")) - 1, min(int(row.get("max")), MAX_COLS_PER_SHEET))
                )
            continue
        n = int(row.get("r", "0"))
        marked = row.get("hidden") in {"1", "true"} or n <= 0
        values = {}
        clear = {}
        for cell in row:
            ref = cell.get("r", "")
            col = _COLUMN.match(ref)
            if not col:
                continue
            idx = _col(col.group())
            if idx >= MAX_COLS_PER_SHEET:
                continue
            val = None
            formula = False
            for tag in cell:
                local = tag.tag.rsplit("}", 1)[-1]
                if local == "f":
                    formula = True
                if local == "v":
                    val = tag.text
                if local == "is":
                    val = "".join(tag.itertext())
            if not val:
                continue
            if cell.get("t") == "s":
                val = shared[int(val)]
            val = val.strip()
            if val:
                values[idx] = val
                if (
                    not marked
                    and not formula
                    and idx not in hidden
                    and ref[len(col.group()) :] == str(n)
                ):
                    clear[idx] = val
        row.clear()
        while row.getprevious() is not None:
            del row.getparent()[0]
        if not values:
            continue
        rows += 1
        if rows <= 15:
            probe.append((n, values, clear))
            if rows == 15:
                h = _detect_header_index([(j, v) for j, v, _ in probe])
                labels = {
                    i: k for i, v in probe[h][2].items() if (k := _flat(v).strip()) in _HEADER
                }
                for no, _, cells in probe[h + 1 :]:
                    output.extend((kind, value, no) for kind, value in _row_keys(labels, cells))
        elif clear and labels:
            output.extend((kind, value, n) for kind, value in _row_keys(labels, clear))
    if rows <= MAX_ROWS_PER_SHEET + 15:
        return None
    return output


def _read(job):
    work, r, path = job
    sha = r["source_sha"]
    if _hash(path) != sha:
        raise ValueError("Original modificado.")
    check = sha
    if r["ext"] == ".xls":
        path = converted_path(work / "conversion", sha, "xls")
        check = r["derived_sha"]
        if not path or _hash(path) != check:
            raise ValueError("Conversión inválida.")
    results = []
    with ZipFile(path) as book:
        shared = _load_shared_strings(book)
        xml = etree.fromstring(
            book.read("xl/workbook.xml"), etree.XMLParser(resolve_entities=False, no_network=True)
        )
        concealed = {
            s.get("name")
            for s in xml.findall(".//{*}sheet")
            if s.get("state", "visible") != "visible"
        }
        for index, (name, member) in enumerate(_resolve_workbook_sheets(book), 1):
            with book.open(member) as f:
                if (
                    sum(b.count(b"<row") for b in iter(lambda: f.read(1048576), b""))
                    < MAX_ROWS_PER_SHEET
                ):
                    continue
            with book.open(member) as f:
                rows = _scan(f, shared)
            if rows is not None:
                results.append((index, [] if name in concealed else rows))
    if len(results) != r["truncated_sheets"] or _hash(path) != check:
        raise ValueError("Datos incompletos.")
    return sha, results


def run(work, archive, dest):
    if dest.exists():
        raise ValueError("Ya existe el índice.")
    tmp = dest.with_suffix(".pending")
    if tmp.exists():
        raise ValueError("Ya existe el temporal.")
    recs = [
        r
        for r in json.loads((work / "manifest.json").read_text(encoding="utf8"))
        if r.get("truncated_sheets")
    ]
    _, files = aliases(archive, [r["source_sha"] for r in recs])
    jobs = [(work, r, files[r["source_sha"]][1]) for r in recs]
    jobs.sort(key=lambda j: -j[2].stat().st_size)
    stats = Counter()
    with closing(sqlite3.connect(tmp)) as db, ProcessPoolExecutor(max_workers=2) as pool:
        db.execute("""CREATE TABLE locators(
          kind TEXT,value TEXT,sha256 TEXT,sheet INTEGER,rownum INTEGER,
          PRIMARY KEY(kind,value,sha256,sheet,rownum)) WITHOUT ROWID""")
        for sha, results in pool.map(_read, jobs):
            stats["books"] += 1
            for index, items in results:
                stats["sheets"] += 1
                db.executemany(
                    "INSERT INTO locators VALUES(?,?,?,?,?)",
                    ((k, v, sha, index, n) for k, v, n in items),
                )
                stats.update(k for k, v, n in items)
            print(json.dumps(stats), flush=True)
        db.commit()
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("Índice dañado.")
    tmp.rename(dest)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("work", type=Path)
    p.add_argument("--archive", type=Path, default=Path("D:/fiaga_ola2/archivo.sqlite"))
    args = p.parse_args()
    run(args.work, args.archive, args.work / "overflow.sqlite")
