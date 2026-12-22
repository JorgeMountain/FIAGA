"""Ejemplo trazable de conciliación. No calcula importes ni autoriza entregar el libro."""

from __future__ import annotations

import hashlib
import re

from .sap_index import PROJECTS


def _chunk(item):
    sheet, sep, row = item.locator.rpartition(":")
    if not sep or not row.isdigit():
        return ""
    idx = sheet.removeprefix(f"sht_{item.doc_id}_")
    if not idx.isdigit():
        return ""
    return f"{item.doc_id}:s{int(idx)}:r{int(row)}"


def _label(code):
    return re.sub(r"^(ASCON|BUPPE)-", r"\1", code)


def _hash(quote):
    return hashlib.sha256(quote.encode()).hexdigest()


def example(bridge, scope, paths, evidence, detail):
    """Usar una sola ruta completa y reproducible. La selección no depende del monto."""
    linked = [
        p
        for p in paths
        if p.cross
        and p.anchor.locator != p.cross.locator
        and p.ref[0] in PROJECTS
        and _chunk(p.anchor)
        and _chunk(p.cross)
    ]
    if not linked:
        return []
    link = min(linked, key=lambda p: (int(dict(p.anchor.refs)["matrix_row"].split("-")[1]), p.ref))
    items = [("project", link.anchor), ("cross", link.cross)]
    vouchers = sorted(
        (
            (d, e.receipt, e.doc_id, e.locator, e)
            for path, e, d, w in evidence
            if path == link and w == "inside" and dict(e.refs).get("payment_doc") and _chunk(e)
        ),
        key=lambda pair: pair[:4],
    )
    if vouchers:
        items.append(("booking", vouchers[0][-1]))
    orders = sorted(
        (d, e.doc_id, e.locator, e)
        for path, e, d, w in detail
        if path == link
        and w == "inside"
        and dict(e.refs).get("order_no")
        and dict(e.refs).get("payment_doc")
        and _chunk(e)
        and all(_chunk(e) != _chunk(old) for _, old in items)
    )
    if orders:
        items.append(("order", orders[0][-1]))
    ids = [_chunk(item) for _, item in items]
    _, chunks = bridge.resolve_selected(
        list(dict.fromkeys(e.doc_id for _, e in items)),
        scope["case_id"],
        scope["allowed_collection_ids"],
        chunk_ids=ids,
        verify_sha=True,
    )
    selected = {
        c["chunk_id"]: c
        for c in chunks
        if not c.get("needs_review")
        and c.get("origin_case_id") in (None, scope["case_id"])
        and c.get("lane") == "tabular"
    }
    result = []
    for (kind, item), cid in zip(items, ids, strict=True):
        c = selected.get(cid)
        if not c:
            return []
        ref = dict(item.refs)
        detail = dict(
            kind=kind,
            official=link.official,
            project=_label(link.ref[1]),
            reference=dict(link.anchor.refs)["contract_no"],
            row=dict(link.anchor.refs)["matrix_row"],
            literal=_hash(c["quote"]),
        )
        if kind == "order":
            detail.update(order=ref["order_no"], payment_doc=ref["payment_doc"])
        if kind == "booking":
            detail.update(
                receipt=item.receipt, day=ref["booking_date"], payment_doc=ref["payment_doc"]
            )
        result.append(
            {
                **c,
                "role": "historical_evidence"
                if c["category"] == "historical_attachment"
                else "fact",
                "sap_citation": detail,
                "reason": "Cotejo de proyecto y registros. Verificar el giro en Tesorería.",
            }
        )
    return result


def paragraphs(supports, inventory_chunk):
    """Exigir las citas de las dos hojas y, para el movimiento, su propia fila."""
    items = {}
    for s in supports:
        detail = s.get("sap_citation")
        if not isinstance(detail, dict):
            continue
        if s.get("needs_review") or _hash(s.get("quote", "")) != detail.get("literal"):
            return []
        kind = detail.get("kind")
        if kind in items:
            return []
        items[kind] = s
    if not {"project", "cross"} <= items.keys():
        return []
    a, b = items["project"], items["cross"]
    info = a["sap_citation"]
    code, project = info.get("official", ""), info.get("project", "")
    if (
        a.get("source_id") != b.get("source_id")
        or not re.fullmatch(r"CO1\.PCCNTR\.\d{3,15}", code)
        or not re.fullmatch(r"[A-Z0-9-]{4,32}", project)
        or code not in b["quote"].upper()
        or project not in _label_in_quote(a["quote"])
        or any(
            any(
                s["sap_citation"].get(k) != info.get(k)
                for k in ("row", "official", "project", "reference")
            )
            for s in items.values()
        )
    ):
        return []
    ids = [inventory_chunk, b["chunk_id"], a["chunk_id"]]
    result = [
        dict(
            text=f"La matriz de Ingeniería vincula el contrato {code} de SECOP II "
            f"con el proyecto {project}.",
            cited_chunk_ids=ids,
        )
    ]
    order = items.get("order")
    if order:
        doc = order["sap_citation"]
        number = doc.get("order", "")
        quote = order["quote"].upper()
        if (
            re.fullmatch(r"(?:45|80)\d{8}", number)
            and project in _label_in_quote(quote)
            and number in quote
            and "ORDEN PEDIDO" in quote
            and "EGRESO" in quote
            and doc.get("payment_doc")
            and doc["payment_doc"] in quote
        ):
            result.append(
                dict(
                    text=f"La contabilidad de {project} registra la orden de pedido "
                    f"{number} junto con un documento de pago. La orden por sí sola "
                    "no acredita un desembolso a la contraparte.",
                    cited_chunk_ids=[*ids, order["chunk_id"]],
                )
            )
    c = items.get("booking")
    if c:
        detail = c["sap_citation"]
        day = detail.get("day", "")
        quote = c["quote"].upper()
        if (
            project in _label_in_quote(quote)
            and re.fullmatch(r"\d{4}-\d\d-\d\d", day)
            and day in quote
            and "EGRESO" in quote
            and "COMPROBANTE TESORER" in quote
            and detail.get("receipt")
            and detail["receipt"] in quote
            and detail.get("payment_doc")
            and detail["payment_doc"] in quote
        ):
            result.append(
                dict(
                    text=f"Para el proyecto {project} se localizó un registro de egreso "
                    f"del {day[8:]}/{day[5:7]}/{day[:4]} con referencias a un documento de pago "
                    "y a un comprobante de Tesorería. Para establecer el importe girado por la "
                    "Universidad, falta cotejar el beneficiario y el concepto en el comprobante "
                    "original.",
                    cited_chunk_ids=[*ids, c["chunk_id"]],
                )
            )
    return result


def _label_in_quote(quote):
    return re.sub(r"\b(ASCON|BUPPE)[ -](?=\d)", r"\1", quote.upper())
