"""Sumas reproducibles de contratos identificados en los pasajes de un párrafo."""

import re

from .claim_attribution import _original_refs
from .claim_values import claim_values
from .partial_records import _AMOUNT, receipt_fields
from .retrieval_local import _SECOP, _secop_ids
from .source_scope import _plain_lexical_text as plain
from .source_scope import source_in_scope

_TOTAL = re.compile(
    r"\b(?:valor (?:total|acumulado|conjunto)|monto (?:total|acumulado)|"
    r"suma de los valores|valores (?:publicados )?.{0,50}\bsuman)\b"
)
_OTHER = re.compile(
    r"\b(?:pag\w*|giro\w*|factur\w*|saldo\w*|desembols\w*|abono\w*|"
    r"presupuest\w*|adicion\w*|ejecutad\w*|dolar\w*|euro\w*|usd|eur)\b"
)


def verified_receipts(finding):
    """Identidades mínimas ya verificadas. Excluir candidatos, consultas y metadatos."""
    if not finding.get("secop_lookups"):
        return []
    selected = {s["source_id"] for s in finding.get("supports", []) if s.get("source_id")}
    return [
        {key: entry[key] for key in ("status", "query", "source_id", "version")}
        for entry in finding.get("secop_lookups", [])
        if (entry.get("status") == "verified" and entry.get("source_id") in selected
            and not entry.get("incomplete") and not entry.get("listing")
            and type(entry.get("version")) is int and entry["version"] > 0
            and re.fullmatch(r"CO1\.PCCNTR\.\d{5,12}", entry.get("query") or ""))
    ]


def for_claims(finding):
    """En la caché del redactor solo pueden quedar las identidades necesarias para la suma."""
    result = {k: v for k, v in finding.items() if k not in {"secop_lookups", "verified_receipts"}}
    if len(verified := verified_receipts(finding)) >= 2:
        result["verified_receipts"] = verified
    return result


def _matrix_matches(text, ids, cents):
    # Una fila íntegra con el mismo universo puede corroborar la cifra, nunca
    # aportar la moneda. No basta que el número figure en cualquier columna.
    columns = [plain(c.strip()) for line in text.splitlines() for c in line.split("|")]
    values, refs = [], []
    for column in columns:
        label, _, value = column.partition(":")
        if label in {"moneda", "divisa"} and value.strip() not in {"cop", "pesos colombianos"}:
            return False
        if label in {"valor acumulado", "valor total", "monto acumulado", "monto total"}:
            values.append(value.strip())
        if label in {"numero del convenio o contrato", "numero del contrato", "id del contrato"}:
            refs.append(value.strip())
    if len(refs) != 1 or len(values) != 1 or _secop_ids(text) != ids:
        return False
    return (cents % 100 == 0 and values[0] == str(cents // 100)
            and len(_SECOP.findall(refs[0])) == len(ids) and _secop_ids(refs[0]) == ids
            and not _SECOP.sub("", refs[0]).strip(" ,;"))


def contract_sum(request, record, paragraph, statement, sources, by_source, passages):
    """Comprobar el cálculo sin certificar la atribución, el estado ni un pago."""
    if (not request or not request.get("case_id") or not request.get("id")
            or request["id"] != record.get("request_id")
            or request["case_id"] != record.get("case_id", request["case_id"])
            or record.get("stale") or record.get("scope_reduced")
            or paragraph.get("cited_fact_ids") or not _TOTAL.search(plain(statement))
            or _OTHER.search(plain(statement))):
        return None
    amounts = [v for kind, v in claim_values(statement) if kind == "cop"]
    if len(amounts) != 1 or not amounts[0].isdigit():
        return None
    original = " ".join(ref["quote"] for ref in _original_refs(request))
    ids = _secop_ids(original)
    if (len(ids) < 2 or not _TOTAL.search(plain(original))
            or ids != _secop_ids(request.get("description", ""))
            or ids != _secop_ids(paragraph["text"]) or _secop_ids(statement) not in (set(), ids)):
        return None
    traces = (verified_receipts(record) if "secop_lookups" in record
              else record.get("verified_receipts", []))
    terms, needed, rows = {}, [], []
    cents = 0
    for key in paragraph["cited_chunk_ids"]:
        source = sources.get(key) or {}
        meta = source.get("retrieval_metadata") or {}
        if (not source_in_scope(request, source) or not source.get("is_latest")
                or source.get("needs_review") or source.get("method") != "native"
                or source.get("origin_case_id") or source.get("origin_selection") == "candidate"
                or source.get("validity") in {"superseded", "repealed"}
                or meta.get("catalog_validity") == "superseded"
                or any(meta.get(k) for k in ("partial_extract", "row_example", "review_only"))):
            return None
        if ((source.get("lane") or meta.get("lane")) == "tabular"
                and source.get("category") == "historical_attachment"
                and source.get("role") == "historical_evidence"):
            if rows or source.get("line_start") != source.get("line_end"):
                return None
            rows = [pid for pid in by_source[key] if passages[pid]["use"] == "attributed_content"]
            if len(rows) != 1:
                return None
            continue
        logs = [r for r in traces if r["source_id"] == source.get("source_id")]
        if len(logs) != 1 or source.get("case_id") != request["case_id"]:
            return None
        code = logs[0]["query"]
        cited = [pid for pid in by_source[key] if passages[pid]["use"] == "verified_fact"]
        fields = receipt_fields(source, [passages[pid]["text"] for pid in cited], logs[0])
        value = (fields or {}).get("Valor del contrato", "")
        if code not in ids or code in terms or len(value) > 48 or not _AMOUNT.fullmatch(value):
            return None
        terms[code] = value
        pesos, _, fraction = value[1:-4].replace(".", "").partition(",")
        cents += int(pesos) * 100 + int(fraction or 0)
        # Una misma línea puede repetirse en dos aspectos de cobertura.
        for label in (f"ID del contrato SECOP II: {code}", f"Valor del contrato: {value}"):
            match = next((p for p in cited if label in passages[p]["text"].splitlines()), None)
            if not match:
                return None
            if match not in needed:
                needed.append(match)
    if ids != terms.keys() or amounts[0] != str(cents):
        return None
    if rows or re.search(r"\b(?:matriz|excel|hoja|tabla)\b", plain(statement)):
        if not rows or not _matrix_matches(passages[rows[0]]["text"], ids, cents):
            return None
        needed.extend(rows)
    return {"terms": terms, "total_cop_cents": str(cents), "passage_ids": needed}
