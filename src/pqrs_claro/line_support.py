"""Completar referencias de un mismo pasaje público sin cambiar el texto del borrador."""

import re
from collections import Counter, defaultdict

from .literal_ranges import _SEAL, _range
from .passage_confidence import diagnostic_eligible

_MARKERS = re.compile(r"(?:\[[1-9][0-9]{0,4}\][ \t]*)+")
_ITEM = re.compile(r"^(?:[a-zA-Z]\)|\d{1,2}[.)]|[•-])\s+[A-ZÁÉÍÓÚÑ]")
_RESTRICTION = re.compile(
    r"^par[aá]grafo(?:\s+\d+[°º]?)?[.:]\s*(?:no|excepto|salvo|s[oó]lo|se excluyen?)\b", re.I,
)
_SECTION = re.compile(r"^\s*(?:art[ií]culo|t[ií]tulo|cap[ií]tulo)\s+(?:\d|[IVXL]+\b)", re.I)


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


def _supplement(n, claim, row, bounds, selected):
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
        if pos in selected or not (_ITEM.match(line) or _RESTRICTION.match(line)):
            continue
        # No cruzar de artículo ni de capítulo para justificar una coincidencia.
        if sections[pos] not in covered_sections:
            continue
        result, error = _range(dict(n=n, inicio=pos, fin=pos), row, bounds)
        if error:
            continue
        quote, trace = result
        end = trace["fin"]
        if (trace["inicio"] != pos or end - pos > 7 or not quote.rstrip().endswith(".")
                or any(i in selected for i in range(pos, end + 1))
                or any(_ITEM.match(s.strip()) or _SECTION.match(s) for s in lines[pos:end])):
            continue
        if _distinctive(quote, claim, counts):
            matches.append(dict(n=n, inicio=pos, fin=end))
    return matches[0] if len(matches) == 1 else None


def extend_support(proposal, sealed, bounds):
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
        # El enmascaramiento puede impedir revalidar la huella de un alias.
        # Ese alias conserva su rango original y no se vuelve a explorar.
        if not diagnostic_eligible(row):
            continue
        trace = result[1]
        selected[n].update(range(trace["inicio"], trace["fin"] + 1))

    additions = []
    for n, text in _linked_claims(proposal["respuesta"]):
        if n not in selected:
            continue
        ref = _supplement(n, set(_sequences(text)), sealed[n], bounds, selected[n])
        if ref:
            selected[n].update(range(ref["inicio"], ref["fin"] + 1))
            additions.append(ref)
    if not additions:
        return proposal, []
    updated = {**proposal, "evidencia": [*proposal["evidencia"], *additions]}
    return updated, [dict(code="linked_lines_added", **ref) for ref in additions]
