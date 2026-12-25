"""Contraste agregado de dos hojas de movimientos con el almacén de tablas.

La igualdad de campos es un indicio de solapamiento. Nunca certifica un giro.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

from pqrs_claro.corpus_tabular import _resolve_workbook_sheets, extract_xlsx_file
from pqrs_claro.financial_sheets import _skip_cells
from pqrs_claro.tabular_engine import parse_amount, parse_date
from pqrs_claro.wave3_financial import _flat, _readonly
from scripts.wave5_sheets import _hash
from scripts.wave5_sheets_extract import aliases

_PROJECT = re.compile(r"^(ASCON|EDNOF)[ _-]?(\d\d)[ _-](\d{3,4})(?![A-Z0-9])")
_SUPPORT = {
    "documento de pago": "payment",
    "documento pago": "payment",
    "comprobante tesoreria": "receipt",
    "comprobante de tesoreria": "receipt",
    "comprobante de egreso": "receipt",
    "orden pedido": "contract",
    "orden de pedido": "contract",
    "referencia sap": "sap",
    "documento referencia sap": "sap",
}
_DIRECT = {
    "documento pago": "payment",
    "comprobante tesoreria": "receipt",
    "orden pedido": "contract",
    "contrato prestacion servicios": "contract",
    "documento referencia sap": "sap",
    "referencia sap": "sap",
}


@lru_cache(maxsize=5000)
def _norm(value):
    return _flat(value).strip()


def _id(value):
    m = _PROJECT.match(value.upper().strip())
    if not m:
        return ""
    return ("ASCON-" if m[1] == "ASCON" else "EDNOF") + m[2] + "-" + m[3]


def _shape(headers):
    return {
        v: _norm(v)
        for v in headers
        if _norm(v) in _DIRECT
        or _norm(v)
        in {
            "tipo de soporte",
            "numero de soporte",
            "proyecto",
            "codigo proyecto",
            "tipo",
            "tipo movimiento",
            "tipo operacion",
            "fecha",
            "valor",
        }
    }


def _movement(row, labels, targets):
    data = {v: row[k] for k, v in labels.items() if row.get(k)}
    project = _id(data.get("codigo proyecto") or data.get("proyecto", ""))
    if project not in targets["project"]:
        return None
    direction = _norm(data.get("tipo movimiento") or data.get("tipo", ""))
    if direction not in {"ingreso", "egreso"}:
        direction = "sin_clase"
    date = parse_date(data.get("fecha", ""))
    amount = parse_amount(data.get("valor", ""))
    fields = []
    for name, k in _DIRECT.items():
        if data.get(name) in targets[k]:
            fields.append((name, k, data[name]))
    support = _SUPPORT.get(_norm(data.get("tipo de soporte", "")))
    if support and data.get("numero de soporte") in targets[support]:
        fields.append(("numero de soporte", support, data["numero de soporte"]))
    operation = _norm(data.get("tipo operacion", ""))
    if operation not in {"base", "ajuste", "reverso"}:
        operation = "sin_operacion"
    return (project, direction, date, amount), tuple(fields), operation


def _existing(tab, targets):
    keys = set()
    byref = set()
    loose = set()
    sheets = 0
    for sid, raw in tab.execute("SELECT sheet_id,columns_json FROM workbook_sheets"):
        headers = json.loads(raw)
        labels = _shape(headers)
        if not {"codigo proyecto", "proyecto"} & set(labels.values()):
            continue
        if not {"tipo movimiento", "tipo"} & set(labels.values()):
            continue
        sheets += 1
        for (d,) in tab.execute("SELECT row_json FROM sheet_rows WHERE sheet_id=?", (sid,)):
            record = _movement(json.loads(d), labels, targets)
            if record:
                key, refs, _ = record
                if key[2] is not None and key[3] is not None:
                    keys.add(key)
                    for _, kind, value in refs:
                        byref.add((key, kind, value))
                for _, kind, value in refs:
                    loose.add((key[0], kind, value))
    return keys, byref, loose, sheets


def _compare(path, sha, index, targets, baseline):
    if _hash(path) != sha:
        raise ValueError("Cambió la fuente.")
    book = extract_xlsx_file(path, "src", sha, "book.xlsx", ".xlsx", max_rows_per_sheet=100000)
    sheet = next(s for s in book.sheets if s.sheet_index == index)
    if sheet.truncated:
        raise ValueError("Inspección incompleta.")
    with ZipFile(path) as z:
        hidden, skip = _skip_cells(z, _resolve_workbook_sheets(z)[index - 1][1])
    labels = _shape(sheet.columns)
    keys, byref, loose, _ = baseline
    stats = Counter()
    distinct = defaultdict(set)
    points = {}
    first = sheet.rows[0][0]
    for n, row, _ in sheet.rows:
        rec = _movement(row, labels, targets)
        if not rec:
            continue
        key, fields, operation = rec
        project, direction, date, amount = key
        stats["project_rows"] += 1
        distinct["project"].add(project)
        stats[direction] += 1
        stats[operation] += 1
        if date:
            stats["date"] += 1
            distinct["dates"].add(date.isoformat())
        if amount is not None:
            stats["amount"] += 1
        usable = date is not None and amount is not None and direction != "sin_clase"
        if usable:
            stats["project_movement_date_amount"] += 1
            stats["same_key" if key in keys else "unseen_key"] += 1
            distinct["key"].add(key)
        if fields:
            stats["anchored_rows"] += 1
        if any(k == "payment" for _, k, _ in fields) and any(k == "receipt" for _, k, _ in fields):
            stats["payment_and_receipt"] += 1
        blocked = skip.get(n, ())
        if blocked is None:
            stats["hidden"] += 1
            continue
        if any(h in labels and i in (set(blocked) | hidden) for i, h in enumerate(sheet.columns)):
            stats["blocked_column"] += 1
            continue
        stats["visible"] += 1
        if usable:
            stats["visible_key"] += 1
        for name, kind, value in fields:
            ref = (key, kind, value)
            stats["field_" + name + "_" + kind] += 1
            distinct["id_" + kind].add(value)
            if not usable:
                continue
            stats["ref_" + kind] += 1
            stats[("already_" if ref in byref else "unseen_") + kind] += 1
            if (project, kind, value) not in loose:
                stats["new_project_ref_" + kind] += 1
            if ref not in byref:
                points.setdefault(kind, n)
                if direction == "egreso" and operation == "base":
                    points.setdefault(kind + "_egreso_base", n)
    out = {
        "sha": sha,
        "sheet": index,
        "header": sheet.header_row_num,
        "first": first,
        "rows": len(sheet.rows),
        "counts": dict(stats),
        "distinct": {k: len(s) for k, s in distinct.items()},
        "examples": points,
    }
    if distinct["dates"]:
        out["range"] = [min(distinct["dates"]), max(distinct["dates"])]
    return out


def run(work, archive, targets, folder):
    target = {
        k: set(values) for k, values in json.loads(targets.read_text(encoding="utf-8-sig")).items()
    }
    with closing(_readonly(folder / "tabular_store.sqlite")) as tab:
        baseline = _existing(tab, target)
    print(
        json.dumps(
            {"sheets": baseline[3], "known_keys": len(baseline[0]), "known_ref": len(baseline[1])}
        ),
        flush=True,
    )
    items = json.loads((work / "manifest.json").read_text(encoding="utf8"))
    for start, index in (("9209797790e47", 1), ("35345b0", 2)):
        (sha,) = [
            r["source_sha"]
            for r in items
            if r["source_sha"].startswith(start) and r.get("truncated_sheets")
        ]
        _, files = aliases(archive, [sha])
        result = _compare(files[sha][1], sha, index, target, baseline)
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("work", type=Path)
    p.add_argument("--archive", type=Path, default=Path("D:/fiaga_ola2/archivo.sqlite"))
    p.add_argument("--targets", type=Path, default=Path("D:/fiaga_ola4/targets.json"))
    p.add_argument("--folder", type=Path, default=Path("D:/fiaga_ola5/corpus"))
    args = p.parse_args()
    run(args.work, args.archive, args.targets, args.folder)
