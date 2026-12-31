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
    "Se solicita que se facilite al peticionario el acceso inmediato al programa de salud mental.",
    "Faciliten a la estudiante el acceso oportuno a los servicios de orientación.",
    "Solicito acceso a la atención psicológica.",
    "Coordinar y facilitar el acceso al servicio de bienestar.",
])
def test_service_is_an_action_without_a_document_target(text):
    req = {"description": text}
    assert classify_request_intent(req)["intents"] == ["future_action"]
    assert delivery_document_target(req)["status"] == "not_requested"
    assert not document_delivery_states(req, [])
    assert [a["reason_code"] for a in fulfillment_actions(req)] == ["service_access"]
    assert not fulfillment_actions(req)[0]["blocks_approval"]


@pytest.mark.parametrize("text", [
    "Facilite el acceso inmediato al servicio y remita copia del acta.",
    "Solicito copia del acta y solicito acceso a la asesoría.",
    "Facilite el acceso a la atención médica y suministre el documento.",
])
def test_mixed_service_and_document_preserve_both(text):
    req = {"description": text}
    assert classify_request_intent(req)["intents"] == ["document_delivery", "future_action"]
    assert {a["reason_code"] for a in fulfillment_actions(req)} == {
        "service_access", "document_delivery"}
    assert "acceso" not in delivery_request_text(req)


def test_explicit_transfer_after_an_information_request_preserves_the_condition():
    req = {"description": (
        "Informe si existen actas. En caso afirmativo, indique el criterio "
        "adoptado y suministrar copia de las actas cuando sean de carácter público."
    )}
    assert classify_request_intent(req)["intents"] == ["information", "document_delivery"]
    assert "suministrar copia" in delivery_request_text(req)
    [action] = fulfillment_actions(req)
    assert not action["blocks_approval"]
    assert "afirmativa" in action["description"] and "público" in action["description"]


@pytest.mark.parametrize("text", [
    "Informe cómo se facilita el acceso al servicio.",
    "Indique si el usuario debe solicitar y suministrar copia de la cédula.",
    "Por favor, facilite al solicitante el acceso inmediato a la plataforma.",
])
def test_no_new_command_from_a_procedure_or_platform(text):
    assert classify_request_intent({"description": text})["intents"] == ["information"]


def test_internal_copy_is_distinct_from_an_explicit_delivery():
    text = ("Solicito que se realice de oficio una auditoría e inspección de archivos "
            "para ubicar, asegurar y extraer de manera íntegra la copia fiel del acta.")
    assert classify_request_intent({"description": text})["intents"] == ["future_action"]
    assert not delivery_request_text({"description": text})
    mixed = {"description": text + " Y remita una copia a mi correo."}
    assert classify_request_intent(mixed)["intents"] == ["document_delivery", "future_action"]
    assert delivery_request_text(mixed).startswith("remita una copia")


@pytest.mark.parametrize("text", [
    "Facilite una copia del programa de bienestar.",
    "Solicito copia del protocolo de acceso a los servicios.",
    "Solicito acceso al expediente de la consulta médica.",
    "Facilite el informe de la auditoría.",
])
def test_document_about_a_service_is_still_a_document(text):
    assert classify_request_intent({"description": text})["intents"] == ["document_delivery"]


@pytest.mark.parametrize("text", [
    "No realice una auditoría. Solicito el informe anual.",
    "No garantice el acceso al programa de bienestar.",
    "No se me facilite el acceso al servicio de orientación.",
    "No se adelante la inspección de archivos.",
])
def test_negated_action_is_not_a_mandate(text):
    assert fulfillment_actions({"description": text}) == []


@pytest.mark.parametrize("text", [
    "Solicito que se me facilite acceso a la asesoría jurídica en formato PDF.",
    "Solicito acceso a la asesoría jurídica escrita del 7 de marzo.",
    "No realice la auditoría y remita copia del acta.",
])
def test_written_advice_and_explicit_positive_delivery_are_retained(text):
    assert classify_request_intent({"description": text})["intents"] == ["document_delivery"]


@pytest.mark.parametrize("text", [
    "Solicito una auditoría para ubicar la copia del acta y su entrega digital.",
    "Realice una auditoría para extraer la copia digital del contrato "
    "para su remisión al suscrito.",
    "Realizar una inspección para extraer la copia del expediente y suministrármela.",
])
def test_audit_and_explicit_transfer_of_the_same_copy(text):
    req = {"description": text}
    assert {a["reason_code"] for a in fulfillment_actions(req)} == {
        "internal_inspection", "document_delivery"}
    assert "copia" in delivery_request_text(req)


@pytest.mark.parametrize("text", [
    "Envíen copia de las actas si son públicas.",
    "Remita el oficio siempre que tenga carácter público.",
    "Adjunte el contrato cuando sea de carácter público.",
    "Si las actas son públicas, entregue copia.",
])
def test_public_condition_is_independent_of_delivery_verb(text):
    [action] = fulfillment_actions({"description": text})
    assert "carácter público" in action["description"]
    assert "respuesta es afirmativa" not in action["description"]
    assert not action["blocks_approval"]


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
