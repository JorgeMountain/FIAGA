"""Completar indicios de cobertura que se perdieron al filtrar normas públicas."""

import re

from .directed_evidence import _concepts
from .page_rescue import _expressions, recover_pages
from .passage_confidence import assess_passages, diagnostic_eligible
from .source_scope import _plain_lexical_text

_PRIVATE = re.compile(r"\b(?=[\w-]{10,}\b)(?=[\w-]*\d)[\w-]+\b|@")
_HISTORICAL = {"historical_attachment", "historical_response"}
_PROGRAM = re.compile(r"\b(doctorado|maestría|especialización|pregrado)s?\b", re.I)
_NAME = re.compile(
    r"\b[A-ZÁÉÍÓÚÑ][a-záéíóúñ]{3,}(?:(?: de | en | y | )[A-ZÁÉÍÓÚÑ][a-záéíóúñ]{3,})+"
)
_INSTRUMENT = re.compile(
    r"\b(acuerdo academico|acuerdo superior|resolucion rectoral|ley|decreto)"
    r"\s+(?:n(?:o|umero)?\.?\s*)?(\d+)(?:(?:\s+de\s+|\s*[-/]\s*)((?:19|20)\d{2}))?\b"
)
_TITLE_DATE_YEAR = re.compile(r"(?:[·(]\s*|\b)((?:19|20)\d{2})(?:[-/]\d{2}[-/]\d{2})")


def _compatible(text, row):
    """No completar un acto numerado con páginas de un acto o año distinto."""
    query = _plain_lexical_text(text)
    named = [
        (kind, num.lstrip("0") or "0", year)
        for kind, num, year in _INSTRUMENT.findall(query)
    ]
    title = _plain_lexical_text(row.get("title") or "")
    title_named = [
        (kind, num.lstrip("0") or "0", year)
        for kind, num, year in _INSTRUMENT.findall(title)
    ]
    if named:
        title_date = _TITLE_DATE_YEAR.search(row.get("title") or "")
        fallback_year = title_date.group(1) if title_date else ""
        if not any(
            k == tk
            and n == tn
            and (not y or not (ty or fallback_year) or y == (ty or fallback_year))
            for k, n, y in named
            for tk, tn, ty in title_named
        ):
            return False
    periods = set(re.findall(r"\b20\d\d-[12]\b", query))
    return not periods or any(period in title for period in periods)


def _spare(row):
    # Exclusivamente en la lectura pública. Un antecedente de expediente, un
    # conflicto o una verificación pendiente nunca se sacrifica por una norma.
    meta = row.get("retrieval_metadata") or {}
    return (row.get("category") in _HISTORICAL
            and row.get("review_status") in {"pending", None}
            and not any(row.get(f) or meta.get(f) for f in (
                "case_id", "origin_case_id", "related_role", "is_external_case_antecedent",
                "identity_conflict", "link_source", "conflict", "correction", "contradiction",
                "window_anchor", "explicit_article", "coverage_priority", "review_only",
                "row_example", "sheet_name", "partial_extract", "needs_review",
                "tabular_query", "direct_norm_match", "act_heading", "document_heading",
                "visual_context", "object_scope", "appointment", "related_key",
                "document_identity_rank", "contract_match",
            )))


def _roots(text):
    return {t[:6] for t in _concepts(text) if t.isalpha()}


def _hits(pattern, row):
    text = (row.get("title") or "") + "\n" + row["quote"]
    return set(pattern.findall(_plain_lexical_text(text)))


def _usable(r):
    meta = r.get("retrieval_metadata") or {}
    return (diagnostic_eligible(r) and r.get("validity") not in {"repealed", "superseded"}
            and meta.get("article_status") != "derogado"
            and meta.get("inferred_doc_status") != "derogada_o_sustituida")


def _gap(parts, eligible):
    """Un solo refuerzo transversal para el apartado con menos anclas compartidas."""
    gaps = []
    for i, part in enumerate(parts, 1):
        pattern = _expressions(part)
        if not pattern:
            continue
        target = set(pattern.findall(_plain_lexical_text(part)))
        hits = [_hits(pattern, r) for r in eligible if _compatible(part, r)]
        # Una parte es débil si no existe una pareja de indicios en ningún
        # pasaje o si más de la mitad de los términos faltan en todo el lote.
        missing = target - set().union(*hits)
        best = max(map(len, hits), default=0)
        if len(missing) >= 2 and (best < 2 or 2 * len(missing) > len(target)):
            gaps.append((best, i, pattern, missing))
    return min(gaps, default=None)


def _focus(part, prefix, missing):
    # Mantener un nombre propio y su nivel cuando una cabecera compartida
    # identificaba el tipo de programa solicitado para cada apartado.
    name = _NAME.search(part)
    program = _PROGRAM.search(prefix)
    if program and name and _roots(name[0]) & missing:
        years = re.findall(r"\b(?:19|20)\d{2}\b", prefix + " " + part)
        return " ".join([program[1], "en", name[0], *years])
    words = _concepts(part)
    terms = [w for w in words if w[:6] in missing][:6]
    terms += [w for w in words if w.isdigit()]
    terms += [w for w in words if w not in terms][:6]
    return " ".join(dict.fromkeys(terms))


def _new(rows, extra):
    for r in rows:
        if r["source_id"] == extra["source_id"]:
            if any(r.get(f) != extra.get(f) for f in ("sha256", "version", "collection_id")):
                return False
            if (r["page"] == extra["page"] and r["line_start"] <= extra["line_start"]
                    and r["line_end"] >= extra["line_end"]):
                return False
        if r["chunk_id"] == extra["chunk_id"]:
            return False
    return True


def supplement(retriever, query, parts, rows, limit, auth, lookup, trace):
    """Hasta dos adiciones verificadas, sin desplazar una sola norma del lote inicial."""
    out = list(rows[:limit])
    trace.update(added=[], lookups=0)
    if _PRIVATE.search(query):
        trace["reason"] = "private_reference"
        return out
    slots = [i for i, r in enumerate(out) if _spare(r)]
    budget = min(2, limit - len(out) + len(slots))
    if not budget:
        trace["reason"] = "protected_limit"
        return out
    eligible = [r for r in out if _usable(r)]
    trace["eligible_before"] = len(eligible)
    # Un encabezado compartido puede preguntar por una propiedad (duración,
    # modalidad, etc.) que no se repite en cada inciso de la enumeración.
    prefix = query.partition(parts[0])[0] if parts and parts[0] in query else ""
    prefix = re.sub(r"\(?1[.)]\s*$", "", prefix).strip()
    contexts = tuple(f"{prefix} {p}".strip() for p in parts) or (query,)

    def add(row, via, component):
        nonlocal slots
        if len(trace["added"]) >= budget or not _usable(row) or not _new(out, row):
            return
        if via == "page":
            if len(out) >= limit:
                out.pop(slots.pop())
            pos = next(
                (i for i, r in enumerate(out) if r.get("source_id") == row.get("source_id")),
                len(out) - 1,
            )
            out.insert(pos + 1, row)
            slots = [s + 1 if s >= pos + 1 else s for s in slots]
        elif len(out) < limit:
            out.append(row)
        else:
            out[slots.pop()] = row
        eligible.append(row)
        trace["added"].append(dict(via=via, component=component, chunk_id=row["chunk_id"]))

    anchors = [r for r in eligible if any(_compatible(text, r) for text in contexts)]
    if anchors:
        pages, _ = recover_pages(retriever, contexts, anchors, len(anchors) + budget,
                                 gaps=True, **auth)
        for row in pages[len(anchors):]:
            targets = [i for i, text in enumerate(contexts) if _compatible(text, row)]
            if targets:
                hits = _roots(row["quote"])
                best = max(targets, key=lambda i: len(_roots(contexts[i]) & hits))
                add(row, "page", best + 1)
    if len(trace["added"]) < budget and (gap := _gap(parts or (query,), eligible)):
        best, number, pattern, missing = gap
        # Priorizar conceptos ausentes conservando el ámbito y las cifras.
        focus = _focus((parts or (query,))[number - 1], prefix, missing)
        if focus and focus != query:
            trace.update(lookups=1, component=number, missing_terms=len(missing))
            extra = assess_passages(retriever, lookup(focus), **auth)
            ranked = []
            for r in extra:
                if not _usable(r) or not _compatible(contexts[number - 1], r):
                    continue
                hits = _hits(pattern, r)
                if len(hits) >= max(2, best) and hits & missing:
                    ranked.append((len(hits & missing), len(hits), r))
            for _, _, row in sorted(ranked, key=lambda x: x[:2], reverse=True):
                add(row, "search", number)
                if len(trace["added"]) >= budget:
                    break
    trace["reason"] = ("added" if trace["added"] else
                       "no_new_support" if trace["lookups"] else "no_strong_gap")
    return out
