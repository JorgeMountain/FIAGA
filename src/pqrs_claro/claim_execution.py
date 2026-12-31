"""Evitar que una función o una solicitud se convierta en un hecho consumado."""

from __future__ import annotations

import re
import unicodedata

# Conservar las tildes. «Realizo», «realizó» y «realizará» tienen distinto alcance.
_ROOTS = ("realiz", "efectu", "ejecut", "elabor", "revis", "aprob", "autoriz",
          "entreg", "registr", "certific", "design", "practic", "tramit", "verific")
_ACTION = re.compile(
    rf"\b(?P<verb>{'|'.join(_ROOTS)})(?P<form>ó|aron|ad[oa]s?|an?|ar|ará|arán)\b"
)
_PERFECT = re.compile(r"\b(?:ha|han|había|habían)\s+$")
_PASSIVE = re.compile(r"\b(?:fue|fueron|(?:ha|han|habían?) sido)\s+$")
_OPEN = re.compile(
    r"\b(?:deben?|deberán?|pueden?|podrán?|corresponde|compete|encargad[oa]s? de|"
    r"responsables? de|función de|solicitan?|solicitó|solicito|piden?|pidió|requieren?)\b"
)
_SUBJECT = re.compile(r"\b(?:la|el|las|los)(?:\s+\w+){1,5}\s+$")
_NOUN = re.compile(r"\b(?:la|una|su|dicha|esta|cada|hace|hizo|de)\s+$")
_ASKED = re.compile(r"\b(?:solicitan?|solicitó|solicito|piden?|pidió|requieren?) (?:la|su) $")
_UNCERTAIN = re.compile(
    r"\b(?:no|nunca|tampoco|ni|pendiente|(?:verificar|determinar|confirmar|comprobar|"
    r"precisar|informar|establecer|indicar)(?:se)? si|pregunta si|consulta si)\b"
)
_SPLIT = re.compile(r"[.;:!?\n]|\b(?:pero|sin embargo)\b")
_SKIP = frozenset("para como esta este estos estas dicha dicho caso sobre según cuando "
                  "debe puede anterior mediante quien cuales misma mismo".split())


def _normalized(text):
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _events(text):
    for clause in _SPLIT.split(text):
        for match in _ACTION.finditer(clause):
            before = clause[:match.start()]
            form = match["form"]
            passive = form.startswith("ad") and _PASSIVE.search(before)
            completed = form in {"ó", "aron"} or (
                form.startswith("ad") and (passive or _PERFECT.search(before))
            ) or (match["verb"] == "entreg" and form == "a" and before.endswith("hizo "))
            # Una pregunta sobre la ejecución no la acredita ni la afirma.
            if completed:
                if _UNCERTAIN.search(before):
                    continue
            elif form in ("a", "an"):
                # Un acto en presente puede ser constitutivo («se aprueba»).
                # Limitar la alerta de presente a una función con sujeto expreso.
                if (match["verb"] == "entreg" and _NOUN.search(before)
                        and not _ASKED.search(before)):
                    continue
                if (re.search(r"\bse\s+$", before) or not (
                    re.search(r"\b(?:lo|la|los|las)\s+$", before)
                    or _SUBJECT.search(before) or _ASKED.search(before)
                )):
                    continue
            elif form not in ("ará", "arán") and not (
                form == "ar" and _OPEN.search(before)
            ):
                continue
            # Comparar el objeto de la actuación, incluso ante un objeto antepuesto.
            after = clause[match.end():]
            words = re.findall(r"\b[a-záéíóúüñ]{4,}\b", after)[:8]
            if passive:
                # El complemento de agente («por la oficina») no es el objeto.
                subject = re.findall(r"\b[a-záéíóúüñ]{4,}\b", before[:passive.start()])
                words = subject[-8:] or words
            elif not words or re.search(r"\b(?:lo|la|los|las)\s+$", before):
                words.extend(re.findall(r"\b[a-záéíóúüñ]{4,}\b", before)[-8:])
            terms = frozenset(w for w in words if w not in _SKIP)
            if terms:
                yield match["verb"], completed, terms


def execution_shift(statement, evidence):
    """Solo objetar el salto observado. La falta de alerta nunca valida la acción."""
    statement = _normalized(statement)
    if not _ACTION.search(statement):
        return False
    claims = [(verb, terms) for verb, done, terms in _events(statement) if done]
    if not claims:
        return False
    events = [event for passage in evidence for event in _events(_normalized(passage["text"]))]
    for verb, terms in claims:
        matches = [done for action, done, scope in events if action == verb and terms & scope]
        if matches and not any(matches):
            return True
    return False
