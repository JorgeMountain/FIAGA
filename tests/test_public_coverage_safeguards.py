from unittest.mock import Mock

import pytest

from pqrs_claro.public_support import check_lines

QUESTION = "¿Qué fecha se registró el pago AB12345? Necesito la fecha exacta."
LIMIT = "No puedo verificar la fecha en que se registró el pago AB12345. Falta el comprobante."
OPINION = "¿Se emitió el concepto favorable para AB12345? Quiero el resultado individual."
RESERVE = "No puedo confirmar si se emitió el concepto favorable para AB12345. Se requiere el acta."


def reserve(query, text, **updates):
    check = dict(afirma_hecho_o_regla=False, explica_limite=True,
                 identifica_soporte_faltante=True, apartados_reservados=[1])
    check.update(updates)
    call = Mock(return_value=check)
    draft = dict(respuesta=text, estado="abstencion", evidencia=[])
    result, issues, edits, log = check_lines(query, draft, call)
    call.assert_called_once()
    assert result == draft and not edits
    return [i["code"] for i in issues], log[0]


@pytest.mark.parametrize(("query", "text"), [(QUESTION, LIMIT), (OPINION, RESERVE)])
def test_limit_on_the_same_event_preserves_the_original_assessment(query, text):
    issues, log = reserve(query, text)
    assert not issues and log["apartados_reservados"] == [1]
    assert log["shared_scope"] == dict(part=2, reserved_with=1)


@pytest.mark.parametrize(("query", "text"), [
    (QUESTION, LIMIT.replace("registró", "ordenó")),
    (QUESTION, LIMIT.replace("AB12345", "CD56789")),
    (QUESTION, LIMIT.split(".")[0]),
    (QUESTION, LIMIT + " Sin embargo se pagó el 2 de mayo."),
    (QUESTION, "No hay información. Consulte su expediente."),
    (QUESTION.replace("fecha exacta", "fecha exacta de expedición"), LIMIT),
    (QUESTION.replace("fecha exacta", "fecha exacta y el importe"), LIMIT),
    (QUESTION.replace("la fecha exacta", "el certificado"), LIMIT),
    ("1) ¿Qué fecha se registró el pago AB12345? 2) Necesito la fecha exacta.", LIMIT),
    (OPINION, RESERVE.replace("favorable", "desfavorable")),
    (OPINION.replace("Se emitió", "Quién emitió"), RESERVE),
    (OPINION.replace("resultado individual", "resultado de la apelación"), RESERVE),
    (OPINION.replace("resultado individual", "dato registrado"), RESERVE),
])
def test_a_different_action_subject_or_question_must_remain_pending(query, text):
    issues, log = reserve(query, text)
    assert "incomplete_request_reservation" in issues and "shared_scope" not in log


@pytest.mark.parametrize("update", [
    {"afirma_hecho_o_regla": True}, {"explica_limite": False},
    {"identifica_soporte_faltante": False}, {"apartados_reservados": []},
    {"apartados_reservados": [2]}, {"apartados_reservados": [1, 1]},
    {"apartados_reservados": [1, 3]},
])
def test_shared_scope_never_replaces_a_missing_or_negative_assessment(update):
    issues, log = reserve(QUESTION, LIMIT, **update)
    assert "incomplete_request_reservation" in issues and "shared_scope" not in log


SOURCE = "¿Quién decide? Solo con la norma, ¿se puede determinar si mi beca fue concedida?"
ANSWER = ("El comité decide. [3] La norma no permite confirmar si tu beca fue concedida. "
          "Falta el acta. [3]")


def review_question(query=SOURCE, text=ANSWER, status="reserva", judgment="limite"):
    call = Mock(return_value=dict(
        controles=[dict(unidad=1, juicio="sustentado", ajuste=""),
                   dict(unidad=2, juicio=judgment, ajuste="")],
        apartados=[dict(apartado=1, unidades=[1], estado="respondido"),
                   dict(apartado=2, unidades=[2], estado=status)],
        nota_segun_citas="no_aplica", nota_segun_respuesta="no_aplica",
    ))
    src = dict(estado="completa", respuesta=text,
               evidencia=[dict(n=3, cita="La decisión corresponde al comité.")])
    result = check_lines(query, src, call)
    assert src["estado"] == "completa"
    call.assert_called_once()
    return result


def test_scope_question_with_explicit_limit_is_partial_and_keeps_its_citation():
    answer, issues, edits, log = review_question()
    assert answer["estado"] == "parcial" and answer["respuesta"] == ANSWER
    assert log[-1]["parts"] == [dict(part=2, status="reserva")]
    assert not issues and edits == [dict(n=0, code="partial_scope_reservation", part=2)]


@pytest.mark.parametrize("change", [
    {"query": "¿Quién decide? ¿Se concedió mi beca?"},
    {"text": ANSWER.replace("beca", "apelación")},
    {"text": ANSWER.replace("norma", "resolución")},
    {"text": ANSWER.replace("Falta el acta.", "No se sabe.")},
    {"text": ANSWER.replace("Falta el acta.", "Sin embargo el acta confirma que se concedió.")},
    {"text": ANSWER.removesuffix(" [3]")},
    {"status": "omitido"}, {"judgment": "contradicho"}, {"judgment": "insuficiente"},
])
def test_a_reservation_cannot_mask_an_omission_or_unverified_claim(change):
    answer, issues, edits, _ = review_question(**change)
    assert issues and not edits and answer["estado"] == "completa"


def test_supported_statements_do_not_discharge_a_separate_copy_request():
    query = ("1) ¿Quién decide? 2) Solicito copia simple, sin autenticación. "
             "¿Cuándo se reúne el comité?")
    text = "El comité decide. [3] Sesiona cada mes. [3]"
    _, issues, edits, _ = review_question(query, text, status="omitido", judgment="sustentado")
    assert not edits and issues == [dict(n=0, code="omitted_request", part=2)]
