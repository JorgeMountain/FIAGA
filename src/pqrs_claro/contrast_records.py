"""Atribuir versiones documentadas sin decidir cuál debe prevalecer.

El texto libre del lector y el de los pendientes nunca son fuente para escribir.
Los vínculos del pendiente solo delimitan los fragmentos que deben cotejarse.
"""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal

from .contract_modifications import extension_paragraphs
from .partial_records import _AMOUNT, receipt_fields
from .retrieval_local import _CHANGE, _EXTENSION, _SECOP, _secop_ids
from .secop_partial import pesos
from .source_scope import _plain_lexical_text as plain
from .source_scope import source_in_scope, tokenize
from .source_validity import parse_date_text
from .tabular_report import norm

# Número y vigencia del instrumento. No confundir el número con el de una cuenta.
_NUMBER_YEAR = re.compile(r"(?<![\w.-])(\d{1,8})\s+(?:de|del)\s+(20\d\d)\b", re.I)
_INSTRUMENT = re.compile(
    r"\b(?:contrato|convenio|instrumento)(?: interadministrativo)?\s+"
    r"(?:n(?:\.?[º°]|ro\.?|o\.?|umero|\.)?\s*)?(\d{1,8})\s*(?:del?|[-–—/])\s*(20\d\d)\b",
    re.I,
)
_MONEY_FIELD = re.compile(
    r"\b(?:valor (?:inicial|final|total)|total del (?:contrato|convenio))\s*:?\s*"
    r"(\$\s*\d{1,3}(?:\.\d{3})+(?:,\d{2})?)(?!\d|[.,]\d)", re.I,
)
_PAYMENT_CONTEXT = re.compile(
    r"(\b(?:pago|abono|anticipo|desembolso|cuota) (?:correspondiente |equivalente )?"
    r"(?:(?:al|del|de|de un) )?\d{1,3}(?:[.,]\d{1,2})? ?(?:%|PTO|PCT|por ciento) del(?: valor)?)"
    r"(?: [\d.,]+){0,6} $", re.I,
)


def _amount_literal(match):
    """Conservar el concepto del pago aunque el PDF intercale columnas de importes."""
    context = _PAYMENT_CONTEXT.search(match.string, max(0, match.start() - 220), match.start())
    if not context:
        return f"«{match[0]}»"
    if context.end(1) + 1 == match.start():
        return f"«{match.string[context.start():match.end()]}»"
    return f"«{context[1]}» […] «{match[0]}»"


def _disputes(items):
    return [p for p in items if p.get("basis") == "contradiction"]


def _tabular(source):
    return (source.get("lane") or (source.get("retrieval_metadata") or {}).get("lane")) == "tabular"


def _linked_record(anchor, source, rows, cols):
    """Vincular solo una fila de la misma hoja y versión de la consulta reproducida."""
    if any(not source.get(k) or source[k] != anchor.get(k)
           for k in ("source_id", "sha256", "version", "page")):
        return None
    number = source.get("line_start")
    prefix = f"{source['source_id']}:s{source['page']}:r"
    if (not anchor["chunk_id"].startswith(prefix) or not number or not source.get("quote")
            or source["chunk_id"] != f"{prefix}{number}" or source.get("line_end") != number):
        return None
    for matches in rows.values():
        if len(matches) != 1 or matches[0]["excel_row_num"] != number:
            continue
        row = matches[0]
        cells = set(source["quote"].splitlines()[-1].split(" | "))
        if all(f"{cols[k]}: {row['data'][cols[k]]}" in cells for k in ("id", "party")):
            return row
    return None


def _matrix_pairs(finding, pending):
    from .matrix_periods import period_citations

    report = finding.get("tabular_result") or {}
    if report.get("mode") != "records":
        return
    cols = report["columns"]
    rows = defaultdict(list)
    for row in report["records"]:
        ref = row["data"].get(cols["id"]) or ""
        if match := _NUMBER_YEAR.fullmatch(str(ref).strip()):
            rows[match.groups()].append(row)
    supports = {s["chunk_id"]: s for s in finding["supports"]}
    anchors = [s for s in supports.values() if s.get("tabular_query")]
    for gap in _disputes(pending):
        linked = set(gap.get("linked_chunk_ids") or [])
        if not linked or not linked <= supports.keys():
            continue
        direct = [supports[cid] for cid in linked if _tabular(supports[cid])]
        if direct:
            if len(anchors) == len(direct) == 1 and len(linked) > 1:
                if row := _linked_record(anchors[0], direct[0], rows, cols):
                    yield row, linked, None
            continue
        if (len(anchors) == 1 and _tabular(anchors[0]) and cols.get("party")
                and (row := _linked_record(anchors[0], anchors[0], rows, cols))):
            if quotes := period_citations(finding, supports, gap, linked, row, cols):
                yield row, set(quotes) | {anchors[0]["chunk_id"]}, quotes
                continue
        # Las referencias del título solo se usan para descartar cruces o
        # ambigüedad. El número que se muestra debe estar también en la matriz.
        shared = set(rows)
        for cid in linked:
            source = supports[cid]
            refs = set(_NUMBER_YEAR.findall(" ".join(
                (source.get("title") or "", source["quote"])
            )))
            if len(refs) != 1:
                shared.clear()
                break
            shared &= refs
        if len(shared) == 1:
            matched = rows[shared.pop()]
            if len(matched) == 1:
                yield matched[0], linked, None


def matrix_conflicts(finding):
    """Señalar exclusivamente filas inequívocas en el anexo ya reproducido."""
    return {
        row["excel_row_num"]: "Hay información discrepante. Cotejar antes de confirmar."
        for row, _, _ in _matrix_pairs(finding, finding.get("missing") or finding.get("checks", []))
    }


def _matches_instrument(passages, row, cols):
    """No usar un título ni una mención de otro contrato en el mismo documento."""
    ref = _NUMBER_YEAR.fullmatch(str(row["data"][cols["id"]]).strip()).groups()
    party = norm(row["data"][cols["party"]])
    return any(
        set(_INSTRUMENT.findall(plain(quote))) == {ref}
        and f" {party} " in f" {norm(quote)} "
        for quote in passages
    )


def _matrix_contrast(request, finding, pending, documents, sources):
    from .independent_support import secondary_source_ids
    from .matrix_periods import _difference
    from .tabular_answers import table_paragraphs
    from .tabular_engine import parse_amount

    tables = table_paragraphs(finding)
    pairs = list(_matrix_pairs(finding, pending))
    if (not tables or len(pairs) != len(_disputes(pending))
            or {row["excel_row_num"] for row, _, _ in pairs} != set(matrix_conflicts(finding))):
        return None
    cols = finding["tabular_result"]["columns"]
    notices = {}
    for row, linked, quotes in pairs:
        direct = [s for s in finding["supports"] if s["chunk_id"] in linked and _tabular(s)]
        if direct:
            # row_example solo identifica la fila en disputa. Las demás filas
            # proceden de la consulta completa, reproducida antes de publicar.
            source, = direct
            meta = source.get("retrieval_metadata") or {}
            other = linked - {source["chunk_id"]}
            if (source.get("category") != "historical_attachment"
                    or source.get("role") != "historical_evidence"
                    or not source_in_scope(request, source) or source.get("origin_case_id")
                    or source.get("origin_selection") == "candidate"
                    or source.get("source_id") in secondary_source_ids(finding)
                    or not source.get("is_latest") or source.get("needs_review")
                    or source.get("validity") in ("superseded", "repealed")
                    or source.get("method") != "native"
                    or source.get("extraction_status") != "ready"
                    or meta.get("review_only") or meta.get("partial_extract")):
                return None
            if quotes:
                if not all(q in documents.get(cid, []) for cid, q in quotes.items()):
                    return None
            elif not all(_matches_instrument(documents.get(cid, []), row, cols)
                         or (cid in sources
                             and sources[cid].get("category") == "historical_attachment"
                             and sources[cid].get("role") == "historical_evidence"
                             and sources[cid].get("provenance_receipt")
                             and (sources[cid].get("retrieval_metadata") or {}).get(
                                 "matrix_period_check")
                             and _difference(sources[cid]["quote"], row, cols))
                         for cid in other):
                return None
            number = row["excel_row_num"]
            if number not in notices:
                notices[number] = dict(
                    text=f"Queda pendiente cotejar la fila {number} de la matriz "
                         "con el documento citado antes de confirmar los datos del instrumento.",
                    cited_chunk_ids=[tables[0]["cited_chunk_ids"][0]],
                )
                tables.append(notices[number])
            notice = notices[number]
            notice["cited_chunk_ids"] = sorted(linked | set(notice["cited_chunk_ids"]))
            continue
        if not linked <= documents.keys():
            return None
        fields = {}
        for cid in sorted(linked):
            for quote in documents.get(cid, []):
                for match in _MONEY_FIELD.finditer(" ".join(quote.split())):
                    amount = parse_amount(match[1])
                    if amount is not None:
                        # Una misma acta puede repetir un importe inicial y final.
                        if amount not in fields or plain(match[0]).startswith("valor final"):
                            fields[amount] = _amount_literal(match), cid
        reported = parse_amount(row["data"].get(cols["value"]))
        if (len(fields) != 2 or reported not in fields
                or {cid for _, cid in fields.values()} != linked):
            return None
        literals = " y ".join(value for value, _ in fields.values())
        tables.append(dict(
            text=f"Para el instrumento {row['data'][cols['id']]} de la fila "
                 f"{row['excel_row_num']}, los documentos consignan {literals}. "
                 "Queda pendiente cotejar ambos registros y el concepto de cada importe "
                 "antes de confirmar el valor contractual.",
            cited_chunk_ids=[tables[0]["cited_chunk_ids"][0], *sorted(linked)],
        ))
    return tables


def _receipts(request, passages, sources, lookups, codes):
    """Exigir una única constancia verificada por cada ID de la petición."""
    facts = {}
    for cid, quotes in passages.items():
        source = sources[cid]
        if source.get("case_id") != request["case_id"]:
            continue
        logs = [x for x in lookups if x.get("source_id") == source["source_id"]]
        if len(logs) != 1:
            continue
        code = logs[0].get("query")
        fields = receipt_fields(source, quotes, logs[0])
        if code in codes and fields:
            if code in facts:
                return {}
            facts[code] = cid, fields
    return facts


def _status_contrast(query, receipts, documents, disputed, restricted):
    requested = set(tokenize(query))
    if not requested.intersection({"estado", "estados"}):
        return None
    paragraphs = []
    values = []
    for code, (cid, fields) in sorted(receipts.items()):
        state = fields.get("Estado del contrato", "")
        if (not re.fullmatch(r"[A-Za-zÁÉÍÓÚÑáéíóúñ ]{3,55}", state)
                or restricted.search(plain(state)) or plain(state).startswith("no ")):
            return None
        line = f"Para {code}, SECOP II registra «Estado del contrato: {state}»"
        value = fields.get("Valor del contrato", "")
        if (requested.intersection({"valor", "valores", "monto", "cuantia"})
                and _AMOUNT.fullmatch(value)):
            values.append(Decimal(value[1:-4].replace(".", "").replace(",", ".")))
            line += f" y «Valor del contrato: {value}»"
        paragraphs.append(dict(text=line + ".", cited_chunk_ids=[cid]))
    if (len(values) == len(receipts) > 1
            and requested.intersection({"acumulado", "total", "suma"})):
        paragraphs.append(dict(
            text=f"Los valores publicados para estos instrumentos suman {pesos(sum(values))}.",
            cited_chunk_ids=[cid for cid, _ in receipts.values()],
        ))
    # El oficio debe nombrar exactamente los identificadores solicitados en
    # el mismo pasaje. No convertir el texto en certificación del estado real.
    for cid in sorted(documents):
        if cid not in disputed:
            continue
        for quote in documents[cid]:
            literal = " ".join(quote.split())
            if (_secop_ids(literal) != receipts.keys() or not 40 <= len(literal) <= 700
                    or not re.search(r"\b(?:ejecuci\w*|termin\w*|conclu\w*|liquid\w*|"
                                     r"finaliz\w*|suspend\w*|vigente\w*)\b", plain(literal))
                    or restricted.search(plain(_SECOP.sub("", literal)))
                    or any(c in literal for c in '«»"')):
                continue
            # Identificar la comunicación por su fecha únicamente si también está citada.
            headers = [" ".join(q.split()) for q in documents[cid] if len(q.strip()) <= 65
                       and parse_date_text(q) and not restricted.search(plain(q))
                       and not any(c in q for c in '«»"')]
            header = f" con fecha «{headers[0]}»" if len(headers) == 1 else ""
            suffix = "" if literal.endswith(".") else " […]"
            paragraphs.append(dict(
                text=f"En el documento{header} se lee «{literal.rstrip('.')}{suffix}». "
                     "Queda pendiente cotejar esta información con el estado que figura "
                     "en SECOP II antes de confirmar la situación actual.",
                cited_chunk_ids=[cid],
            ))
            return paragraphs
    return None


def _overlap_context(request, finding, sources, linked, code):
    """La ficha verifica identidad. Una fila del control interno nunca aporta texto."""
    from .independent_support import secondary_source_ids

    logs = [x for x in finding.get("secop_lookups", []) if x.get("query") == code]
    if (len(logs) != 1 or logs[0].get("status") != "verified" or logs[0].get("listing")
            or logs[0].get("incomplete")):
        return False
    log = logs[0]
    receipts = [s for cid, s in sources.items() if cid in linked
                and s.get("source_id") == log.get("source_id")]
    if len(receipts) != 1:
        return False
    source = receipts[0]
    if (source.get("case_id") != request["case_id"] or source.get("category") != "case_evidence"
            or source.get("role") != "fact" or source.get("version") != log.get("version")
            or not (source.get("origin") or "").startswith("SECOP II (datos.gov.co)")
            or _secop_ids(source["quote"]) != {code}
            or source["quote"].splitlines().count(f"ID del contrato SECOP II: {code}") != 1):
        return False
    controls = {s["chunk_id"]: s for s in finding["supports"]}
    for cid in linked - sources.keys():
        row = controls.get(cid) or {}
        meta = row.get("retrieval_metadata") or {}
        if (not _tabular(row) or meta.get("contract_match") != "exact"
                or row.get("category") != "historical_attachment" or row.get("needs_review")
                or row.get("role") != "historical_evidence" or not row.get("is_latest")
                or row.get("validity") in ("superseded", "repealed")
                or row.get("method") != "native" or row.get("extraction_status") != "ready"
                or not source_in_scope(request, row) or row.get("origin_case_id")
                or row.get("source_id") in secondary_source_ids(finding)
                or any(meta.get(k) for k in ("review_only", "partial_extract", "row_example"))
                or _secop_ids(row.get("quote") or "") != {code}):
            return False
    return True


def contrast_paragraphs(request, finding, pending, sources, passages, restricted):
    """Reconstruir una discrepancia acotada, manteniendo todos los bloqueos."""
    checks = _disputes(pending)
    linked = {cid for p in checks for cid in p.get("linked_chunk_ids", [])}
    if (not linked
            or not finding["sufficiency"].get("attribution_only_allowed")
            or any(p.get("reason_code") == "provenance" for p in pending)
            or any(not p.get("blocks_approval") or not p.get("linked_chunk_ids")
                   or p.get("state") != "confirmation_pending"
                   or p.get("request_ids") != [request["id"]]
                   or p.get("resolution") not in (None, {"status": "open"})
                   for p in checks)):
        return None
    documents = {
        cid: quotes for cid, quotes in passages.items()
        if (sources[cid]["category"] == "historical_attachment"
            and sources[cid].get("role") == "historical_evidence"
            and (sources[cid].get("doc_family")
                 or (sources[cid].get("retrieval_metadata") or {}).get("doc_family"))
            != "institutional_locator")
    }
    if any(p.get("reason_code") == "source_identity" for p in pending):
        # Un control de identidad nunca llega a los contrastes de fichas o
        # matrices. Solo cabe transcribir dos campos de otro original autónomo.
        from .independent_records import separate_act

        return separate_act(request, finding, pending, checks, sources, documents, restricted)
    if finding.get("tabular_result"):
        return _matrix_contrast(request, finding, pending, documents, sources)
    from .independent_records import independent_paragraphs

    independent = independent_paragraphs(request, finding, checks, sources, documents, restricted)
    if independent:
        return independent
    query = request["description"]
    codes = _secop_ids(query)
    original = " ".join(r.get("quote") or "" for r in request.get("source_refs", []))
    if not codes or (original and _secop_ids(original) != codes):
        return None
    receipts = _receipts(request, passages, sources, finding.get("secop_lookups", []), codes)
    if len(codes) == 1 and (_CHANGE.search(plain(query)) or _EXTENSION.search(plain(query))):
        code = next(iter(codes))
        if not linked <= sources.keys() or code not in receipts:
            if len(checks) != 1 or not _overlap_context(request, finding, sources, linked, code):
                return None
            if code not in receipts:
                return extension_paragraphs(
                    code, None, documents, linked, restricted, overlap_only=True,
                )
        return extension_paragraphs(code, receipts[code], documents, linked, restricted)
    if receipts.keys() != codes or not linked <= sources.keys():
        return None
    return _status_contrast(query, receipts, documents, linked, restricted)
