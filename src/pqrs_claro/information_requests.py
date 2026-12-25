"""Solicitud interna derivada de brechas abiertas, sin envío ni decisiones automáticas."""

import re

from .source_scope import _plain_lexical_text

_POSITIVE = re.compile(
    r"\b(?:en caso (?:afirmativo|positivo)|de ser (?:asi|afirmativ[oa]|positiv[oa])|"
    r"si (?:la respuesta )?(?:es|fuera|resulta) (?:afirmativ[oa]|positiv[oa]|si)|"
    r"si se confirma que existen?|si existen?(?=\s*[,;:]))\b"
)
_COPY = re.compile(r"\b(?:copias?|adjunt\w*|remit\w*|anex\w*|entreg\w*|envi\w*)\b")
_ACTIONS = {
    "fact_confirmation": "¿Qué puede confirmar la dependencia sobre este hecho y con qué soporte?",
    "applicability": "¿Qué disposición rige este caso, en ese periodo, y quién la aplica?",
    "source_identity": "¿Qué referencia o documento permite identificar el archivo exacto?",
    "search_incomplete": "¿Qué registro corresponde a la solicitud y dónde se conserva?",
    "document_search": "¿Dónde se conserva el original y cómo puede obtenerse una copia?",
    "specific_gap": "¿Qué información verificable permite completar este punto?",
}


def conditional_copy(request):
    """Solo reconocer una entrega supeditada explícitamente a una respuesta positiva."""
    # Una referencia literal puede conservar la condición que el resumen abrevia.
    texts = [request.get("description") or ""]
    if request.get("source_refs"):
        texts.append(" ".join(r.get("quote") or "" for r in request["source_refs"]))
    condition_found = False
    for raw in texts:
        text = _plain_lexical_text(raw)
        if not _COPY.search(text):
            continue
        condition = _POSITIVE.search(text)
        if not condition:
            # Un mandato adicional nunca se posterga por una frase condicional.
            if len(_COPY.findall(text)) > 1:
                return False
            continue
        if _COPY.search(text[:condition.start()]):
            return False
        tail = re.sub(r"^\s*(?:\(si\))?[\s,;:.]*", "", text[condition.end():])
        clauses = re.split(r"[.;]\s+|\b(?:ademas|independientemente)\b", tail)
        if not _COPY.search(clauses[0]) or any(_COPY.search(c) for c in clauses[1:]):
            return False
        condition_found = True
    return condition_found


def _open(item):
    resolution = item.get("resolution") or {}
    return (
        item.get("blocks_approval", True) and item.get("stage", "evidence") == "evidence"
        and item.get("basis") != "metadata_only" and item.get("state") != "analysis_error"
        and resolution.get("action", "open") == resolution.get("status", "open") == "open"
    )


def awaiting_condition(request, missing):
    # Esta excepción solo evita generar un duplicado mecánico sobre identidad.
    # El hecho y la necesidad de aportar la copia siguen en la evaluación original.
    kinds = {item.get("kind") for item in missing if _open(item)}
    return "fact" in kinds and conditional_copy(request) and (
        "document" in kinds or any(
            p.get("kind") == "document"
            and p.get("reason_code") in {
                "requested_followup", "document_search", "document_delivery"
            }
            and p.get("state") != "resolved" for p in missing
        )
    )


def information_request(row):
    """Proyectar al leer, después de aplicar el alcance y las decisiones vigentes."""
    if row.get("stale") or row.get("scope_reduced") or row.get("status") == "approved":
        return None
    gaps = [
        item for item in row.get("pending", [])
        if _open(item) and item.get("reason_code") in _ACTIONS
    ]
    if not gaps:
        return None

    request = row.get("request_snapshot") or row
    conditional = awaiting_condition(request, row["pending"])
    questions = []
    for gap in gaps:
        prompt = _ACTIONS[gap["reason_code"]]
        if conditional and gap["kind"] == "document":
            prompt = "Solo si la respuesta es afirmativa, ¿pueden remitir copia de los soportes?"
        detail = " ".join(gap["description"].split())
        claim = " ".join((gap.get("affected_claim") or detail).split())
        questions.append(dict(
            pending_id=gap["id"], question=prompt, detail=detail, affected_claim=claim,
            linked_chunk_ids=gap.get("linked_chunk_ids") or [],
        ))
    title = row.get("title") or row["request_id"]
    lines = [f"Solicitamos el apoyo de la dependencia competente para responder «{title}»."]
    if request.get("reference_date"):
        lines.append(f"La fecha de referencia de la petición es {request['reference_date']}.")
    for n, question in enumerate(questions, 1):
        lines.append(f"{n}. {question['question']}\n{question['detail']}")
    if conditional and not any(p["kind"] == "document" for p in gaps):
        lines.append("Solo si la respuesta es afirmativa, remitan copia de los soportes.")
    lines.append(
        "Indiquen la fecha y el origen de su respuesta. Si un documento no se localiza, "
        "precisen qué fuentes se consultaron y qué dependencia podría custodiarlo."
    )
    return dict(
        request_id=row["request_id"], revision=row["revision"], questions=questions,
        conditional_copy=conditional, text="\n\n".join(lines),
        preserve_text=bool(row.get("edited_by")),
        evidence=[
            {key: source.get(key) for key in (
                "chunk_id", "source_id", "title", "page", "location_kind", "version"
            )}
            for source in row.get("available_supports", [])
        ],
    )


def with_information_request(row):
    proposal = information_request(row)
    return {**row, "information_request": proposal} if proposal else row
