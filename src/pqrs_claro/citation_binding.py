"""Corregir un alias solo si un literal identifica unívocamente el pasaje ya aportado."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

_IDENTITY = (
    "source_id", "document_id", "version", "sha256", "extraction_revision",
    "category", "case_id", "collection_id", "validity", "review_status",
)
_MARKER = re.compile(r"\[([1-9][0-9]*)\]")
_ALERTS = (
    "origin_case_id", "review_only", "partial_extract", "row_example", "identity_conflict",
    "mention_only", "locator_only", "is_external_case_antecedent",
)


def _literal(text):
    # No convertir acentos, numerales, signos ni mayúsculas. NFC coincide con el
    # contrato de suficiencia. Un salto de línea PDF equivale a un espacio.
    return " ".join(unicodedata.normalize("NFC", text).split())


def _clean(row):
    meta = row.get("retrieval_metadata") or {}
    confidence = meta.get("passage_confidence")
    return (
        row.get("is_latest") is True and row.get("needs_review") is False
        and row.get("method") == "native" and row.get("extraction_status") == "ready"
        and row.get("location_kind") == "page"
        and all(row.get(k) for k in ("source_id", "document_id", "chunk_id", "category"))
        and row.get("extraction_revision") is not None
        and type(row.get("version")) is int and row["version"] >= 1
        and re.fullmatch("[a-f0-9]{64}", str(row.get("sha256") or ""))
        and all(type(row.get(k)) is int and row[k] > 0 for k in ("page", "line_start", "line_end"))
        and len(row["quote"].splitlines()) == row["line_end"] - row["line_start"] + 1
        and row.get("review_status") != "rejected" and not row.get("tabular_query")
        and row.get("validity") not in {"repealed", "superseded"}
        and meta.get("catalog_validity") not in {"repealed", "superseded"}
        and meta.get("article_status") != "derogado"
        and meta.get("inferred_doc_status") != "derogada_o_sustituida"
        and not any(meta.get(k) or row.get(k) for k in _ALERTS)
        and (confidence is None or confidence.get("status") == "clean")
    )


def _target(origin, quote, candidates):
    """Un solo fragmento y una sola aparición. Ningún acceso fuera de este lote."""
    if origin not in candidates or not isinstance(quote, str):
        return None
    literal = _literal(quote)
    # Una cifra, un título breve o un dato oculto no identifican una atribución.
    if len(literal.split()) < 4 or re.search(r"[…\[\]<>\ufffd]|\.\.\.", literal):
        return None
    if not all(isinstance(row.get("quote"), str) for row in candidates.values()):
        return None
    current = candidates[origin]
    if literal in _literal(current["quote"]) or not _clean(current):
        return None
    hit = None
    # NFKC también se usa en el cotejo diagnóstico. Una colisión por compatibilidad
    # invalida la unicidad, pero nunca basta para acreditar un literal distinto.
    key = unicodedata.normalize("NFKC", literal)
    for alias, row in candidates.items():
        text = unicodedata.normalize("NFKC", _literal(row["quote"]))
        pos = text.find(key)
        if pos < 0:
            continue
        if hit is not None or text.find(key, pos + 1) >= 0:
            return None
        # Evitar que la subcadena «2 días a partir» se enlace con «12 días a partir».
        end = pos + len(key)
        if ((pos and text[pos - 1].isalnum() and key[0].isalnum())
                or (end < len(text) and text[end].isalnum() and key[-1].isalnum())):
            return None
        hit = alias
    if hit is None:
        return None
    other = candidates[hit]
    if (not _clean(other) or literal not in _literal(other["quote"])
            or current["chunk_id"] == other["chunk_id"]
            or any(current.get(k) != other.get(k) for k in _IDENTITY)):
        return None
    return hit


def bind_citations(answer, candidates):
    """Reasignar conjuntamente el marcador y su cita en el diagnóstico numerado.

    Recibe únicamente los candidatos autorizados enviados al lector. Se conserva
    el texto del modelo. El cotejo literal y la validación posterior siguen vigentes.
    """
    text, quotes = answer.get("respuesta"), answer.get("evidencia")
    if (not isinstance(text, str) or not isinstance(quotes, list)
            or answer.get("estado") not in {"parcial", "completa"}
            or not all(type(k) is int and k > 0 for k in candidates)
            or not all(isinstance(q, dict) and type(q.get("n")) is int for q in quotes)):
        return answer
    markers = Counter(_MARKER.findall(text))
    counts = Counter(q["n"] for q in quotes)
    if (set(markers) != set(map(str, counts)) or not counts.keys() <= candidates.keys()
            or re.search(r"[\[\]]", _MARKER.sub("", text))):
        return answer
    mapping = {}
    for q in quotes:
        n = q["n"]
        if counts[n] != 1 or markers[str(n)] != 1:
            continue
        target = _target(n, q.get("cita"), candidates)
        if target is not None:
            mapping[n] = target
    # Una sustitución no puede fundir dos afirmaciones en una sola referencia.
    if not mapping or len({mapping.get(n, n) for n in counts}) != len(counts):
        return answer
    labels = {str(k): f"[{v}]" for k, v in mapping.items()}
    return {
        **answer,
        "respuesta": _MARKER.sub(lambda m: labels.get(m[1], m[0]), text),
        "evidencia": [{**q, "n": mapping.get(q["n"], q["n"])} for q in quotes],
    }


def bind_reader_citations(selection, candidates):
    """Vincular una regla literal entre dos soportes que el lector ya seleccionó.

    El lector de rangos no transcribe citas. Solo una afirmación idéntica al
    rango COMPLETO del otro alias permite reconocer el desliz. No inferir nunca
    un rango de una paráfrasis ni rescatar coordenadas inválidas.
    """
    roles = {s.chunk_id: s.role for s in selection.supports}
    if len(roles) != len(selection.supports):
        return selection, []
    coverage, changes = list(selection.coverage), []
    for i, item in enumerate(coverage):
        if (item.use not in {"rule", "attributed_content"} or len(item.citations) != 1
                or item.application.status != "not_requested"
                or item.application.uncertainty_indexes):
            continue
        cite = item.citations[0]
        old = cite.chunk_id
        if roles.get(old) != "rule":
            continue
        start, end = cite.line_start, cite.line_end
        if old not in candidates:
            continue
        original = candidates[old]["quote"].splitlines(True)
        if not 1 <= start <= end <= len(original):
            continue
        before = "".join(original[start - 1:end])
        if not before.strip() or len(before) > 10000:
            continue
        target = _target(old, item.claim, candidates)
        if target is None or roles.get(target) != "rule":
            continue
        lines = candidates[target]["quote"].splitlines(True)
        if end > len(lines) or _literal("".join(lines[start - 1:end])) != _literal(item.claim):
            continue
        # Un alias explícito en la prosa no se puede cambiar implícitamente.
        if any(re.search(rf"\b{re.escape(old)}\b", s) for s in (
            item.aspect, item.explanation, item.application.explanation, item.claim,
        )):
            continue
        coverage[i] = item.model_copy(update={
            "citations": [cite.model_copy(update={"chunk_id": target})],
        })
        changes.append(dict(aspect_index=i, citation_index=0,
                            previous_chunk_id=candidates[old]["chunk_id"],
                            chunk_id=candidates[target]["chunk_id"]))
    return (selection.model_copy(update={"coverage": coverage}) if changes else selection), changes
