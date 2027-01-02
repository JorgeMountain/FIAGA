"""Elegir qué pasajes cotejar y leer sin mutilar citas ni confundir casos."""

import re

from .source_scope import _plain_lexical_text as plain

_NUMBER = re.compile(r"\b(?:co1\.pccntr\.)?\d{5,15}\b")
_CONTRACT = re.compile(r"\b(?:contrat\w*|convenio\w*|pedido\w*|secop|otrosi|adicion\w*|pagos?)\b")
_RULE = re.compile(r"\b(?:articulos?|reglamento\w*|decreto\w*|ley|norma\w*|resolucion\w*)\b")
_WIDE = re.compile(
    r"\b(?:desagrega\w*|listado\w*|relacion completa|cada uno|totalidad|consolidado)\b"
)


def budget(request, *, followup=False):
    text = plain(request.get("description") or request.get("text") or "")
    if not text:
        return 24
    count = len(request.get("request_requirements") or ())
    numbers = set(_NUMBER.findall(text))
    if _WIDE.search(text) or count >= 5 or len(numbers) >= 3 or len(text) > 900:
        size = 18
    elif _CONTRACT.search(text) or numbers:
        size = 12
    elif _RULE.search(text) or count >= 3:
        size = 9
    else:
        size = 6
    return min(24, size + (4 if followup else 0))


def choose(request, candidates, *, followup=False):
    """SECOP se descubre sobre toda la lista. La ampliación puede volver al resto."""
    limit = budget(request, followup=followup)
    if len(candidates) <= limit:
        return candidates
    query = plain(request.get("description") or "")
    numbers = set(_NUMBER.findall(query))
    keep = set()
    for i, row in enumerate(candidates):
        meta = row.get("retrieval_metadata") or {}
        if meta.get("review_only"):
            continue
        if (
            row.get("category") == "case_evidence"
            or row.get("tabular_query")
            or row.get("document_identity_rank")
            or meta.get("contract_match") == "exact"
            or any(
                meta.get(k)
                for k in (
                    "coverage_priority",
                    "visual_context",
                    "explicit_article",
                    "direct_norm_match",
                    "appointment",
                    "related_key",
                    "identity_conflict",
                    "contradiction",
                    "object_scope",
                    "document_heading",
                    "act_heading",
                )
            )
            or (
                numbers
                and numbers.intersection(
                    _NUMBER.findall(
                        plain((row.get("title") or "") + " " + (row.get("quote") or ""))
                    )
                )
            )
        ):
            keep.add(i)
    # Conservar pistas contrarias, el primer lugar y las reservas aun al superar el cupo.
    keep.add(0)
    for i, row in enumerate(candidates):
        if len(keep) >= limit:
            break
        if not (row.get("retrieval_metadata") or {}).get("review_only"):
            keep.add(i)
    return [row for i, row in enumerate(candidates) if i in keep]
