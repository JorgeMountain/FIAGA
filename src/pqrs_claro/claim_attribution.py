"""Atribuciones locales reproducibles que no convierten el escrito en evidencia."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .evidence_partial import COPY_CONDITION, COPY_PENDING, IDENTITY_CAUTIONS, _contract
from .information_requests import _POSITIVE, _open, conditional_copy
from .source_context import period_scope_digest
from .source_scope import _plain_lexical_text, source_in_scope


@dataclass(frozen=True)
class Attribution:
    code: str
    description: str
    passage_id: str | None = None
    error: str | None = None


def _original_refs(request, *, periods=False):
    """Usar solo líneas de este punto cotejadas contra el original conservado."""
    context = request.get("context") or {}
    original = context.get("document_context") or {}
    refs = request.get("source_refs") or []
    if (not request.get("id") or not refs or context.get("origin") != "same_petition"
            or context.get("target_request_id") != request["id"]
            or original.get("origin") != "original_petition"
            or original.get("purpose") != "scope_only_not_evidence"
            or original.get("status") != "available"
            or original.get("unverified_request_reference_count") != 0):
        return []
    # En escritos largos puede faltar el extracto. Es preferible solicitar el
    # cotejo a inferir la condición de un resumen o de otra pregunta del escrito.
    lines = {}
    for piece in original.get("excerpts") or []:
        if (not isinstance(piece, dict) or piece.get("needs_review") is not False
                or piece.get("method") != "native" or not isinstance(piece.get("quote"), str)
                or not _valid_location(piece)):
            continue
        texts = piece["quote"].splitlines()
        if len(texts) != piece["line_end"] - piece["line_start"] + 1:
            return []
        for n, text in enumerate(texts, piece["line_start"]):
            key = piece["page"], n
            if key in lines:
                return []
            lines[key] = text
    if (periods and original.get("selection_mode") == "outside_request_ranges"
            and len(refs) == 1 and request.get("case_id") and _valid_location(refs[0])
            and isinstance(refs[0].get("quote"), str)
            and context.get("period_scope_digest") == period_scope_digest(
                request["case_id"], request["id"], refs[0]
            )):
        # Solo para períodos. No ampliar las citas ni la validación de copias.
        ref = refs[0]
        for n, text in enumerate(ref["quote"].splitlines(), ref["line_start"]):
            key = ref["page"], n
            if key in lines:
                return []
            lines[key] = text
    ranges = original.get("question_ranges") or []
    if (not all(_valid_location(r) and r.get("request_id") for r in ranges)
            or sum(r["request_id"] == request["id"] for r in ranges) != len(refs)):
        return []
    seen = set()
    for ref in refs:
        if not _valid_location(ref) or not isinstance(ref.get("quote"), str) or not ref["quote"]:
            return []
        page, start, end = ref["page"], ref["line_start"], ref["line_end"]
        if end - start >= len(lines):
            return []
        location = dict(page=page, line_start=start, line_end=end, request_id=request["id"])
        if ranges.count(location) != 1 or (page, start, end) in seen:
            return []
        seen.add((page, start, end))
        for other in ranges:
            if (other["request_id"] != request["id"] and other["page"] == page
                    and other["line_start"] <= end and other["line_end"] >= start):
                return []
        if ref["quote"].split("\n") != [lines.get((page, i)) for i in range(start, end + 1)]:
            return []
    return refs


def _valid_location(row):
    return (isinstance(row, dict) and all(type(row.get(k)) is int and row[k] > 0
                                         for k in ("page", "line_start", "line_end"))
            and row["line_end"] >= row["line_start"])


def _request_scope(request, literal):
    refs = _original_refs(request)
    if literal is not None:
        # Una transcripción nunca se valida por equivalencia semántica.
        if len(refs) == 1 and " ".join(refs[0]["quote"].split()) == literal:
            return refs[0]
        return None
    # El resumen del lector queda fuera de la comprobación del condicional.
    if len(refs) != 1 or not conditional_copy({"source_refs": refs}):
        return None
    plain = _plain_lexical_text(refs[0]["quote"])
    conditions = list(_POSITIVE.finditer(plain))
    if len(conditions) != 1:
        return None
    # Una pregunta anterior puede ofrecer las opciones sí y no. Exigir que el
    # mandato condicional inicie una oración propia, sin negaciones ni excepciones.
    before = plain[:conditions[0].start()].rstrip()
    tail = plain[conditions[0].end():]
    if ((before and before[-1] not in ".!?")
            or re.search(r"\b(?:excepto|salvo|nunca|sin|no)\b", tail)):
        return None
    if re.match(
        r"^\s*(?:\(si\))?[\s,;:.]*(?:por favor\s+)?(?:remita|envie|suministre|solicito|"
        r"adjunte|entregue|aporte|anexe|facilite|allegue|expida)\s+(?:(?:una|la|las)\s+)?copias?\b",
        tail,
    ):
        return refs[0]
    return None


def _located_header(request, source, paragraph, passage_ids, passages):
    """Reproducir el encabezado y sus cautelas, sin acreditar identidad ni entrega."""
    if not source or not request or not request.get("case_id"):
        return None
    family = source.get("doc_family") or (source.get("retrieval_metadata") or {}).get("doc_family")
    if (family != "contract_record" or source.get("category") != "historical_attachment"
            or source.get("origin_selection") == "candidate" or source.get("origin_case_id")
            or source.get("method") != "native" or not source.get("is_latest")
            or source.get("extraction_status") not in (None, "ready")
            or source.get("tabular_query") or source.get("secop_inventory")
            or source.get("needs_review") or source.get("validity") == "superseded"
            or not source_in_scope(request, source)):
        return None
    for pid in passage_ids:
        item = passages[pid]
        if item["use"] != "attributed_content":
            continue
        text = " ".join(item["text"].split())
        if _contract(request.get("description", ""), source, text) == paragraph:
            return pid
    return None


def local_attributions(request, record, parts, keys, sources, passage_ids, passages):
    """Derivar la procedencia de nuevo tras una edición. Los índices son del párrafo."""
    if not parts:
        return {}
    matched = bool(request and request.get("case_id") and request.get("id")
                   and request["id"] == record.get("request_id")
                   and request["case_id"] == record.get("case_id", request["case_id"]))
    result = {}
    for i, part in enumerate(parts):
        literal = re.fullmatch(r"(?:La petición|La solicitud) (?:solicita|pide) «([^«»]+)»\.", part)
        if part != COPY_CONDITION and not literal:
            continue
        ref = _request_scope(request, literal[1] if literal else None) if matched else None
        if not ref:
            result[i] = Attribution("request_scope", "", error="scope_unverified")
            continue
        result[i] = Attribution(
            "request_scope", f"Alcance del escrito, página {ref['page']}, líneas "
            f"{ref['line_start']}–{ref['line_end']}. No acredita hechos externos.",
        )
        gaps = record.get("pending", record.get("missing")) or []
        if (part == COPY_CONDITION and parts[i+1:] == [COPY_PENDING]
                and any(g.get("kind") == "fact" and _open(g) for g in gaps)):
            result[i+1] = Attribution(
                "procedural_caution", "Confirmación de la condición pendiente."
            )
    if result and len(result) == len(parts):
        # Repetir la pregunta y la cautela no justifica una cita documental.
        result[0] = Attribution("request_scope", "", error="scope_unverified")
    if (matched and len(keys) == 1 and len(parts) == 3 and tuple(parts[1:]) == IDENTITY_CAUTIONS):
        pid = _located_header(request, sources.get(keys[0]), " ".join(parts), passage_ids, passages)
        if pid:
            result[0] = Attribution("located_quote", "Encabezado localizado literalmente.", pid)
            for i in (1, 2):
                result[i] = Attribution("procedural_caution", "Cautela de identificación de FIAGA.")
    return result
