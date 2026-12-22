"""Conciliación a demanda de documentos de pago con originales de Tesorería.

El índice FTS local sirve para localizar páginas. Una mención, un informe de
legalización o una orden de pago no constituyen un comprobante de ejecución.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal

import pymupdf

from .corpus_entities import fold_ascii
from .sap_index import PROJECTS, _read
from .sap_text import (
    _DATE,
    _PAYER,
    _RECEIVER,
    _VETO,
    _WRONG,
    _money,
    _tokens,
)
from .sap_types import Entry
from .tabular_engine import parse_date

_NUMBER = r"(?:\s+(?:N(?:UMERO|RO|O|°)?\.?|#))?\s*[:#-]?\s*"
_RECEIPT = re.compile(
    r"^(?:COMPROBANTE (?:DE )?(?:EGRESO|TESORERIA|TRANSFERENCIA|GIRO|PAGO)|"
    r"RECIBO DE EGRESO|EGRESO DE TESORERIA)"
    + _NUMBER
    + r"((?:[A-Z]{1,5}-?)?\d{3,12}(?:-20\d{2})?)$",
    re.M,
)
_PAYMENT = re.compile(
    r"^(?:DOCUMENTO (?:DE )?PAGO(?: SAP)?|DOC\.? (?:DE )?PAGO)" + _NUMBER + r"(\d{6,12})$",
    re.M,
)
_BENEFICIARY = re.compile(
    r"^(?:NOMBRE (?:DEL|DE LA) )?(?:BENEFICIARI[OA]|DESTINATARI[OA]|A FAVOR DE|PAGADO A)"
    r"\s*[:=-]\s*([A-Z][A-Z& .'-]{3,120})$",
    re.M,
)
_CONCEPT = re.compile(r"^CONCEPTO(?: DEL (?:PAGO|GIRO))?\s*[:=-]\s*(.{3,240})$", re.M)
_SUCCESS = re.compile(
    r"^(?:ESTADO(?: DE(?:L| LA)? (?:PAGO|TRANSFERENCIA|OPERACION|GIRO|TRANSACCION))?"
    r"\s*[:=-]\s*(?:PAGAD[OA]|EXITOS[OA]|REALIZAD[OA]|EFECTUAD[OA]|COMPLETAD[OA])|"
    r"(?:PAGO|GIRO|TRANSFERENCIA|TRANSACCION) (?:EXITOS[OA]|REALIZAD[OA]|EFECTUAD[OA]))$",
    re.M,
)
_EXCLUDE = re.compile(
    r"\b(?:INFORME|RESUMEN|RELACION DE PAGOS|CONSOLIDADO|COTIZACION|PRESUPUESTO|"
    r"EXTRACTOS INDEPENDIENTES|PRUEBA|MODELO|SIN CONFIRMAR|SIN EJECUTAR|"
    r"SIN BENEFICIARIO|NO EJECUTAD\w*|EN PROCESO|EN TRAMITE|PROGRAMAD\w*)\b"
)
_ADJUSTMENTS = {
    "reversals": re.compile(r"\b(?:REVERS\w*|CONTRAASIENTO\w*|CONTRACARGO\w*)\b"),
    "refunds": re.compile(r"\b(?:DEVOLUC\w*|DEVUELT\w*|REINTEGRO\w*|REEMBOLS\w*)\b"),
    "cancellations": re.compile(r"\b(?:ANUL\w*|CANCELAD\w*|CANCELACION)\b"),
}
_CORRECTION = re.compile(
    r"^(ANULACION|REVERSO|REVERSA|DEVOLUCION|REINTEGRO|CANCELACION)"
    r" (?:DE |DEL )?(COMPROBANTE (?:DE )?(?:EGRESO|TESORERIA|TRANSFERENCIA|GIRO|PAGO)"
    r"|DOCUMENTO (?:DE )?PAGO(?: SAP)?)" + _NUMBER + r"(\d{5,12})$",
    re.M,
)
_ADVANCE = re.compile(r"\b(?:ANTICIPOS?|PAGO ANTICIPADO|ADELANTO)\b")
_PLACEHOLDER = re.compile(
    r"\b(?:N/?A|PENDIENTE|VARIOS|NINGUN\w*|SIN DATOS|NO APLICA|POR DEFINIR|"
    r"NO IDENTIFICAD\w*|DESCONOCID\w*|NO REGISTRAD\w*)\b"
)
_DIRECT = re.compile(
    r"^(?:(?:ID (?:DE(?:L)? )?)?(?:CONTRATO|CONVENIO|SECOP)(?: SECOP)?(?: II)?"
    + _NUMBER
    + r"CO1\.PCCNTR\.\d{4,15}|"
    r"(?:PEDIDO|ORDEN(?: DE (?:COMPRA|SERVICIO|PEDIDO))?|CONTRATO) SAP"
    + _NUMBER
    + r"(?:45|80)\d{8})$",
    re.M,
)


@dataclass(frozen=True)
class _Voucher:
    receipt: str
    payment: str
    day: str
    amount: Decimal
    beneficiary: str
    concept: str
    refs: frozenset
    kind: str


def _extract(text):
    """Solo formularios con un evento en la página y campos no ambiguos."""
    lines = [" ".join(line.split()) for line in fold_ascii(text).upper().splitlines()]
    page = "\n".join(lines)
    ids, docs = _RECEIPT.findall(page), _PAYMENT.findall(page)
    if _EXCLUDE.search(page):
        return None
    correction = _CORRECTION.findall(page)
    if len(correction) == 1 and not ids and not docs:
        # Una nota independiente es motivo de revisión aun sin repetir el pago.
        # El importe no se descuenta ni se atribuye a un convenio.
        action, label, number = correction[0]
        kind = next(k for k, p in _ADJUSTMENTS.items() if p.fullmatch(action))
        receipt, payment = ("", number) if label.startswith("DOCUMENTO") else (number, "")
        return _Voucher(receipt, payment, "", Decimal(0), "", "", frozenset(), kind)
    if len(ids) != 1 or len(docs) > 1:
        return None
    if _RECEIPT.search(page).start() > 220:
        return None
    days = _DATE.findall(page)
    when = parse_date(days[0]) if len(days) == 1 else None
    amounts = [Decimal(n) for line in lines for n in _money(line)]
    names, concepts = _BENEFICIARY.findall(page), _CONCEPT.findall(page)
    refs = frozenset(pair for line in lines for _, _, pair in _tokens(line))
    events = [k for k, p in _ADJUSTMENTS.items() if p.search(page)]
    # Una anulación bloquea la contabilización incluso cuando no repite los
    # demás campos del original. Nunca convertirla en un segundo giro.
    if events:
        kind = events[0] if len(events) == 1 else "ambiguous"
    elif (
        not when
        or len(amounts) != 1
        or len(names) != 1
        or len(concepts) != 1
        or _PLACEHOLDER.search(names[0])
        or _PLACEHOLDER.search(concepts[0])
        or _VETO.search(page)
        or re.search(r"\b(?:SUBCONTRATO|TERCERO|PAGO PARCIALMENTE ANULADO)\b", page)
        or _WRONG.search(page)
        or _RECEIVER.search(page)
        or len(_PAYER.findall(page)) != 1
        or not any(_PAYER.fullmatch(line) for line in lines)
        or len(re.findall(r"^(?:PAGADOR[A]?|ORDENANTE|ENTIDAD PAGADORA)\b", page, re.M)) > 1
        or len(re.findall(r"^ESTADO\b", page, re.M)) > 1
        or len(_SUCCESS.findall(page)) != 1
        or len(dict(refs)) != len(refs)
        or not _DIRECT.search(page)
    ):
        kind = "ambiguous"
    else:
        kind = "advances" if _ADVANCE.search(page) else "verified_payments"
    return _Voucher(
        ids[0],
        docs[0] if docs else "",
        when.isoformat() if when else "",
        amounts[0] if amounts else Decimal(0),
        names[0] if names else "",
        concepts[0] if concepts else "",
        refs,
        kind,
    )


def _literal_pdf(path, number, literal):
    """No aceptar un comprobante creado o modificado solo en el índice."""
    try:
        if path.suffix.lower() != ".pdf":
            return False
        with pymupdf.open(path, filetype="pdf") as pdf:
            if pdf.needs_pass or not 1 <= number <= len(pdf):
                return False
            text = pdf[number - 1].get_text("text", sort=True)
            return text.replace("\r\n", "\n").replace("\r", "\n") == literal
    except (OSError, ValueError, RuntimeError):
        return False


def _hits(bridge, scope, terms, verified):
    # Validar por documento antes de obtener el literal, incluidos ámbito,
    # autorización, vigencia, sensibilidad y huella del archivo de origen.
    from .sap_review import _visible

    folder = bridge.corpus_dir
    with (
        closing(_read(folder, "corpus_master.sqlite")) as master,
        closing(_read(folder, "corpus_text.sqlite")) as text,
    ):
        master.row_factory = sqlite3.Row
        pages = set()
        terms = sorted(terms)
        for i in range(0, len(terms), 64):
            query = " OR ".join(f'"{n}"' for n in terms[i : i + 64])
            pages.update(
                text.execute(
                    """SELECT DISTINCT doc_id,page_no FROM blocks_fts
                WHERE blocks_fts MATCH ?""",
                    (query,),
                )
            )
        for did, number in sorted(pages):
            row = text.execute(
                """SELECT sha256 FROM document_text_meta
                WHERE doc_id=? AND text_origin='native' AND any_page_needs_review=0""",
                (did,),
            ).fetchone()
            if not row:
                continue
            key = did, row[0], "documental"
            if key not in verified:
                verified[key] = _visible(
                    bridge,
                    master,
                    scope,
                    Entry(did, "", ()),
                    row[0],
                    "documental",
                )
            if not verified[key]:
                continue
            record = text.execute(
                """SELECT literal_text FROM document_pages WHERE doc_id=? AND page_no=?
                AND method='native' AND needs_review=0""",
                (did, number),
            ).fetchone()
            if record:
                voucher = _extract(record[0])
                if not voucher or _literal_pdf(verified[key], number, record[0]):
                    yield did, number, row[0], voucher


def _keys(v):
    return {(k, n) for k, n in (("receipt", v.receipt), ("payment_doc", v.payment)) if n}


def _references(rows, report):
    found = defaultdict(list)
    for link, entry, day, _ in rows:
        r = dict(entry.refs)
        if (
            entry.review
            or r.get("movement", "EGRESO") != "EGRESO"
            or r.get("operation", "BASE") != "BASE"
            or not day
            or not report["start"] <= day <= report["end"]
        ):
            continue
        year = r.get("fiscal_year") or day[:4]
        for kind, value in (("receipt", entry.receipt), ("payment_doc", r.get("payment_doc", ""))):
            if re.fullmatch(r"(?:[A-Z]{1,5}-?)?\d{3,12}(?:-20\d{2})?", value):
                found[kind, value].append((link, year, entry))
    return found


def _owner(v, refs, owners, report):
    """Comprobar el tipo de número, ejercicio, contrato directo y fechas."""
    if not v.day or not report["start"] <= v.day <= report["end"]:
        return ""
    codes = dict(v.refs)
    official = codes.get("secop_id")
    order = ("order_no", codes.get("order_no"))
    orders = owners.get(order, set())
    if order[1] and (len(orders) != 1 or (official and official not in orders)):
        return ""
    if not official and len(orders) == 1:
        official = next(iter(orders))
    if not official:
        return ""
    for pair in v.refs:
        if pair[0] in PROJECTS and owners.get(pair) != {official}:
            return ""
    common = _keys(v) & refs.keys()
    if not common:
        return ""
    for key in common:
        linked = [(link, e) for link, year, e in refs[key] if year == v.day[:4]]
        if not linked or {link.official for link, _ in linked} != {official}:
            return ""
        for link, entry in linked:
            if not link.start or not link.end or not link.start <= v.day <= link.end:
                return ""
            if entry.receipt and v.receipt != entry.receipt:
                return ""
            other = dict(entry.refs).get("payment_doc")
            if other and v.payment and other != v.payment:
                return ""
            if entry.paid and (entry.paid_on != v.day or Decimal(entry.amount or 0) != v.amount):
                return ""
    return official


def reconcile(bridge, scope, report, paths, entries, evidence, *, audit=None, verified=None):
    """Regresa solo recuentos. El detalle opcional contiene ubicaciones y estados."""
    refs = _references([*entries, *evidence], report)
    stats = dict(
        receipts_checked=len({n for k, n in refs if k == "receipt"}),
        payment_documents_checked=len(
            {(n, y) for (k, n), values in refs.items() if k == "payment_doc" for _, y, _ in values}
        ),
        original_receipts=0,
        verified_payments=0,
        advances=0,
        reversals=0,
        refunds=0,
        cancellations=0,
        beneficiaries=0,
        duplicates=0,
        ambiguous=0,
        candidate_pages=0,
    )
    if (
        not refs
        or not scope.get("allowed_collection_ids")
        or not getattr(bridge, "corpus_dir", None)
    ):
        return stats
    owners = defaultdict(set)
    for link in paths:
        owners[link.ref].add(link.official)
    records = defaultdict(list)
    by_number = defaultdict(set)
    visited = set()
    if verified is None:
        verified = {}
    try:
        # Una devolución separada puede citar únicamente el número del recibo
        # descubierto por el documento SAP. Buscarlo una sola vez más.
        wanted = set(refs)
        for _pass in range(2):
            if not wanted:
                break
            for did, page, sha, v in _hits(bridge, scope, {n for _, n in wanted}, verified):
                if (did, page) in visited:
                    continue
                visited.add((did, page))
                stats["candidate_pages"] += 1
                if not v or not _keys(v).intersection(wanted):
                    continue
                key = v.receipt or "payment-" + v.payment, v.day[:4]
                records[key].append((v, did, page, sha))
                for pair in _keys(v):
                    by_number[pair].add(key)
            wanted = set(by_number) - refs.keys()
    except (OSError, sqlite3.Error):
        stats["unavailable"] = 1
        return stats
    names = set()
    details = []
    for key, group in records.items():
        unique = {v for v, *_ in group}
        stats["duplicates"] += len(group) - len(unique)
        changes = {v.kind for v in unique if v.kind in _ADJUSTMENTS}
        for change in changes:
            stats[change] += 1
        disposition = "ambiguous"
        if len(unique) == 1 and not changes:
            v = next(iter(unique))
            collision = any(len(by_number[pair]) != 1 for pair in _keys(v))
            if v.kind != "ambiguous" and _keys(v).intersection(refs):
                stats["original_receipts"] += 1
                if not collision and _owner(v, refs, owners, report):
                    disposition = v.kind
                    names.add(v.beneficiary)
                    stats[disposition] += 1
        if changes:
            disposition = "adjusted"
        elif disposition == "ambiguous":
            stats["ambiguous"] += 1
        if audit is not None:
            details.extend(
                dict(
                    doc_id=d,
                    page_no=p,
                    sha256=sha,
                    receipt=v.receipt,
                    payment_doc=v.payment,
                    kind=v.kind,
                    result=disposition,
                )
                for v, d, p, sha in group
            )
    stats["beneficiaries"] = len(names)
    if audit is not None:
        audit["treasury"] = details
    return stats
