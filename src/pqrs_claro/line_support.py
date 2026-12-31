"""Completar referencias de un mismo pasaje público sin cambiar el texto del borrador."""

import re
import unicodedata
from collections import Counter, defaultdict

from .literal_ranges import _SEAL, _range
from .passage_confidence import diagnostic_eligible

_MARKERS = re.compile(r"(?:\[[1-9][0-9]{0,4}\][ \t]*)+")
_ITEM = re.compile(r"^(?:[a-zA-Z]\)|\d{1,2}[.)]|[•-])\s+[A-ZÁÉÍÓÚÑ]")
_RESTRICTION = re.compile(
    r"^par[aá]grafo(?:\s+\d+[°º]?)?[.:]\s*(?:no|excepto|salvo|s[oó]lo|se excluyen?)\b", re.I,
)
_SECTION = re.compile(r"^\s*(?:art[ií]culo|t[ií]tulo|cap[ií]tulo)\s+(?:\d|[IVXL]+\b)", re.I)
_PARAGRAPH = re.compile(r"^par[aá]grafo\s+\d+[°º]?\.\s+", re.I)
_SCOPE = re.compile(
    r"\b(?:art[ií]culo|par[aá]grafo|resoluci[oó]n|acuerdo|decreto|ley|cap[ií]tulo)\b", re.I,
)


def masked_passage(row):
    """La misma proyección para seleccionar y para verificar el rango ampliado."""
    def masked(text):
        return re.sub(r"\d{7,}", "[identificador]",
                      re.sub(r"[\w.+%-]+@[\w.-]+", "[correo]", text))

    return {**row, "quote": masked(row["quote"]), "title": masked(row["title"])[:160]}


def _linked_claims(text):
    start = 0
    for markers in _MARKERS.finditer(text):
        claim = text[start:markers.start()].strip().split("\n\n")[-1]
        start = markers.end()
        # Una referencia múltiple no indica qué parte respalda cada fuente.
        ids = re.findall(r"\d+", markers[0])
        if len(ids) == 1 and "[" not in claim and "]" not in claim:
            yield int(ids[0]), claim


def _sequences(text):
    words = re.findall(r"\w+", text.casefold())
    for i in range(len(words) - 4):
        yield tuple(words[i:i + 5])


def _distinctive(text, claim, counts):
    # Dos secuencias distintas suman siete palabras diferentes como mínimo.
    # Nunca basta una fórmula breve ni una frase repetida en la ventana.
    shared = {part for part in _sequences(text) if counts[part] == 1 and part in claim}
    terms = {word for part in shared for word in part}
    specific = {word for word in terms if len(word) >= 5 or word.isdigit()}
    return len(terms) >= 7 and len(specific) >= 3


def _condition(text, literal):
    """Recuperar un parágrafo condicional completo, nunca modificar la afirmación."""
    text = re.sub(r"^\d+[.)]\s+", "", text)
    if not re.match(r"^si\b", text, re.I) or _SCOPE.search(text):
        return False
    body = _PARAGRAPH.sub("", literal, count=1)
    if not re.match(r"^(?:si |en (?:el )?caso (?:de )?que |cuando )", body, re.I):
        return False
    if not ("," in text and "," in body):
        return False

    def terms(part):
        plain = "".join(c for c in unicodedata.normalize("NFD", part.casefold())
                        if not unicodedata.combining(c))
        return {re.sub(r"iones$", "ion", w).removesuffix("s")
                for w in re.findall(r"\w+", plain) if len(w) >= 5}

    # Se exige coincidencia específica en la hipótesis y en la consecuencia,
    # sin trasladar negaciones o cantidades entre ambas partes.
    for a, b, minimum in zip(text.split(",", 1), body.split(",", 1), (5, 3), strict=True):
        anchors = r"\b(?:no|sin|excepto|salvo|nunca|ni|\d+)\b"
        if (re.findall(anchors, a.lower()) != re.findall(anchors, b.lower())
                or len(terms(a) & terms(b)) < minimum):
            return False
    return True


def _supplement(n, text, row, bounds, selected):
    claim = set(_sequences(text))
    lines = row["quote"].splitlines(True)
    lo, hi = bounds[n]
    counts = Counter(_sequences("".join(lines[lo - 1:hi])))
    matches = []
    sections, section = {}, 0
    for pos in range(lo, hi + 1):
        if _SECTION.match(lines[pos - 1]):
            section += 1
        sections[pos] = section
    covered_sections = {sections[j] for j in selected}
    for pos in range(lo, hi + 1):
        line = lines[pos - 1].strip()
        paragraph = _PARAGRAPH.match(line)
        if pos in selected or not (paragraph or _ITEM.match(line) or _RESTRICTION.match(line)):
            continue
        # Un parágrafo anterior al primer artículo visible puede respaldar
        # otra afirmación del mismo marcador. Nunca asociarlo al artículo siguiente.
        same_section = sections[pos] in covered_sections
        if not same_section and not (paragraph and sections[pos] == 0 and lo == 1):
            continue
        result, error = _range(dict(n=n, inicio=pos, fin=pos), row, bounds)
        if error:
            continue
        quote, trace = result
        end = trace["fin"]
        if (trace["inicio"] != pos or end - pos > 7 or not quote.rstrip().endswith(".")
                or any(i in selected for i in range(pos, end + 1))
                or any(_ITEM.match(s.strip()) or _SECTION.match(s)
                       or _PARAGRAPH.match(s.strip()) for s in lines[pos:end])):
            continue
        if ((same_section and (_ITEM.match(line) or _RESTRICTION.match(line))
             and _distinctive(quote, claim, counts))
                or (paragraph and _condition(text, " ".join(quote.split())))):
            matches.append(dict(n=n, inicio=pos, fin=end))
    return matches[0] if len(matches) == 1 else None


def extend_support(proposal, sealed, bounds, *, originals=None):
    """Agregar rangos al mismo marcador. El materializador vuelve a validar cada cita.

    Solo se consideran líneas vistas por el lector. La coincidencia de texto
    recupera contexto para revisión, sin declarar que una afirmación sea cierta.
    """
    if proposal["estado"] == "abstencion" or not isinstance(bounds, dict):
        return proposal, []
    selected = defaultdict(set)
    for item in proposal["evidencia"]:
        n = item["n"]
        row = sealed.get(n)
        if not row or _SEAL not in row or n not in bounds:
            return proposal, []
        result, error = _range(item, row, bounds)
        if error:
            return proposal, []
        # Si se ocultó el pie de página se exige la misma edición íntegra
        # y la proyección exacta que vio el lector. Jamás se cita el texto oculto.
        if not diagnostic_eligible(row):
            if not originals or n not in originals:
                continue
            raw = originals[n]
            if (not diagnostic_eligible(raw)
                    or masked_passage(raw) != {k: v for k, v in row.items() if k != _SEAL}):
                continue
        trace = result[1]
        selected[n].update(range(trace["inicio"], trace["fin"] + 1))

    additions = []
    for n, text in _linked_claims(proposal["respuesta"]):
        if n not in selected:
            continue
        ref = _supplement(n, text, sealed[n], bounds, selected[n])
        if ref:
            if originals and n in originals:
                span = slice(ref["inicio"] - 1, ref["fin"])
                if (originals[n]["quote"].splitlines()[span]
                        != sealed[n]["quote"].splitlines()[span]):
                    continue
            selected[n].update(range(ref["inicio"], ref["fin"] + 1))
            additions.append(ref)
    if not additions:
        return proposal, []
    updated = {**proposal, "evidencia": [*proposal["evidencia"], *additions]}
    return updated, [dict(code="linked_lines_added", **ref) for ref in additions]
