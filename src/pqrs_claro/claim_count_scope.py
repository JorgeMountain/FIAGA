"""Contrastes locales de cantidades cuando el pasaje distingue relaciones explícitas."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .citation_identity import _fold
from .claim_counts import _QUOTES, _unit, count_phrases

# Distinguir nombres expresos de unidades y de frases como «el mínimo de alumnos».
_TITLE = r"[A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]+"
_NAME = rf"{_TITLE}(?: (?:(?:de la|del|de) )?{_TITLE}){{0,4}}"
_SUBJECT = re.compile(
    r"\b(?:(?:[Mm]ínimo|[Mm]áximo|[Ee]l|[Ll]a|[Cc]upo) de |[Ee]n |[Pp]ara )"
    rf"(?P<name>{_NAME})(?=,? (?:es|era|será|se|son|requiere|exige|tiene|admite)\b)"
    rf"|\b(?!Se |El |La )(?P<actor>{_NAME})(?= (?:exige|requiere|tiene|admite)\b)"
)
_LIST = re.compile(
    rf"\b({_NAME}) y ({_NAME}) (?:exigen|requieren|admiten|tienen) "
    r"([0-9]+)(?: y ([0-9]+))? ([a-záéíóúñ]+)(,? respectivamente)?\b"
)
_PERIOD = re.compile(
    r"\b(?P<past>semestre (?:pasado|anterior)|anterior semestre)\b"
    r"|\b(?P<now>este semestre|semestre (?:actual|en curso)|actualmente)\b"
    r"|\b(?P<next>proximo semestre|semestre (?:proximo|siguiente))\b"
    r"|\b(?P<first>primer semestre)\b|\b(?P<second>segundo semestre)\b"
)
_CONTINUES = re.compile(
    r"(?:[.;]| y) (?:este semestre (?:se (?:conserva|mantiene) (?:el mismo|la misma) "
    r"(?P<kind>minimo|maximo|cantidad|cupo|requisito)|sigue siendo el mismo)"
    r"|(?:la condicion )?se mantiene este semestre)[.]?"
)
_LIMIT = re.compile(
    r"\b(?P<lower>minimo|al menos|por lo menos|no menos de|no inferior a)\b"
    r"|\b(?P<upper>maximo|hasta|a lo sumo|no mas de|no superior a)\b"
)
_NEUTRAL = re.compile(
    r"\b(?:se (?:admiten|admitieron|matricularon|inscribieron|registraron)|"
    r"hay|hubo|asistieron|participaron|ingresaron|el grupo tiene)\b"
)
_CLAUSE = re.compile(r"[.;!?\n]|\s+(?:y|pero|mientras que)\s+")


@dataclass(frozen=True)
class _Count:
    value: str
    unit: str
    subject: str = ""
    period: str = ""
    limit: str = ""
    conflict: bool = False
    spelled: bool = False
    continues: bool = False


def _last(pattern, text):
    matches = list(pattern.finditer(text))
    return matches[-1].lastgroup if matches else ""


def _counts(text):
    # Las listas con dos valores solo fijan el orden si se indica «respectivamente».
    text = " ".join(text.split())
    lists = []
    for pair in _LIST.finditer(text):
        a, b, first, second, unit, ordered = pair.groups()
        if second and not ordered:
            continue
        lists.append(pair.span())
        for name, digits in ((a, first), (b, second or first)):
            yield _Count(digits.lstrip("0") or "0", _unit(_fold(unit)), _fold(name))

    folded = _fold(text)
    for match, value, unit, conflict in count_phrases(folded):
        if any(a <= match.start() < b for a, b in lists):
            continue
        before = _CLAUSE.split(text[:match.start()])[-1]
        after = _CLAUSE.split(folded[match.end():], 1)[0]
        names = list(_SUBJECT.finditer(before))
        subject = _fold(names[-1][names[-1].lastgroup]) if names else ""
        left = _fold(before)
        period = _last(_PERIOD, left) or _last(_PERIOD, after)
        limit = _last(_LIMIT, left)
        if suffix := re.match(r"\s+(?:como )?(minimo|maximo)\b", after):
            limit = "lower" if suffix[1] == "minimo" else "upper"
        if re.match(r"\s+no es (?:un )?(?:minimo|maximo)\b", after):
            limit = "neutral"
        if not limit and _NEUTRAL.search(left):
            limit = "neutral"
        # Una referencia anafórica tiene que seguir al dato en el MISMO pasaje.
        # «Sigue el máximo» no prorroga el mínimo, ni una tarifa el cupo.
        continues = False
        if period == "past" and (ref := _CONTINUES.fullmatch(folded[match.end():])):
            expected = {"minimo": "lower", "maximo": "upper"}.get(ref["kind"])
            continues = expected == limit if expected else ref["kind"] != "cupo" or unit == "cupo"
        yield _Count(
            value, unit, subject, period, limit, conflict=conflict,
            spelled=bool(match["word"]), continues=continues,
        )


def count_scope_issue(text, evidence):
    """Exigir que una misma aparición satisfaga las relaciones reconocidas."""
    # Las citas literales ya se comprobaron. Revisar las conclusiones fuera de ellas.
    claims = list(_counts(_QUOTES.sub(" ", text)))
    if not claims:
        return None
    counts = [n for item in evidence for n in _counts(item["text"])]
    for claim in claims:
        same_unit = [n for n in counts if n.unit == claim.unit]
        if not same_unit:
            continue
        possible = [n for n in same_unit if n.value == claim.value and not n.conflict]
        if not possible:
            if claim.spelled and len(same_unit) == 1:
                if same_unit[0].conflict:
                    return "source_number_conflict"
                return "number_word_mismatch"
            continue
        if claim.subject:
            possible = [n for n in possible if not n.subject or n.subject == claim.subject]
            if not possible:
                return "count_subject_mismatch"
        if claim.period:
            matching = [
                n for n in possible if not n.period or n.period == claim.period
                or (claim.period == "now" and n.continues)
            ]
            if not matching:
                return "count_period_mismatch"
            possible = matching
        if claim.limit in {"upper", "lower"} and all(
            n.limit and n.limit != claim.limit for n in possible
        ):
            return "count_bound_mismatch"
    return None
