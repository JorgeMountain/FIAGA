"""Alertas de identidad para cotejo humano entre adjuntos del mismo expediente.

Los localizadores describen lo que se lee, sin decidir autenticidad, entrega o prevalencia.
Nunca se produce un alias entre el consecutivo negado y el señalado como correcto.
"""

import re
import unicodedata
from collections import defaultdict

_DASHES = re.compile(r"[\u00ad‐‑‒–—−]")
_ACCENTS = re.compile(r"[\u0300-\u036f]")
_POSSIBLE_ID = re.compile(r"[0-9][-\u00ad‐‑‒–—−](?:19|20)[0-9]{2}")
_YEAR = r"(?:19|20)[0-9]{2}"
_LONG = rf"[0-9]{{5,12}}-[0-9]{{1,8}}-{_YEAR}"
_NUMBER = rf"(?:{_LONG}|[0-9]{{1,8}}-{_YEAR})"
_LABEL = r"(?:oficio|radicado|consecutivo)\s+(?:(?:no\.?|n[°º]|numero)\s*)?"
_ID = re.compile(rf"(?<![\w/-])(?:{_LABEL}({_NUMBER})|({_LONG}))(?![\w/-])", re.I)
_HEADER = re.compile(rf"(?:{_LABEL}({_NUMBER})|({_LONG}))\.?")
_SUBJECT = re.compile(r"asunto\s*:\s*(.+)")
_NOTICE = re.compile(
    rf"^(?:nos permitimos notificarle|le notificamos|se notifica) (?:el )?"
    rf"{_LABEL}({_NUMBER})(?![\w/-])"
)
_DENIAL = re.compile(
    rf"^(?:no existe(?: en (?:los archivos|el archivo|el sistema|el consecutivo)"
    rf"(?: ni en el consecutivo)?(?: de la [\w ]{{1,50}})?)? (?:el )?"
    rf"{_LABEL}({_NUMBER})|(?:el )?{_LABEL}({_NUMBER}) no existe)[.]?$"
)
_CORRECTION = re.compile(
    rf"\b(?:corresponde al|el correcto es el|debe decir) {_LABEL}({_NUMBER})(?![\w/-])"
)
_QUOTED_CONTEXT = re.compile(
    r"[¿«“\"]|\b(?:solicit\w*|peticionari\w*|pregunt\w*|transcri\w*|adjunto|anexo|"
    r"aclarar si|certifi\w* si|manifiest\w*|afirm\w*|indico que|siguiente texto)\b"
)


def _plain(text):
    text = unicodedata.normalize("NFD", _DASHES.sub("-", text).casefold())
    return " ".join(_ACCENTS.sub("", text).split())


def office_identifiers(text: str) -> list[str]:
    """Mantener prefijo, consecutivo y año completos, con sus ceros y en orden."""
    if not _POSSIBLE_ID.search(text):
        return []
    return list(dict.fromkeys(m[1] or m[2] for m in _ID.finditer(_plain(text))))


def _location(source_id, page, start, role, end=None):
    return dict(source_id=source_id, page=page, line_start=start, line_end=end or start, role=role)


def _reported(lines, i):
    # No tomar la continuación de una pregunta o una cita como voz propia.
    previous = lines[i-1] if i else ""
    return bool(previous and not previous.endswith(".") and _QUOTED_CONTEXT.search(previous))


def _correction(lines, index, denied, source, page):
    # Solo la frase inmediatamente posterior de la misma página. No enlazar
    # números próximos si faltan el verbo de rectificación o la serie común.
    start = index + 1
    while start < len(lines) and lines[start] in {"", "•", "-", "*"}:
        start += 1
    for end in range(start, min(start + 4, len(lines))):
        phrase = " ".join(lines[start:end+1])
        if re.search(r"[¿?«»“”\"]|\b(?:si|no|solicit\w*|podria|deberia)\b", phrase):
            break
        if m := _CORRECTION.search(phrase):
            code = m[1]
            old, new = denied.split("-"), code.split("-")
            if (old[:-2] == new[:-2] and old[-1] == new[-1] and code != denied
                    and office_identifiers(phrase) == [code]):
                return code, _location(source, page, start + 1, "Corrección", end + 1)
            break
        if lines[end].endswith("."):
            break
    return None


def native_page(page):
    n = page.get("number")
    return (page.get("method") == "native" and page.get("needs_review") is False
            and type(n) is int and n > 0 and isinstance(page.get("text"), str)
            and bool(page["text"].strip()))


def complete_reading(document):
    pages = document.get("pages", [])
    return (bool(pages) and document.get("extraction_status", "ready") == "ready"
            and not document.get("needs_review")
            and len(pages) == document.get("page_count", len(pages)))


def office_header(page):
    """Solo una marca en línea propia, antes del asunto. Nunca inferirla del título."""
    if page.get("number") != 1 or not native_page(page):
        return None
    lines = [_plain(line) for line in page["text"].splitlines()[:24]]
    subject = next(((j, m[1]) for j, line in enumerate(lines)
                    if (m := _SUBJECT.fullmatch(line))), None)
    boundary = min(12, subject[0]) if subject else 12
    marks = [(i, m[1] or m[2]) for i, line in enumerate(lines[:boundary])
             if (m := _HEADER.fullmatch(line))]
    if len(marks) == 1 and not _reported(lines, marks[0][0]):
        i, code = marks[0]
        return code, i + 1, subject
    return None


def _scan(document, headers, notices, denials):
    source = document["source_id"]
    for page in document.get("pages", []):
        n = page.get("number")
        if not native_page(page):
            continue
        if not _POSSIBLE_ID.search(page["text"]):
            continue
        lines = [_plain(line) for line in page["text"].splitlines()]
        if mark := office_header(page):
            code, number, subject = mark
            headers[code].append((_location(source, n, number, "Encabezado"), subject))
        for i, line in enumerate(lines):
            if not _POSSIBLE_ID.search(line) or _reported(lines, i):
                continue
            if m := _DENIAL.fullmatch(line):
                code = m[1] or m[2]
                denials.append((code, _location(source, n, i + 1, "Negación"),
                                _correction(lines, i, code, source, n)))
            elif (m := _NOTICE.match(line)) and "?" not in line:
                notices[m[1]].append(_location(source, n, i + 1, "Notificación"))


def _alerts(documents):
    headers, notices, denials = defaultdict(list), defaultdict(list), []
    for doc in sorted(documents, key=lambda d: d["source_id"]):
        _scan(doc, headers, notices, denials)
    for code, denial, correction in denials:
        src = denial["source_id"]
        originals = [(loc, subj) for loc, subj in headers[code] if loc["source_id"] != src]
        notifications = [loc for loc in notices[code] if loc["source_id"] != src]
        if not originals and not notifications:
            continue
        references, locations = [code], [denial]
        kind = "un encabezado" if originals else "una notificación"
        message = f"Un documento niega el consecutivo {code} y {kind} lo identifica."
        if correction:
            replacement, location = correction
            references.append(replacement)
            locations.append(location)
            message += f" La misma comunicación señala como correcto {replacement}."
            alternatives = [(loc, subj) for loc, subj in headers[replacement]
                            if loc["source_id"] != src]
            for loc, _ in alternatives:
                locations.append(dict(loc, role="Encabezado alternativo"))
            if len(originals) == len(alternatives) == 1:
                left, right = originals[0], alternatives[0]
                if left[1] and right[1] and left[1][1] != right[1][1]:
                    message += " Las líneas de asunto de los dos oficios difieren."
                    for loc, (i, _) in (left, right):
                        locations.append(_location(loc["source_id"], 1, i + 1, "Asunto"))
        locations.extend(loc for loc, _ in originals)
        locations.extend(notifications)
        yield dict(code="office_identity_conflict", references=references, locations=locations,
                   message=message + " Cotejar originales, consecutivos y constancias de envío.")


def detect_conflicts(documents: list[dict]) -> list[dict]:
    """Trabaja solo con adjuntos visibles y vigentes del ámbito proporcionado."""
    groups = defaultdict(list)
    for doc in documents:
        if (doc.get("category", "case_evidence") != "case_evidence"
                or not doc.get("source_id") or doc.get("is_latest") is False
                or doc.get("validity") == "superseded" or not complete_reading(doc)):
            continue
        groups[doc.get("case_id")].append(doc)
    return [alert for group in groups.values() for alert in _alerts(group)]
