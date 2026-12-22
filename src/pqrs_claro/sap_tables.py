"""Pistas SAP/técnicas obtenidas de columnas de una misma fila, sin texto libre.

Una referencia de tesorería, un cierre de nómina o la fecha de contabilización
no prueban por sí solos el giro. La autorización de cada doc_id corresponde al
llamador, antes de construir el índice y también antes de verificar las citas.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

from .corpus_tabular import open_tabular_store
from .ingestion.financial import _flat
from .sap_types import Entry
from .tabular_engine import parse_amount, parse_date


def _norm(s):
    return _flat(s).strip()


_ORDER = re.compile(r"(?:45|80)[0-9]{8}")
_OFFICIAL = re.compile(r"(?<![A-Z0-9])CO1\.(PCCNTR|REQ|NTC|BDOS)\.[0-9]{3,15}(?![A-Z0-9])", re.I)
_PROJECT = re.compile(r"(ASCON|BUPPE)[ -]?([0-9]{2,4})[- ]([0-9]{2,7})")
_OTHER_PROJECT = re.compile(
    r"(?:(?:PI|EDNOF|LAB)[0-9]{2,4}-[0-9]{2,7}|RF-[0-9]{8}|"
    r"[A-Z]{1,5}[0-9]{8}(?:-[A-Z0-9]{1,8})?|[A-Z][0-9]{2}-[0-9]{3,4})"
)
_DOC = re.compile(r"([0-9]{6,10})(?:[-/](20[0-9]{2}))?")
_CONTRACT = re.compile(
    r"(?:[0-9]{1,10}-(?:19|20)[0-9]{2}|[0-9]{8}-[0-9]{2,6}(?:-20[0-9]{2})?|"
    r"(?:[A-Z]{1,6}-){1,4}[0-9]{1,9}-(?:19|20)[0-9]{2}|"
    r"[0-9]{1,5}-[A-Z]{1,5}[0-9]{2,5}-[0-9]{1,5}|[0-9]{5,10})"
)


def contract_ref(value: str) -> str:
    """Equivalencias conservadoras, sin concatenar listas ni extraer el año suelto."""
    text = str(value or "").strip().upper()
    if not text or len(text) > 70:
        return ""
    text = re.sub(r"^(?:CONTRATO|CONVENIO)\s+(?:(?:N[O°º]?\.?|NRO\.?|NÚMERO)\s+)?", "", text)
    text = re.sub(r"\s+DE\s+(?=[12][0-9]{3}$)", "-", text)
    text = re.sub(r"\s*[-–—_]\s*", "-", text)
    text = re.sub(r"^([0-9]{1,8})/(20[0-9]{2})$", r"\1-\2", text)
    text = re.sub(r"^([A-Z]{1,6})\s+(?=\d)", r"\1-", text)
    if not _CONTRACT.fullmatch(text) or not text.strip("0"):
        return ""
    return text


def _project(val):
    value = re.sub(r"\s+", " ", val.strip().upper())
    code = _PROJECT.fullmatch(value)
    if code:
        return code[1].lower(), "-".join(code.groups())
    value = value.replace(" ", "-")
    if _OTHER_PROJECT.fullmatch(value):
        return "project", value
    return None


_GROUPS = {
    "contract_no": (
        "contrato",
        "n contrato",
        "no contrato",
        "n o de contrato",
        "numero de contrato",
        "numero contrato",
        "referencia del contrato",
        "convenio",
        "convenio o referencia",
        "contrato o referencia",
        "contrato o convenio",
        "numero del contrato o convenio",
        "numero del convenio o contrato interadministrativo",
        "numero del convenio o contrato",
        "no contrato convenio",
        "convenio o contrato",
        "numero de contrato o convenio",
    ),
    "service_contract": (
        "contrato informado",
        "contrato prestacion servicios",
        "contrato de prestacion de servicios",
    ),
    "order_no": (
        "documento de compra",
        "orden pedido",
        "orden de pedido",
        "pedido",
        "pedido sap",
        "pedido en consolidada",
        "numero de pedido",
        "numero pedido",
        "orden de compra",
        "pedido v20",
        "pedido v18",
        "pedido v19",
        "n pedido",
        "no pedido",
    ),
    "project": (
        "elemento pep",
        "pep",
        "proyecto",
        "proyecto codigo",
        "codigo proyecto",
        "codigo de proyecto",
        "ascon",
        "buppe",
        "codigo pep",
        "codigo de origen pep",
    ),
    "secop": (
        "numero del proceso en secop",
        "secop ii y modalidad documentada",
        "id del contrato secop ii",
        "id contrato secop ii",
        "id contrato secop",
        "proceso secop",
        "secop",
        "secop ii",
        "id del proceso",
        "id del contrato",
        "identificador secop",
        "enlace secop ii",
        "link secop",
        "proceso de compra",
    ),
    "crp": ("crp", "crp del gasto", "numero crp", "numero de crp", "n crp"),
    "payment_doc": (
        "no documento de pago",
        "documento de pago",
        "doc de pago",
        "documento pago",
        "numero de documento de pago",
        "documento de pago sap",
    ),
    "sap_doc": (
        "referencia sap",
        "documento referencia sap",
        "documento sap",
        "documento de referencia sap",
        "numero documento sap",
        "no doc finanzas",
    ),
    "year": (
        "ej documento pago",
        "ejercicio de pago",
        "ejercicio del pago",
        "ejercicio documento pago",
    ),
    "receipt": (
        "comprobante tesoreria",
        "comprobante de tesoreria",
        "comprobante de egreso",
        "comprobante de pago",
        "numero de comprobante de egreso",
        "numero de comprobante",
        "comprobante en perseo",
        "comprobante",
    ),
    "paid_on": (
        "fecha de giro",
        "fecha del giro",
        "fecha de pago",
        "fecha del pago",
        "fecha pago",
        "fecha de desembolso",
        "fecha de pago declarada",
        "fecha declarada perseo",
    ),
    "amount": (
        "importe cop",
        "valor girado",
        "valor pagado",
        "importe pagado",
        "valor girado cop",
        "valor pagado cop",
        "valor de giro cop",
        "valor del giro",
        "valor de pago",
        "monto pagado",
    ),
    "currency": ("moneda", "moneda transaccion", "tipo de moneda"),
    "payer": ("entidad pagadora", "pagador", "ordenante", "entidad que gira"),
    "status": ("estado del giro", "estado de pago", "estado del pago", "estado de transferencia"),
    "booking_date": ("fecha", "fecha de contabilizacion", "fecha documento", "fecha de documento"),
    "movement": ("tipo movimiento", "tipo de movimiento"),
    "matrix_row": ("fila en hoja 34", "fila en 34"),
    "scope": ("alcance del vinculo",),
}
_COLS = {h: k for k, hs in _GROUPS.items() for h in hs}

_COLS.update(
    {
        "referencia sap": "sap_ref",
        "no doc finanzas": "finance_doc",
        "tipo operacion": "operation",
        "tipo de operacion": "operation",
    }
)
_BOOK = {"project", "crp", "sap_doc", "sap_ref", "payment_doc", "finance_doc", "service_contract"}
_HEAD = {
    "matrix_row",
    "secop",
    "order_no",
    "receipt",
    "payment_doc",
    "sap_doc",
    "sap_ref",
    "finance_doc",
}
_FISCAL_DOC = {"sap_doc", "finance_doc", "sap_ref", "payment_doc"}
_VOID = re.compile(
    r"\b(?:revers(?:ado|ada|o|a|i[oó]n)|anul(?:ado|ada|aci[oó]n)|estorn(?:ado|ada|o)|"
    r"rechazad[oa]|fallid[oa]|devoluci[oó]n|devuelt[oa]|cancelaci[oó]n de giro)\b",
    re.I,
)
_NEGATIVE = re.compile(
    r"\b(?:reversad\w*|anulad\w*|pendiente|solicitud|borrador|"
    r"no (?:se )?(?:giro|pago|pagado|realizado)|"
    r"proyeccion|rechazad\w*|sin (?:aprobar|pago|giro)|por pagar|estimado|anticipo propuesto)\b"
)


def _plan(raw):
    columns = json.loads(raw)
    hs = {h: _norm(h) for h in columns}
    use = [(h, _COLS[key], key) for h, key in hs.items() if key in _COLS]
    kinds = {kind for _, kind, _ in use}
    if not (
        kinds & _HEAD or "contract_no" in kinds or "service_contract" in kinds and "crp" in kinds
    ):
        return None
    if "movement" not in kinds:
        use = [c for c in use if c[1] not in {"booking_date", "operation"}]
    if "receipt" not in kinds:
        use = [c for c in use if c[1] not in {"payer", "status", "currency", "amount", "paid_on"}]
    if "scope" not in kinds and "secop ii y modalidad documentada" not in hs.values():
        use = [c for c in use if c[1] != "matrix_row"]
    return (
        use,
        ("crp" in kinds or "service_contract" in kinds),
        "scope" in kinds,
        len(hs) != len(columns),
    )


def _extract(did, sid, number, plan, row, raw):
    use, service, is_project_only, review = plan
    refs = {}
    evidence = {}
    uncertain = False
    for col, kind, key in use:
        value = row.get(col)
        if not isinstance(value, str) or not value or f"{col}: {value}" not in raw:
            continue
        value = value.strip()
        if not value:
            continue
        if kind == "scope":
            is_project_only = _norm(value) != "convenio y proyecto"
        elif kind == "matrix_row":
            if re.fullmatch(r"[1-9][0-9]{0,5}", value):
                refs.setdefault(kind, set()).add("34-" + value)
        elif kind == "project":
            project = _project(value)
            if project:
                refs.setdefault(project[0], set()).add(project[1])
        elif kind == "secop" or (kind == "contract_no" and _OFFICIAL.fullmatch(value)):
            for m in _OFFICIAL.finditer(value):
                # REQ identifica el proceso y NTC su aviso, no son dos procesos.
                id_kind = {"PCCNTR": "secop_id", "NTC": "notice"}.get(m[1].upper(), "process")
                refs.setdefault(id_kind, set()).add(m[0].upper())
        elif kind in ("order_no", "contract_no", "service_contract"):
            if _ORDER.fullmatch(value):
                refs.setdefault("order_no", set()).add(value)
            elif kind != "order_no" and (code := contract_ref(value)):
                if kind == "contract_no" and service and re.fullmatch(r"[0-9]{5,6}", code):
                    kind = "service_contract"
                refs.setdefault(kind, set()).add(code)
            elif len(_ORDER.findall(value)) > 1 or re.search(r"\d{4}\s*/\s*\d+-\d{4}", value):
                review = True
        elif kind in _FISCAL_DOC or kind == "crp":
            if (m := _DOC.fullmatch(value)) and m[1].strip("0"):
                code = m[1]
                if m[2]:
                    if kind == "payment_doc":
                        refs.setdefault("fiscal_year", set()).add(m[2])
                    elif kind == "sap_doc":
                        code += "-" + m[2]
                refs.setdefault(kind, set()).add(code)
        elif kind == "year":
            if re.fullmatch("20[0-9]{2}", value):
                refs.setdefault("fiscal_year", set()).add(value)
        elif kind in {"movement", "operation"}:
            if value.upper() in (
                {"INGRESO", "EGRESO"} if kind == "movement" else {"BASE", "AJUSTE", "REVERSO"}
            ):
                refs.setdefault(kind, set()).add(value.upper())
        elif kind == "booking_date":
            if date := parse_date(value):
                refs.setdefault(kind, set()).add(date.isoformat())
        elif kind in {"receipt", "paid_on", "amount", "currency", "payer", "status"}:
            if kind in evidence and (key, value) != evidence[kind]:
                uncertain = True
            evidence[kind] = (key, value)
    if is_project_only:
        refs.pop("contract_no", None)
        refs.pop("matrix_row", None)
    if "movement" not in refs:
        refs.pop("booking_date", None)
        refs.pop("operation", None)
    if "payment_doc" not in refs:
        refs.pop("fiscal_year", None)
    if "matrix_row" in refs and not (
        refs.keys() & {"contract_no", "secop_id", "order_no", "project", "ascon", "process"}
    ):
        refs.pop("matrix_row")
    if any(len(v) > 1 for v in refs.values()):
        review = True
    pairs = tuple(sorted((k, next(iter(v))) for k, v in refs.items() if len(v) == 1))
    if not pairs:
        return None
    label, receipt = evidence.get("receipt", ("", ""))
    if not re.fullmatch(
        r"(?:[A-Z]{1,4}-)?[0-9]{3,14}(?:-20[0-9]{2})?", receipt.upper()
    ) or not receipt.strip("0"):
        receipt = ""
    kinds = {k for k, v in pairs}
    substantive = kinds - {"movement", "operation", "booking_date", "fiscal_year", "matrix_row"}
    if not substantive or not (
        "order_no" in kinds
        or "secop_id" in kinds
        and len(kinds) > 1
        or "process" in kinds
        and len(kinds) > 1
        or receipt
        or "payment_doc" in kinds
        or "sap_doc" in kinds
        or len(substantive) > 1
        and kinds & (_BOOK | {"ascon", "buppe"})
    ):
        return None
    locator = f"{sid}:{number}"
    # Conservar el vínculo contable de una anulación para cotejo, nunca
    # presentarla como comprobante de un giro o usarla de puente directo.
    if _VOID.search(" ".join(str(v) for v in row.values())) or ("operation", "AJUSTE") in pairs:
        return Entry(did, locator, pairs, review=True)
    if not receipt:
        return Entry(did, locator, pairs, review=review)

    def entry_value(k):
        return evidence.get(k, ("", ""))[1]

    date = parse_date(entry_value("paid_on"))
    amount = parse_amount(entry_value("amount"))
    currency = _norm(entry_value("currency"))
    cop = currency in {"cop", "pesos colombianos"} or (
        not currency and evidence.get("amount", ("",))[0].endswith(" cop")
    )
    total = ""
    if cop and amount is not None and amount > 0 and amount.as_tuple().exponent >= -2:
        total = format(amount, "f")
    payer = _norm(entry_value("payer")) in {"udea", "universidad de antioquia"}
    done = _norm(entry_value("status")) in {"realizado", "pagado", "girado", "efectuado", "exitoso"}
    review = (
        review
        or uncertain
        or bool(_NEGATIVE.search(_norm(raw)))
        or "declarada" in evidence.get("paid_on", ("",))[0]
    )
    paid = (
        payer
        and done
        and bool(date and total)
        and label
        in {
            "comprobante tesoreria",
            "comprobante de tesoreria",
            "comprobante de egreso",
            "numero de comprobante de egreso",
            "comprobante de pago",
        }
        and "declarada" not in evidence.get("paid_on", ("",))[0]
        and ("movement", "INGRESO") not in pairs
        and bool(kinds & {"order_no", "secop_id", "contract_no", "service_contract"})
        and not review
    )
    return Entry(
        did, locator, pairs, receipt.upper(), date.isoformat() if date else "", total, paid, review
    )


def iter_tables(folder: Path, doc_ids: set[str], stats: Counter) -> Iterator[Entry]:
    if not doc_ids:
        return
    with closing(open_tabular_store(Path(folder) / "tabular_store.sqlite", readonly=True)) as db:
        sheets = db.execute(
            """
            SELECT sheet_id,doc_id,columns_json FROM workbook_sheets
            WHERE doc_id IN (SELECT value FROM json_each(?))
            ORDER BY doc_id,sheet_index""",
            (json.dumps(sorted(doc_ids)),),
        )
        for sid, did, columns in sheets:
            plan = _plan(columns)
            if not plan:
                continue
            stats["sheets"] += 1
            for n, r, raw in db.execute(
                """SELECT excel_row_num,row_json,row_text FROM sheet_rows
                    WHERE sheet_id=? ORDER BY excel_row_num""",
                (sid,),
            ):
                stats["rows"] += 1
                if item := _extract(did, sid, n, plan, json.loads(r), raw):
                    stats["entries"] += 1
                    stats["receipts"] += bool(item.receipt)
                    stats["paid"] += item.paid
                    stats["review"] += item.review
                    yield item


def verify_tables(folder: Path, entries: list[Entry]) -> set[Entry]:
    """Rehacer la interpretación desde las filas originales con una sola conexión."""
    grouped = defaultdict(dict)
    for entry in entries:
        sid, sep, n = entry.locator.rpartition(":")
        if sep and n.isdigit() and len(n) <= 7:
            grouped[sid].setdefault(int(n), set()).add(entry)
    verified = set()
    with closing(open_tabular_store(Path(folder) / "tabular_store.sqlite", readonly=True)) as db:
        for sid, requested in grouped.items():
            info = db.execute(
                "SELECT doc_id,columns_json FROM workbook_sheets WHERE sheet_id=?", (sid,)
            ).fetchone()
            if not info or not (plan := _plan(info[1])):
                continue
            for n, r, raw in db.execute(
                """SELECT excel_row_num,row_json,row_text FROM sheet_rows
                    WHERE sheet_id=? AND excel_row_num IN (SELECT value FROM json_each(?))""",
                (sid, json.dumps(list(requested))),
            ):
                current = _extract(info[0], sid, n, plan, json.loads(r), raw)
                if current in requested[n]:
                    verified.add(current)
    return verified


def verify_table(folder: Path, entry: Entry) -> bool:
    return entry in verify_tables(folder, [entry])
