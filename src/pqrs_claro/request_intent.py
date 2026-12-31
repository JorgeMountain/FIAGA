"""Actos pedidos por una pregunta, separados de hechos o documentos mencionados.

La clasificación orienta los pendientes; no decide competencias ni acredita que una
actuación se haya realizado. El contexto recuperado sirve para interpretar el objeto,
pero las actuaciones de padres y hermanos no se convierten en exigencias nuevas.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

TEMPORAL_SCOPE_GUIDANCE = """
Conserva el tiempo de cada hecho según su pasaje: distingue la fecha del documento,
el estado de la actuación y el momento previsto para su resultado. Un anuncio o
una actuación en curso no acredita ejecución ni resultado obtenido. Una fecha
prevista, aunque haya transcurrido, tampoco acredita que el acto se realizó.
Comprueba este alcance desde la primera redacción y revisión, también dentro de
negaciones y preguntas indirectas: decir que no se conoce cuál fue un resultado
puede presuponer que ya se obtuvo. Si el pasaje no lo acredita, expresa únicamente
que la fuente no informa el resultado, conservando el anuncio y su condición.
No censures el pasado respaldado de un acto concluido ni el pretérito que atribuye
un anuncio anterior; conserva también presentes en curso y supuestos condicionales.
No conviertas una previsión en hecho ni una condición en resultado definitivo.
Al acotar el tiempo conserva la fecha, el lugar y las condiciones que sí responden
a lo solicitado, con sus citas. Mantén el seguimiento pedido y los controles
legítimos; no agregues una duda o tarea solo por cautela cuando el contenido puede
responderse con ese alcance, ni exijas hoy la prueba de un resultado futuro.
"""


PENDING_TASK_GUIDANCE = """
Cada pendiente conserva un solo objeto y finalidad. Un cotejo material de una firma
que YA aparece en el documento es evidencia: precisa qué defecto concreto impide
validarla y usa fact_confirmation, separado de preparar, firmar o entregar una copia
futura. No conviertas el cotejo en fulfillment al unirlo con «y preparar la copia».
Preparación y entrega siguen siendo fulfillment no bloqueante; no acreditan autenticidad.
No exijas cotejo por pedir copia simple, por mencionar un firmante o por una firma
que todavía se tramitará en la respuesta. Conserva cotejos humanos ya documentados.
Un seguimiento futuro expresamente solicitado se conserva como actuación específica
no bloqueante, con su objeto y condición de ejecución. Que la explicación de lo
conocido esté completa no acredita haber realizado ese seguimiento. No exijas hoy
el documento de una decisión futura ni conviertas una consulta sobre calendario o
procedimiento en una tarea de vigilancia no solicitada. Reutiliza el control conocido
cuando exista, sin repetirlo ni trasladar una actuación de otra solicitud.
""" + TEMPORAL_SCOPE_GUIDANCE


def _plain(value: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFKD", value.casefold())
        if not unicodedata.combining(char)
    )


_INFORMATION = re.compile(
    r"\b(?:informar|informe[n]?|aclarar|aclare[n]?|precisar|precise[n]?|"
    r"confirmar|confirme[n]?|responder|responda[n]?|explicar|explique[n]?|"
    r"indicar|indique[n]?|enumerar|enumere[n]?|describir|describa[n]?|"
    r"detallar|detalle[n]?|listar|liste[n]?|senalar|senale[n]?|saber|conocer|"
    r"informacion|explicacion|descripcion)\b"
)
_DELIVERY = re.compile(
    r"\b(?:copias?|anexar|anexe[n]?|adjuntar|adjunte[n]?|remitir|remita[n]?|"
    r"entregar|entregue[n]?|enviar|envie[n]?|facilitar|facilite[n]?|acceso a)\b"
)
# _DELIVERY también sirve de filtro conservador de respuestas históricas en
# ra_replies. Solo al interpretar el mandato distinguimos persona y contexto.
_COPY_OBJECT = r"(?=\s+(?:(?:una?|el|las?|los?)\s+)?(?:copias?|archivos?|documentos?)\b)"
_IMPERATIVE = (
    r"(?:(?:anexe|adjunte|remita|entregue|env[ií]e|facilite)n?(?:(?:me|nos)(?:l[oa]s?)?)?"
    rf"|suministren?(?:me|nos)?{_COPY_OBJECT})"
)
_INFINITIVE = (
    r"(?:(?:anexar|adjuntar|remitir|entregar|enviar|facilitar)(?:me|nos)?"
    rf"|suministrar(?:me|nos)?{_COPY_OBJECT})"
)
_DIRECTED = (
    r"(?:(?:haga|hiciera)n?(?:me|nos)?|hacer(?:me|nos)?) llegar|"
    r"(?:me|nos) (?:compartieran?|enviaran?|remitieran?|pudieran? compartir)|"
    r"(?:deje|ponga)n? a (?:mi|nuestra) disposicion|"
    r"(?:pasar|compartir)(?:me|nos)? (?:el |un )?enlace de descarga"
)
_INSPECTION = (
    r"(?:quisiera|deseo|permitan?|dejen?) (?:consultar|revisar|examinar|ver)"
    r"(?:l[oa]s? (?:en linea|en persona|en la sede)|"
    r" (?:en persona |en la sede )?(?:el |la |los |las |mi |mis )?"
    r"(?:expedientes?|documentos?|archivos?|actas?|informes?|original(?:es)?))"
)
# «Acceso al» también puede referirse a un lugar. Admitir la contracción
# nueva solo cuando el objeto sea documental.
_DOCUMENT_ACT = re.compile(
    rf"\b(?:{_IMPERATIVE}|{_INFINITIVE}|{_DIRECTED}|{_INSPECTION}|copias?|"
    r"acceso\s+a|acceso\s+al(?=\s+(?:expediente|archivo|documento|acta|registro|"
    r"informe|contrato|correo|oficio|convenio|original|acuerdo|certificado)\b))\b"
)
_RECIPIENT = r"(?:(?:al|a la)\s+(?:peticionari[oa]|solicitante|estudiante|usuari[oa])\s+)?"
_ACCESS = r"acceso\s+(?:(?:inmediato|urgente|gratuito|prioritario|oportuno)\s+){0,2}al?\s+"
_DIGITAL_ACCESS = re.compile(
    rf"\s*{_RECIPIENT}(?:el\s+)?{_ACCESS}(?:(?:la|el|mi|su|nuestra|nuestro|una?)\s+)?"
    r"(?:plataforma|campus|portal|sistema|cuenta(?! de cobro)|buzon|intranet|"
    r"correo(?! (?:del? (?:fecha|\d)|enviado|recibido)))\b"
)
# «Facilitar al solicitante el acceso inmediato al servicio» pide una
# actuación. El objeto de «facilitar una copia del programa» es otro.
_SERVICE_OBJECT = (
    r"(?:servicios?(?!\s+de\s+(?:copias?|consulta\s+de\s+documentos))|"
    r"programas?\s+de\s+(?:salud|bienestar|atencion|apoyo|orientacion|asistencia)|"
    r"(?:atencion|asistencia|consulta)\s+(?:medica|psicologica|psiquiatrica|en\s+salud)|"
    r"salud\s+mental|asesoria|terapia|tratamiento)"
)
_SERVICE_ACCESS = re.compile(
    rf"\b{_ACCESS}(?:(?:la|el|los|las|un|una|mis?|sus?)\s+)?{_SERVICE_OBJECT}\b"
)
_WRITTEN_OBJECT = re.compile(
    r"(?:\s+(?!(?:y|e|que|para|o)\b)\w+){0,3}\s+"
    r"(?:por escrito|escrit[ao]s?|documentad[ao]s?|firmad[ao]s?|"
    r"(?:en\s+)?(?:formato\s+)?(?:pdf|docx?|digital|impreso))\b"
)
_SERVICE_VERB = (
    r"(?:facilit(?:en?|ar)(?:me|nos)?|garantiz(?:ar|a)|garanticen?|permitan?)"
)
_SERVICE_ORDER = re.compile(
    rf"\b(?:{_SERVICE_VERB}|solicit[oa]|pid[oe]|requier[oe]|necesit[oa]|dese[oa]|quiero)\s+"
    rf"{_RECIPIENT}(?:(?:el|mi|su|un)\s+)?$"
)
_INSPECTION_VERB = r"(?:realicen?|realizar|practiquen?|practicar|adelanten?|adelantar)"
_INSPECTION_ORDER = re.compile(
    rf"\b(?:{_INSPECTION_VERB}|solicit[oa])\s+"
    r"(?:de oficio\s+)?(?:(?:una|la)\s+)?(?:auditoria|inspeccion)\b"
)
_PUBLIC_CONDITION = re.compile(
    r"\b(?:si|cuando|siempre (?:y )?que|en caso de que|solo (?:los|las) que)\s+"
    r"(?:(?:los|las|estos|estas|dichos|dichas)\s+(?:documentos|actas|registros|archivos)\s+)?"
    r"(?:sean?|es|son|tengan?|tienen?)\s+(?:(?:de\s+)?caracter\s+)?public[oa]s?\b"
)
_INTERNAL_TASK = r"(?:ubicar|localizar|asegurar|extraer|cotejar|verificar)"
_INTERNAL_COPY = re.compile(
    rf"\b(?:para|con el fin de)\s+{_INTERNAL_TASK}(?:\s*(?:,|y|e)\s+{_INTERNAL_TASK})*"
    r"(?:\s+de manera [^.;!?]{1,60})?\s+(?:la|las|una|unas)\s+$"
)
_TRANSFER_CUE = re.compile(
    r"\b(?:entrega|envio|remision|suministro)\s+(?:digital|electronic[ao]|al?|por)\b|"
    r"\b(?:su|la|el)\s+(?:entrega|envio|remision|suministro)\b|"
    r"\b(?:suministrar|remitir|enviar|entregar|facilitar)(?:me|nos|se)l[oa]s?\b|"
    r"\bpara\s+(?:(?:el|la)\s+)?(?:mi|suscrit[oa]|peticionari[oa]|solicitante)\b"
)
_UNACCENTED_PAST = r"(?:ayer|ya|previamente)\s+(?:(?:le|les|te)\s+)?"
_PAST_WITH_ACCENT = r"envié|adjunté|anexé|facilité|entregué"
_REPORTED = re.compile(
    rf"\b(?:{_PAST_WITH_ACCENT}|remiti|recibi|pedi|solicite|enviaron|remitieron|"
    rf"entregaron|adjuntaron|anexaron|aportaron|{_UNACCENTED_PAST}envie)\b|"
    r"(?:^|,\s*)(?:les? )?(?:adjunto|anexo|aporto|remito|envio(?! (?:\w+ )?de\b))\b"
)
_PROCEDURE = re.compile(
    r"\b(?:costos?|costes?|precio|valor|tarifas?|plazos?|terminos?|requisitos?|"
    r"procedimiento|tramite|tiempo)\s+(?:de|del|para|por)\b|\bcuanto cuesta\b"
)
_ASK = re.compile(r"\b(?:solicit[oa]|pid[oe]|requier[oe]|necesit[oa]|dese[oa]|quiero|ruego)\b")
_ACTION_IMPERATIVE = r"(?:certifiquen?|verifiquen?|expidan?|emitan?|firmen?|vigilen?|controlen?)"
_ACTION_INFINITIVE = r"(?:certificar|verificar|expedir|emitir|firmar|vigilar|controlar)"
_FUTURE = re.compile(
    rf"\b(?:{_ACTION_IMPERATIVE}|{_ACTION_INFINITIVE}|"
    r"supervigilancia|juramento|adelante[n]?|ejerza[n]?)\b"
)
_CERTIFICATE = r"certifica(?:cion(?:es)?|dos?|das?)"
# La exclusión termina ante otra orden. No confundir «sin certificar X, adjunte Y»
# con «sin certificar X ni adjuntar Y». Las comprobaciones de evidencia se derivan
# independientemente de estos mandatos.
_EXCLUDED_ACTION = re.compile(
    r"\b(?:desisto de|no\s+(?:(?:le|les|se)\s+)?(?:solicito|solicitan?|pido|piden?|"
    r"requiero|requieren?|necesito|necesitan?|deseo|desean?|quiero|estoy solicitando)|"
    rf"sin\s+(?:{_ACTION_INFINITIVE}|{_INFINITIVE})|"
    rf"no\s+(?:se\s+)?(?:{_ACTION_IMPERATIVE}|{_ACTION_INFINITIVE}))\b"
    r".*?(?=(?:[;,]\s*|\b)(?:pero|solo|solamente|ademas)\b|"
    rf"(?:[;,]\s*|\by\s+)(?:por favor,?\s+)?(?:{_ACTION_IMPERATIVE}|{_IMPERATIVE})\b|"
    rf"[;,]\s*(?:{_ACTION_INFINITIVE}|{_INFINITIVE})\b|$)"
)
# Un verbo transcrito en una cita atribuida no es una orden del remitente.
_REPORTED_QUOTE = re.compile(
    r"\b(?:aviso|nota|documento|guia|reglamento|norma|oficio|comunicado|circular)\b"
    r"[^¿?!.;«»]{0,60}"
    r'\b(?:dice|indica|asegura|establece|senala|afirma|dispone)\s*:?\s*'
    r'(?:«[^»]+»|“[^”]+”|"[^"]+")'
)


def _intent_text(request: dict[str, Any]) -> str:
    # NFKD igualaría «envié» (hecho) con «envíe» (orden) y «sí» con «si».
    raw = str(request.get("description") or request.get("title") or "")
    parts = re.split(
        rf"\b({_PAST_WITH_ACCENT}|envíe|sí)\b", unicodedata.normalize("NFC", raw.casefold())
    )
    return "".join(part if i % 2 else _plain(part) for i, part in enumerate(parts))


def _request_clauses(text: str) -> list[str]:
    # Una oración puede contener varios actos coordinados. La parte subordinada a
    # «informar si / quién» describe la pregunta y no manda ejecutar esos verbos.
    clauses = re.split(
        r"[.!?]\s+|\n+|;\s*(?=(?:no\s+)?(?:solicita|pide|solicito|pido|"
        rf"{_IMPERATIVE}|{_ACTION_IMPERATIVE}|"
        r"explique[n]?|informe[n]?|detalle[n]?|enumere[n]?|indique[n]?|describa[n]?|"
        r"aclare[n]?|precise[n]?|responda[n]?|liste[n]?|senale[n]?)\b)|"
        r"(?:\b(?:tambien|ademas|pero|y)\s+|,\s*)(?=(?:les? )?"
        r"(?:solicita|pide|solicito|pido|ruego|agradeceria)\b)", _REPORTED_QUOTE.sub(" ", text)
    )
    result = []
    for clause in clauses:
        # An explicit exclusion is not a second command. Preserve a later positive
        # instruction after its contrast, e.g. "no solicito copia; solo explique".
        clause = _EXCLUDED_ACTION.sub("", clause)
        if not _is_information_clause(clause):
            clause = re.sub(
                r"\bno\s+(?:se\s+)?(?:(?:me|nos)\s+)?"
                rf"(?:{_IMPERATIVE}|{_INFINITIVE}|{_SERVICE_VERB}|{_INSPECTION_VERB})\b"
                r".*?(?=(?:[;,]\s*|\b)(?:pero|solo|solamente|ademas)\b|"
                rf"(?:\by\s+|[;,]\s*)(?:{_IMPERATIVE}|{_SERVICE_VERB}|{_INSPECTION_VERB})\b|$)",
                "", clause,
            )
        if clause.strip():
            result.append(clause.strip())
    return result


def _is_information_clause(clause: str) -> bool:
    # «¿Puede enviarme ...?» es una petición cortés. «¿Puede el estudiante
    # enviar ...?» pregunta por una posibilidad.
    if re.match(
        rf"^[¿\s]*(?:(?:me|nos)\s+)?(?:pueden?|podrian?)\s+"
        rf"(?:por favor,?\s+)?(?:{_INFINITIVE}|{_DIRECTED})\b", clause
    ):
        return False
    question = re.search(
        r"(?:^|¿)\s*(?:(?:ante|con|en|a|de|desde|hasta)\s+)?"
        r"(?:que|cual|cuales|quien|quienes|cuando|como|donde|cuanto|"
        r"cuantos|cuantas|por que|pueden?|podrian?|podia|existe|es posible)\b", clause
    )
    if question and (
        question.start() == 0
        or (_DOCUMENT_ACT.search(clause, question.end())
            and not _DOCUMENT_ACT.search(clause, 0, question.start()))
        or (_FUTURE.search(clause, question.end())
            and not _FUTURE.search(clause, 0, question.start())
            and not _DOCUMENT_ACT.search(clause, 0, question.start()))
    ):
        return True
    if re.search(
        r"\bsi\s+(?:solicito|pido|requiero|necesito|se solicita)\b[^¿]*¿", clause
    ):
        return True
    # «Qué debo verificar» pregunta por el trámite a cargo del solicitante.
    own_task = re.search(r"\bque\s+deb(?:o|emos)\s+verificar\b", clause)
    if own_task and not any(
        p.search(clause, 0, own_task.start()) for p in (_DOCUMENT_ACT, _FUTURE)
    ):
        return True
    information = _INFORMATION.search(clause)
    if not information:
        return False
    other = [match for pattern in (_DOCUMENT_ACT, _FUTURE) if (match := pattern.search(clause))]
    return not other or information.start() < min(match.start() for match in other)


def _service_spans(clause):
    for access in _SERVICE_ACCESS.finditer(clause):
        if _WRITTEN_OBJECT.match(clause, access.end()):
            continue
        order = _SERVICE_ORDER.search(clause[:access.start()])
        yield order.start() if order else access.start(), access.end(), bool(order)


def _delivery_match(clause: str, service_spans=(), inspection=None) -> re.Match[str] | None:
    """Una mención previa no anula una orden posterior ni identifica su objeto."""
    for match in _DOCUMENT_ACT.finditer(clause):
        if (inspection and match[0] in {"copia", "copias"}
                and _INTERNAL_COPY.search(clause[inspection.end():match.start()])
                and not _TRANSFER_CUE.search(clause[match.end():])):
            continue
        if any(start <= match.start() < end for start, end, _ in service_spans):
            continue
        if (_DIGITAL_ACCESS.match(clause, match.start())
                or _DIGITAL_ACCESS.match(clause, match.end())):
            continue
        prefix = clause[:match.start()]
        if match[0] == "envie" and re.search(rf"\b{_UNACCENTED_PAST}$", prefix):
            continue
        if not re.fullmatch(_IMPERATIVE, match[0]):
            # El nuevo «solicito» delimita el objeto en «envié X y solicito Y».
            context = _ASK.split(prefix)[-1]
            if _REPORTED.search(context):
                continue
            coordinated = re.search(r"\by\s+(?:(?:una?|las?|los?)\s+)?$", context)
            if _PROCEDURE.search(context) and not coordinated:
                continue
        return match
    return None


def _coordinated_delivery(clause: str) -> re.Match[str] | None:
    """An infinitive coordinated with an informational mandate can be a new act.

    A verb inside "qué debe entregar y remitir el interesado" remains described
    procedure. No domain, actor name or document type decides the classification.
    """
    command = re.search(
        r"(?:\b(?:y|ademas)|,)\s+(?:por favor,?\s+)?(?:que\s+)?(?:(?:se|me|nos)\s+)?"
        rf"(?:{_IMPERATIVE}|{_INSPECTION}|expidan?|emitan?|certifiquen?|firmen?|verifiquen?)\b",
        clause,
    )
    if command and not re.search(r"\bpara\s+que\b", clause[:command.start()]):
        return command
    command = re.search(
        rf"\b(?:y|ademas)\s+{_INFINITIVE}\b",
        clause,
    )
    if command and not re.search(
        r"\b(?:que|quien|quienes|cual|cuales|como|cuando|donde|para|"
        r"debe\w*|debia\w*|puede\w*|podia\w*)\b", clause[:command.start()]
    ):
        return command
    return None


def _certification_requested(clauses: list[str]) -> bool:
    for clause in clauses:
        # «Solicito aclarar quién expidió la certificación» o «si podía firmar
        # certificados» son información. Una segunda orden coordinada se conserva.
        if _is_information_clause(clause):
            command = re.search(
                r"\b(?:y|ademas)\s+(?:que\s+)?(?:se\s+)?"
                r"(?:certifique[n]?|certificar|expida[n]?|expedir|emita[n]?|emitir)\b",
                clause,
            )
            if not command:
                continue
            clause = clause[command.start():]
        if re.search(r"\b(?:certificar|certifique[n]?)\b", clause):
            if re.search(
                r"\b(?:documentos|archivos|actas|registros|pruebas|soportes)\b"
                r"[^.;]{0,180}\bque\s+certifique[n]?\b", clause
            ) and not re.search(r"\b(?:expida[n]?|expedir|emita[n]?|emitir)\b", clause):
                continue
            return True
        if re.search(
            rf"\b(?:expedir|expida[n]?|emitir|emita[n]?)\b[^.;]{{0,180}}\b{_CERTIFICATE}\b",
            clause,
        ):
            return True
        # Pedir copia de un certificado existente no equivale a pedir expedirlo.
        if _DOCUMENT_ACT.search(clause):
            continue
        if re.search(
            rf"\b(?:solicito|solicita|pido|pide|(?<!para )obtener)\s+"
            rf"(?:(?:una?|la|el|nueva?|nuevo)\s+){{0,3}}{_CERTIFICATE}\b",
            clause,
        ):
            return True
    return False


def _other_point(clause: str, following: str) -> bool:
    # Un encabezado compartido puede anunciar una copia en otro punto. Si la
    # pregunta continúa sobre esa misma entrega, se conserva su antecedente.
    if re.search(r"\bes objeto del (?:inciso|punto|apartado|numeral) anterior\b", clause):
        return True
    if not re.match(
        r"en (?:el )?(?:otro|ultimo|siguiente|anterior) (?:inciso|punto|apartado|numeral)\b",
        clause,
    ):
        return False
    if re.search(
        r"\b(?:recibire|recibiremos|l[oa]s? (?:quiero|necesito)|(?:me|nos) (?:la |las |lo |los )?"
        r"(?:entreg|envi|remit)\w*)\b", following
    ):
        return False
    return bool(
        "¿" in following or _ASK.search(following) or _INFORMATION.search(following)
    )


def _request_acts(clauses: list[str]) -> tuple[set[str], list[str]]:
    """Clasificación y objeto de entrega deben proceder del mismo mandato."""
    intents: set[str] = set()
    deliveries = []
    for i, clause in enumerate(clauses):
        information_first = _is_information_clause(clause)
        if information_first:
            intents.add("information")
            # Un verbo dentro del contenido interrogado no es una orden nueva.
            # Sí lo es «... y que adjunte una copia / y expida una certificación».
            coordinated = _coordinated_delivery(clause)
            if not coordinated:
                continue
            clause = clause[coordinated.start():]
        # Una condición «no se entreguen documentos sin ...» no es una entrega
        # adicional; conserva la vigilancia pedida en su cláusula principal.
        directive = re.sub(
            rf"\bno\s+(?:se\s+)?(?:{_IMPERATIVE}|{_INFINITIVE})\b",
            lambda m: " " * len(m[0]), clause,
        )
        service_spans = list(_service_spans(directive))
        if any(ordered for _, _, ordered in service_spans):
            intents.add("service_access")
        inspection = _INSPECTION_ORDER.search(directive)
        if inspection:
            intents.add("internal_inspection")
        delivery = _delivery_match(directive, service_spans, inspection)
        future = _FUTURE.search(directive)
        if delivery and i + 1 < len(clauses) and _other_point(clause, clauses[i + 1]):
            delivery = None
        # Supervisar que otro responda o entregue es una actuación futura. No
        # multiplica las mismas obligaciones documentales en cada supervisor.
        if future and (not delivery or future.start() < delivery.start()):
            intents.add("future_action")
            if re.search(r"\by\s+(?:que\s+)?(?:aclare[n]?|informe[n]?|confirme[n]?)\b", clause):
                intents.add("information")
            continue
        if delivery:
            intents.add("document_delivery")
            deliveries.append(_plain(clause[delivery.start():]))
            if re.search(r"\b(?:y|que)\s+(?:explique[n]?|aclare[n]?|informe[n]?)\b", clause):
                intents.add("information")
        elif _INFORMATION.search(clause):
            intents.add("information")
    return intents, deliveries


def classify_request_intent(request: dict[str, Any]) -> dict[str, Any]:
    """Clasifica el mandato propio de la pregunta sin heredar actos de sus hermanos."""
    clauses = _request_clauses(_intent_text(request))
    certification = _certification_requested(clauses)
    intents, _ = _request_acts(clauses)
    if certification:
        intents.add("future_action")
    actions = intents.intersection({"service_access", "internal_inspection"})
    other_action = "future_action" in intents
    if actions:
        intents.add("future_action")
    if not intents:
        intents.add("information")
    ordered = [
        value for value in ("information", "document_delivery", "future_action") if value in intents
    ]
    return {
        "primary": ordered[0] if len(ordered) == 1 else "mixed",
        "intents": ordered,
        "certification_requested": certification,
        "document_delivery_requested": "document_delivery" in intents,
        "future_action_requested": "future_action" in intents,
        **{f"{act}_requested": True for act in sorted(actions)},
        **({"other_action_requested": other_action} if actions else {}),
    }


def delivery_request_text(request: dict[str, Any]) -> str:
    """Texto de la entrega pedida, sin usar otro documento de una consulta coordinada.

    «Explique el reglamento X y adjunte la circular Y» pide la copia de Y. El
    encabezado de X no debe habilitarse como si fuera el archivo solicitado.
    """
    _, deliveries = _request_acts(_request_clauses(_intent_text(request)))
    return "; ".join(deliveries)


DELIVERY_FALLBACK = (
    "Preparar la entrega de los archivos que correspondan a esta pregunta y "
    "comprobar su inclusión al generar la comunicación. Mantener aparte cualquier "
    "búsqueda o cotejo pendiente; localizar un archivo no acredita su entrega."
)
ACTION_FALLBACKS = {
    "service_access": (
        "Coordinar con el área responsable el acceso al servicio solicitado. "
        "La respuesta no acredita que se haya prestado el servicio."
    ),
    "internal_inspection": (
        "Tramitar la auditoría o inspección solicitada y documentar su alcance y resultado. "
        "No dar por realizada la actuación."
    ),
}


def _action_object(text, reason):
    """Compara el objeto pedido, sin confundir el trámite con su finalidad."""
    if reason == "internal_inspection":
        target = re.search(r"\b(?:auditoria|inspeccion)\b", text)
        if not target:
            return None
        obj = re.split(r"[.;!?]|\b(?:para|con el fin de|indicando)\b", text[target.start():])[0]
        omit = {"incluido", "incluidos"}
    else:
        access = list(_SERVICE_ACCESS.finditer(text))
        if len(access) != 1:
            return None
        obj = re.split(r"[.,;!?]", text[access[0].start():])[0]
        omit = {"acceso", "servicio", "programa", "inmediato", "urgente",
                "prioritario", "oportuno", "gratuito"}
    omit |= {"el", "las", "la", "los", "del", "en", "al", "a", "de", "un", "una",
             "y", "e", "o", "solicitado", "solicitada"}
    terms = set(re.findall(r"\w+", obj)) - omit
    return terms if terms - {"auditoria", "inspeccion"} else None


def specific_action(request, action, reason):
    """No sustituir dos actuaciones distintas ni un cotejo de disponibilidad."""
    text = _plain(action.get("description", ""))
    target = _action_object(_intent_text(request), reason)
    if not target or target != _action_object(text, reason):
        return False
    if reason == "internal_inspection":
        return bool(len(_INSPECTION_ORDER.findall(_intent_text(request))) == 1
                    and re.match(r"(?:realizar|practicar|adelantar|tramitar)\b", text))
    return (
        reason == "service_access"
        and any(ordered for _, _, ordered in _service_spans(text))
    )


def fulfillment_actions(request: dict[str, Any]) -> list[dict[str, Any]]:
    """Obligaciones futuras visibles; no se dan por cumplidas ni impiden redactar.

La aprobación es del contenido que se va a generar. Una firma o entrega posterior
no puede exigirse como prueba de ese mismo contenido antes de prepararlo.
"""
    intent = classify_request_intent(request)
    text = _plain(str(request.get("description") or request.get("title") or ""))
    actions = []
    for reason, description in ACTION_FALLBACKS.items():
        if intent.get(f"{reason}_requested"):
            actions.append(dict(kind="clarification", reason_code=reason, description=description))
    if intent["certification_requested"]:
        actions.append({
            "kind": "clarification",
            "reason_code": "certification_preparation",
            "description": (
                "Preparar la certificación solicitada y someter su contenido a la autoridad "
                "competente para su expedición. Conservar los hechos y soportes específicos; "
                "el borrador no acredita que la certificación ya haya sido expedida."
            ),
        })
    elif intent.get("other_action_requested", intent["future_action_requested"]):
        if re.search(r"\b(?:firme[n]?|firmar)\b", text):
            reason, description = "response_signature", (
                "Tramitar la firma de la respuesta aprobada por el responsable solicitado. "
                "La firma futura no es evidencia exigible para preparar esta misma respuesta."
            )
        elif re.search(
            r"supervigilancia|vigilancia|\b(?:verifique[n]?|verificar|vigile[n]?)\b", text
        ):
            reason, description = "supervision", (
                "Asignar y tramitar la actuación de vigilancia o verificación solicitada "
                "ante el responsable competente, conservando las preguntas a las que se refiere. "
                "Su ejecución se registra cuando ocurra; "
                "no presupone una respuesta final existente."
            )
        else:
            reason, description = "response_preparation", (
                "Preparar y tramitar la actuación solicitada después de revisar su contenido "
                "y competencia. No dar por realizada su declaración, firma o envío."
            )
        actions.append({"kind": "clarification", "reason_code": reason,
                        "description": description})
    if intent["document_delivery_requested"]:
        description = DELIVERY_FALLBACK
        if (_PUBLIC_CONDITION.search(delivery_request_text(request))
                or any(_PUBLIC_CONDITION.match(clause) and _request_acts([clause])[1]
                       for clause in _request_clauses(_intent_text(request)))):
            condition = ("la respuesta es afirmativa y "
                         if "en caso afirmativo" in text else "")
            description = (
                f"Preparar la entrega solo si {condition}se cumplen las "
                "condiciones indicadas para la copia. "
                "Comprobar el carácter público de cada documento antes de suministrarlo. "
                "Localizar un archivo no acredita su entrega."
            )
        actions.append({
            "kind": "clarification",
            "reason_code": "document_delivery",
            "description": description,
        })
    return [{**item, "stage": "fulfillment", "blocks_approval": False} for item in actions]
