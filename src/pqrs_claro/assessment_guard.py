"""Puerta experimental para consultas extractivas de un solo punto.

Una lista vacía habilita el paso siguiente. Los motivos son códigos cerrados para
trazas. La decisión nunca aprueba una respuesta ni modifica controles del catálogo.
"""

from __future__ import annotations

import re

from .request_intent import classify_request_intent
from .request_requirements import build_requirements
from .source_context import _scope_quotes
from .source_documents import (
    available_copy_matches,
    delivery_document_target,
    numbered_document_references,
)
from .source_scope import _plain_lexical_text as plain
from .source_scope import source_in_scope, tokenize
from .source_sufficiency import (
    _legal_application_language,
    _normative_description_only,
    coverage_uses,
    document_delivery_states,
)
from .source_validity import validity_check_outcome

_NORMS = {"institutional_norm", "national_norm"}
_RISK = re.compile(
    r"\b(?:actual\w*|continu\w*|permane\w*|sigue\w*|ejerc\w*|posesion\w*|nombramiento\w*|"
    r"tesoreria|sap|secop|pago\w*|pagad\w*|giro\w*|girad\w*|desembolso\w*|transferencia\w*|"
    r"ejecucion|ejecutad\w*|saldo\w*|otrosi\w*|prorrog\w*|modific\w*|adicion\w*|suspens\w*|"
    r"liquida\w*|cesion\w*|anexos?|adjuntos?|trazabilidad|autentic\w*|certific\w*|"
    r"conflicto\w*|contradic\w*|incompatib\w*|discrep\w*|diferencia\w*|compar\w*|"
    r"fundament\w*|motivo\w*|justifi\w*|expli\w*|interpre\w*|competencia\w*|excepcion\w*|"
    r"listado\w*|relacion\w*|cantidad\w*|total\w*|suma\w*|promedio\w*|cuantos?|calcu\w*)\b"
)
_DATE = re.compile(
    r"(?<!\d)(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{4}|"
    r"\d{1,2}\s+de\s+(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|setiembre|octubre|noviembre|diciembre)\s+del?\s+\d{4})(?!\d)"
)
_ARTICLE = re.compile(r"\barticulo\s+\d+\b")
_SIMPLE = re.compile(r"\b(?:fecha|valor|numero|codigo|correo|direccion|telefono|nombre)\b")
_NUMBER = re.compile(r"(?:(?:[$€]|cop|usd)\s*)?[+-]?\d+(?:[.,:/-]\d+)*(?:\s*%)?")
_DOUBT = re.compile(
    r"\b(?:contradic\w*|conflicto\w*|duda\w*|ambigu\w*|incertidumbre|pendiente\w*|"
    r"discrep\w*|faltante\w*|posiblemente|no (?:consta|acredita|demuestra|se puede))\b"
)
_INVALID = (KeyError, IndexError, ValueError, TypeError, AttributeError)


def _closed_scope(request):
    context = request.get("context") or {}
    doc = context.get("document_context") or {}
    audit = request.get("search_audit") or {}
    if (not request.get("id") or not request.get("case_id")
            or request.get("_claims_to_verify") or request.get("access_limited")
            or context.get("target_request_id", request["id"]) != request["id"]
            or context.get("origin", "same_petition") != "same_petition"
            or doc.get("original_fully_retained") is False
            or any(context.get(k) for k in (
                "truncated", "retrieval_truncated", "unresolved_references", "children",
                "ancestors", "referenced_requests", "preceding_section", "omitted_request_ids"))
            or any(doc.get(k) for k in (
                "truncated", "omitted_ranges", "unverified_request_reference_count"))
            or audit.get("retrieval_error") or audit.get("access_limited")
            or audit.get("catalog_complete") is False
            or audit.get("content_search_complete") is False):
        return False
    scope = plain(" ".join([
        request.get("title", ""), request.get("description", ""), *_scope_quotes(doc),
        *(ref["quote"] for ref in request.get("source_refs", [])),
    ]))
    return not (_RISK.search(scope) or _legal_application_language(scope))


def _trusted(request, source):
    meta = source.get("retrieval_metadata") or {}
    return (
        source_in_scope(request, source)
        and source["category"] in _NORMS | {"case_evidence"}
        and (source["category"] in _NORMS or source.get("case_id") == request["case_id"])
        and source["source_id"] and source["chunk_id"] and source["document_id"]
        and all(type(source[k]) is int and source[k] > 0
                for k in ("page", "version", "line_start", "line_end"))
        and source["line_end"] >= source["line_start"]
        and source["quote"].strip() and re.fullmatch(r"[0-9a-fA-F]{64}", source["sha256"])
        and source["is_latest"] is True and source["extraction_revision"]
        and source["validity"] in {"current", "not_applicable"}
        and not validity_check_outcome(source, request)["required"]
        and source["method"] == "native" and source["extraction_status"] == "ready"
        and source["review_status"] == "reviewed" and source["needs_review"] is False
        and not source.get("related_source_ids")
        and not any(meta.get(k) for k in (
            "review_only", "row_example", "partial_extract", "object_scope", "dossiers",
            "conflict", "contradiction", "related_source_ids"))
        and all(row["source_id"] == source["source_id"]
                for row in request.get("catalog_matches", []))
    )


def _cell(text, source):
    """Solo una celda nominal de una fila explícita. Los totales van al motor tabular."""
    meta = source["retrieval_metadata"]
    row = meta["excel_row_num"]
    sheet = meta["sheet_name"]
    if (not sheet or not meta["sheet_id"] or type(row) is not int
            or not re.search(rf"\bfila (?:excel )?{row}\b", text)
            or not re.search(rf"\bhoja {re.escape(plain(sheet))}(?!\w)", text)
            or source["line_start"] != row or source["line_end"] != row
            or not source["quote"].startswith(f"Hoja: {sheet} (fila Excel {row})\n")):
        return None
    cells = [f"{key}: {value}" for key, value in meta["row_data"].items()
             if key and value and re.search(rf"(?<!\w){re.escape(plain(key))}(?!\w)", text)]
    literal = source["quote"].split("\n")[1].split(" | ")
    return cells[0] if len(cells) == 1 and cells[0] in literal else None


def _intent(request, source):
    text = plain(request["description"])
    intent = classify_request_intent(request)["primary"]
    if (re.search(r"\b(?:y|ademas|o|tambien|ni)\b|[,;]", text)
            or len(numbered_document_references(text)) > 1):
        return None
    meta = source.get("retrieval_metadata") or {}
    if (meta.get("lane") == "tabular" or source.get("tabular_query") or meta.get("row_data")
            or plain(source.get("filename", "")).endswith((".xlsx", ".xls", ".csv"))):
        return "cell" if intent == "information" and _cell(text, source) else None
    if intent == "document_delivery":
        target = delivery_document_target(request)
        if target.get("identity") and available_copy_matches(request, source):
            return "copy"
    elif intent == "information":
        if source["category"] in _NORMS:
            if (_normative_description_only(request) and _ARTICLE.search(text)
                    and _ARTICLE.findall(text) == _ARTICLE.findall(plain(source["quote"]))):
                return "article"
        elif len(labels := _SIMPLE.findall(text)) == 1:
            if _SIMPLE.findall(plain(source["quote"])).count(labels[0]) != 1:
                return None
            if labels[0] == "fecha":
                return "date" if len(_DATE.findall(plain(source["quote"]))) == 1 else None
            return "field"
    return None


def route(request: dict, candidates: list[dict]) -> list[str]:
    """Exige evaluación habitual ante un alcance incierto o evidencia no unívoca."""
    try:
        requirements = build_requirements(request)
        if len(requirements) != 1 or request.get("request_requirements") != requirements:
            return ["requirements"]
        if not _closed_scope(request):
            return ["scope"]
        fields = request.get("_field_review") or {}
        if (fields.get("matrix") or fields.get("verified_secop")
                or any(v["state"] != "sin_verificar" for v in fields.get("fields", {}).values())):
            return ["cross_check"]
        # Ningún documento ni pasaje discrepante se descarta para habilitar esta vía.
        if len(candidates) != 1:
            return ["candidate_count"]
        source = candidates[0]
        if not _trusted(request, source):
            return ["source"]
        if _RISK.search(plain(source["quote"])):
            return ["complex_evidence"]
        if not _intent(request, source):
            return ["intent"]
    except _INVALID:
        return ["invalid_input"]
    return []


def _coverage(request, result):
    sufficiency = result["sufficiency"]
    rows = sufficiency["coverage"]
    checks = sufficiency["requirement_checks"]
    if (sufficiency["coverage_complete"] is not True or len(rows) != 1
            or sufficiency["request_requirements"] != request["request_requirements"]
            or sufficiency["uncertainties"] or sufficiency["evaluated_gaps"]
            or len(checks) != 1 or checks[0]["status"] != "supported"
            or checks[0]["requirement_id"] != request["request_requirements"][0]["id"]
            or checks[0]["missing_indexes"] or checks[0]["uncertainty_indexes"]
            or checks[0]["coverage_indexes"] != [0]
            or type(checks[0]["coverage_indexes"][0]) is not int
            or not checks[0]["explanation"].strip()
            or rows[0]["application"]["status"] != "not_requested"
            or rows[0]["application"]["uncertainty_indexes"]):
        return None
    return rows[0]


def _literal(source, result, row):
    support, = result["supports"]
    citation, = row["citations"]
    location, = result["citation_locations"]
    if (any(support.get(key) != value or type(support.get(key)) is not type(value)
            for key, value in source.items())
            or row["use"] not in coverage_uses(source, support["role"])
            or citation["chunk_id"] != source["chunk_id"] or not citation["quote"].strip()):
        return False
    start, end = location["passage_line_start"], location["passage_line_end"]
    lines = source["quote"].splitlines(True)
    return (
        all(type(location[k]) is int for k in (
            "aspect_index", "citation_index", "page", "chunk_line_start", "chunk_line_end",
            "passage_line_start", "passage_line_end"))
        and 1 <= start <= end <= len(lines)
        and citation["quote"] == "".join(lines[start - 1:end])
        and location == dict(
            kind="coverage", aspect_index=0, citation_index=0, chunk_id=source["chunk_id"],
            source_id=source["source_id"], page=source["page"],
            chunk_line_start=source["line_start"], chunk_line_end=source["line_end"],
            passage_line_start=start, passage_line_end=end)
    )


def _unsupported_detail(result, row, quote):
    """Una cita íntegra tampoco autoriza agregar cifras o fechas en una explicación."""
    details = " ".join([
        row["aspect"], row["explanation"], row["application"]["explanation"],
        result["sufficiency"]["requirement_checks"][0]["explanation"],
        result["supports"][0]["reason"], result["summary"],
    ])
    if _DOUBT.search(plain(details)):
        return True
    for pattern in (_DATE, _NUMBER):
        values = {v.strip() for v in pattern.findall(plain(quote))}
        if any(v.strip() not in values for v in pattern.findall(plain(details))):
            return True
    return False


def _extractive(request, source, result, row, intent):
    """No recomponer nombres, fechas, importes o negaciones con tokens aislados."""
    claim = " ".join(row["claim"].split()).rstrip(".")
    quote = row["citations"][0]["quote"]
    if _unsupported_detail(result, row, quote):
        return False
    if intent == "cell":
        return (result["supports"][0]["role"] == "fact"
                and row["use"] in {"attributed_content", "verified_fact"}
                and claim == _cell(plain(request["description"]), source) and claim in quote)
    if not claim or claim != " ".join(quote.split()).rstrip("."):
        return False
    if intent == "copy":
        states = document_delivery_states(request, [source])
        state = states[source["source_id"]]
        return (row["use"] == "document_delivery" and not state["authentication_requested"]
                and state["availability"] == "identified_copy"
                and result["sufficiency"]["document_states"] == states
                and available_copy_matches(request, {**source, "quote": quote}))
    if intent == "article":
        if (result["supports"][0]["role"] != "rule"
                or row["use"] not in {"attributed_content", "rule"}
                or not _ARTICLE.search(plain(quote))):
            return False
    elif (result["supports"][0]["role"] != "fact"
          or row["use"] not in {"attributed_content", "verified_fact"}
          or _SIMPLE.findall(plain(request["description"]))[0] not in _SIMPLE.findall(plain(quote))
          or (intent == "date" and not _DATE.search(plain(quote)))):
        return False
    anchors = set(tokenize(request["description"])) - {
        "dice", "dispone", "establece", "segun", "texto", "transcriba", "indiqueme",
    }
    return bool(anchors and anchors <= set(tokenize(quote + " " + source["title"])))


def risk_flags(request: dict, candidates: list[dict], result: dict) -> list[str]:
    """Verifica el resultado materializado, sin intentar subsanar una lectura dudosa."""
    reasons = route(request, candidates)
    if reasons:
        return reasons
    try:
        source = candidates[0]
        intent = _intent(request, source)
        if (result["status"] != "references_found" or result["request_id"] != request["id"]
                or result["evidence_states"] != ["support_found"]
                or result["analysis_diagnostic"]["code"] != "validated"
                or result["selection_status"] != "all_candidates_selected"
                or result["missing"] != [] or result["warnings"] != []
                or any(result.get(k) for k in (
                    "error", "gap_decisions", "analysis_notices",
                    "citation_validation", "secondary_source_checks", "verifications",
                    "independent_verifications", "contradictions"))):
            return ["unresolved"]
        actions = result["actions"]
        if (result["checks"] != actions or len(actions) != int(intent == "copy")
                or any(a["stage"] != "fulfillment" or a["reason_code"] != "document_delivery"
                       or a["blocks_approval"] is not False or a["resolution"]["status"] != "open"
                       for a in actions)):
            return ["controls"]
        row = _coverage(request, result)
        if not row:
            return ["coverage"]
        if not _literal(source, result, row):
            return ["citation"]
        if not _extractive(request, source, result, row, intent):
            return ["claim"]
    except _INVALID:
        return ["invalid_result"]
    return []
