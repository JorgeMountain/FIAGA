"""Pistas numéricas para el cotejo y la reparación. No emiten veredictos."""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from collections import defaultdict
from itertools import accumulate

from .claim_counts import aligned_count, count_frame, matching_indices, number_at
from .claim_origins import resolution_spans
from .claim_values import _VALUE, _value

NUMERIC_GUIDE_VERSION = "numeric-guide-v5"
_MAX_CHARS = 6000
_GUIDE = (
    "Cada ubicación indica [pasaje, fuente, primera línea interna, última línea interna]. "
    "Son pistas para localizar cifras, no pruebas. Verifica el texto original, la entidad, "
    "el acto, el sentido, la fecha, la unidad y las condiciones. Las ubicaciones pueden "
    "incluir conteos equivalentes. Si faltan, coteja los pasajes permitidos. No lo deduzcas "
    "del título, de otras líneas ni de cifras parciales. Respeta los cálculos autorizados. "
)
_CHECK = "Incluye en passage_ids todos los pasajes necesarios si respaldan el enunciado."
_REPAIR = (
    "Corrige solo los problemas señalados. Conserva las afirmaciones respaldadas, sus "
    "condiciones y sus citas. No imprimas los identificadores ni las líneas de esta guía."
)


def _values(text, references=None):
    spans = list(resolution_spans(text, references))
    for m, pair in spans:
        yield m, ("rectoral", pair), None
    for m in _VALUE.finditer(text):
        if not any(act.start() <= m.start() and m.end() <= act.end() for act, _ in spans):
            count = number_at(text, m)
            yield m, ("number", count.bucket) if count else _value(m), count


def _locations(pid, passage):
    """Numeración interna de grounding, con los saltos de línea originales."""
    if not re.fullmatch(r"L[1-9]\d*", pid) or not re.fullmatch(r"S[1-9]\d*", passage["source"]):
        return None
    for field in ("page", "chunk_start", "start", "end"):
        if type(passage.get(field)) is not int or passage[field] <= 0:
            return None
    text = passage.get("text")
    if not isinstance(text, str):
        return None
    lines = text.splitlines(keepends=True)
    start = passage["start"]
    if not text.strip() or passage["end"] - start + 1 != len(lines):
        return None
    ends = list(accumulate(map(len, lines)))
    index = defaultdict(list)
    for match, key, count in _values(text):
        first = start + bisect_right(ends, match.start())
        last = start + bisect_right(ends, match.end() - 1)
        index[key].append((count, (pid, passage["source"], first, last)))
    return index


def _targets(context, paragraphs, passages):
    if "statement_review" in context:
        for statement in context["statement_review"]["statements"]:
            # Los períodos de la consulta ya están señalados en statement_review.
            # No buscar en fuentes externas lo que solo delimita la pregunta.
            if not statement.get("contract_sum") and not statement.get("request_periods"):
                yield (
                    statement["paragraph_index"],
                    {"statement_id": statement["statement_id"]},
                    statement["text"],
                    statement["allowed_passage_ids"],
                    statement.get("resolution_references"),
                )
    else:
        for n in context.get("repair_targets", []):
            if type(n) is int and 0 <= n < len(paragraphs):
                paragraph = paragraphs[n]
                cited = paragraph["cited_chunk_ids"]
                refs = [pid for pid, p in passages.items() if p["source"] in cited]
                yield n, {"paragraph_index": n}, paragraph["text"], refs, None


def with_numeric_guide(context: dict) -> dict:
    """Trabajar solo con pasajes ya conciliados por grounding y citas del párrafo."""
    if "numeric_review" in context:
        return context
    paragraphs = (context.get("draft") or context.get("review") or {}).get("paragraphs")
    checking = "statement_review" in context
    passages = (
        context["statement_review"].get("passages")
        if checking
        else context.get("authorized_passages")
    )
    if not paragraphs or not passages:
        return context

    index = {}
    items = []
    guide = {"guide": _GUIDE + (_CHECK if checking else _REPAIR), "items": items}
    for n, target, text, refs, references in _targets(context, paragraphs, passages):
        if type(n) is not int or not 0 <= n < len(paragraphs) or not refs:
            continue
        paragraph = paragraphs[n]
        cited = set(paragraph["cited_chunk_ids"])
        if not cited or paragraph.get("cited_fact_ids") or any(k not in passages for k in refs):
            continue
        refs = list(dict.fromkeys(refs))
        if {passages[k]["source"] for k in refs} != cited:
            continue
        for k in refs:
            if k not in index:
                index[k] = _locations(k, passages[k])
            if label := passages[k].get("locator"):
                text = text.replace(label, "la fuente indicada")
        if any(index[k] is None for k in refs):
            continue

        values = {}
        frame = count_frame(text)
        for match, key, count in _values(text, references):
            identity = key, count
            if identity in values:
                continue
            hits = [pair for k in refs for pair in index[k].get(key, ())]
            if count:
                selected, _ = matching_indices(count, [c for c, _ in hits])
                hits = [hits[i] for i in selected]
            locations = dict.fromkeys(loc for _, loc in hits)
            if count and frame:
                # La frase equivalente abarca el pasaje completo ya conciliado.
                for k in refs:
                    passage = passages[k]
                    if not any(loc[0] == k for loc in locations) and aligned_count(
                        frame, passage["text"]
                    ):
                        location = (k, passage["source"], passage["start"], passage["end"])
                        locations.setdefault(location)
            item = {"literal": match[0], "locations": [list(loc) for loc in locations]}
            if count and count.unit:
                item["unit"] = count.unit
            values[identity] = item
        if values:
            items.append({**target, "values": list(values.values())})
            # Omitir la guía completa antes que truncar las ubicaciones o el texto fuente.
            if len(json.dumps(guide, ensure_ascii=False)) > _MAX_CHARS:
                return context
    return {**context, "numeric_review": guide} if items else context
