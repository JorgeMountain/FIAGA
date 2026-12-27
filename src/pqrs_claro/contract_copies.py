"""Localizar originales por nombres cuando la petición no proporciona un identificador."""

from __future__ import annotations

import re

from .corpus_entities import fold_ascii
from .field_routing import flat, route
from .retrieval_local import _CUTOFF, _EFFECTIVE, _SIGNED, _identifiers, _iso, _labelled_date
from .retrieval_query import extract_query_tokens

_COPY = re.compile(
    r"\b(?:copia|adjunt\w*|remit\w*|entreg\w*)\b[^.;\n]{0,64}\b(?:contrato|convenio)\b", re.I
)
_NAME = re.compile(r"\b[A-Z][A-Za-z]{2,}\b(?:[ \t]+[A-Z][A-Za-z]{2,}\b){0,5}")
_GENERIC = frozenset(
    "solicito contrato convenio entidad publicas privadas copia adjuntar remitir empresa "
    "formato digital suscrito solicitud objeto proyecto servicio servicios nacional "
    "municipio departamento ciudad informacion entrega presente senores".split()
)
_SECONDARY = re.compile(
    r"\b(?:acta|estudio previo|borrador|propuesta|modelo|poliza|otrosi|informe|"
    r"liquidacion|adicion|respuesta|peticion|certificacion)\b"
)
_CODE = re.compile(r"\b[a-z]{2,8}\d{1,5}[-/]\d{2,8}\b", re.I)


def copy_clues(query):
    """Un nombre compuesto y una pista independiente, ambos aportados por la consulta."""
    request = _COPY.search(query)
    if (
        not request
        or _SECONDARY.search(flat(request[0]))
        or route(query).specific
        or _identifiers(query)
        or _CODE.search(query)
    ):
        return []
    words = set(extract_query_tokens(query)) - _GENERIC
    groups = []
    for match in _NAME.finditer(fold_ascii(query)):
        parts = match[0].lower().split()
        if any(part not in words for part in parts):
            continue
        if len(set(parts)) == len(parts) and parts not in groups:
            groups.append(parts)
            if len(groups) == 16:
                break
    searches = []
    for group in groups:
        if len(group) < 2:
            continue
        other = dict.fromkeys(
            w for g in groups if set(g).isdisjoint(group) for w in g if len(w) >= 4
        )
        if other:
            searches.append((" ".join(group[:2]), tuple(other)[:10]))
    return searches[:4]


def _passages(db, doc, phrase, other, cutoff):
    """Confirmar el encabezado y las señales en el texto, no solo en la carpeta."""
    rows = db.execute(
        """SELECT block_id,clean_text FROM document_blocks
           WHERE doc_id=? ORDER BY seq LIMIT 96""",
        (doc["doc_id"],),
    ).fetchall()
    if not rows:
        return []
    head = flat(rows[0]["clean_text"][:220])
    if not re.search(r"\b(?:contrato|convenio)\b", head) or _SECONDARY.search(head):
        return []
    blocks = [(r["block_id"], flat(r["clean_text"])) for r in rows]
    if f" {phrase} " not in f" {blocks[0][1]} ":
        return []
    if cutoff:
        dates = [_iso(doc["doc_date"])]
        for row in rows:
            body = fold_ascii(row["clean_text"]).lower()
            dates.extend(_labelled_date(pattern, body) for pattern in (_SIGNED, _EFFECTIVE))
        if any(date and date > cutoff for date in dates):
            return []
    # El objeto y la contraparte pueden aparecer en distintos bloques del mismo original.
    matched = [(len(set(body.split()).intersection(other)), bid) for bid, body in blocks]
    hits, context = max(matched, key=lambda item: item[0])
    if not hits:
        return []
    code = next((r["block_id"] for r in rows[:8] if _CODE.search(r["clean_text"])), None)
    if code and context in {blocks[0][0], code}:
        # Si las dos pistas ya están en el encabezado, aprovechar la reserva
        # libre para el objeto que concuerda con la petición y sus localizadores.
        context = next(
            (bid for bid, body in blocks[1:8] if bid != code
             and "objeto" in body.split() and set(body.split()).intersection(other)),
            context,
        )
    ids = [blocks[0][0], context]
    if code:
        ids.append(code)
    return list(dict.fromkeys(ids))


def named_copy_blocks(db, query, auth_sql, auth_params, reference_date):
    """Reservar hasta dos originales para cotejo sin atribuirles identidad contractual."""
    clues = copy_clues(query)
    if not clues:
        return {}
    cutoff = _labelled_date(_CUTOFF, fold_ascii(query).lower()) or _iso(reference_date)
    choices = {}
    for phrase, other in clues:
        # El índice de documentos contiene solo un extracto de cabecera. La
        # segunda señal puede estar en otra página y se coteja en _passages.
        rows = db.execute(
            f"""SELECT d.doc_id,d.title,d.doc_date,d.year,d.ext,d.needs_review
                FROM docs_fts CROSS JOIN master.documents d ON d.doc_id=docs_fts.doc_id
                WHERE docs_fts MATCH ? AND {auth_sql}
                AND d.doc_family='contract_record' AND d.lane='documental'
                AND d.case_id IS NULL AND d.extract_status='ready'
                ORDER BY rank LIMIT 12""",
            [f'"{phrase}"', *auth_params],
        )
        for position, row in enumerate(rows):
            did = row["doc_id"]
            title = flat(row["title"])
            if did in choices or _SECONDARY.search(title):
                continue
            if cutoff and row["year"] and int(row["year"]) > int(cutoff[:4]):
                continue
            bids = _passages(db, row, phrase, other, cutoff)
            if bids:
                # El rótulo firmado desempata, nunca demuestra por sí solo una firma.
                order = (
                    not re.search(r"\bfirmad[oa]\b", title),
                    row["ext"].lower() != ".pdf",
                    bool(row["needs_review"]),
                    position,
                )
                choices[did] = (order, bids)
    # Una versión preliminar puede participar en la búsqueda normal, pero no
    # ocupa una reserva si hay una copia expresamente rotulada como firmada.
    if not choices:
        return {}
    ordered = sorted(choices, key=lambda d: choices[d][0])
    unsigned = choices[ordered[0]][0][0]
    return {did: choices[did][1] for did in ordered[:2] if choices[did][0][0] == unsigned}
