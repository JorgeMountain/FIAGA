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
_IMPERATIVE = r"(?:anexe|adjunte|remita|entregue|env[ií]e|facilite)n?(?:(?:me|nos)(?:l[oa]s?)?)?"
_INFINITIVE = r"(?:anexar|adjuntar|remitir|entregar|enviar|facilitar)(?:me|nos)?"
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
_DIGITAL_ACCESS = re.compile(
    r"\s*(?:el\s+)?acceso\s+al?\s+(?:(?:la|el|mi|su|nuestra|nuestro|una?)\s+)?"
    r"(?:plataforma|campus|portal|sistema|cuenta(?! de cobro)|buzon|intranet|"
    r"correo(?! (?:del? (?:fecha|\d)|enviado|recibido)))\b"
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
_FUTURE = re.compile(
    r"\b(?:certificar|certifique[n]?|expedir|expida[n]?|emitir|emita[n]?|"
    r"firmar|firme[n]?|verificar|verifique[n]?|vigilar|vigile[n]?|"
    r"controlar|controle[n]?|supervigilancia|juramento|adelante[n]?|ejerza[n]?)\b"
)
_CERTIFICATE = r"certifica(?:cion(?:es)?|dos?|das?)"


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
        rf"{_IMPERATIVE}|"
        r"explique[n]?|informe[n]?|detalle[n]?|enumere[n]?|indique[n]?|describa[n]?|"
        r"aclare[n]?|precise[n]?|responda[n]?|liste[n]?|senale[n]?)\b)|"
        r"(?:\b(?:tambien|ademas|pero|y)\s+|,\s*)(?=(?:les? )?"
        r"(?:solicita|pide|solicito|pido|ruego|agradeceria)\b)", text
    )
    result = []
    for clause in clauses:
        # An explicit exclusion is not a second command. Preserve a later positive
        # instruction after its contrast, e.g. "no solicito copia; solo explique".
        clause = re.sub(
            r"\b(?:desisto de|no\s+(?:(?:le|les)\s+)?(?:solicito|solicita|pido|pide|"
            r"requiero|requiere|necesito|necesita|deseo|desea|quiero|estoy solicitando))\b"
            r".*?(?=(?:[;,]\s*|\b)(?:pero|solo|solamente|ademas)\b|$)",
            "", clause,
        )
        if not _is_information_clause(clause):
            clause = re.sub(
                rf"\bno\s+(?:(?:se|me|nos)\s+)?(?:{_IMPERATIVE}|{_INFINITIVE})\b"
                r".*?(?=(?:[;,]\s*|\b)(?:pero|solo|solamente|ademas)\b|$)",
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
        r"(?:^|¿)\s*(?:(?:ante|con|en|a|de)\s+)?"
        r"(?:que|cual|cuales|quien|quienes|cuando|como|donde|cuanto|"
        r"cuantos|cuantas|por que|pueden?|podrian?|podia|existe|es posible)\b", clause
    )
    if question and (
        question.start() == 0
        or (_DOCUMENT_ACT.search(clause, question.end())
            and not _DOCUMENT_ACT.search(clause, 0, question.start()))
    ):
        return True
    if re.search(
        r"\bsi\s+(?:solicito|pido|requiero|necesito|se solicita)\b[^¿]*¿", clause
    ):
        return True
    information = _INFORMATION.search(clause)
    if not information:
        return False
    other = [match for pattern in (_DOCUMENT_ACT, _FUTURE) if (match := pattern.search(clause))]
    return not other or information.start() < min(match.start() for match in other)


def _delivery_match(clause: str) -> re.Match[str] | None:
    """Una mención previa no anula una orden posterior ni identifica su objeto."""
    for match in _DOCUMENT_ACT.finditer(clause):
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
            rf"\b(?:solicito|solicita|pido|pide|obtener)\s+"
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
        delivery, future = _delivery_match(directive), _FUTURE.search(directive)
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
    }


def delivery_request_text(request: dict[str, Any]) -> str:
    """Texto de la entrega pedida, sin usar otro documento de una consulta coordinada.

    «Explique el reglamento X y adjunte la circular Y» pide la copia de Y. El
    encabezado de X no debe habilitarse como si fuera el archivo solicitado.
    """
    _, deliveries = _request_acts(_request_clauses(_intent_text(request)))
    return "; ".join(deliveries)


def fulfillment_actions(request: dict[str, Any]) -> list[dict[str, Any]]:
    """Obligaciones futuras visibles; no se dan por cumplidas ni impiden redactar.

La aprobación es del contenido que se va a generar. Una firma o entrega posterior
no puede exigirse como prueba de ese mismo contenido antes de prepararlo.
"""
    intent = classify_request_intent(request)
    text = _plain(str(request.get("description") or request.get("title") or ""))
    actions = []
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
    elif intent["future_action_requested"]:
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
        actions.append({
            "kind": "clarification",
            "reason_code": "document_delivery",
            "description": (
                "Preparar la entrega de los archivos que correspondan a esta pregunta y "
                "comprobar su inclusión al generar la comunicación. Mantener aparte cualquier "
                "búsqueda o cotejo pendiente; localizar un archivo no acredita su entrega."
            ),
        })
    return [{**item, "stage": "fulfillment", "blocks_approval": False} for item in actions]
