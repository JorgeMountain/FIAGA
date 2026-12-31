"""Los mandatos excluidos, referidos o subordinados no son trámites futuros."""

import pytest

from pqrs_claro.evidence_contract import apply_evidence_contract, pending_registry
from pqrs_claro.request_intent import (
    classify_request_intent,
    delivery_request_text,
    fulfillment_actions,
)


@pytest.mark.parametrize("text", [
    "Describa el procedimiento. Citar sus apartados, sin certificar su vigencia actual.",
    "Indique los requisitos. No se solicita certificar su vigencia.",
    "No se pide expedir certificado de notas ni verificar un caso individual.",
    "Solo texto documental; no certificar la vigencia hoy.",
    "No certifiquen el trámite ni verifiquen la calificación.",
    "No se requiere una copia del informe ni certificar el documento.",
    "Sin remitir copia, cite el artículo pertinente.",
    "No se solicita verificar el resultado ni tramitar una copia.",
    "No se solicitan copias de los resultados.",
    "Citar el decreto sin verificar su aplicabilidad.",
    "¿Hasta cuándo y por qué medio debe enviar los anexos el contratista?",
    "Según el reglamento, ¿desde cuándo queda en firme la decisión?",
    "Tras la evaluación, ¿qué debo verificar?",
    "Tras la evaluación, ¿sé si mi inscripción fue aprobada y qué debo verificar?",
    "Distinguir los créditos mínimos para obtener una certificación.",
    "Una nota dice «Se debe enviar el formulario». ¿Es correcta?",
    "Una guía asegura «Pueden expedir certificados sin autorización». Contraste esa tesis.",
    "No solicito certificados ni copia de los soportes.",
])
def test_avoid_excluded_or_reported_act(text):
    request = {"id": "P1", "description": text}
    assert classify_request_intent(request)["intents"] == ["information"]
    assert not delivery_request_text(request)
    assert not fulfillment_actions(request)
    assert not apply_evidence_contract(request, {})["actions"]


@pytest.mark.parametrize("text,reason", [
    ("No se solicita copia, pero certifique la nota.", "certification_preparation"),
    ("No certificar la autenticidad. Entregue copia simple.", "document_delivery"),
    ("Sin certificar el origen, remita copia del convenio.", "document_delivery"),
    ("Sin certificar la vigencia, remitir copia de la circular.", "document_delivery"),
    ("No se solicitan certificados, por favor envíeme copia del acta.", "document_delivery"),
    ("Explique qué debo verificar y verifique el pago.", "supervision"),
    ("No se solicita verificar la firma y remita copia del oficio.", "document_delivery"),
    ("Remita la copia sin certificar su autenticidad.", "document_delivery"),
    ("No se solicita copia; verifique el pago.", "supervision"),
    ("No se solicita copia, verifique la firma.", "supervision"),
    ("Cite los hechos y certifique que se recibieron los documentos.", "certification_preparation"),
    ("Verifique que no se envíen copias sin autorización.", "supervision"),
    ("No se solicita certificar la norma. Verifique que se aplicó.", "supervision"),
    ("La guía dice «Adjunte el recibo». Certifique el pago.", "certification_preparation"),
    ("Solicito obtener un certificado de matrícula.", "certification_preparation"),
    ("Solicito que se me remita copia de la resolución «Sin vigencia».", "document_delivery"),
    ("Explique cómo verificar la firma y remita copia.", "document_delivery"),
    ("Solicito que verifiquen la autenticidad antes de responder.", "supervision"),
    ("Si no se solicita copia, verifique el registro de la petición.", "supervision"),
])
def test_separate_affirmative_command_survives(text, reason):
    req = {"id": "P3", "description": text}
    assert [a["reason_code"] for a in fulfillment_actions(req)] == [reason]


def test_do_not_suppress_material_or_existing_checks():
    req = {"id": "P1", "description": "Citar los artículos, sin certificar su vigencia."}
    finding = apply_evidence_contract(req, {
        "missing": [{"kind": "norm", "reason_code": "validity",
                     "description": "Comprobar la vigencia aplicable de la norma."}],
    })
    assert not finding["actions"]
    [check] = finding["missing"]
    assert check["blocks_approval"] and check["reason_code"] == "validity"

    previous = apply_evidence_contract(
        {"id": "P1", "description": "Expida un certificado de notas."}, {}
    )
    assert previous["actions"]
    assert pending_registry(req, previous) == previous["checks"]
