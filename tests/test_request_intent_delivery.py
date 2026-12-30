"""El contexto de una copia no equivale a pedirla en este inciso."""

import unicodedata

import pytest

from pqrs_claro.request_intent import (
    classify_request_intent,
    delivery_request_text,
    fulfillment_actions,
)
from pqrs_claro.source_documents import (
    delivery_document_target,
    referenced_document,
    requested_document_number,
)
from pqrs_claro.source_sufficiency import document_delivery_states


@pytest.mark.parametrize("text", [
    "Ayer envié los documentos.",
    "Envié una copia del acta al comité.",
    unicodedata.normalize("NFD", "ENVIÉ el informe."),
    "Le adjunté una copia del acuerdo.",
    "Recibí copia del oficio. ¿Es válida?",
    "Necesito acceso a la plataforma.",
    "Restablezcan mi acceso al campus virtual.",
    "Solicito acceso a mi correo institucional.",
    "No tengo acceso a la cuenta de correo.",
    "¿Cuánto cuesta una copia del acta?",
    "Costo y plazo de envío de copias.",
    "Solicito el precio de una copia certificada.",
    "Requisitos para solicitar copias.",
    "Si solicito una copia del informe, ¿quién asume el costo?",
    "Según la guía, ¿qué copia acompaña la comunicación?",
    "En caso de silencio, ¿cuándo se deben entregar las copias?",
    "En otro inciso solicito copia simple. ¿Quién presidía la sesión?",
    "¿Puede un estudiante solicitar una copia por internet?",
    "No me envíe copia del acta, solo indique el precio.",
    "Entregué una copia de la factura y una copia del informe.",
    "Ya envie el contrato.",
    "Por favor, facilite el acceso al portal.",
    "Si apelo, ¿ante quién, con qué copia y en qué plazo lo hago?",
    "¿En qué oficina tramito las copias?",
    "El año pasado pedí que me remitieran la resolución y la recibí.",
    "Desisto de la solicitud de copias de las actas.",
    "No estoy solicitando copias del expediente.",
    "La copia es objeto del punto anterior. Solo pregunto quién firmó.",
    "Adjunto copia de mi identificación. Solicito actualizar el domicilio.",
    "Les remito copia del recibo que acredita el pago.",
    "Para completar mi solicitud, aporto una copia de la orden de pago.",
    "¿Adjuntaron a su anterior respuesta una copia del convenio?",
    "Solicito acceso al auditorio para la reunión de representantes.",
])
def test_no_delivery_action_or_target_for_a_mention(text):
    request = {"description": text, "title": "Solicitud de copia"}
    assert classify_request_intent(request)["intents"] == ["information"]
    assert delivery_request_text(request) == ""
    assert fulfillment_actions(request) == []
    assert delivery_document_target(request)["status"] == "not_requested"
    assert document_delivery_states(request, []) == {}
    assert request["description"] == text


@pytest.mark.parametrize("text", [
    "Envíe los documentos.",
    "Envie los documentos.",
    unicodedata.normalize("NFD", "ENVÍE el informe."),
    "Envíeme el acta por correo institucional.",
    "Copia de la resolución.",
    "Faciliten copia del oficio.",
    "Solicita acceso a los documentos públicos y archivos institucionales.",
    "Solicito acceso al expediente digital.",
    "Necesito acceso a los correos de 2015.",
    "Solicito copia del acuerdo e información sobre su costo.",
    "Sí pido una copia, ¿qué precio tiene?",
    "En otro inciso pido copia del acto. ¿Cuándo me la entregan?",
    "En el último apartado pido copia del certificado. ¿Cuándo recibiré el archivo?",
    "Si procede, solicito copias. ¿Cuándo llegan?",
    "Indique el precio y remita copia de la circular.",
    "¿Puede enviarme una copia de la resolución?",
    "¿Me podrían remitir el acta?",
    "Explique el procedimiento y adjunte una copia.",
    "Solicito copia de los mensajes de mi correo institucional.",
    "Envíe por la plataforma el oficio que solicité.",
    "Solicito acceso a la cuenta de cobro 62.",
    "Solicito acceso al correo del 12 de junio.",
    "Entregue el duplicado del recibo.",
    "Quisiera consultar el expediente.",
    "Le agradecería que me hiciera llegar la resolución.",
    "Pongan a mi disposición el acta.",
    "¿Me pueden compartir el enlace de descarga del acta?",
    "Cuando respondan, les ruego que incluyan una copia del concepto.",
    "Solicito el precio de las copias y una copia del acta.",
    "En el último punto solicito copia del acta. La quiero en PDF.",
    "Envío de copias de las actas.",
    "Agradecería si me pudieran compartir por correo el reglamento.",
    "Solicito que me permitan examinar el original del convenio.",
    "El acta aparece bloqueada. Solicito que me permitan consultarla en línea.",
    "Solicito que me informen el resultado y que me dejen revisar en la sede el acta.",
    "Envié el informe, por favor remita una copia sellada.",
    "¿Adjuntaron el convenio? En caso negativo, remitan copia de ese documento.",
    "Solicito requisitos de prácticas y copia del acta del comité institucional.",
    "Envío efectivo de la copia simple solicitada.",
])
def test_keep_explicit_delivery_including_polite_and_mixed_requests(text):
    request = {"description": text}
    assert classify_request_intent(request)["document_delivery_requested"]
    assert delivery_request_text(request)
    assert delivery_document_target(request)["status"] != "not_requested"
    actions = fulfillment_actions(request)
    assert [a["reason_code"] for a in actions] == ["document_delivery"]
    assert not actions[0]["blocks_approval"]
    assert request["description"] == text


@pytest.mark.parametrize("background", [
    "Ayer envié copia de la Circular 100 de 2024 y hoy",
    "Adjunto copia de la Circular 100 de 2024 y",
    "No tengo acceso a la plataforma de la Circular 100 de 2024, pero",
    "En el último punto pido copia de la Circular 100 de 2024.",
    "Si pido copia de la Circular 100 de 2024, ¿cuánto cuesta?",
])
def test_only_current_delivery_identifies_the_document(background):
    request = {"description": f"{background} solicito copia de la Circular 402 de 2025."}
    assert classify_request_intent(request)["document_delivery_requested"]
    assert "100" not in delivery_request_text(request)
    assert requested_document_number(request, "circular") == "402"


def test_past_email_is_searchable_without_requesting_delivery():
    request = {"description": "Ayer envié un correo. Verifique su recepción."}
    assert referenced_document(request) == "correo"
    assert classify_request_intent(request)["intents"] == ["future_action"]
    assert [a["reason_code"] for a in fulfillment_actions(request)] == ["supervision"]


def test_title_fallback_keeps_the_difference_between_sent_and_send():
    assert delivery_request_text({"title": "Envié el acta."}) == ""
    assert delivery_request_text({"title": "Envíe el acta."}) == "envie el acta."


def test_copy_of_existing_certificate_and_issuing_one_are_distinct():
    copy = classify_request_intent({"description": "Remítame copia del certificado."})
    assert copy["intents"] == ["document_delivery"]
    issue = classify_request_intent({"description": "Expida un certificado de notas."})
    assert issue["certification_requested"]
    assert issue["intents"] == ["future_action"]
