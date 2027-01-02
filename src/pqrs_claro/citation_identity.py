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
    # La clase y el número son obligatorios (normalizando ceros a la izquierda,
    # p. ej. 0376 <-> 376). Subtipo y año pueden desmentir la identidad si
    # constan expresamente en ambas referencias.
    kind, subtype, number, year = wanted
    other_kind, other_subtype, other_number, other_year = found
    return (
        kind == other_kind
        and (number.lstrip("0") or "0") == (other_number.lstrip("0") or "0")
        and (not subtype or not other_subtype or subtype == other_subtype)
        and (not year or not other_year or year == other_year)
    )


def _title_act(title):
    folded = _fold(title or "").lstrip(" «")
    match = _ACT.match(folded)
    if not match and "·" in folded:
        _, _, after = folded.partition("·")
        match = _ACT.match(after.lstrip())
    return match


def _body_links_act_and_article(literal, act, article_num):
    """Require an inline mention linking `article_num` to `act`, not the doc's own heading."""
    body = _HEADING.sub(" ", literal)
    other_ref = re.compile(
        r"\b(?:este|dicho|presente|mismo)\s+(?:acuerdo|decreto|reglamento|estatuto|"
        r"resolucion|ley|circular)\b"
    )
    own_after = re.compile(
        r"^\s*(?:de\s+(?:este|dicho|presente|mismo)|del\s+(?:presente|mismo))\s+"
        r"(?:acuerdo|decreto|reglamento|estatuto|resolucion|ley|circular)\b"
    )
    own_before = re.compile(r"\b(?:nuestr[oa]|su\s+propio|el\s+propio)\s+$")
    clause_break = re.compile(r"\b(?:pero|sin\s+embargo|aunque|sino|antecedente)\b")
    for clause in re.split(r"[.;!?]+", body):
        act_matches = [m for m in _ACT.finditer(clause) if _same(act, m.groups())]
        if not act_matches:
            continue
        art_matches = [m for m in _ARTICLE.finditer(clause) if m.group(1) == article_num]
        if not art_matches:
            continue
        for am in art_matches:
            if own_after.match(clause[am.end():]) or own_before.search(clause[:am.start()]):
                continue
            for cm in act_matches:
                lo, hi = (
                    (am.end(), cm.start()) if am.end() <= cm.start() else (cm.end(), am.start())
                )
                between = clause[lo:hi]
                if (
                    len(between) <= 60
                    and not other_ref.search(between)
                    and not clause_break.search(between)
                    and not _ACT.search(between)
                ):
                    return True
    return False


def _inline_articles_for_act(literal, target_act):
    """Inline article mentions in `literal` not explicitly coupled to another act."""
    found = set()
    for match in _ARTICLE.finditer(literal):
        if target_act:
            after = literal[match.end():]
            if coupled := re.match(r"^\s*(?:del|de\s+la|de\s+el)\s+", after):
                if act_match := _ACT.match(after[coupled.end():]):
                    if not _same(target_act, act_match.groups()):
                        continue
        found.add(match.group(1))
    return found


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
    article_num = next(iter(articles), None)
    available, enclosing_headings, conflicting = [], set(), False
    for entry in passages:
        title, quote = entry[0], entry[1]
        enclosing = entry[2] if len(entry) > 2 else None
        literal = _fold(quote)
        header = _title_act(title)
        if act and header and not _same(act, header.groups()):
            # Una referencia expresa a la disposición citada en las propias
            # líneas sigue sujeta al control semántico de la modificación.
            # Si además se atribuye un artículo a ese otro acto, el encabezado
            # propio del documento citado no basta: debe constar el vínculo en el cuerpo.
            if not any(_same(act, m) for m in _ACT.findall(literal)):
                conflicting = True
                continue
            if article_num and not _body_links_act_and_article(literal, act, article_num):
                conflicting = True
                continue
        available.append((literal, header))
        # Solo heredar el encabezado envolvente del propio documento citado
        # cuando el enunciado no atribuye el artículo a un acto distinto.
        if enclosing and (not act or (header and _same(act, header.groups()))):
            enclosing_headings.add(str(enclosing))
    if not available and conflicting:
        return "wrong_act"
    headings = enclosing_headings | {
        n for literal, _ in available for n in _HEADING.findall(literal)
    }
    if articles and headings and not articles & headings and not any(
        articles & _inline_articles_for_act(literal, act or (header.groups() if header else None))
        for literal, header in available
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
