"""Separar los datos del inciso y las referencias a actos de las cifras de fondo."""

from __future__ import annotations

import re

from .citation_identity import _ACT, _fold, _same
from .claim_attribution import _original_refs
from .claim_values import claim_values

# Solo identificadores tipados. Nunca partir importes, fechas, fracciones ni
# secuencias de cifras para formar una referencia con dos lugares distintos.
_RESOLUTION = re.compile(
    r"\b(?P<kind>RR|resolución(?:\s+rectoral)?)\s+(?P<number>\d{1,8})"
    r"(?:(?:/|\s+de\s+)(?P<year>(?:19|20)\d{2}))?"
    r"(?!\w|[.,:/-]\d|\s+de\s+\d|\s*%)", re.I,
)
_IDENTITY = re.compile(
    r"\b(ley|oficio)\s+(?:(?:no\.?|n[º°])\s*)?(\d+(?:[-/]\d+)*)"
    r"(?:\s+de\s+((?:19|20)\d{2}))?(?!\w|[.,:/-]\d|\s*%)", re.I,
)
_TYPED_ARTICLE = re.compile(
    r"\bart(?:[íi]culo|\.)\s+(?P<num>\d+)(?!\w|[.,:/-]\d|\s*%)", re.I,
)
# Only plural «artículos / arts.» can introduce a coordinated list of numbers
# (e.g. «artículos 7 y 8»), and never swallow a trailing quantity/unit like «18 días».
_PLURAL_UNIT_FOLLOW = (
    r"(?!\w|[.,:/-]\d|\s*%|\s+(?:d[ií]as?|mes(?:es)?|a[ñn]os?|horas?|semanas?|"
    r"semestres?|pesos?|cop|usd|smmlv|salarios?|cr[eé]ditos?|estudiantes?|"
    r"personas?|equipos?|cursos?|puntos?|cupos?|millones?|mil|por\s+ciento)\b)"
)
_TYPED_ARTICLE_LIST = re.compile(
    r"\b(?:"
    r"art(?:[íi]culos|s\.)\s+(?P<plural>\d+(?:\s*(?:,|y|e)\s*\d+)+)"
    + _PLURAL_UNIT_FOLLOW
    + r"|"
    r"art(?:[íi]culo|\.)\s+(?P<single>\d+)(?!\w|[.,:/-]\d|\s*%)"
    r")",
    re.I,
)
_TYPED_ACT_REF = re.compile(
    r"\b(acuerdo|resoluci[óo]n|decreto|ley|circular)"
    r"(?:\s+(acad[ée]mic[oa]|superior|rectoral|administrativ[ao]|de facultad))?"
    r"\s+(?:n(?:o\.?|[°º])?\s*)?(\d{1,8})"
    r"(?:(?:\s+de\s+|\s*·\s*|/)((?:19|20)\d{2}))?(?!\w|[.,:/-]\d|\s*%)",
    re.I,
)
_TYPED_BUDGET_YEAR = re.compile(
    r"\b(?:presupuesto|vigencia)(?:\s+(?:general|anual|de\s+la\s+\w+))?"
    r"\s+(?:de|del|para(?:\s+la\s+vigencia)?)\s+(?P<year>(?:19|20)\d{2})"
    r"(?:\s+consultad[oa])?(?!\w|[.,:/-]\d|\s*%)",
    re.I,
)
_PERIOD = re.compile(r"(?<![\w/-])(?:19|20)\d{2}[-/]0?[12](?!\w|[.,:/-]\d|\s*%)")
_SCOPE_DECL = re.compile(
    r"^(?:"
    r"el\s+(?:per[ií]odo|a[ñn]o|presupuesto|vigencia|alcance|supuesto)"
    r"(?:\s+(?:normativ[oa]|acad[ée]mic[oa]|fiscal))?\s+consultad[oa]\s+"
    r"(?:es|corresponde\s+al?)"
    r"|(?:la\s+(?:consulta|pregunta|petici[óo]n|solicitud)|el\s+inciso)\s+"
    r"(?:se\s+refiere\s+al?|versa\s+sobre|corresponde\s+al?)"
    r")\s+(?P<tail>[^.;:!?«»“”\"]{1,120})\.?$",
    re.I,
)
_SCOPE_FORBIDDEN = re.compile(
    r"\b(?:que|quien(?:es)?|donde|cuando|como|por\s+cuanto|en\s+vigor|"
    r"se|ayer|hoy|ma[ñn]ana|a[úu]n|todav[ií]a|"
    r"confirma\w*|certifica\w*|acredita\w*|demuestra\w*|prueba\w*|"
    r"vigentes?|derogad\w*|aplicabl\w*|aplica\w*|rige\w*|prorrog\w*|"
    r"establece\w*|dispone\w*|ordena\w*|fija\w*|proh[ií]be\w*|otorga\w*|"
    r"autoriza\w*|exige\w*|aprueba\w*|paga\w*|entrega\w*|remit\w*|"
    r"recib\w*|obtu\w*|conced\w*|cumpl\w*|venc\w*|ces\w*|entr[óo]|"
    r"resolv\w*|cambi[óo]|sigue\w*)\b",
    re.I,
)
_SCOPE_LEADING_ARTICLE = re.compile(r"^(?:el|la|los|las|un|una)\s+")
_SCOPE_NEG_PREFIX = frozenset({"no", "sin", "ni", "nunca", "tampoco", "jamas", "salvo", "excepto"})
_SCOPE_FISCAL_HEADS = frozenset({"presupuesto", "vigencia", "ejercicio"})
_SPANISH_SMALL = {
    "un": "1", "uno": "1", "una": "1", "dos": "2", "tres": "3", "cuatro": "4",
    "cinco": "5", "seis": "6", "siete": "7", "ocho": "8", "nueve": "9",
}
_SPANISH_DIGIT_PAREN = re.compile(
    r"(?<![\w.,:/-])(?P<word>un|uno|una|dos|tres|cuatro|cinco|seis|siete|ocho|nueve)"
    r"\s*\(\s*0(?P<digit>[1-9])\s*\)(?![\w/-]|[.,:]\d)",
    re.I,
)
_PLAIN_SMALL_DIGIT = re.compile(r"(?<![\w.,:/-])(?P<digit>[1-9])(?![\w/-]|[.,:]\d)")
_COUNT_ID_NOUN = re.compile(
    r"\b(?:codigo|radicado|referencia|resolucion|acuerdo|decreto|ley|circular|"
    r"oficio|acta|articulo|art\.?|numeral|literal|inciso|paragrafo|ficha|folio|"
    r"registro|formato|version|lote|serie|clave|expediente|contrato|convenio|"
    r"cuenta|tarjeta|cedula|nit|id|consecutivo|identificador)\b"
)
_COUNT_RULE_BRIDGE = re.compile(
    r"\b(?:establece\w*|fija\w*|exige\w*|dispone\w*|ordena\w*|senala\w*|"
    r"indica\w*|preve\w*|requiere\w*|autoriza\w*|otorga\w*|contempla\w*|"
    r"minimo|maximo|cantidad|total)\b"
)
_COUNT_NOUN_AFTER = re.compile(
    r"^\s+(?:de\s+)?(?:estudiantes?|alumnos?|participantes?|personas?|cupos?|"
    r"salarios?|smmlv|smlmv|creditos?|semestres?|mes(?:es)?|dias?|anos?|horas?|"
    r"semanas?|puntos?|unidades?|miembros?|integrantes?|sedes?|programas?|"
    r"cursos?|grupos?|plazas?|becas?|cohortes?|ejemplares?|copias?|veces|"
    r"equipos?|docentes?|profesores?|funcionarios?|proyectos?|informes?|"
    r"sesiones?|requisitos?|criterios?|opciones?|etapas?|fases?|pasos?|"
    r"niveles?|cargos?|por\s+ciento)\b"
)
_COUNT_PREDICATE_BEFORE = re.compile(
    r"\b(?:minimo|maximo|numero\s+(?:minimo|maximo)|cantidad|total|"
    r"al\s+menos|como\s+minimo|como\s+maximo)\b"
)
# Se admite exclusivamente un límite de conocimiento sobre el objeto consultado.
# Un período alegado en la petición jamás se incorpora a los valores de la fuente.
_LIMIT_START = re.compile(
    r"^(?:sin embargo, )?(?:(?:(?:este|ese|el) (?:pasaje|fragmento|texto)|"
    r"(?:esta|esa|la) regla) no (?:describe|explica|acredita|permite determinar|informa si)\b|"
    r"con (?:los|las) (?:pasajes|fuentes|soportes) (?:disponibles|citados|citadas) "
    r"no es posible (?:precisar|confirmar|establecer|determinar)\b|"
    r"(?:y )?no (?:explica|acredita|describe)\b|pero no permite determinar\b)", re.I,
)
_SCOPE_PREFIX = re.compile(
    r"\b(?:que (?:el inciso|la solicitud|la petición) (?:ubica|sitúa|menciona) en "
    r"(?:(?:el )?(?:período|semestre) )?|"
    r"(?:la consulta|la pregunta|la solicitud) sobre [^.;:!?]{1,120}\ben |"
    r"(?:período|semestre) consultado,? |"
    r"consultad[oa] para (?:el (?:período|semestre) )?)$", re.I,
)
_SCOPE_SUFFIX = re.compile(
    r"^ (?:indicad[oa]|señalad[oa]|mencionad[oa]) en (?:la solicitud|la petición|el inciso)\b",
    re.I,
)
_ASSERTION = re.compile(
    r"\b(?:dado que|debido a|a causa de|en vista de|puesto que|porque|pues|"
    r"en consecuencia|en razón de|toda vez que|por lo que|por eso)\b|"
    r"[«»“”\";:!?]|\b(?:pero|aunque|además|sin embargo|en cambio|efectivamente|"
    r"consta|ocurrió|hubo|fue|fueron|está|quedó|ya|sí|hemos|certificamos|confirmamos|"
    r"se (?:ha|han|pag\w*|cobr\w*|realiz\w*|matricul\w*|aprob\w*|remit\w*|"
    r"entreg\w*|certific\w*|confirm\w*|ejecut\w*|efectu\w*|registr\w*))\b", re.I,
)


def _scope_phrase_in_original(tail, original):
    """Require an exact contiguous span from the original petition without dropping negation."""
    tail_words = re.findall(r"[a-z0-9]+", _fold(tail))
    orig_words = re.findall(r"[a-z0-9]+", _fold(original))
    if not tail_words or not orig_words:
        return False
    tail_str = " ".join(tail_words)
    core_str = _SCOPE_LEADING_ARTICLE.sub("", tail_str)
    core_words = core_str.split()
    if not core_words:
        return False
    variants = [core_words]
    # Equivalencia estrictamente acotada «de YYYY» <-> «para YYYY» al cierre de un
    # ejercicio presupuestario/vigencia cuando la entidad y el año coinciden exactamente.
    if (
        len(core_words) >= 3
        and core_words[0] in _SCOPE_FISCAL_HEADS
        and re.fullmatch(r"(?:19|20)\d{2}", core_words[-1])
        and core_words[-2] in {"de", "para"}
    ):
        alt_prep = "para" if core_words[-2] == "de" else "de"
        variants.append([*core_words[:-2], alt_prep, core_words[-1]])
    for target in variants:
        span = len(target)
        for i in range(len(orig_words) - span + 1):
            if orig_words[i : i + span] != target:
                continue
            if i > 0 and orig_words[i - 1] in _SCOPE_NEG_PREFIX:
                continue
            return True
    return False


def period_scope(text, request):
    """Identificar una cautela, sin omitir su dictamen semántico ni sus referencias."""
    if not request or not request.get("case_id"):
        return None
    prose = " ".join(text.split())
    if decl := _SCOPE_DECL.fullmatch(prose):
        tail = decl["tail"]
        if _ASSERTION.search(prose) or _SCOPE_FORBIDDEN.search(tail):
            return None
        vals = claim_values(prose)
        year_match = re.search(r"\b((?:19|20)\d{2})\b$", tail)
        if year_match:
            year = year_match.group(1)
            if vals != {("number", year)}:
                return None
            periods_out = [year]
        elif vals:
            return None
        else:
            periods_out = []
        refs = _original_refs(request, periods=True)
        if len(refs) != 1:
            return None
        ref = refs[0]
        original = " ".join(ref["quote"].replace("\u00ad", "-").split())
        if not _scope_phrase_in_original(tail, original):
            return None
        if periods_out and not re.search(rf"(?<!\d){re.escape(periods_out[0])}(?!\d)", original):
            return None
        return dict(page=ref["page"], line_start=ref["line_start"], line_end=ref["line_end"],
                    periods=periods_out)
    if not _PERIOD.search(text):
        return None
    prefix = _LIMIT_START.match(prose)
    if not prefix or _ASSERTION.search(prose[prefix.end():]):
        return None
    periods = list(_PERIOD.finditer(prose))
    if claim_values(prose) != {("number", p[0]) for p in periods}:
        return None
    tail = _SCOPE_SUFFIX.sub("", prose[periods[-1].end():])
    if tail not in ("", ".", ",") and not re.match(
        r"^,? ni(?: (?:acredita|identificar|confirma)\b|(?:, de ser así,)? por qué\.?$)",
        tail, re.I,
    ):
        return None
    for i, match in enumerate(periods):
        left, right = prose[:match.start()], prose[match.end():]
        if _SCOPE_PREFIX.search(left) or (
            re.search(r"\b(?:período|semestre) $", left, re.I) and _SCOPE_SUFFIX.match(right)
        ):
            continue
        # Un segundo semestre solo puede ser el término de la misma consulta.
        if i != 1 or not re.fullmatch(
            r",? (?:de )?(?:una? [\wáéíóú]+ )?para cursar (?:el semestre )?",
            prose[periods[0].end():match.start()], re.I,
        ):
            return None
    refs = _original_refs(request, periods=True)
    if len(refs) != 1:
        return None
    ref = refs[0]
    original = " ".join(ref["quote"].replace("\u00ad", "-").split())
    asked = [m[0] for m in _PERIOD.finditer(original)
             if re.search(r"\b(?:semestre|per[ií]odo)(?: académico)? $",
                          original[:m.start()], re.I)]
    values = [p[0] for p in periods]
    # Distintos separadores de un mismo semestre. Mantener los dígitos exactos
    # y el texto original en la traza y en los controles de cifras de hechos.
    def normalized(sequence):
        return [period.replace("/", "-") for period in sequence]

    if not any(normalized(asked[i:i+len(values)]) == normalized(values)
               for i in range(len(asked))):
        return None
    return dict(page=ref["page"], line_start=ref["line_start"], line_end=ref["line_end"],
                periods=values)


def _rectoral(match):
    return match["kind"].casefold() != "resolución"


def resolution_spans(text, references=None):
    """El localizador numérico y el validador usan el mismo par indivisible."""
    for m in _RESOLUTION.finditer(text):
        year = m["year"]
        if year and _rectoral(m):
            yield m, (m["number"], year)
        elif not year and references and m["number"] in references:
            yield m, (m["number"], references[m["number"]])


def full_resolutions(text):
    return {pair for _, pair in resolution_spans(text)}


def resolution_scope(text, prior, evidence):
    """Una abreviación exige un antecedente completo e inequívoco en el mismo párrafo."""
    if len(evidence) != 1 or not prior:
        return {}
    available = full_resolutions(evidence[0]["text"])
    result = {}
    for m in _RESOLUTION.finditer(text):
        if m["year"]:
            continue
        number = m["number"]
        years = {y for n, y in prior | available if n == number}
        if len(years) == 1:
            year = next(iter(years))
            if (number, year) in prior and (number, year) in available:
                result[number] = year
    return result


def _identities(text):
    return {(m[1].casefold(), m[2], m[3])
            for m in _IDENTITY.finditer(text.replace("\u00ad", "-"))}


def _article_numbers(text):
    return {
        num
        for m in _TYPED_ARTICLE_LIST.finditer(text.replace("\u00ad", "-"))
        for num in re.findall(r"\d+", m["plural"] or m["single"])
    }


def factual_values(text):
    """Un identificador documental o número de artículo no respalda cantidades ni plazos."""
    text = _IDENTITY.sub("el documento", text.replace("\u00ad", "-"))
    text = _TYPED_ARTICLE_LIST.sub("el artículo", text)
    text = _RESOLUTION.sub(
        lambda m: "el acto" if _rectoral(m) and m["year"] else m[0], text,
    )
    return claim_values(text)


def _is_count_context(folded, start, end):
    """Require a genuine non-identifier count context around a small digit."""
    clause_start = max((folded.rfind(ch, 0, start) for ch in ".;:!?\n"), default=-1) + 1
    left = folded[clause_start:start]
    # Si un sustantivo identificador («código», «radicado», «resolución», «expediente», ...)
    # precede al número sin un verbo normativo o predicado cuantitativo intermedio,
    # el número actúa como identificador — incluso con la palabra «número» de por medio.
    id_matches = list(_COUNT_ID_NOUN.finditer(left))
    if id_matches:
        after_id = left[id_matches[-1].end():]
        if not _COUNT_RULE_BRIDGE.search(after_id):
            return False
    return bool(
        _COUNT_NOUN_AFTER.match(folded[end:])
        or _COUNT_PREDICATE_BEFORE.search(left)
    )


def _padded_count_digits(text):
    folded = _fold(text.replace("\u00ad", "-"))
    digits = set()
    for m in _SPANISH_DIGIT_PAREN.finditer(folded):
        if _SPANISH_SMALL[m["word"]] == m["digit"] and _is_count_context(
            folded, m.start(), m.end()
        ):
            digits.add(m["digit"])
    return digits


def _plain_count_digits(text):
    folded = _fold(text.replace("\u00ad", "-"))
    digits = set()
    for m in _PLAIN_SMALL_DIGIT.finditer(folded):
        if _is_count_context(folded, m.start(), m.end()):
            digits.add(m["digit"])
    return digits


def _align_concordant_counts(text, evidence):
    """Align zero-padded Spanish counts («ocho (08)» <-> «8») only in count contexts.

    Never converts identifiers, codes, resolutions, dates or decimals on either side.
    """
    padded_ev = set().union(*(_padded_count_digits(p["text"]) for p in evidence))
    plain_ev = set().union(*(_plain_count_digits(p["text"]) for p in evidence))
    if not (padded_ev or plain_ev):
        return text
    if padded_ev:
        folded = _fold(text.replace("\u00ad", "-"))

        def _pad_plain(m):
            d = m["digit"]
            if d in padded_ev and _is_count_context(folded, m.start(), m.end()):
                return f"0{d}"
            return m[0]

        text = _PLAIN_SMALL_DIGIT.sub(_pad_plain, text)
    if plain_ev:
        folded = _fold(text.replace("\u00ad", "-"))

        def _unpad_paren(m):
            d = m["digit"]
            if (
                d in plain_ev
                and _SPANISH_SMALL[m["word"].casefold()] == d
                and _is_count_context(folded, m.start(), m.end())
            ):
                return d
            return m[0]

        text = _SPANISH_DIGIT_PAREN.sub(_unpad_paren, text)
    return text


def _act_matches_passage(wanted, passage):
    found = passage.get("_norm_act")
    if not found:
        return False
    if wanted[3] and wanted[3] != found[3]:
        return False
    return _same(wanted, found)


def _strip_verified_norm_refs(text, evidence):
    """Strip typed article/act/budget-year refs verified on the cited norm passage.

    Never converts act/article/title numbers into bare factual quantities, and
    never attaches a passage's enclosing article to a different norm mentioned in
    the text or in another cited passage.
    """
    enclosing_passages = [p for p in evidence if p.get("_enclosing_article")]
    norm_acts = [p["_norm_act"] for p in evidence if p.get("_norm_act")]
    scope_years = {y for p in evidence for y in (p.get("_norm_scope_years") or ())}
    if not (enclosing_passages or norm_acts or scope_years):
        return text
    if enclosing_passages:
        mentioned_acts = []
        for am in _TYPED_ACT_REF.finditer(text):
            if folded := _ACT.match(_fold(am[0])):
                mentioned_acts.append((am.start(), am.end(), folded.groups()))

        def _replace_article(match):
            num = match["num"]
            owners = [p for p in enclosing_passages if str(p["_enclosing_article"]) == num]
            if not owners:
                return match[0]
            # If the article is immediately coupled to an explicit act
            # (e.g. «artículo 21 del Decreto 111»), require THAT exact act to
            # match the SAME passage that owns the enclosing article.
            after = text[match.end() :]
            coupled = re.match(
                r"^\s*(?:del|de\s+la|de\s+el)\s+(?:[^.;:!?]{0,60}\bdel\s+)?",
                after,
                re.I,
            )
            if coupled:
                act_start = match.end() + coupled.end()
                for s, _, wanted in mentioned_acts:
                    if s == act_start:
                        return (
                            "el artículo citado"
                            if any(_act_matches_passage(wanted, p) for p in owners)
                            else match[0]
                        )
            # If any other act is named in the same statement without matching an
            # owner of this enclosing article, do not guess which norm owns it.
            if mentioned_acts and not all(
                any(_act_matches_passage(wanted, p) for p in owners)
                for _, _, wanted in mentioned_acts
            ):
                return match[0]
            return "el artículo citado"

        text = _TYPED_ARTICLE.sub(_replace_article, text)
    if norm_acts:
        def _replace_act(match):
            folded = _ACT.match(_fold(match[0]))
            if not folded:
                return match[0]
            wanted = folded.groups()
            for found in norm_acts:
                # If the claim states a year, the verified norm header must carry
                # that exact year (never invent a year from a yearless header).
                if wanted[3] and wanted[3] != found[3]:
                    continue
                if _same(wanted, found):
                    return "el acto citado"
            return match[0]

        text = _TYPED_ACT_REF.sub(_replace_act, text)
    if scope_years:
        text = _TYPED_BUDGET_YEAR.sub(
            lambda m: "el presupuesto consultado" if m["year"] in scope_years else m[0],
            text,
        )
    return text


def document_values(text, evidence, references):
    """Comprobar cada par en un pasaje autorizado y dejar intactos los demás valores."""
    text = _strip_verified_norm_refs(text, evidence)
    if articles := _article_numbers(text):
        # Un número de artículo nunca se satisface con una cantidad o plazo
        # (p. ej. «12 días» no respalda «artículo 12»).
        available_articles = set().union(*(_article_numbers(p["text"]) for p in evidence))
        if not articles <= available_articles:
            return None
        text = _TYPED_ARTICLE_LIST.sub("el artículo", text.replace("\u00ad", "-"))
    if identities := _identities(text):
        # No basta con ver el mismo número en un artículo o en el nombre del PDF.
        available = set().union(*(_identities(p["text"]) for p in evidence))
        for kind, number, year in identities:
            years = {y for k, n, y in available if (k, n) == (kind, number)}
            if not years or (year and year not in years) or (not year and len(years - {None}) > 1):
                return None
        text = _IDENTITY.sub("el documento", text.replace("\u00ad", "-"))
    if not _RESOLUTION.search(text):
        return claim_values(_align_concordant_counts(text, evidence))
    available = set().union(*(full_resolutions(p["text"]) for p in evidence))
    invalid = False

    def replace(match):
        nonlocal invalid
        number, year = match["number"], match["year"]
        if not year and number in references:
            year = references[number]
        elif not year or not _rectoral(match):
            if not year and len({y for n, y in available if n == number}) > 1:
                invalid = True
            return match[0]
        if (number, year) not in available:
            invalid = True
        return "el acto citado"

    remaining = _RESOLUTION.sub(replace, text)
    return None if invalid else claim_values(_align_concordant_counts(remaining, evidence))


_STATUS = (
    r"(?:(?:(?:aún|todavía) )?(?:está|continúa|sigue) vigente|conserva vigencia(?: parcial)?|"
    r"(?:fue|ha sido) (?:modificada|derogada|revocada)(?: o (?:derogada|revocada))?"
    r"(?: posteriormente)?)"
)
_STATUS_QUESTION = re.compile(
    r"^(?:esta|esa|la) (?:referencia|concordancia|fuente) no "
    r"(?:permite (?:establecer|determinar|confirmar)|informa|indica) si (?:la )?"
    rf"ACTO {_STATUS}(?:, {_STATUS})*"
    r"(?:,? ni (?:precisa|indica) su (?:incidencia|aplicación|alcance)"
    r"(?: actual)?(?: respecto de (?P<scope>[a-záéíóúüñ]+(?: [a-záéíóúüñ]+){0,6}))?)?[.;]?$",
    re.I,
)


def limited_reference(text, evidence, references):
    """Autorizar solo la mención del acto al delimitar una pregunta de vigencia."""
    matches = list(resolution_spans(text, references))
    if (len(matches) != 1 or _identities(text)
            or document_values(text, evidence, references) != set()):
        return False
    match, pair = matches[0]
    if not any(pair in full_resolutions(p["text"]) for p in evidence):
        return False
    question = text[:match.start()] + "ACTO" + text[match.end():]
    parsed = _STATUS_QUESTION.fullmatch(question)
    if not parsed:
        return False
    subject = parsed["scope"] or ""
    return not (_ASSERTION.search(subject) or re.search(
        r"\b(?:y|se|ni|que|certifica|confirma|cuando|desde|pues|\w+ó|\w+aron)\b", subject, re.I,
    ))
