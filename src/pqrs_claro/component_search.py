"""Búsqueda de apartados explícitos con un cupo común de pasajes autorizados."""

import re

from .retrieval_query import extract_query_tokens

_MARK = re.compile(r"(?<!\S)(?:\((\d{1,2})\)|(\d{1,2})[.)])\s+")
_QUESTION = re.compile(r"¿[^¿?]{12,1500}\?")
_MAX_PARTS = 4


def components(text):
    """Separar enumeraciones inequívocas sin cortar fechas, importes ni numerales aislados."""
    marks = list(_MARK.finditer(text))
    if 2 <= len(marks) <= _MAX_PARTS and [
        int(m[1] or m[2]) for m in marks
    ] == list(range(1, len(marks) + 1)):
        parts = [text[m.end():marks[i+1].start() if i+1 < len(marks) else None].strip()
                 for i, m in enumerate(marks)]
    else:
        parts = _QUESTION.findall(text)
        if _QUESTION.sub("", text).strip(" \n\t;,."):
            return ()
    if (2 <= len(parts) <= _MAX_PARTS and len(set(parts)) == len(parts)
            and all(len(extract_query_tokens(p)) >= 3 for p in parts)):
        return tuple(parts)
    return ()


def merge_components(original, groups, limit):
    """Intercalar cada apartado, dejando también espacio para el contexto común."""
    if not groups:
        return list(original[:limit])
    selected, seen, spans = [], set(), set()
    identities = {}
    for group in [original, *groups]:
        for row in group:
            meta = row.get("retrieval_metadata") or {}
            fingerprint = tuple(row.get(k) for k in (
                "sha256", "version", "source_id", "case_id", "collection_id", "quote",
                "needs_review", "is_latest", "extraction_status", "page", "document_id",
                "line_start", "line_end", "review_status",
            )) + (bool(meta.get("review_only")),)
            if identities.setdefault(row["chunk_id"], fingerprint) != fingerprint:
                raise ValueError("Las versiones o los controles de un pasaje no coinciden.")

    def add(row):
        key = row["chunk_id"]
        span = tuple(row.get(k) for k in ("sha256", "page", "line_start", "line_end"))
        if key in seen or (all(span) and span in spans) or len(selected) >= limit:
            return
        seen.add(key)
        spans.add(span)
        selected.append(row)

    # Los anclajes no sustituibles pertenecen al escrito completo. Retener su
    # metadato aunque otra consulta devuelva el mismo fragmento con menor rango.
    for row in original:
        meta = row.get("retrieval_metadata") or {}
        if any(meta.get(k) for k in ("explicit_article", "coverage_priority", "review_only")):
            add(row)
    # Una misma cita puede satisfacer dos apartados sin aparecer dos veces.
    for i in range(max(map(len, [original, *groups]))):
        for group in groups:
            if i < len(group):
                add(group[i])
        if i % 2 == 0 and i // 2 < len(original):
            add(original[i // 2])
        if len(selected) >= limit:
            break
    for row in original:
        add(row)
    return selected
