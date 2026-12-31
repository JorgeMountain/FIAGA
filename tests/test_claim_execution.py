"""Una tarea asignada puede constar sin que haya constancia de su ejecución."""

import pytest

from pqrs_claro.claim_grounding import Grounding


def audit(statement, *quotes):
    passages = {f"L{i}": {"text": text, "source": f"S{i}", "use": "attributed_content"}
                for i, text in enumerate(quotes, 1)}
    return Grounding(passages, [dict(statement_id="T1", paragraph_index=0, text=statement,
                                     allowed_passage_ids=list(passages))], {})


def supported(*keys):
    return [dict(statement_id="T1", status="supported", passage_ids=list(keys),
                 explanation="Control semántico de prueba.")]


@pytest.mark.parametrize("statement, quote", [
    ("El antecedente dice que la oficina realizó el estudio de costos.",
     "Este estudio de costos lo realiza la oficina competente."),
    ("La unidad ejecutó el traslado.", "La unidad debe ejecutar el traslado."),
    ("Se entregó la copia.", "El usuario solicitó entregar la copia."),
    ("Se entregó la copia.", "El usuario solicitó la entrega de la copia."),
    ("Se hizo entrega de la copia.", "El escrito pide la entrega de la copia."),
    ("La comisión ha revisado el plan.", "La comisión revisará el plan."),
    ("El informe fue elaborado.", "El informe lo elabora la coordinación."),
    ("La copia fue entregada al solicitante.", "La oficina debe entregar la copia."),
    ("Los gestores registraron las solicitudes.", "Los gestores registran las solicitudes."),
    ("La comisión autorizó el pago.", "La comisión puede autorizar el pago."),
])
def test_role_request_or_future_does_not_accredit_execution(statement, quote):
    review = audit(statement, quote)
    for verdict in (None, supported("L1")):
        issues = review.validate(verdict)[1]
        assert [x["code"] for x in issues] == ["execution_not_established"]


def test_only_selected_passages_count_even_if_other_source_records_completion():
    review = audit("El área realizó la inspección.", "El área realiza la inspección.",
                   "El área realizó la inspección.", "El área realizó la compra.")
    assert not review.validate(supported("L1", "L2"))[1]
    assert review.validate(supported("L1", "L3"))[1][0]["code"] == "execution_not_established"
    assert review.validate(supported("L1"))[1][0]["code"] == "execution_not_established"


def test_passive_execution_corroborates_the_object_even_with_an_explicit_agent():
    review = audit("La oficina realizó el estudio.", "La oficina realiza el estudio.",
                   "El estudio fue realizado por la oficina competente.",
                   "La compra fue realizada por la oficina competente.")
    assert not review.validate(None)[1]
    assert not review.validate(supported("L2"))[1]
    assert not review.validate(supported("L1", "L2"))[1]
    assert review.validate(supported("L1", "L3"))[1][0]["code"] == "execution_not_established"


@pytest.mark.parametrize("statement, quote", [
    ("El área realiza la inspección.", "El área realiza la inspección."),
    ("Se aprobó el plan.", "Por el presente acto se aprueba el plan."),
    ("La unidad realizó la visita.", "La unidad realiza el examen."),
    ("La oficina realizó el estudio.", "La oficina ha realizado el estudio."),
    ("La oficina realizó el estudio.", "El estudio fue realizado por la oficina."),
    ("Se entregó la copia.", "Se pidió la entrega de la copia. Se hizo entrega de la copia."),
    ("El informe indicó que ya se entregó la copia.", "Se entregó la copia."),
    ("Se entregó la copia.", "Respecto a la entrega de la copia, se hace entrega de la copia."),
    ("Se practicó la visita.", "La práctica de la visita consta en el registro."),
])
def test_does_not_block_supported_or_unrelated_verbs(statement, quote):
    review = audit(statement, quote)
    assert not review.validate(supported("L1"))[1]
    assert review.validate([])[1]


def test_doubt_and_absence_of_execution_are_distinct():
    review = audit("Los pasajes no informan si se efectuó el giro.",
                   "La entidad efectuará el giro.")
    assert not review.validate(None)[1]
    assert review.validate([dict(statement_id="T1", status="uncertain",
                                 passage_ids=[], explanation="Falta respaldo.")])[1]
    denied = audit("La entidad efectuó el giro.", "La entidad efectuará el giro.",
                   "No se efectuó el giro.")
    assert denied.validate(supported("L1", "L2"))[1][0]["code"] == "execution_not_established"


@pytest.mark.parametrize("head", [
    "Debe verificarse", "Debe confirmarse", "Debe comprobarse", "Falta comprobar",
])
def test_a_call_for_verification_is_not_execution(head):
    review = audit(f"{head} si se entregó la copia.", "La usuaria solicita la entrega de la copia.")
    assert not review.validate(None)[1]
    assert not review.validate([dict(statement_id="T1", status="limitation", passage_ids=[],
                                     explanation="Queda por comprobar.")])[1]
