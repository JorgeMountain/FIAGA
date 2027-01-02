"""Abstenerse ante hechos individuales ausentes del lote de normas públicas."""

from __future__ import annotations

import re

from .literal_ranges import _clean_sealed

ABSTENTION_GUIDE = """
Si solo se solicita un dato o una actuación individual y no hay constancia específica,
usa estado abstencion, evidencia vacía y texto sin corchetes ni referencias. Menciona el
dato que no puedes confirmar y qué documento o registro concreto lo acreditaría. No
describas pasajes irrelevantes. Una norma general no acredita que se hiciera el trámite.
Si también se pregunta por una regla, responde esa parte con las líneas que la respaldan
y reserva el juicio sobre el hecho individual. Conserva las citas de toda afirmación de fondo.
"""

_PERSONAL = re.compile(
    r"\b(?:mi|mis|me|expediente|radicado|caso|inscripción|trámite|registro|referencia|"
    r"solicitud|certificado|envío|orden)\b", re.I,
)
_RULE = re.compile(
    r"\b(?:artículo|ley|según la norma|reglamento|normativa|regla|procedimiento|plazo|"
    r"requisitos?|debería|debo|puedo|explique|contraste|además)\b|[;]|\d+\)", re.I,
)
_LIMIT = re.compile(
    r"^(?:no (?:puedo|es posible|se puede) (?:confirmar|determinar|identificar|verificar)"
    r"|(?:los pasajes|el pasaje|las fuentes|la información) "
    r"(?:(?:suministrad|aportad|facilitad)[oa]s? )?no "
    r"(?:permiten?|indican?|identifican?|contienen?|mencionan?|acreditan?))\b", re.I,
)
# Un inciso temático fuera de alcance, seguido de la explicación de la carencia.
# Nunca se quita una referencia aislada del texto al que estaba vinculada.
_ASIDE = re.compile(
    r"(?::\s+|(?<=\.)\s+(?:el (?:único )?pasaje|la norma citada|el acuerdo|los pasajes) )"
    r"(?:tratan? (?:de|del|sobre)|se refiere a|describe aspectos generales de) "
    r"(?P<topic>[\w áéíóúüñ-]{3,110}?)(?: y |, (?:pero )?)no "
    r"(?:mencionan?|contienen?|acreditan?|aportan?|informan?) "
    r"(?P<absence>[\w áéíóúüñ-]{4,140}?)"
    r"(?:\. (?P<post>(?:\[[1-9]\d{0,3}\])+)| (?P<pre>(?:\[[1-9]\d{0,3}\])+)\.)(?=\s|$)", re.I,
)
_SUBSTANCE = re.compile(
    r"\d|\b(?:debe\w*|permite\w*|prohíbe\w*|exige\w*|solicita\w*|concede\w*|regula\w*|"
    r"plazo\w*|requisito\w*|derecho a|dispone|establece|artículo|excepto|salvo|pero|"
    r"es|fue|son|será|hay|sino|sí|aunque|según|y|porque|pues|\w+ó|"
    r"obligación|prohibición|dispensa|condici[oó]n|aprobaci[oó]n|rechazo|expedici[oó]n)\b", re.I,
)
_NOTE = re.compile(
    r"(?<=\. )\[(?P<note>(?:para verificar(?:lo|la)? haría falta |"
    r"el pasaje no es pertinente para )[^.\[\]\n]{8,200}\.)\]$", re.I,
)
_SUPPORT = re.compile(
    r"\b(?:haría falta|se necesitaría|se requiere|hace falta|sería necesario|"
    r"se necesita|se precisaría|se debería consultar|debe revisarse)\b", re.I,
)


# Describir qué se podría verificar, sin asegurar que una actuación haya ocurrido
# ni que la institución exija al solicitante aportar estos soportes.
_RECORDS = (
    (r"desembolso|pago|consignación|reembolso|devolución",
     "el comprobante de la operación o un registro de pago que identifique el trámite, "
     "su estado y la fecha"),
    (r"calificación|puntaje|nota|resultado del examen",
     "un registro de evaluación que identifique la prueba, a la persona y su resultado"),
    (r"notificación|notificaron|notificó|notificado",
     "la constancia de notificación con el acto, el destinatario, el medio y la fecha"),
    (r"entrega|entregaron|recibo del envío",
     "un comprobante de entrega que identifique el envío, el receptor y la fecha"),
    (r"designación|nombramiento|designaron|nombraron",
     "el acto de designación que identifique a la persona, la función y la fecha"),
)


def _missing_record(question):
    matches = [record for pattern, record in _RECORDS
               if re.search(rf"\b(?:{pattern})\b", question, re.I)]
    return matches[0] if len(matches) == 1 else None


def normalize_abstention(question, proposal, candidates, bounds):
    """Normalizar solo reservas individuales sin citas ni una respuesta normativa.

    Usar tras validar la propuesta y antes de materializar. Los casos dudosos
    siguen su curso normal, incluidos los controles de referencias incompletas.
    """
    text = proposal["respuesta"]
    if (proposal["estado"] not in {"abstencion", "parcial"} or proposal["evidencia"]
            or not _PERSONAL.search(question) or _RULE.search(question)
            or question.count("?") > 1 or not _LIMIT.match(text)):
        return proposal, []
    actions = []
    if proposal["estado"] == "abstencion" and (note := _NOTE.search(text)):
        text = text[:note.start()] + note["note"]
        actions.append(dict(code="unwrapped_support_note"))
    elif aside := _ASIDE.search(text):
        markers = aside["pre"] or aside["post"]
        aliases = [int(n) for n in re.findall(r"\d+", markers)]
        tail = text[aside.end():].strip()
        head = text[:aside.start()].rstrip(".")
        if (re.search(r"[.!?;\n]|\b(?:pero|aunque|sin embargo|sí)\b", head, re.I)
                or not _SUPPORT.search(tail)
                or not re.match(r"^(?:para verificar|la falta de )", tail, re.I)
                or re.search(r"[.!?]\s+|\b(?:pero|aunque|sin embargo|sí)\b", tail, re.I)
                or re.search(r"\bse\b", aside["topic"], re.I)
                or _SUBSTANCE.search(aside["topic"] + " " + aside["absence"])
                or any(not _clean_sealed(n, candidates.get(n), bounds) for n in aliases)):
            return proposal, []
        text = head + ". " + tail
        actions.append(dict(code="omitted_unrelated_topic", aliases=aliases))
    elif (proposal["estado"] == "abstencion" and not candidates
          and not _SUPPORT.search(text) and (record := _missing_record(question))):
        text = text.rstrip().rstrip(".") + ". Para verificarlo haría falta " + record + "."
        actions.append(dict(code="specified_missing_record"))
    if not actions or "[" in text or "]" in text:
        return proposal, []
    return {**proposal, "respuesta": text, "estado": "abstencion"}, actions
