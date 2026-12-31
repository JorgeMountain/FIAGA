"""Evitar que una premisa de una norma se presente como hecho acreditado."""

from __future__ import annotations

import re

# Solo se transforma el conector inicial de oraciones declarativas aislables.
_CAUSE = re.compile(
    r"(?:^|(?<=[.!?\]]))\s*(?P<link>Como|Dado que|Ya que|Puesto que) "
    r"(?P<fact>[^,\n.;:!?\[\]]{8,240}),\s*(?P<result>[^.!?;\n\[]{8,350})",
    re.M,
)
_CONDITION = re.compile(r"\bsi\s+([^,.;:!?]{8,350}),\s*([^.;!?]{8,500})", re.I)
_MARKERS = re.compile(r"(?:\[\d+\]\s*)+")
_NEGATIVE = re.compile(r"\b(?:no|ni|sin|nunca|salvo|excepto|únicamente|solo|y|o)\b", re.I)


def _words(text):
    return re.findall(r"\w+", text.casefold())


def _terms(words):
    return {w for w in words if len(w) >= 5 and w not in {"donde", "cuando", "dicho", "mismo"}}


def _premise_words(text):
    """Ignorar el énfasis ante un sustantivo, sin borrar «por cuenta propia»."""
    return _words(re.sub(
        r"\b(el|la|los|las)\s+propi[oa]s?\s+(?=[^\W\d_]{3,}\b)", r"\1 ",
        text, flags=re.I,
    ))


def _same_rule(fact, result, premise, consequence):
    """Exigir sujeto y predicado comunes y una consecuencia reconocible."""
    left, right = _premise_words(fact), _premise_words(premise)
    if len(left) < 5 or left[:2] != right[:2]:
        return False
    suffix = []
    for a, b in zip(reversed(left), reversed(right)):
        if a != b:
            break
        suffix.append(a)
    if len(suffix) < 4 or len(_terms(suffix)) < 2:
        return False
    return len(_terms(_words(result)) & _terms(_words(consequence))) >= 3


def qualify_conditions(question, answer):
    """Conservar la cita y volver hipotético un supuesto causal no acreditado.

    Solo para normas públicas. Una coincidencia ambigua queda para el revisor.
    No evalúa expedientes individuales ni sustituye el control de fondo.
    """
    text = answer["respuesta"]
    supplied = " " + " ".join(_premise_words(question)) + " "
    if answer["estado"] == "abstencion":
        return answer, [], []
    changes, pending = [], []
    for match in _CAUSE.finditer(text):
        fact, result = match["fact"], match["result"]
        if " " + " ".join(_premise_words(fact)) + " " in supplied:
            continue
        # La atribución puede estar al cierre del párrafo, pero nunca se toma
        # de otro apartado. Con varios marcadores no se elige uno por similitud.
        tail = text[match.end():].split("\n", 1)[0]
        marks = _MARKERS.search(tail)
        if not marks:
            continue
        aliases = {int(s) for s in re.findall(r"\d+", marks[0])}
        rules = []
        for item in answer["evidencia"]:
            if item["n"] in aliases:
                quote = " ".join(item["cita"].split())
                rules.extend((item["n"], premise, conclusion)
                             for premise, conclusion in _CONDITION.findall(quote)
                             if _same_rule(fact, result, premise, conclusion))
        if not rules:
            continue
        n, premise, conclusion = rules[0]
        # No inventar equivalencias entre importes, plazos o requisitos.
        if (_terms(_premise_words(fact)) - _terms(_premise_words(premise))
                or re.findall(r"\d+", fact) != re.findall(r"\d+", premise)
                or re.findall(r"\d+", result) != re.findall(r"\d+", conclusion)
                or len(aliases) != 1 or len(rules) != 1 or _NEGATIVE.search(fact + " " + premise)
                or bool(re.search(r"\bno\b", result, re.I))
                != bool(re.search(r"\bno\b", conclusion, re.I))):
            pending.append(dict(code="ambiguous_condition", n=n))
            continue
        start, end = match.span("link")
        changes.append(dict(code="condition_restored", n=n, start=start, end=end,
                            original=match["link"]))
    for change in reversed(changes):
        text = text[:change["start"]] + "Si" + text[change["end"]:]
    return {**answer, "respuesta": text}, changes, pending
