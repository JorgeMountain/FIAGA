"""Elegir contexto ya autorizado sin modificar los originales ni asignar nuevos alias."""

import re
from collections import Counter, defaultdict

from .component_search import components
from .source_scope import tokenize

_NORMS = {"national_norm", "institutional_norm"}
_GENERIC = frozenset(
    "articulo articulos norma normas ley acuerdo resolucion decreto antes despues presente "
    "puede debe deben documento documentos texto diga explique saber respuesta solicita "
    "dentro caso solo tambien cuales cada siguiente".split()
)
_PROTECTED = (
    "explicit_article", "coverage_priority", "review_only", "identity_conflict",
    "origin_case_id", "partial_extract", "mention_only", "locator_only", "row_example",
    "contradiction", "conflict", "related_role", "is_external_case_antecedent",
)
_CHANGE = re.compile(
    r"\b(?:corr[ií]g\w*|correcci[oó]n|modif[ií]c\w*|der[oó]g\w*|sustit[uú]\w*|"
    r"excepto|except[uú]\w*|excepci[oó]n|salvo|sin embargo|sin perjuicio|no obstante|"
    r"a menos que|en ning[uú]n caso|no se|no podr\w*|prohib\w*)\b", re.I,
)
_HEADING = re.compile(r"^(?:ART[IÍ]CULO|CAP[IÍ]TULO|T[IÍ]TULO|SECCI[OÓ]N)\s+\w", re.I)
_BOUNDARY = re.compile(r"""[.!?][»"”')\]]*$""")
_CONTINUATION = re.compile(
    r"^(?:\d+[.)]|\(?[a-z][.)]|[-•–]|par[aá]grafo|numeral|literal|[úu]nico|"
    r"no\b|ni\b|y\b|o\b|pero\b|si\b|tampoco\b|para (?:ello|estos?|tal)\b|"
    r"(?:lo|la|el) anterior|en (?:este|estos|todo) caso|en consecuencia|"
    r"(?:dicha|estas?|estos?|ese|esa|asimismo|por tanto|por lo tanto)\b)", re.I,
)
_TABLE = re.compile(
    r"\t|\||\S[ ]{3,}\S|^\s*(?:\d+(?:\.\d+)*[.)]|\d+(?:\.\d+)+|[a-z][.)]|[•–])\s",
    re.M | re.I,
)
_DATE = re.compile(
    r"\b(?:\d{1,2}\s+de\s+[a-z]+\s+de[l]?\s+\d{4}|\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4})\b",
    re.I,
)


def _terms(text):
    # No reducir importes, fechas ni referencias a sus radicales.
    return {t.removesuffix("s") if len(t) > 5 else t for t in tokenize(text)
            if t not in _GENERIC and (t.isdigit() or len(t) > 2)}


def _protected(row):
    meta = row.get("retrieval_metadata") or {}
    return (
        row.get("category") not in _NORMS or row.get("case_id")
        or row.get("method", "native") != "native" or row.get("needs_review")
        or row.get("is_latest") is False or row.get("review_status") == "rejected"
        or row.get("validity") in ("superseded", "repealed")
        or row.get("extraction_status", "ready") != "ready"
        or meta.get("article_status") == "derogado"
        or (meta.get("passage_confidence") or {}).get("status", "clean") != "clean"
        or any(row.get(k) or meta.get(k) for k in _PROTECTED)
    )


def focus_passages(query: str, candidates: dict[int, dict]) -> dict[int, dict]:
    """Retener señales por apartado y relaciones entre páginas sin cambiar su posición.

    El llamante ya comprobó permisos y elegibilidad. No deduplicar por contenido:
    dos copias textualmente idénticas pueden tener ámbitos o revisiones distintas.
    """
    if len(candidates) <= 3:
        return dict(candidates)
    parts = components(query) or (query,)
    # Si hay una cabecera común (por ejemplo una vigencia), conservar su señal.
    if len(parts) > 1 and not query.startswith(parts[0]):
        parts = (*parts, query)
    body = {n: _terms(r["quote"]) for n, r in candidates.items()}
    titles = {n: _terms(r.get("title") or "") for n, r in candidates.items()}
    # Mantener la cabeza semántica aunque el léxico de la pregunta sea diferente.
    keep = set(list(candidates)[:3])
    keep.update(n for n, r in candidates.items() if _protected(r))
    for part in parts:
        terms = _terms(part)
        matching = {n: terms & (words | titles[n]) for n, words in body.items()}
        scores = {n: len(hits) + len(hits & body[n]) for n, hits in matching.items()}
        best = max(scores.values())
        if best < 4 or not any(t for hits in matching.values() for t in hits if not t.isdigit()):
            # Un apartado sin ancla léxica puede depender solo de la búsqueda semántica.
            return dict(candidates)
        counts = Counter(term for hits in matching.values() for term in hits)
        leaders = sorted(candidates, key=scores.get, reverse=True)[:3]
        for n, hits in matching.items():
            if (n in leaders and hits or 2 * scores[n] >= best
                    or any(counts[t] == 1 or t.isdigit() and len(t) >= 3 for t in hits)
                    # Una fórmula general de modificación en otra norma no
                    # equivale a una corrección de la norma consultada.
                    or (any(counts[t] <= 2 and not t.isdigit() for t in hits)
                        and _CHANGE.search(candidates[n]["quote"]))):
                keep.add(n)

    editions = defaultdict(set)
    anchors = defaultdict(set)
    for n, row in candidates.items():
        # Mantener juntos los ejemplares homónimos, revisiones y ventanas hermanas.
        for key in ("document_id", "source_id", "title"):
            if value := row.get(key):
                editions[key, value].add(n)
        meta = row.get("retrieval_metadata") or {}
        for key in (row.get("chunk_id"), meta.get("window_anchor")):
            if key:
                anchors[key].add(n)
    for group in editions.values():
        versions = {(candidates[n].get("sha256"), candidates[n].get("version"),
                     candidates[n].get("extraction_revision")) for n in group}
        if len(versions) > 1 or (keep & group and any(
                _CHANGE.search(candidates[n]["quote"]) for n in group)):
            keep.update(group)
    # Una ventana puede anclar a otra. Resolver la cadena sin depender del orden.
    previous = -1
    while previous != len(keep):
        previous = len(keep)
        for group in anchors.values():
            if keep & group:
                keep.update(group)
    return {n: row for n, row in candidates.items() if n in keep}


def _safe_break(lines, index):
    """Se permite separar artículos o párrafos completos, nunca una enumeración."""
    previous = lines[index-1].strip()
    if not _BOUNDARY.search(previous) or re.search(r"\b(?:art|no|pág|etc|núm)\.$", previous, re.I):
        return False
    start = index
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start == len(lines):
        return False
    following = lines[start].strip()
    return bool(_HEADING.match(following) or (
        start > index and following[0].isupper() and not _CONTINUATION.match(following)
        and not _CHANGE.search(following)
    ))


def focused_lines(query: str, row: dict) -> tuple[int, int]:
    """Intervalo relativo, inclusivo y contiguo en las líneas literales del pasaje."""
    quote = row["quote"]
    lines = quote.splitlines()
    full = 1, len(lines)
    meta = row.get("retrieval_metadata") or {}
    if (_protected(row) or len(quote) < 1000 or len(lines) < 5 or _TABLE.search(quote)
            or meta.get("window_kind") == "other_page" or meta.get("unit_id")
            or row.get("sheet_name") or row.get("tabular_query")):
        return full
    if "line_start" in row or "line_end" in row:
        start, end = row.get("line_start"), row.get("line_end")
        if (type(start) is not int or type(end) is not int
                or start < 1 or end - start + 1 != len(lines)):
            return full
    # Las preguntas compuestas pueden corresponder a artículos distantes.
    wanted = _terms(query)
    wanted = {word for word in wanted if not word.isdigit() or len(word) >= 3}
    hits = [wanted & _terms(line) for line in lines]
    if len(set().union(*hits)) < 2:
        return full
    required = [i for i, line in enumerate(lines)
                if hits[i] or _CHANGE.search(line) or _DATE.search(line)]
    # Una ampliación no puede perder el bloque que la originó.
    if anchor := meta.get("window_anchor"):
        try:
            sid, page, lo, hi = anchor.rsplit(":", 3)
            if (sid != row["source_id"] or int(page) != row["page"]
                    or not row["line_start"] <= int(lo) <= int(hi) <= row["line_end"]):
                return full
            required.extend([int(lo) - row["line_start"], int(hi) - row["line_start"]])
        except (AttributeError, KeyError, TypeError, ValueError):
            return full
    breaks = [0, *(i for i in range(1, len(lines)) if _safe_break(lines, i)), len(lines)]
    # Añadir un párrafo a cada lado del bloque de interés para conservar el contexto.
    first = max(i for i, offset in enumerate(breaks) if offset <= min(required))
    last = min(i for i, offset in enumerate(breaks) if offset > max(required))
    lo, hi = breaks[max(0, first-1)], breaks[min(len(breaks)-1, last+1)]
    if len("\n".join(lines[:lo] + lines[hi:])) < 200:
        return full
    return lo+1, hi
