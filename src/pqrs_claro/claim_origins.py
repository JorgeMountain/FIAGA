"""Separar los datos del inciso y las referencias a actos de las cifras de fondo."""

from __future__ import annotations

import re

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
_PERIOD = re.compile(r"(?<![\w/-])(?:19|20)\d{2}[-/]0?[12](?!\w|[.,:/-]\d|\s*%)")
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


def period_scope(text, request):
    """Identificar una cautela, sin omitir su dictamen semántico ni sus referencias."""
    if not request or not request.get("case_id") or not _PERIOD.search(text):
        return None
    prose = " ".join(text.split())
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


def factual_values(text):
    """Un identificador documental por sí solo no respalda cantidades ni plazos."""
    text = _IDENTITY.sub("el documento", text.replace("\u00ad", "-"))
    text = _RESOLUTION.sub(
        lambda m: "el acto" if _rectoral(m) and m["year"] else m[0], text,
    )
    return claim_values(text)


def document_values(text, evidence, references):
    """Comprobar cada par en un pasaje autorizado y dejar intactos los demás valores."""
    if identities := _identities(text):
        # No basta con ver el mismo número en un artículo o en el nombre del PDF.
        available = set().union(*(_identities(p["text"]) for p in evidence))
        for kind, number, year in identities:
            years = {y for k, n, y in available if (k, n) == (kind, number)}
            if not years or (year and year not in years) or (not year and len(years - {None}) > 1):
                return None
        text = _IDENTITY.sub("el documento", text.replace("\u00ad", "-"))
    if not _RESOLUTION.search(text):
        return claim_values(text)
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
    return None if invalid else claim_values(remaining)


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
