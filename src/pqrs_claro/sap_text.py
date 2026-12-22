"""Relaciones SAP y comprobantes legibles en un bloque literal de una fuente permitida.

El llamador fija el ámbito y verifica la huella de origen. No se infiere un vínculo
de una mera coincidencia de página, de un título ni de una ruta de archivo.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

from .corpus_entities import fold_ascii
from .corpus_text import open_corpus_text
from .sap_types import Entry
from .tabular_engine import parse_amount, parse_date
from .wave3_dossiers import _literal

# La consulta FTS solo escoge bloques candidatos. Todo identificador vuelve a
# extraerse de la cita literal después de la verificación de su SHA-256.
_PREFILTER = (
    "pedido* OR orden* OR contrato* OR convenio* OR sap OR pep OR "
    "comprobante* OR egreso* OR transferencia* OR crp OR proyecto* OR "
    "ascon* OR buppe* OR ednof* OR giro* OR secop OR co1 OR transaccion* OR "
    '"certificado de registro presupuestal"'
)
_QUICK = re.compile(
    r"(?:45|80)\d{8}|[A-Z]\d{2}-\d{3}|ASCON|BUPPE|EDNOF|PI20\d{2}|"
    r"\b(?:SAP|PEP|CRP|CO1|COMPROBANTE|EGRESO|TRANSFERENCIA|RECIBO)\b|"
    r"REGISTRO\s+PRESUPUESTAL|CRP|CONTRATO\s+DE\s+(?:PRESTACI\wN\s+DE\s+)?SERVICIO"
)
_NUM = r"\s*(?:(?:N(?:UMERO|UM|RO|O|[°º])?\.?|#)\s*)?[:#-]?\s*"
_TAIL = r"(?![\w/\-]|\.\w|\s*[-_/]\s*\d)"
_YEAR = r"(?:19|20)\d{2}"
_STRUCTURED = (
    r"(?:21\d{6}[-_]\d{3,10}(?:[-_]" + _YEAR + r")?"
    r"|(?:[A-Z]{1,8}(?:-[A-Z]{1,5})?[ -])?\d{1,9}(?:[-_/]|\s+DE\s+)"
    + _YEAR
    + r"|"
    + _YEAR
    + r"[-_/]\d{2,7})"
)
_CODES = {
    "secop_id": r"(CO1\.PCCNTR\.\d{4,15})",
    "process": r"(CO1\.(?:REQ|NTC|BDOS)\.\d{4,15})",
    "order_no": r"(?:ORDEN(?: DE (?:PEDIDO|COMPRA|SERVICIO))?|PEDIDO|CONTRATO)"
    r"(?: SAP)?" + _NUM + r"((?:45|80)\d{8})",
    "contract_no": r"(?:CONTRATO|CONVENIO)(?: INTERADMINISTRATIVO)?"
    + _NUM
    + r"("
    + _STRUCTURED
    + ")",
    "ascon": r"(ASCON[ _-]*\d{2}[-_]\d{2,5})",
    "buppe": r"(BUPPE[ _-]*20\d{2}[-_]\d{3,6})",
    "project": r"((?:PI20\d{2}|EDNOF\d{2})-\d{3,6}|[A-Z]\d{2}-\d{3,4})",
    "pep": r"(?:ELEMENTO )?PEP" + _NUM + r"([A-Z0-9]{1,10}(?:[./-][A-Z0-9]{1,10}){1,5})",
    "sap_doc": r"(?:DOCUMENTO(?: CONTABLE| DE REFERENCIA)? SAP|DOC\.? SAP|"
    r"COMPROBANTE SAP|REFERENCIA SAP)"
    + _NUM
    + r"(\d{10}(?:(?:[-/]|\s+EJERCICIO(?: FISCAL)?\s*:?\s*)"
    + _YEAR
    + r")?)",
    "crp": r"(?:CRP|CERTIFICADO DE REGISTRO PRESUPUESTAL)" + _NUM + r"(\d{10})",
    "service_contract": r"CONTRATO DE (?:PRESTACION DE )?SERVICIOS?" + _NUM + r"(\d{5,6})",
}
_PATTERNS = {kind: re.compile(r"(?<![\w./@-])" + expr + _TAIL) for kind, expr in _CODES.items()}
_RECEIPT = re.compile(
    r"\b(?:COMPROBANTE (?:DE )?(?:EGRESO|PAGO|GIRO|TRANSFERENCIA)|"
    r"EGRESO (?:DE )?TESORERIA|RECIBO DE EGRESO|TRANSFERENCIA (?:REALIZADA|EXITOSA))"
    + _NUM
    + r"((?:[A-Z]{1,5}-?)?\d{3,12}(?:-20\d{2})?)"
    + _TAIL
)
_MARKER = re.compile(r"\b(?:COMPROBANTE|EGRESO|TRANSFERENCIA|RECIBO|TESORERIA)\b")
_PAYER = re.compile(
    r"\b(?:ORDENANTE|PAGADOR[A]?|ENTIDAD (?:PAGADORA|ORDENANTE|GIRADORA)|"
    r"(?:PAGO|GIRO|TRANSFERENCIA) (?:EFECTUAD[OA]|REALIZAD[OA]) POR|"
    r"(?:GIRADO|PAGADO|DESEMBOLSADO) POR)\s*[:=-]?\s*(?:LA )?"
    r"(?:UNIVERSIDAD DE ANTIOQUIA|UDEA)\b"
)
_RECEIVER = re.compile(
    r"\b(?:BENEFICIARI[OA]|RECEPTOR[A]?|DESTINATARI[OA]|PAGADO A|A FAVOR DE|"
    r"TRANSFERENCIA A|PAGO A|RECAUDO DE)\s*[:=-]?\s*(?:LA )?"
    r"(?:UNIVERSIDAD DE ANTIOQUIA|UDEA)\b"
)
_STATUS = re.compile(
    r"\b(?:ESTADO(?: DE(?:L| LA)? (?:PAGO|TRANSFERENCIA|OPERACION|GIRO|TRANSACCION))?"
    r"\s*[:=-]\s*(?:PAGAD[OA]|EXITOS[OA]|REALIZAD[OA]|EFECTUAD[OA]|COMPLETAD[OA])|"
    r"(?:PAGO|GIRO|TRANSFERENCIA|TRANSACCION) (?:EXITOS[OA]|REALIZAD[OA]|EFECTUAD[OA]))\b"
)
_DATE = re.compile(
    r"\bFECHA (?:DE(?:L| LA)? )?(?:PAGO|GIRO|TRANSFERENCIA|DESEMBOLSO|EGRESO|TRANSACCION)"
    r"\s*[:=-]?\s*(\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}[/-]\d{1,2}[/-]\d{1,2})" + _TAIL
)
_AMOUNT = re.compile(
    r"\b(?:VALOR|TOTAL|IMPORTE|MONTO) (?:NETO )?(?:PAGADO|GIRADO|DESEMBOLSADO|"
    r"TRANSFERIDO|DEL PAGO|DEL GIRO|DE LA TRANSFERENCIA)"
    r"\s*[:=]?\s*(?P<prefix>COP\s*\$?|\$)?\s*(?P<number>\d[\d.,]*\d|\d)"
    r"(?:\s*(?P<suffix>COP|PESOS(?: COLOMBIANOS)?))?(?![\w,./-]|\s+\d)"
)
_VETO = re.compile(
    r"\b(?:SIMULACI\w*|EJEMPLO\w*|MANUAL|INSTRUCTIVO|PLANTILLA|SOLICITUD|"
    r"PROYECTADO|BORRADOR|PENDIENTE\w*|NO (?:SE |FUE |HA SIDO |ESTA )?(?:PAG\w*|GIR\w*|"
    r"REALIZ\w*|EFECTU\w*|APROBAD\w*|EXITOS\w*|TRANSF\w*)|SIN (?:PAGO|GIRAR|PAGAR)|"
    r"ANUL\w*|FALLID\w*|REVERS\w*|RECHAZ\w*|NEGAD\w*|CANCELAD\w*|DEVUELT\w*|"
    r"PRESUPUESTADO|AUTORIZACION DE PAGO|ORDEN DE PAGO|CUENTA DE COBRO|NOMINA|SALARIOS?|"
    r"USD|EUR|DOLARES?|EUROS?)\b"
)
_WRONG = re.compile(
    r"\b(?:OTRO|OTRA|NO (?:CORRESPONDE|APLICA|ASOCIADO|VINCULADO)|"
    r"AJENO|EXCLUIDO|SIN RELACION|COMPARADO|REEMPLAZA|EJEMPLO|MANUAL|INSTRUCTIVO)\b"
)
_SEPARATOR = re.compile(
    r"(?:[\s.,|;:/()#=-]|\b(?:Y|DE|DEL|LA|EL|EN|A|AL|CON|PARA|ID|NUMERO|CODIGO|"
    r"ASOCIAD[OA]|RELACIONAD[OA]|CORRESPONDE|CORRESPONDIENTE|SECOP|II|SAP|"
    r"PROYECTO|PROCESO|VINCULAD[OA])\b)*"
)
_SKIP_LINE = re.compile(r"https?://|www\.|@|[?&]\w+=", re.I)
_SINGLE = {"order_no", "sap_doc", "crp", "service_contract"}
_FINANCE = {"order_no", "sap_doc", "crp", "service_contract", "project", "ascon", "buppe"}


def _normalize(kind, raw):
    if kind in {"ascon", "buppe"}:
        return kind, re.sub(r"^[A-Z]+[ _-]*", kind.upper() + "-", raw).replace("_", "-")
    if kind == "pep":
        return "project", raw
    if kind == "sap_doc":
        return kind, re.sub(r"\s+EJERCICIO(?: FISCAL)?\s*:?\s*|/", "-", raw)
    if kind == "contract_no":
        return kind, re.sub(r"\s+DE\s+|[ _/]", "-", raw)
    return kind, raw


def _tokens(line):
    found = []
    for key, pattern in _PATTERNS.items():
        for match in pattern.finditer(line):
            if key == "pep" and not re.search(r"\d", match[1]):
                continue
            found.append((match.start(), match.end(), _normalize(key, match[1])))
    # El año del contrato, una clave que forma parte de otra o la repetición
    # del PEP dentro del campo etiquetado no constituyen referencias nuevas.
    end = -1
    result = []
    for start, stop, pair in sorted(found, key=lambda r: (r[0], -r[1])):
        if start >= end:
            result.append((start, stop, pair))
            end = stop
    return result


def _row_groups(line, tokens):
    if not tokens or _WRONG.search(line):
        return []
    groups = []
    refs = set()
    end = 0
    for start, stop, pair in tokens:
        between = line[end:start]
        if refs and (len(between) > 64 or not _SEPARATOR.fullmatch(between)):
            groups.append(refs)
            refs = set()
        refs.add(pair)
        end = stop
    groups.append(refs)
    return groups


def _consistent(refs):
    return len({k for k, _ in refs}) == len(refs)


def _money(line):
    for match in _AMOUNT.finditer(line):
        if not (match["prefix"] or match["suffix"]):
            continue
        value = parse_amount(match["number"])
        if value and value > 0 and value.as_tuple().exponent >= -2:
            yield format(value, "f")


def _receipt_entry(doc, locator, text, refs, review, page):
    identifiers = [v for line in text.splitlines() for v in _RECEIPT.findall(line)]
    if len(identifiers) != 1 or not _consistent(refs) or _WRONG.search(text):
        return None
    # El comprobante debe identificar un único evento, no un informe con
    # pagos heterogéneos. Nunca asociar títulos de extractos a otras líneas.
    if len(_RECEIPT.findall(page)) != 1 or "EXTRACTOS INDEPENDIENTES" in page:
        return None
    dates = [v for line in text.splitlines() for v in _DATE.findall(line)]
    values = [v for line in text.splitlines() for v in _money(line)]
    when = parse_date(dates[0]) if len(dates) == 1 else None
    amount = values[0] if len(values) == 1 else ""
    if not refs and not (amount or when):
        return None
    veto = bool(_VETO.search(page) or _RECEIVER.search(page))
    # Dos valores distintos, otra referencia del mismo tipo o una devolución
    # en otro bloque de la página invalidan la lectura automática del giro.
    page_refs = {pair for line in page.splitlines() for _, _, pair in _tokens(line)}
    if not _consistent(page_refs) or page_refs != refs:
        return None
    confirmed = bool(
        refs
        and not review
        and not veto
        and when
        and amount
        and len(_AMOUNT.findall(page)) == 1
        and len(_DATE.findall(page)) == 1
        and _PAYER.search(text)
        and _STATUS.search(text)
    )
    return Entry(
        doc,
        locator,
        tuple(sorted(refs)),
        identifiers[0],
        when.isoformat() if when else "",
        amount,
        confirmed,
        not confirmed,
    )


def _parse(doc, locator, raw, review=False, page_text=""):
    text = fold_ascii(raw).upper()
    if not re.search(r"\d", text):
        return set()
    result = set()
    all_refs = set()
    groups = []
    form = set()
    for line in text.splitlines():
        line = " ".join(line.split())
        if _SKIP_LINE.search(line) or not line:
            form = set()
            continue
        tokens = _tokens(line) if re.search(r"\d", line) else []
        pairs = {v for _, _, v in tokens}
        all_refs.update(pairs)
        groups.extend(_row_groups(line, tokens))
        # Campos contiguos en un formulario, sin texto libre de por medio.
        if (
            len(tokens) == 1
            and not _WRONG.search(line)
            and _SEPARATOR.fullmatch(line[: tokens[0][0]])
            and _SEPARATOR.fullmatch(line[tokens[0][1] :])
        ):
            form = form | pairs
            if len(form) > 1 and _consistent(form):
                groups.append(form)
        else:
            form = set()
    receipt = None
    if _MARKER.search(text) and _RECEIPT.search(text):
        page = fold_ascii(page_text).upper() if page_text else text
        # Si no es una ficha, la mención incidental de otro contrato en un
        # párrafo no lo vincula con el recibo.
        anchored = all(
            not (hits := _tokens(line))
            or _SEPARATOR.fullmatch(line[: hits[0][0]])
            or _RECEIPT.search(line)
            for line in text.splitlines()
        )
        if anchored:
            receipt = _receipt_entry(doc, locator, text, all_refs, review, page)
            if receipt:
                result.add(receipt)
    for refs in groups:
        if receipt and refs.issubset(receipt.refs):
            continue
        kinds = {k for k, _ in refs}
        if len(refs) > 1 and _consistent(refs) and (kinds & _FINANCE or "secop_id" in kinds):
            result.add(Entry(doc, locator, tuple(sorted(refs)), review=review))
        else:
            for pair in refs:
                if pair[0] in _SINGLE:
                    result.add(Entry(doc, locator, (pair,), review=review or not _consistent(refs)))
    return result


_BLOCK = """
    SELECT b.doc_id,b.block_id,b.line_start,b.line_end,b.literal_sha256,
           p.literal_text,p.method,p.needs_review,m.any_page_needs_review,
           m.text_origin
    FROM document_blocks b JOIN document_pages p USING(doc_id,page_no)
    JOIN document_text_meta m USING(doc_id)
    WHERE b.block_id=? AND b.doc_id=?"""


def _extract(db, doc, locator, marked):
    row = db.execute(_BLOCK, (locator, doc)).fetchone()
    if not row:
        return set()
    quote = _literal(row)
    if not quote:
        return set()
    review = bool(
        doc in marked
        or row["needs_review"]
        or row["any_page_needs_review"]
        or row["method"] != "native"
        or row["text_origin"] != "native"
        or "Extractos independientes" in row["literal_text"]
    )
    return _parse(doc, locator, quote, review, row["literal_text"])


def _review_docs(folder, doc_ids):
    path = folder / "corpus_master.sqlite"
    if not path.is_file():
        return set()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return {
            d
            for (d,) in db.execute(
                "SELECT doc_id FROM documents WHERE needs_review=1 AND doc_id IN "
                "(SELECT value FROM json_each(?))",
                (json.dumps(sorted(doc_ids)),),
            )
        }


def iter_text(folder: Path, doc_ids: set[str], stats: Counter) -> Iterator[Entry]:
    if not doc_ids:
        return
    marked = _review_docs(folder, doc_ids)
    with closing(open_corpus_text(folder / "corpus_text.sqlite", readonly=True)) as db:
        rows = db.execute(
            """
            SELECT doc_id,block_id,clean_text FROM blocks_fts WHERE blocks_fts MATCH ?
            AND doc_id IN (SELECT value FROM json_each(?))
            """,
            (_PREFILTER, json.dumps(sorted(doc_ids))),
        )
        for did, bid, raw in rows:
            if did not in doc_ids or not _QUICK.search(raw.upper()):
                continue
            stats["text_blocks"] += 1
            for item in sorted(_extract(db, did, bid, marked), key=lambda x: (x.refs, x.receipt)):
                stats["text_entries"] += 1
                stats["text_review"] += int(item.review)
                stats["text_paid"] += int(item.paid)
                stats["text_receipt"] += int(bool(item.receipt))
                stats["text_links"] += int(len(item.refs) > 1)
                yield item


def verify_text(folder: Path, entry: Entry) -> bool:
    marked = _review_docs(folder, {entry.doc_id})
    with closing(open_corpus_text(folder / "corpus_text.sqlite", readonly=True)) as db:
        return entry in _extract(db, entry.doc_id, entry.locator, marked)
