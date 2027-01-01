"""Vincular las referencias expresas al acto y al artículo del soporte citado."""

import re
import unicodedata

_ACT = re.compile(
    r"\b(acuerdo|resolucion|decreto|ley|circular)"
    r"(?:\s+(academico|superior|rectoral|administrativa|de facultad))?"
    r"\s+(?:n(?:o\.?|[°º])?\s*)?(\d{1,8})"
    r"(?:(?:\s+de\s+|\s*·\s*|/)((?:19|20)\d{2}))?(?!\w|[.,-]\d)"
)
_ARTICLE = re.compile(r"\bart(?:iculo|\.)\s+(\d+)(?!\w|[.,-]\d)")
_HEADING = re.compile(r"(?m)^[ \t]*articulo\s+(\d+)(?!\w|[,-]\d)")
_NEGATED = re.compile(
    r"\b(?:no (?:es |se trata d|corresponde a|aplica |pertenece a)|"
    r"sin (?:acreditar|verificar)|no (?:permite|consta|se (?:puede|acredita)))"
)


def _fold(text):
    return "".join(c for c in unicodedata.normalize("NFD", text.casefold())
                   if not unicodedata.combining(c))


def _same(wanted, found):
    # La clase y el número son obligatorios. Subtipo y año pueden desmentir
    # la identidad si constan expresamente en ambas referencias.
    kind, subtype, number, year = wanted
    other_kind, other_subtype, other_number, other_year = found
    return (kind == other_kind and number == other_number
            and (not subtype or not other_subtype or subtype == other_subtype)
            and (not year or not other_year or year == other_year))


def attribution_issue(text, passages):
    """Solo objetar incoherencias. El catálogo no acredita una afirmación.

    Cada par (título, líneas autorizadas) se comprueba por separado. Una
    modificación puede identificar en sus líneas un acto distinto al del título.
    No forzar una identidad en una reserva o en una comparación de actos.
    """
    claim = _fold(text)
    acts = set(_ACT.findall(claim))
    articles = set(_ARTICLE.findall(claim))
    if len(acts) > 1 or len(articles) > 1 or _NEGATED.search(claim):
        return None
    if not (acts or articles) or not passages:
        return None
    act = next(iter(acts), None)
    available, conflicting = [], False
    for title, quote in passages:
        literal = _fold(quote)
        header = _ACT.match(_fold(title or "").lstrip(" «"))
        if act and header and not _same(act, header.groups()):
            # Una referencia expresa a la disposición citada en las propias
            # líneas sigue sujeta al control semántico de la modificación.
            if not any(_same(act, m) for m in _ACT.findall(literal)):
                conflicting = True
                continue
        available.append(literal)
    if not available and conflicting:
        return "wrong_act"
    headings = {n for literal in available for n in _HEADING.findall(literal)}
    if articles and headings and not articles & headings and not any(
        articles & set(_ARTICLE.findall(literal)) for literal in available
    ):
        return "wrong_article"
    return None


def check_attributions(answer, candidates, units):
    """Examinar la versión final, incluso si el lector ha corregido el texto."""
    errors = []
    for i, (start, end, aliases) in enumerate(units, 1):
        if not aliases:
            continue
        passages = [(candidates[item["n"]]["title"], item["cita"])
                    for item in answer["evidencia"] if item["n"] in aliases]
        code = attribution_issue(answer["respuesta"][start:end], passages)
        if code:
            errors.append(dict(unit=i, n=aliases[0], code=code))
    return errors
