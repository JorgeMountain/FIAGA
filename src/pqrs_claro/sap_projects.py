"""Validar la remisión de Cruces a una fila de contratación y otra de pagos."""

import json
import re
from collections import defaultdict
from contextlib import closing

from .sap_index import _read
from .sap_tables import _project
from .sap_types import Entry

_PROJECT = re.compile(
    r"^(?P<project>(?:ASCON|EDNOF|BUPPE)\d{2,4}-\d{3,7})\s*·\s*(?P<cv>CV\d{8})\s+"
    r"Contrato\s+(?P<service>\d{6})\s+Punto_15_16,\s*fila\s+(?P<row>\d+)\.\s*"
    r"PS Pagos,\s*fila\s+(?P<payment>\d+)\.?\s*$",
    re.I,
)


def _ref(raw):
    match = _PROJECT.fullmatch((raw or "").strip())
    if not match:
        return None
    project = _project(match["project"])
    if project:
        return (
            project,
            match["cv"].upper(),
            match["service"],
            int(match["row"]),
            int(match["payment"]),
        )
    return None


def _consistent(pointer, service, payment):
    _, cv, number, row, _ = pointer
    return bool(
        service.get("Código Proyecto") == cv
        and service.get("N° Contrato") == number
        and payment.get("Contrato") == number
        and payment.get("Fila matriz") == str(row)
        and re.fullmatch(r"\d{6,12}", str(service.get("CRP", "")))
        and service["CRP"] == payment.get("CRP")
        and re.fullmatch(r"\d{6,12}", str(payment.get("Doc. de pago", "")))
    )


def _fetch(db, sheet, nums):
    if not nums:
        return {}
    return {
        n: json.loads(raw)
        for n, raw in db.execute(
            """select excel_row_num,row_json from sheet_rows where sheet_id=?
        and excel_row_num in (select value from json_each(?))""",
            (sheet, json.dumps(sorted(nums))),
        )
    }


def supplement(bridge, master, scope, report, targets, entries, verified):
    """La imputación de un tercero se usa para buscar, nunca como prueba del giro principal."""
    from .sap_review import _visible

    requests = {}
    for e in entries:
        r = dict(e.refs)
        target = targets.get(r.get("matrix_row"))
        if (
            target
            and target[1]
            and e.doc_id == report["doc_id"]
            and not e.review
            and r.get("secop_id") == target[0]
            and r.get("contract_no") == target[1]
        ):
            requests[e.locator] = e
    if not requests:
        return [], {}
    pointers = {}
    with closing(_read(bridge.corpus_dir, "tabular_store.sqlite")) as db:
        grouped = defaultdict(set)
        for loc in requests:
            sid, num = loc.rsplit(":", 1)
            grouped[sid].add(int(num))
        for sid, nums in grouped.items():
            for n, row in _fetch(db, sid, nums).items():
                pointer = _ref(row.get("Tercero en Matriz 2 o expediente"))
                if pointer:
                    pointers[sid + ":" + str(n)] = pointer
        if not pointers:
            return [], {}
        books = db.execute("""select w.doc_id,w.sha256,a.sheet_id,b.sheet_id from workbooks w
            join workbook_sheets a using(doc_id) join workbook_sheets b using(doc_id)
            where a.sheet_name='Punto_15_16' and b.sheet_name='PS Pagos'
            and not a.truncated and not b.truncated order by w.doc_id""")
        support = defaultdict(set)
        for did, sha, sid, pid in books:
            key = did, sha, "tabular"
            if key not in verified:
                verified[key] = _visible(bridge, master, scope, Entry(did, sid, ()), sha, "tabular")
            if not verified[key]:
                continue
            rows = _fetch(db, sid, {ptr[3] for ptr in pointers.values()})
            payments = _fetch(db, pid, {ptr[4] for ptr in pointers.values()})
            for loc, ptr in pointers.items():
                if ptr[3] in rows and ptr[4] in payments:
                    sr = rows[ptr[3]]
                    pr = payments[ptr[4]]
                    support[loc].add(
                        (sr.get("CRP"), pr.get("Doc. de pago"))
                        if _consistent(ptr, sr, pr)
                        else None
                    )
    records = []
    for loc, observed in support.items():
        if len(observed) == 1 and None not in observed:
            e = requests[loc]
            records.append(Entry(e.doc_id, e.locator, e.refs + (pointers[loc][0],)))
    return records, dict(
        pointed=len(pointers), confirmed=len(records), unresolved=len(pointers) - len(records)
    )
