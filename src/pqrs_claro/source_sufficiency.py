"""Suficiencia por afirmación y uso, sin certificar documentos ni aprobar respuestas.

La cobertura es una evaluación atribuida al modelo. Python verifica sus vínculos
literales y limita su efecto: solo las advertencias de catálogo que no afectan al
contenido consultado dejan de convertirse en requisitos de evidencia.
"""

from __future__ import annotations

import re
import unicodedata

from .models import DomainError
from .request_intent import classify_request_intent
from .request_requirements import validate_requirement_checks
from .source_context import _scope_quotes
from .source_documents import available_copy_matches
from .source_uncertainties import validated_uncertainties

POLICY_VERSION = 13

DOCUMENT_STATE_GUIDANCE = """
document_states separa tres dimensiones locales: availability=identified_copy
identifica el archivo almacenado solicitado; authenticity=not_inferred_from_availability
no certifica autenticidad ni integridad respecto de un original externo; delivery=pending
conserva la entrega futura. No infieras firma, certificación, anexos completos ni envío.
Para ofrecer una copia común identificada, review_status pendiente por sí solo es una
observación, no un impedimento. Conserva los cotejos concretos de identidad, contenido,
transcripción, versión o autenticidad expresamente solicitada. Una entrega pasada
consultada necesita su propia evidencia. Los estados no resuelven comprobaciones humanas.
Certificar la autenticidad de una copia no establece la vigencia de su norma. Pedir
una copia certificada no exige por sí solo comprobar vigencia o aplicación jurídica.
Conserva ese control si se pregunta por vigencia, derogación, efectos o aplicación
de la norma, incluso en un periodo histórico, o si existe una brecha concreta.
Identificar al firmante, cotejar la firma o reconstruir la procedencia e ingreso
del archivo son comprobaciones documentales; no preguntan por sí solas si la norma
está vigente. «La firma corresponde a esa persona» expresa identidad, no un derecho
o aplicación de la norma. Mantén pendientes esos cotejos cuando falte su evidencia.
Un cotejo concreto pendiente de autenticidad del mismo archivo y versión ya incluye
su procedencia: no añadas otra tarea genérica por review_status. Conserva separados
los cotejos materiales distintos y la certificación o entrega futuras. Agrupar una
redundancia no significa resolver ni aprobar el cotejo de autenticidad.
"""

COVERAGE_USES_BY_ROLE = {
    "rule": ["rule", "attributed_content"],
    "antecedent": ["attributed_content"],
    "historical_evidence": ["attributed_content", "verified_fact", "official_status"],
    "document": ["attributed_content", "document_delivery", "official_status"],
    "fact": ["attributed_content", "verified_fact", "official_status"],
}


def coverage_uses(source, role):
    uses = COVERAGE_USES_BY_ROLE.get(role, [])
    if source.get("category") in {"national_norm", "institutional_norm"}:
        permitted = [use for use in uses if use not in {"verified_fact", "official_status"}]
        # The requested original can also contain a rule to explain. Keep one
        # literal support instead of duplicating its chunk under conflicting roles.
        if role == "document":
            permitted.append("rule")
        return permitted
    return uses


def _plain(text):
    return " ".join("".join(
        c for c in unicodedata.normalize("NFKD", str(text).casefold())
        if not unicodedata.combining(c)
    ).split())


def _literal(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def _positive_copy_requirements(texts):
    retained = []
    for text in texts:
        for clause in re.split(
            r"[,.;!?]+|\b(?:pero|sino|solo|solamente|unicamente|sin embargo|no obstante)\b|"
            r"\by\s+si\b|"
            r"\by\s+(?=(?:solicito|requiero|pido|necesito|confirme|verifique)\b)",
            _plain(text),
        ):
            # Only an explicit negative mandate, never 'confirme que no fue firmado'.
            negative = re.search(
                r"(?:^|,\s*)\s*no\s+(?:solicito|requiero|pido|necesito|exijo)\b", clause)
            retained.append(clause[:negative.start()] if negative else clause)
    return ". ".join(retained)


def _copy_scope_texts(request):
    context = request.get("context") or {}
    scope = _scope_quotes(context.get("document_context") or {})
    texts = [request.get("description") or request.get("title") or "", *scope]
    # A parent's explicit qualification also governs the copied child request.
    texts.extend(row.get("description", "") for row in context.get("ancestors", []))
    return texts


def _copy_authentication_requested(request):
    if classify_request_intent(request)["certification_requested"]:
        return True
    return bool(re.search(
        r"\b(?:autenticidad|autenticacion|autenticar|certificad[ao]s?|autenticad[ao]s?|"
        r"autentic[ao]s?|firmad[ao]s?|suscrit[ao]s?|certificacion|legalizad[ao]s?)\b|"
        r"\b(?:version|copia)\s+(?:oficial|expedida)\b|\bcon\s+firma\b|"
        r"\bconstancia\s+de\s+expedicion\b",
        _positive_copy_requirements(_copy_scope_texts(request))))


def document_delivery_states(request, sources):
    """Three independent dimensions, derived locally rather than by the reader.

    Availability describes the stored file only. Neither its hash nor a reviewed
    catalog entry establishes certification, completeness against an external
    original, or dispatch. Existing concrete checks retain their own resolution.
    """
    intent = classify_request_intent(request)
    if not intent["document_delivery_requested"]:
        return {}
    authentication_requested = _copy_authentication_requested(request)
    states = {}
    for source in sources:
        sid = source.get("source_id")
        if not sid:
            continue
        identified = available_copy_matches(request, source)
        if sid in states and states[sid]["availability"] == "identified_copy":
            continue
        states[sid] = {
            "availability": "identified_copy" if identified else "candidate_only",
            "authentication_requested": authentication_requested,
            "authenticity": "not_inferred_from_availability",
            "delivery": "pending",
        }
    return states


def coverage_citation_errors(selection, candidates):
    """Diagnóstico para un único reintento; nunca acepta ni reescribe citas."""
    index = {item["chunk_id"]: item for item in candidates}
    selected = {item.chunk_id for item in selection.supports}
    errors = []
    for aspect_index, item in enumerate(selection.coverage):
        for citation in item.citations:
            candidate = index.get(citation.chunk_id)
            if candidate is None:
                reason = "unknown_candidate"
            elif citation.chunk_id not in selected:
                reason = "candidate_not_selected_in_supports"
            elif (not _literal(citation.quote)
                  or _literal(citation.quote) not in _literal(candidate["quote"])):
                reason = "quote_not_literal_in_candidate"
            else:
                continue
            error = {"aspect_index": aspect_index, "chunk_id": citation.chunk_id,
                     "reason": reason}
            if reason == "quote_not_literal_in_candidate":
                error.update(submitted_quote=citation.quote, candidate_quote=candidate["quote"])
            errors.append(error)
    return errors


_SCOPE_DECISION = (
    r"(?:determin(?:ar|e[n]?)|decid(?:ir|a[n]?)|resolv(?:er|amos)|resuelv(?:a[n]?)|"
    r"establec(?:er)|establezc(?:a[n]?)|evalu(?:ar|e[n]?)|pronunci(?:arse|e[n]?se))"
)
_POSITIVE_MANDATE = (
    r"(?:solicito|pido|necesito|quiero|determinen?|decidan?|resuelvan?|"
    r"establezcan?|evaluen?|informen?|indiquen?|confirmen?|expliquen?|"
    r"aclaren?|precisen?|describan?|detallen?|enumeren?|respondan?|senalen?|"
    r"certifiquen?|verifiquen?|faciliten?|entreguen?)"
)


def _application_request_text(text):
    """Exclude a negated decision mandate, never a question about a negative fact.

    The exclusion stops at sentence/contrast boundaries or another affirmative
    mandate. A quoted rule or an unrecognised negation stays conservative.
    """
    clauses = re.split(
        rf"[.;!?¿]+|\b(?:pero|sin embargo|no obstante|ademas|aunque)\b|"
        rf"(?:\b(?:y|e)\s+|,\s*)(?=(?:si\s+)?{_POSITIVE_MANDATE}\b)", text)
    retained = []
    for clause in clauses:
        # Do not erase the object of an explanatory question: asking why someone
        # did not decide applicability is still a request about current facts.
        if re.match(r"^[\s¿]*(?:por que|como|cuando|quien|explique[n]?|informe[n]?)\b", clause):
            retained.append(clause)
            continue
        exclusion = re.search(
            rf"\b(?:no\s+(?:se\s+)?{_SCOPE_DECISION}|"
            rf"no\s+(?:(?:le|les)\s+)?(?:solicito|pido|requiero|necesito|deseo)\s+"
            rf"(?:que\s+(?:se\s+)?)?{_SCOPE_DECISION}|"
            rf"sin\s+{_SCOPE_DECISION})\b", clause)
        retained.append(clause[:exclusion.start()] if exclusion else clause)
    return ". ".join(retained)


def _requests_current_application(request):
    text = _plain(request.get("description") or request.get("title") or "")
    text = _positive_copy_requirements([text])
    text = _application_request_text(text)
    return bool(re.search(
        r"\b(?:actualmente|hoy|en la actualidad|este (?:semestre|ano|periodo|ciclo)|"
        r"autenticidad|version (?:oficial|expedida|firmada)|"
        r"copia (?:oficial|autentica|certificada)|"
        r"vigentes?|para mi caso|tengo derecho|"
        r"puedo|podemos|debo|debemos|(?:tengo|tenemos) que|"
        r"me corresponde|me aplica)\b",
        text,
    ))


def _requires_more_than_attribution(request):
    return (classify_request_intent(request)["intents"] != ["information"]
            or _requests_current_application(request))


def _documentary_copy_scope(text):
    """Interpret documentary checks only for the catalog-validity decision.

    This never changes the request, its global intent, or its concrete gaps.
    Unknown or mixed objects retain the conservative action/application guard.
    """
    documentary = re.compile(
        r"\b(?:firma|firmante|sello|autenticidad|procedencia|trazabilidad)\b|"
        r"\b(?:cadena de custodia|registro de ingreso)\b|"
        r"\bintegridad\s+(?:del?|de la)\s+(?:archivo|documento|copia|ejemplar)\b"
    )
    other_object = re.compile(
        r"\b(?:derech\w*|obligaci\w*|competenc\w*|competente\w*|facultad\w*|"
        r"autoriz\w*|benefici\w*|ejecucion|tramite|cumplimiento|procedimiento|"
        r"norma|regla|reglamento|estatuto|disposicion|ley|juridic\w*|legal\w*|segun)\b"
    )
    clauses = re.split(r"([.;!?])", text)
    for index, clause in enumerate(clauses):
        parts = re.split(r",|\b(?:y|e)\b", clause)
        if len(parts) > 1 and re.fullmatch(
            r"\s*(?:para|respecto de)\s+(?:cada|todas las|todos los|la|el|las|los)\s+"
            r"(?:copias?|archivos?|documentos?|ejemplares?)\s*", parts[0]
        ):
            parts = parts[1:]
        if not all(documentary.search(part) and not other_object.search(part) for part in parts):
            continue
        # Verify a signature is not an instruction to execute the rule's procedure.
        clause = re.sub(r"\b(?:verificar|verifique[n]?)\b", "informar", clause)
        # Only documentary identity subjects; 'me/le corresponde' still denotes
        # a potential entitlement. No matching across coordinated predicates.
        clause = re.sub(
            r"\b(?:firma|sello|archivo|documento|copia|ejemplar)\b"
            r"(?:(?!\b(?:y|e|me|nos|le|les)\b)[^.;,!?]){0,160}\bcorresponde[n]?\b"
            r"(?=\s+a\s+(?:(?:la|el|esa|ese|esta|este|su|un|una)\s+)?"
            r"(?:persona|suscriptor|firmante|archivo|documento|copia|ejemplar)\b|"
            r"\s+al\s+(?:suscriptor|firmante|archivo|documento|ejemplar)\b)",
            lambda match: re.sub(r"\bcorresponde[n]?\b", "coincide", match.group()), clause,
        )
        clause = re.sub(
            r"\ba (?:quien|que persona) corresponde (?:la|esta|esa) firma\s+"
            r"(?:(?:del?|en (?:el|la))\s+(?:ejemplar|archivo|documento|copia)\b|"
            r"(?:consignada|estampada)\b|que (?:consta|aparece)\b)",
            lambda match: match.group().replace("corresponde", "pertenece"), clause,
        )
        clauses[index] = clause
    return "".join(clauses)


def _copy_without_legal_application(request):
    """A copy's authentication is independent of its rule's legal effect.

    This only waives catalog validity metadata. Material uncertainties always
    remain, including when the reader uses application=unresolved for authenticity.
    An incomplete request context cannot establish absence of a legal question.
    """
    intent = classify_request_intent(request)
    context = request.get("context") or {}
    original = context.get("document_context") or {}
    # Preserve comma-coordinated objects until their purpose is known. Splitting
    # 'verifique la firma, la competencia...' first would hide the second object.
    scoped_text = _application_request_text(_positive_copy_requirements([
        _documentary_copy_scope(_plain(request.get("description") or request.get("title") or ""))
    ]))
    scoped_intent = classify_request_intent({"description": scoped_text})
    if (not intent["document_delivery_requested"]
            or context.get("truncated") or original.get("truncated")
            or original.get("omitted_ranges")
            or (scoped_intent["future_action_requested"]
                and not intent["certification_requested"])):
        return False
    text = _application_request_text(_positive_copy_requirements([
        _documentary_copy_scope(_plain(part)) for part in _copy_scope_texts(request)
    ]))
    # Time alone (the document's year or today's delivery) is not legal effect.
    # Keep broad positive/negative questions about effect, even if mislabeled as
    # attributed content by the reader. Negated decision mandates were removed above.
    return not (_legal_application_language(text) or re.search(r"\bregul\w*\b", text))


_PERSONAL_APPLICATION_RE = (
    r"\b(?:cumpl(?:o|i|ia|ire|iria|imos|iamos|iremos|iriamos)|"
    r"satisfa(?:go|cemos|cia|ciamos|re|remos|ria|riamos)|satisfic(?:e|imos))\b|"
    r"\b(?<!se\s)reun(?:o|i|ia|ire|iria|imos|iamos|iremos|iriamos)\b[^.;!?¿]{0,40}"
    r"\b(?:requisitos?|condici(?:on|ones)|criterios?|exigencias?|parametros?|"
    r"minimos?|puntajes?|calidades?|meritos?)\b|"
    r"\bcalific(?:o|ue|aba|are|aria|amos|abamos|aremos|ariamos)\s+(?:para|como\s+(?:elegib|beneficiari))\b|"
    r"\b(?:he|hemos|habia|habiamos|habria|habriamos)\s+"
    r"(?:cumplido|reunido|calificado|satisfecho)\b|"
    r"\b(?:soy|somos|fui|fuimos|era|eramos|sere|seremos|seria|seriamos|"
    r"estoy|estamos|estuve|estuvimos|estaba|estabamos|estare|estaremos|estaria|estariamos|"
    r"quede|quedamos|quedaria|quedariamos|sigo|seguimos|seguire|seguiria|"
    r"continuo|continuamos|resulto|resultamos|resultaria|resultariamos|"
    r"(?:he|hemos|habia|habria)\s+(?:sido|estado|quedado))\s+"
    r"(?:elegible\w*|habilitad[ao]s?|facultad[ao]s?|autorizad[ao]s?|"
    r"exent[ao]s?|exonerad[ao]s?|obligad[ao]s?|sujet[ao]s?|cobijad[ao]s?|"
    r"amparad[ao]s?|cubiert[ao]s?|beneficiari[ao]s?|admitid[ao]s?|apt[ao]s?)\b|"
    r"(?:(?:^|[.;!?¿]\s*)|\b(?:indicar|informar|confirmar|verificar|determinar|establecer|"
    r"aclarar|precisar|responder|evaluar|decir|saber)\s+si\s+)"
    r"(?:(?:el|la|los|las|mi|nuestr[ao]s?|est[ea]|es[ea]|dich[ao]|yo|nosotros)\s+"
    r"(?:[a-z]+\s+){0,2})?"
    r"(?:(?:cumpl(?:e[n]?|io|ieron|ia[n]?|ira[n]?|iria[n]?)|"
    r"reun(?:e[n]?|io|ieron|ia[n]?|ira[n]?|iria[n]?)|satisface[n]?|"
    r"ha[n]?\s+(?:cumplido|reunido|satisfecho))\b[^.;!?¿]{0,60}"
    r"\b(?:requisitos?|condici(?:on|ones)|criterios?|exigencias?|parametros?|"
    r"minimos?|puntajes?)\b|"
    r"calific(?:a[n]?|o|aron|aba[n]?|ara[n]?|aria[n]?)\s+para\b|"
    r"(?:es|son|fue|fueron|era[n]?|sera[n]?|seria[n]?|esta[n]?|estaria[n]?|"
    r"queda[n]?|quedo|quedaron|quedaria[n]?|resulta[n]?|resultaria[n]?|ha[n]?\s+sido)\s+"
    r"(?:elegible\w*|exent[ao]s?|exonerad[ao]s?|habilitad[ao]s?\s+para|"
    r"apt[ao]s?\s+para|admitid[ao]s?|beneficiari[ao]s?)\b|"
    r"(?:tiene[n]?|tendria[n]?|tendra[n]?|tuvo|tuvieron)\s+(?:el\s+)?derecho\b|"
    r"le[s]?\s+(?:aplica[n]?|corresponde[n]?|cubre[n]?|ampara[n]?|exime[n]?|"
    r"da[n]?\s+(?:el\s+)?derecho)\b)|"
    r"\b(?:me|nos)\s+(?:da[n]?|otorga[n]?|concede[n]?|reconoce[n]?|confiere[n]?|"
    r"genera[n]?)\s+(?:el\s+)?derechos?\b|"
    r"\b(?:se\s+(?:admite|acepta|aprueba|autoriza|reconoce|otorga|concede|niega|"
    r"rechaza|tramita)|procede|prospera)\s+(?:mi|nuestr[ao]s?)\s+"
    r"(?:solicitud|peticion|tramite|reclamacion|recurso|inscripcion|matricula|"
    r"postulacion|caso|beneficio|exencion|reconocimiento|derecho)\b|"
    r"\b(?:mi|nuestr[ao]s?)\s+(?:solicitud|peticion|tramite|reclamacion|"
    r"inscripcion|matricula|postulacion|caso)\s+"
    r"(?:es\s+(?:admisible|procedente|viable|valid[ao])|procede|prospera|"
    r"cumple|se\s+(?:admite|acepta|aprueba))\b"
)
_ATTRIBUTED_VERB_RE = re.compile(
    r"\b(?:segun|contenido|texto|transcrib\w*|describe|describio|describia|"
    r"dice|decia|establece|establecio|establecia|fija|fijo|fijado|"
    r"preve|preveia|senala|senalo|senalaba|indicaba|indica|indico|"
    r"consta|constaba|dispone|disponia|dispuesto|definio|definido)\b"
)


def _legal_application_language(text):
    """Broad legal-effect cues for copy-only requests (where any rule/right demand matters)."""
    return bool(re.search(
        r"\b(?:vigencia|vigentes?|vigor|aplic\w*|derog\w*|rige[n]?|regia[n]?|rigio|rigieron|"
        r"regir\w*|regul(?:a[n]?|aba[n]?|o|aron|ara[n]?|aria[n]?)|"
        r"obligatori\w*|exigib\w*|puedo|podemos|debo|debemos|"
        r"corresponde|derechos?|suspendid[ao]s?|suspension|"
        r"sustituid[ao]s?|reemplazad[ao]s?|subrogad[ao]s?|revocad[ao]s?|abrogad[ao]s?|"
        r"anulad[ao]s?|inexequib\w*|sin\s+vigencia|"
        r"matricularme|inscribirme|presentarme|acogerme|postularme|graduarme|beneficiarme)\b|"
        r"\bpara\s+mi\s+caso\b|\ba\s+la\s+fecha\b|\bal\s+amparo\b|"
        r"\bproximo\s+(?:semestre|periodo|ano|ciclo)\b|"
        r"\b(?:sigue|continua|esta|se\s+mantiene|permanece)\s+en\s+pie\b|"
        r"\bse\s+(?:puede|podra|podria)\s+(?:exigir|aplicar|cobrar|imponer|requerir|"
        r"invocar|reclamar)\b|"
        r"\bse\s+(?:me|nos)\s+(?:permite|puede|exige|aplica|otorga|concede|autoriza)\b|"
        r"\b(?:me|nos)\s+(?:cubre[n]?|ampara[n]?|beneficia[n]?|permite[n]?|obliga[n]?|"
        r"exige[n]?|habilita[n]?|impide[n]?|cobija[n]?|alcanza[n]?|exime[n]?|exonera[n]?)\b|"
        r"\b(?:efectos?|validez|fuerza|eficacia)\s+"
        r"(?:juridic\w*|normativ\w*|legal\w*|vinculante|ejecutori\w*)\b|"
        r"\bperd(?:io|ieron|era|eria|ido)\s+(?:su\s+)?(?:vigencia|validez|fuerza|eficacia)\b|"
        r"\b(?:surt\w*|produc\w*|tiene|conserva|mantiene|preserva|goza\s+de|sin)\s+"
        r"(?:su\s+|plena\s+)?(?:efectos?|eficacia|validez)\b|"
        r"\b(?:(?:aun|todavia)\s+)?(?:sigue|continua)\s+(?:siendo\s+)?valid[ao]\b|"
        r"\b(?:aun|todavia)\s+(?:es|esta|resulta)\s+valid[ao]\b|"
        r"\bdeclarad[ao]s?\s+nul[ao]s?\b|"
        rf"{_PERSONAL_APPLICATION_RE}|"
        r"\b(?:norma|regla|disposicion|acuerdo|resolucion|decreto|ley|circular|"
        r"estatuto|reglamento)\b[^.;!?¿,]{0,100}\b(?:valid[ao]|(?:ya\s+)?caduc\w*)\b|"
        r"\b(?:validez|nulidad)\b[^.;!?]{0,100}\b(?:norma|regla|disposicion|"
        r"acuerdo|resolucion|decreto|ley|circular|estatuto|reglamento)\b",
        text))


_FISCAL_VIGENCIA_RE = re.compile(
    r"\b(?:vigencia\s+(?:fiscal|presupuestal|actual\s+del\s+presupuesto|(?:19|20)\d{2})|"
    r"proxima\s+vigencia|vigencias\s+futuras)\b"
)
_VALIDITY_CLAUSE_TEXT_RE = re.compile(
    r"\b(?:clausula|articulo|disposicion|paragrafo|aparte|texto)\s+"
    r"(?:de|sobre)\s+(?:la\s+)?(?:entrada\s+en\s+)?vigencia(?:\s+y\s+derogatorias?)?\b"
)
_QUOTE_CLAUSE_REQUEST_RE = re.compile(
    r"\b(?:transcrib\w*|copi[ae]\w*\s+(?:literal|textual)\w*|"
    r"copia\s+literal|cita\s+literal|texto\s+(?:literal|exacto)|"
    r"(?:cual\s+es\s+el\s+)?texto\s+de\s+(?:la\s+clausula|el\s+articulo|la\s+disposicion)|"
    r"que\s+(?:dice|decia|establece|senala|dispone|contiene|indica)"
    r"(?:\s+textualmente|\s+literalmente)?\s+"
    r"(?:la\s+clausula|el\s+articulo|la\s+disposicion|el\s+paragrafo|el\s+texto))\b"
)
_NORM_SUBJECT = (
    r"(?:norma|regla|disposicion|acuerdo|resolucion|decreto|ley|circular|"
    r"estatuto|reglamento|articulo|paragrafo|numeral|requisito)"
)
_NORM_STATUS_CHANGE = (
    r"(?:anulad[ao]s?|revocad[ao]s?|sustituid[ao]s?|reemplazad[ao]s?|subrogad[ao]s?|"
    r"abrogad[ao]s?|suspendid[ao]s?|invalidad[ao]s?)"
)
_NORM_STATUS_VERB = (
    r"(?:(?:se\s+)?(?:anul(?:o|aron|a|an)|revoc(?:o|aron|a|an)|"
    r"sustituy(?:o|eron|e|en)|reemplaz(?:o|aron|a|an)|"
    r"subrog(?:o|aron|a|an)|abrog(?:o|aron|a|an)|"
    r"suspend(?:io|ieron|e|en)|invalid(?:o|aron|a|an)|"
    r"dej(?:o|aron)\s+sin\s+(?:efecto|efectos|vigencia|validez))|"
    r"(?:ha|han)\s+(?:anulad|revocad|sustituid|reemplazad|subrogad|abrogad|"
    r"suspendid|invalidad)o)"
)
_EXCLUDED_VALIDITY_RE = re.compile(
    r"\b(?:no\s+(?:(?:pido|solicito|requiero)\s+)?certificar\s+"
    r"(?:(?:la|su)\s+)?|sin\s+certificacion\s+de\s+(?:la\s+)?)"
    r"vigencia\b(?:\s+(?:actual|hoy))?"
)
_NORM_ACT = (
    r"(?:acuerdos?|resolucion(?:es)?|decretos?|ley(?:es)?|"
    r"circular(?:es)?|estatutos?|reglamentos?)"
)
_NORM_MOD = (
    r"(?:superior(?:es)?|academic[ao]s?|rectoral(?:es)?|administrativ[ao]s?|"
    r"nacional(?:es)?|general(?:es)?|estudiantil(?:es)?|profesoral(?:es)?|"
    r"docente(?:s)?|financiero(?:s)?)"
)
_NORM_PROVISION = (
    r"(?:articulos?|paragrafos?|numerales?|literales?|incisos?)\s+"
    r"(?:\d+|unic[oa]|primer[oa]s?|segund[oa]s?|tercer[oa]s?|cuart[oa]s?|"
    r"quint[oa]s?|sext[oa]s?|septim[oa]s?|octav[oa]s?|noven[oa]s?|decim[oa]s?)"
)
_NAMED_NORM_RE = re.compile(
    rf"(?P<det>\b(?:que|cual(?:es)?|algun[oa]?s?|ningun[oa]?|cualquier)\s+)?"
    rf"\b{_NORM_ACT}\s+(?:{_NORM_MOD}\s+)*"
    rf"(?:(?:n[°ºo.]?\s*)?\d+\b|del?\s+(?:19|20)\d{{2}}\b)"
    rf"|\b{_NORM_PROVISION}\b[^.;!?]{{0,100}}\b{_NORM_ACT}\b"
    rf"|\b{_NORM_ACT}\b[^.;!?]{{0,100}}\b{_NORM_PROVISION}\b"
)
# Excluir solo los usos nominales. «Cuál de las dos prima» sigue siendo
# una pregunta de prevalencia aunque no haya un sujeto normativo contiguo.
_NOMINAL_PRIMA_RE = re.compile(
    r"\b(?:(?:la|su|materia)\s+prima|"
    r"prima\s+(?:tecnica|de\s+(?:servicios|navidad|vacaciones)))\b"
)
_NORM_CONFLICT_RE = re.compile(
    r"\b(?:prevalec\w*|prelacion|contradic\w*|antinomia\w*|"
    r"prima|se\s+impone(?:\s+sobre)?|tiene\s+prioridad\s+sobre)\b|"
    rf"\b(?:cual(?:\s+de\s+(?:las|los)\s+dos)?|{_NORM_SUBJECT})\s+(?:tiene\s+prioridad|"
    r"(?:se\s+)?debe\s+preferir(?:se)?)\b|"
    r"\bsi\s+(?:son|resultan|fueran)\s+incompatib\w*\b|"
    r"\bincompatib\w*\s+(?:entre\s+(?:(?:dos|amb[ao]s|est[ao]s|dich[ao]s|los|las|el|la)\s+)?"
    rf"(?:normas?|reglas?|disposiciones|{_NORM_ACT})|"
    rf"con\s+(?:(?:el|la|otr[ao])\s+)?(?:norma|regla|disposicion|{_NORM_ACT}))\b|"
    rf"\b(?:normas?|reglas?|disposiciones|{_NORM_ACT})"
    r"(?:\s+(?:[a-z]+\s+){0,2}\d+(?:\s+de\s+\d{4})?)?"
    r"\s+(?:(?:es|son|resulta[n]?|parece[n]?)\s+)?incompatib\w*\b"
)
_NORM_DESCRIPTION_EFFECT_RE = re.compile(
    r"\b(?:vigencia|vigentes?|vigor|derog\w*|abrog\w*|subrog\w*|inexequib\w*|"
    r"rige[n]?|regia[n]?|rigio|rigieron|regir\w*|"
    r"sin\s+(?:vigencia|validez|efecto|efectos|fuerza)|"
    r"puedo|podemos|podria|podriamos|debo|debemos|deberia|deberiamos|(?:tengo|tenemos)\s+que|"
    r"matricularme|inscribirme|presentarme|acogerme|postularme|graduarme|beneficiarme)\b|"
    r"\b(?:para|en|a)\s+mi\s+(?:caso|solicitud|reclamacion|situacion)\b|"
    r"\b(?:mis?|nuestr[ao]s?)\s+(?:[a-z]{2,20}\s+){1,3}"
    r"(?:(?:tiene|tendria|puede|podria|debe|cumple)n?|(?:es|son)\s+elegibles?|"
    r"les?\s+(?:aplica|corresponde|asiste)n?)\b|"
    r"\btienen?\s+derecho\s+al?\b|"
    r"\ba\s+la\s+fecha\b|\bal\s+dia\s+de\s+hoy\b|\bal\s+amparo\b|"
    r"\b(?:tengo|tenemos|me\s+asiste|nos\s+asiste)\s+derechos?\b|"
    r"\b(?:este|proximo)\s+(?:semestre|periodo|ano|ciclo)\b|"
    r"\b(?:sigue[n]?|continua[n]?|esta[n]?|se\s+mantiene[n]?|permanece[n]?)\s+en\s+pie\b|"
    r"\b(?:sigue[n]?|continua[n]?)\s+(?:aplicando\w*|rigiendo|surtiendo\s+efectos|"
    r"siendo\s+(?:valid[ao]s?|obligatori[ao]s?|exigibles?|vinculantes?))\b|"
    r"\bsi\s+(?:(?:ya\s+)?(?:fue|fueron|ha\s+sido|han\s+sido)\s+)"
    rf"{_NORM_STATUS_CHANGE}\b|"
    r"\bdej[o]\s+de\s+(?:regir|aplicar\w*|estar\s+vigente|tener\s+efectos?)\b|"
    r"\bse\s+(?:puede|podra|podria)\s+(?:exigir|aplicar|cobrar|imponer|requerir|"
    r"invocar|reclamar)\b|"
    r"\bse\s+(?:me|nos)\s+(?:permite|puede|exige|aplica|otorga|concede|autoriza)\b|"
    r"\b(?:me|nos)\s+(?:corresponde|aplica[n]?|cubre[n]?|ampara[n]?|beneficia[n]?|"
    r"permite[n]?|obliga[n]?|exige[n]?|habilita[n]?|impide[n]?|cobija[n]?|alcanza[n]?|"
    r"toca|exime[n]?|exonera[n]?)\b|"
    rf"{_PERSONAL_APPLICATION_RE}|"
    r"\b(?:efectos?|validez|fuerza|eficacia)\s+"
    r"(?:juridic\w*|normativ\w*|legal\w*|vinculante|ejecutori\w*|obligatoria)\b|"
    r"\bperd(?:io|ieron|era|eria|ido)\s+(?:su\s+)?(?:vigencia|validez|fuerza|eficacia)\b|"
    r"\b(?:surt\w*|produc\w*|tiene|conserva|mantiene|preserva|goza\s+de|"
    r"quedo\s+sin|ha\s+quedado\s+sin)\s+(?:su\s+|plena\s+)?(?:efectos?|eficacia|validez)\b|"
    r"\b(?:(?:aun|todavia)\s+)?(?:sigue|continua)\s+(?:siendo\s+)?(?:valid[ao]|eficaz|eficaces)\b|"
    r"\b(?:(?:aun|todavia)\s+(?:es|son|estan?|resultan?)|"
    r"(?:es|son|estan?|resultan?)\s+(?:aun|todavia))\s+"
    r"(?:valid[ao]s?|eficaz|eficaces|obligatori[ao]s?|exigibles?|vinculantes?)\b|"
    r"\bdeclarad[ao]s?\s+nul[ao]s?\b|"
    r"\b(?:de\s+obligad[oa]\s+cumplimiento|de\s+obligatori[oa]\s+cumplimiento|"
    r"cumplimiento\s+obligatori[oa])\b|"
    rf"\b{_NORM_SUBJECT}\b[^.;!?¿,]{{0,90}}\b(?:valid[ao]|(?:ya\s+)?caduc\w*|"
    rf"(?:fue|ha\s+sido|esta|quedo|ha\s+quedado|resulto)\s+{_NORM_STATUS_CHANGE}|"
    rf"{_NORM_STATUS_VERB}|"
    r"(?:ha\s+sido\s+(?:modificad[ao]|reformad[ao])|"
    r"(?:fue|ha\s+sido)\s+(?:modificad[ao]|reformad[ao])\s+"
    r"(?:posteriormente|despues|luego|por\s+otr[ao])))\b|"
    rf"\b(?:(?:fue|ha\s+sido|esta|quedo|ha\s+quedado|resulto)\s+{_NORM_STATUS_CHANGE}|"
    rf"{_NORM_STATUS_VERB})[^.;!?¿,]{{0,80}}\b{_NORM_SUBJECT}\b|"
    rf"\b(?:validez|nulidad|suspension)\b[^.;!?]{{0,80}}\b{_NORM_SUBJECT}\b|"
    rf"\b(?:{_SCOPE_DECISION})\s+(?:si\b|cual\b|que\s+norma\b|mi\b|nuestr[ao]\b|"
    r"la\s+(?:vigencia|aplicacion|validez)\b)"
)
_UNATTRIBUTED_PRESENT_RULE_RE = re.compile(
    r"\b(?:(?:es|son|resulta[n]?)\s+(?:obligatori[ao]s?|exigibles?|vinculantes?|"
    r"de\s+obligad[oa]\s+cumplimiento)|"
    r"aplica[n]?\s+(?:a\s+(?:mi|nuestr[ao]|una?|el|la|los|las)|para\s+(?:mi|el|la|los|las)))\b"
)


def _named_normative_reference(text):
    """Identifica una norma o disposición nombrada, no una pregunta abierta sobre cuál norma hay."""
    return any(not match.group("det") for match in _NAMED_NORM_RE.finditer(text))


def _has_norm_validity_or_conflict(raw_scope, *, attributed: bool):
    cleaned = _FISCAL_VIGENCIA_RE.sub(
        "periodo presupuestal",
        _EXCLUDED_VALIDITY_RE.sub("", raw_scope),
    )
    if _QUOTE_CLAUSE_REQUEST_RE.search(cleaned):
        cleaned = _VALIDITY_CLAUSE_TEXT_RE.sub("clausula consultada", cleaned)
    scope = _application_request_text(cleaned)
    conflict_scope = _NOMINAL_PRIMA_RE.sub("concepto", scope)
    if _NORM_DESCRIPTION_EFFECT_RE.search(scope) or _NORM_CONFLICT_RE.search(conflict_scope):
        return True
    return (not attributed) and bool(_UNATTRIBUTED_PRESENT_RULE_RE.search(scope))


_LIST_ITEM_START_RE = re.compile(
    r"^\s*(?:\d{1,3}[.)]|[a-z][.)]|[-•*]|"
    r"(?:primer[oa]|segund[oa]|tercer[oa]|cuart[oa]|quint[oa])\b)",
    re.I,
)
_INLINE_LIST_BREAK_RE = re.compile(
    r"[.?!;]\s+(?:\d{1,2}[.)]|[a-z][.)])\s+",
    re.I,
)
_STARTED_INLINE_ITEM_RE = re.compile(
    r"^\s*(?:(?:\d{1,2}(?P<dn>[.)])\s+\S.*?\s+\d{1,2}(?P=dn)\s+\S)|"
    r"(?:[a-z](?P<dl>[.)])\s+\S.*?\s+[a-z](?P=dl)\s+\S))",
    re.I,
)
# Only explicit normative back-references (never bare «en el» / «en él» / «en ella»).
_EXPLICIT_NORM_BACKREF_RE = re.compile(
    r"\b(?:en|de|segun|conforme\s+a|bajo)\s+"
    r"(?:dich[ao]s?|es[ao]s?|est[ao]s?|l[ao]s?\s+mism[ao]s?)\s+"
    rf"(?:normas?|reglas?|disposiciones?|{_NORM_ACT})\b|"
    r"\ben\s+su\s+(?:articulo|paragrafo|numeral|literal|inciso|texto)\b"
)
_DISTRIBUTIVE_BACKREF_RE = re.compile(r"\ben\s+cada\s+un[ao]\b")
_DISTRIBUTIVE_FORWARD_RE = re.compile(
    r"\b(?:de\s+cada\s+un[ao]|para\s+cada\s+un[ao]|en\s+cada\s+caso|de\s+amb[ao]s)\b"
)
# «De cada una» puede referirse solo a las normas de la segunda oración.
# La primera también debe aportar los dos términos de la comparación.
_PAIRED_QUESTION_RE = re.compile(
    r"\b(?:y|e|o)\s+(?:cual(?:es)?|cuant[oa]s?|quien(?:es)?|(?:el|la|los|las)\s+del?)\b|"
    r"\b(?:amb[ao]s|respectivamente|cada\s+un[ao])\b"
)
_CONTINUATION_LINK_RE = re.compile(
    r"\b(?:tambien|ademas|asimismo|igualmente|para\s+ello|al\s+respecto|"
    r"para\s+(?:esa|dicha|esta)\s+comparacion)\b"
)
_TOPIC_SWITCH_RE = re.compile(
    r"\b(?:por\s+separado|por\s+otra\s+parte|por\s+otro\s+lado|"
    r"(?:en|sobre)\s+otr[ao]\s+(?:solicitud|asunto|tema)|aparte|cambiando\s+de\s+tema|"
    r"(?:asunto|tema|consulta|solicitud)\s+(?:distint[ao]|independiente))\b|"
    r"\b(?:tambien|ademas|asimismo|igualmente)\s+"
    r"(?:solicito|pido|requiero|pregunto|consulto)\b"
)
_PLURAL_NORM_RE = re.compile(
    r"\b(?:acuerdos|resoluciones|decretos|leyes|circulares|estatutos|reglamentos)\b"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.?!])\s+")
_TOPIC_STOPWORDS = frozenset(
    {
        "para", "como", "cual", "cuales", "sobre", "desde", "hasta", "entre",
        "indicar", "informar", "precisar", "senalar", "explicar", "describir",
        "determinar", "indiquen", "informen", "precisen", "senalen", "expliquen",
        "establecer", "identificar", "consultar", "solicitar", "conocer",
        "tiene", "tienen", "este", "esta", "estos", "estas", "esos", "esas",
        "dicho", "dicha", "dichos", "dichas", "cada", "todo", "toda", "todos",
        "todas", "segun", "mediante", "respecto", "acerca", "cuando", "donde",
        "quien", "quienes", "cuanto", "cuanta", "cuantos", "cuantas",
    }
)


def _has_aligned_original_petition(request):
    context = request.get("context") or {}
    document = context.get("document_context") or {}
    req_id = request.get("id")
    return bool(
        req_id
        and context.get("origin") == "same_petition"
        and not context.get("truncated")
        and context.get("target_request_id") == req_id
        and document.get("origin") == "original_petition"
        and document.get("original_fully_retained")
        and not document.get("truncated")
        and not document.get("unverified_request_reference_count")
        and not document.get("omitted_ranges")
        and any(
            isinstance(ref, dict)
            and ref.get("request_id") == req_id
            and type(ref.get("page")) is int
            and type(ref.get("line_start")) is int
            and type(ref.get("line_end")) is int
            for ref in document.get("question_ranges") or []
        )
    )


def _own_original_quotes(request):
    """Literal original quotes attached to this request and its parent ancestors."""
    parts = []
    for ref in request.get("source_refs") or []:
        if isinstance(ref, dict) and isinstance(ref.get("quote"), str) and ref["quote"].strip():
            parts.append(_plain(ref["quote"]))
    context = request.get("context") or {}
    for ancestor in context.get("ancestors") or []:
        if not isinstance(ancestor, dict):
            continue
        for ref in ancestor.get("source_refs") or []:
            if isinstance(ref, dict) and isinstance(ref.get("quote"), str) and ref["quote"].strip():
                parts.append(_plain(ref["quote"]))
    return ". ".join(parts)


def _linked_original_clause_parts(request):
    """Return (full_clause, own_text) for THIS split sub-request in the same compact paragraph.

    Only uses aligned, non-truncated original lines: the request's own verified
    range plus preceding lines that overlap its first line (wrapped-sentence split)
    or immediately precede an explicit normative back-reference in the same
    paragraph. Never pulls in later siblings, separate list items, bare pronouns
    like «en el»/«en él», or multi-paragraph spans.
    """
    if not _has_aligned_original_petition(request):
        return "", ""
    req_id = request["id"]
    document = request["context"]["document_context"]
    ranges = [
        ref for ref in document.get("question_ranges") or []
        if isinstance(ref, dict)
        and type(ref.get("page")) is int
        and type(ref.get("line_start")) is int
        and type(ref.get("line_end")) is int
        and 1 <= ref["line_start"] <= ref["line_end"]
    ]
    own_ranges = [ref for ref in ranges if ref.get("request_id") == req_id]
    pages = {ref["page"] for ref in own_ranges}
    if len(pages) != 1:
        return "", ""
    page = next(iter(pages))
    page_lines: dict[int, str] = {}
    for excerpt in document.get("excerpts") or []:
        if not isinstance(excerpt, dict) or excerpt.get("page") != page:
            continue
        start = excerpt.get("line_start")
        quote = excerpt.get("quote")
        if type(start) is not int or not isinstance(quote, str):
            continue
        for offset, line in enumerate(quote.splitlines()):
            page_lines[start + offset] = line
    own_start = min(ref["line_start"] for ref in own_ranges)
    own_end = max(ref["line_end"] for ref in own_ranges)
    if any(num not in page_lines for num in range(own_start, own_end + 1)):
        return "", ""
    # Verificar que source_refs coincida literalmente con las líneas conservadas
    # del original; si el rango fue alterado o desalineado, fallar en cerrado.
    own_source_refs = request.get("source_refs") or []
    if not own_source_refs:
        return "", ""
    for ref in own_source_refs:
        if not isinstance(ref, dict) or ref.get("page") != page:
            return "", ""
        ls, le, q = ref.get("line_start"), ref.get("line_end"), ref.get("quote")
        if type(ls) is not int or type(le) is not int or not isinstance(q, str):
            return "", ""
        if any(num not in page_lines for num in range(ls, le + 1)):
            return "", ""
        if q.splitlines() != [page_lines[num] for num in range(ls, le + 1)]:
            return "", ""
    own_raw_lines = [page_lines[num] for num in range(own_start, own_end + 1)]
    own_text = _plain(" ".join(own_raw_lines))
    has_explicit_backref = bool(_EXPLICIT_NORM_BACKREF_RE.search(own_text))
    has_distributive_backref = bool(_DISTRIBUTIVE_BACKREF_RE.search(own_text))
    own_is_item = bool(_LIST_ITEM_START_RE.match(page_lines[own_start]))
    block_start = own_start
    block_end = own_end
    changed = True
    while changed and (block_end - block_start + 1) <= 8:
        changed = False
        for ref in ranges:
            if ref.get("request_id") == req_id or ref["page"] != page:
                continue
            overlaps_start = ref["line_start"] <= block_start <= ref["line_end"]
            overlaps_end = ref["line_start"] <= block_end <= ref["line_end"]
            anaphoric_prev = False
            if (
                block_start == own_start
                and not own_is_item
                and ref["line_end"] + 1 == block_start
                and (has_explicit_backref or has_distributive_backref)
            ):
                if has_explicit_backref:
                    anaphoric_prev = True
                elif all(n in page_lines for n in range(ref["line_start"], ref["line_end"] + 1)):
                    prev_plain = _plain(
                        " ".join(
                            page_lines[n]
                            for n in range(ref["line_start"], ref["line_end"] + 1)
                        )
                    )
                    anaphoric_prev = bool(_PLURAL_NORM_RE.search(prev_plain))
            if (overlaps_start or anaphoric_prev) and ref["line_start"] < block_start:
                block_start = ref["line_start"]
                changed = True
            if overlaps_end and not own_is_item and ref["line_end"] > block_end:
                block_end = ref["line_end"]
                changed = True
    if (block_end - block_start + 1) > 8:
        return "", own_text
    lines = []
    for num in range(block_start, block_end + 1):
        line = page_lines.get(num)
        if line is None or not line.strip():
            return "", own_text
        if num > block_start and _LIST_ITEM_START_RE.match(line):
            return "", own_text
        lines.append(line)
    joined = " ".join(lines)
    if _INLINE_LIST_BREAK_RE.search(joined) or (
        _LIST_ITEM_START_RE.match(joined) and _STARTED_INLINE_ITEM_RE.search(joined)
    ):
        return "", own_text
    return _plain(joined), own_text


def _linked_original_clause(request):
    return _linked_original_clause_parts(request)[0]


def _topic_tokens(text):
    return {
        tok for tok in re.findall(r"[a-z0-9]{4,}", text)
        if tok not in _TOPIC_STOPWORDS
    }


def _sentence_inherits_named_norm(clause, own_text, request_text):
    """Require a direct reference, a back-reference or a linked two-part comparison."""
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(clause) if s.strip()]
    if not sentences:
        return False
    if len(sentences) == 1:
        return _named_normative_reference(sentences[0])

    # Restrict target candidates to sentences present in this request's own lines.
    candidate_indexes = [
        idx for idx, sent in enumerate(sentences)
        if sent in own_text or own_text in sent or (len(sent) >= 12 and sent[-12:] in own_text)
    ]
    if not candidate_indexes:
        candidate_indexes = [len(sentences) - 1]
    if len(candidate_indexes) == 1:
        target_indexes = candidate_indexes
    else:
        req_tokens = _topic_tokens(request_text)
        if not req_tokens:
            return False
        scored = []
        for idx in candidate_indexes:
            sent_tokens = _topic_tokens(sentences[idx])
            overlap = len(req_tokens & sent_tokens)
            score = (2.0 * overlap) / (len(req_tokens) + len(sent_tokens)) if sent_tokens else 0.0
            scored.append((score, overlap, idx))
        best_score = max(item[0] for item in scored)
        if best_score <= 0:
            return False
        target_indexes = [idx for score, _, idx in scored if score == best_score]

    for idx in target_indexes:
        sent = sentences[idx]
        if _named_normative_reference(sent):
            continue
        if idx > 0 and _named_normative_reference(sentences[idx - 1]):
            if _EXPLICIT_NORM_BACKREF_RE.search(sent):
                continue
            if _DISTRIBUTIVE_BACKREF_RE.search(sent) and _PLURAL_NORM_RE.search(sentences[idx - 1]):
                continue
        if idx + 1 == len(sentences) or not _PAIRED_QUESTION_RE.search(sent):
            return False
        following = sentences[idx + 1]
        if (
            following.endswith("?")
            or _TOPIC_SWITCH_RE.search(following)
            or not _named_normative_reference(following)
            or not _PLURAL_NORM_RE.search(following)
            or not _DISTRIBUTIVE_FORWARD_RE.search(following)
        ):
            return False
        if not (
            _CONTINUATION_LINK_RE.search(following)
            or _topic_tokens(sent) & _topic_tokens(following)
        ):
            return False
    return True


def _normative_description_only(request):
    """An attributed norm can explain its text, not silently establish applicable law."""
    if _requires_more_than_attribution(request):
        return False
    text = _plain(request.get("description") or request.get("title") or "")
    context = request.get("context") or {}
    document = context.get("document_context") or {}
    parent = ". ".join(_plain(a.get("description", "")) for a in context.get("ancestors", []))
    shared_parts = []
    if (document and not context.get("truncated") and not document.get("truncated")
            and not document.get("omitted_ranges")):
        try:
            shared_parts = [_plain(". ".join(_scope_quotes(document)))]
        except (KeyError, TypeError, AttributeError):
            shared_parts = None
    raw_scope = ". ".join(part for part in (text, *(shared_parts or ()), parent) if part)
    attributed = bool(_ATTRIBUTED_VERB_RE.search(text))
    if _has_norm_validity_or_conflict(raw_scope, attributed=attributed):
        return False
    # Always inspect the request's own original quotes and linked original
    # paragraph BEFORE any early return so a summarized description cannot hide
    # a validity, repeal, personal-application, or conflict demand.
    own_quotes = _own_original_quotes(request)
    clause, own_text = _linked_original_clause_parts(request)
    for original_part in (own_quotes, own_text, clause):
        if not original_part:
            continue
        orig_attributed = bool(_ATTRIBUTED_VERB_RE.search(original_part))
        if _has_norm_validity_or_conflict(original_part, attributed=orig_attributed):
            return False
    if attributed:
        return True
    # A question that explicitly names a norm/article and asks only about its
    # content (without legal effect, conflict resolution, or case-decision
    # language in the question, parent, or shared petition scope) is descriptive.
    if (_named_normative_reference(text)
            and not context.get("truncated") and not document.get("truncated")
            and not document.get("omitted_ranges")
            and shared_parts is not None):
        return True
    # Some writers specify once that every question asks about a document's
    # contents, or split one prose question into sub-requests sharing a named
    # norm. Only inherit that scope from an aligned, complete original.
    if not _has_aligned_original_petition(request):
        return False
    if clause and _sentence_inherits_named_norm(clause, own_text, text):
        return True
    if parent and _named_normative_reference(parent):
        return True
    try:
        shared = _plain(". ".join(_scope_quotes(document)))
    except (KeyError, TypeError, AttributeError):
        return False
    # A preamble can assign a different purpose to an individual numbered
    # point. Those clauses cannot establish common scope for every question.
    common = ". ".join(clause for clause in re.split(r"[.!?;]+", shared)
                       if not re.search(r"\b(?:punto|numeral|apartado|inciso)\b", clause))
    documentary = re.search(
        r"\b(?:consulta|peticion|consulto|conocer|explicar|describir)\b[^.;]{0,70}"
        r"(?:\b(?:contenido|texto)\s+(?:de|del)\b|"
        r"\b(?:descrit[ao]s?|publicad[ao]s?|previst[ao]s?|consignad[ao]s?)\s+en\b)", common)
    if not documentary:
        return False
    # A separate positive mandate in the request, common scope or a parent
    # always prevails. Remove only the actual exclusion, never the whole clause.
    scope = _EXCLUDED_VALIDITY_RE.sub("", ". ".join([text, shared, parent]))
    return (not _legal_application_language(scope)
            and not re.search(r"\b(?:prevalec\w*|prelacion|comparar|compare[n]?|"
                              r"contradiccion\w*|incompatib\w*)\b", scope)
            and not re.search(rf"\b{_SCOPE_DECISION}\b", _application_request_text(scope)))


def validated_coverage(selection, request, supports):
    """Solo admite pasajes literales de respaldos que pasaron los filtros de ámbito."""
    requirement_checks = validate_requirement_checks(request, selection)
    coverage = [item.model_dump() for item in selection.coverage]
    index = {s["chunk_id"]: s for s in supports}
    if selection.coverage_complete and (not coverage or not index):
        raise DomainError("La cobertura completa necesita afirmaciones y pasajes seleccionados.")
    source_uses = {}
    source_applications = {}
    for item in coverage:
        if any(not item[key].strip() for key in ("aspect", "claim", "explanation")):
            raise DomainError("Cada afirmación necesita explicar su alcance y respaldo.")
        if not item["citations"]:
            raise DomainError("Una afirmación respaldada necesita al menos un pasaje literal.")
        for citation in item["citations"]:
            source = index.get(citation["chunk_id"])
            quote = _literal(citation["quote"])
            if not source:
                raise DomainError(
                    "La evaluación citó un fragmento que no incluyó "
                    "entre los soportes seleccionados.")
            if not quote or quote not in _literal(source["quote"]):
                raise DomainError(
                    "La cobertura no coincide literalmente con un pasaje seleccionado.")
            if source.get("category") == "historical_petition":
                raise DomainError("Una petición anterior no acredita una respuesta ni sus hechos.")
            role = source["role"]
            use = item["use"]
            if (source.get("category") in {"national_norm", "institutional_norm"}
                    and use in {"verified_fact", "official_status"}):
                raise DomainError(
                    "Una norma no acredita un hecho ni un estado oficial del expediente.")
            if use not in coverage_uses(source, role):
                raise DomainError("El respaldo no permite el uso declarado en la cobertura.")
            source_uses.setdefault(source["source_id"], set()).add(use)
            source_applications.setdefault(source["source_id"], set()).add(
                item["application"]["status"])
    intent = classify_request_intent(request)
    scoped_intent = classify_request_intent({"description": _application_request_text(
        _plain(request.get("description") or request.get("title") or ""))})
    copy_scope = request
    if intent["intents"] == ["document_delivery"]:
        # 'Envíeme hoy una copia' sets a delivery time, not current legal effect.
        # Other signals (vigente, para mi caso, versión oficial...) remain intact.
        copy_scope = {**request, "description": re.sub(
            r"\bhoy\b", "", _plain(request.get("description") or request.get("title") or ""))}
    return {
        "policy_version": POLICY_VERSION,
        "coverage_complete": selection.coverage_complete,
        "coverage": coverage,
        "uncertainties": validated_uncertainties(
            selection, request, coverage, supports, requirement_checks),
        "request_requirements": request.get("request_requirements", []),
        "requirement_checks": requirement_checks,
        # Indexes refer to this list. Local safeguards may append a gap without
        # moving any model row. Operational checks are normalized separately.
        "evaluated_gaps": [item.model_dump() for item in selection.missing],
        "source_uses": {sid: sorted(uses) for sid, uses in source_uses.items()},
        "source_applications": {sid: sorted(states) for sid, states in source_applications.items()},
        "document_states": document_delivery_states(request, supports),
        "attribution_only_allowed": not _requires_more_than_attribution(request),
        "normative_description_only": _normative_description_only(request),
        "copy_without_current_application": (
            intent["document_delivery_requested"]
            and not (intent["future_action_requested"] or scoped_intent["future_action_requested"])
            and not (intent["certification_requested"] or scoped_intent["certification_requested"])
            and not _requests_current_application(copy_scope)),
        "copy_without_legal_application": _copy_without_legal_application(request),
        "assessment_kind": "model_coverage_with_literal_checks",
    }


def metadata_check_required(source, coverage, reason):
    """No necesita expedición oficial para explicar contenido atribuido y localizado."""
    if reason not in {"provenance", "issued_version", "validity"}:
        return True
    uses = coverage.get("source_uses", {}).get(source["source_id"], [])
    # Una fuente contextual no usada por ninguna afirmación no impone condiciones
    # a las afirmaciones que están cubiertas por otros archivos seleccionados.
    if not uses:
        return not coverage.get("coverage_complete")
    state = coverage.get("document_states", {}).get(source["source_id"], {})
    if (reason in {"provenance", "issued_version"}
            and coverage.get("copy_without_current_application")
            and state.get("availability") == "identified_copy"
            and state.get("authentication_requested") is False
            and set(uses) <= {"attributed_content", "document_delivery"}):
        # Only metadata_only gaps reach this waiver. A concrete defect, missing
        # annex, requested signed version or historical dispatch remains evidence.
        return False
    if (reason == "validity"
            and source.get("category") in {"national_norm", "institutional_norm"}
            and state.get("availability") == "identified_copy"
            and coverage.get("copy_without_legal_application")
            and set(uses) <= {"attributed_content", "document_delivery"}):
        # Authentication can be supported/unresolved without asserting legal
        # application. Its specific uncertainty and provenance checks stay open.
        return False
    if (reason == "validity"
            and set(coverage.get("source_applications", {}).get(source["source_id"], []))
            & {"supported", "unresolved"}):
        return True
    if (reason == "validity" and source.get("category") in {"national_norm", "institutional_norm"}
            and coverage.get("copy_without_current_application")
            and coverage.get("copy_without_legal_application", True)
            and set(uses) <= {"attributed_content", "document_delivery"}):
        return False
    if reason == "validity" and source.get("category") in {"national_norm", "institutional_norm"}:
        if not coverage.get("normative_description_only", False):
            return True
        apps = coverage.get("source_applications", {}).get(source["source_id"], [])
        if (
            coverage.get("attribution_only_allowed")
            and set(uses) <= {"attributed_content", "rule"}
            and (
                set(uses) == {"attributed_content"}
                or (
                    source.get("validity") not in {"repealed", "superseded"}
                    and bool(apps)
                    and set(apps) == {"not_requested"}
                )
            )
        ):
            return False
    return not coverage.get("attribution_only_allowed") or set(uses) != {"attributed_content"}


def classify_proposed_gaps(items, supports, coverage):
    """Separa SOLO avisos explícitamente derivados de metadatos; audita la decisión.

Un problema de identidad, contradicción, extracción o documento solicitado nunca
se descarta porque haya una cobertura afirmativa. La cobertura no anula brechas.
"""
    index = {s["source_id"]: s for s in supports}
    retained, observations = [], []
    for item in items:
        ids = item.get("linked_source_ids", [])
        reason = item.get("reason_code")
        metadata_only = item.get("basis") == "metadata_only"
        if (metadata_only and ids and all(sid in index for sid in ids)
                and all(not metadata_check_required(index[sid], coverage, reason) for sid in ids)):
            observations.append({
                "original": item,
                "decision": "non_blocking_metadata",
                "reason": (
                    "Se solicita la copia identificada, no determinar los efectos jurídicos "
                    "de la norma. La vigencia de catálogo no condiciona esa copia; "
                    "se conservan la autenticidad solicitada y los cotejos concretos."
                    if reason == "validity" and coverage.get("copy_without_legal_application")
                    else
                    "El archivo solicitado está identificado para preparar su copia. "
                    "Este estado de catálogo no impide ofrecer la copia disponible; "
                    "se conservan los cotejos concretos y la entrega pendiente, "
                    "sin acreditar autenticidad, certificación ni envío."
                    if any(coverage.get("document_states", {}).get(sid, {}).get(
                        "availability") == "identified_copy" for sid in ids)
                    else
                    "La consulta describe el contenido de la norma sin solicitar determinar "
                    "su vigencia o aplicación actual; este metadato de catálogo se conserva "
                    "como advertencia y no acredita vigencia, expedición ni autenticidad."
                    if (
                        reason == "validity"
                        and coverage.get("normative_description_only")
                        and any("rule" in coverage.get("source_uses", {}).get(sid, [])
                                for sid in ids)
                    )
                    else "La respuesta expone contenido atribuido; este metadato de catálogo "
                    "no identifica una afirmación sin respaldo ni acredita "
                    "expedición o autenticidad."
                ),
            })
        else:
            retained.append(item)
    return retained, observations
