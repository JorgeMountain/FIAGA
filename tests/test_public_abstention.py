"""La reserva sobre hechos de un caso nunca debe validar una afirmación positiva."""

from copy import deepcopy

import pytest

from pqrs_claro.literal_ranges import materialize_with_trace, seal_ranges
from pqrs_claro.public_abstention import normalize_abstention
from tests.test_citation_context import page

QUESTION = "¿Firmaron mi autorización de intercambio?"
LIMIT = "No puedo confirmar quién firmó la autorización"
CHECK = "Para verificarlo haría falta la autorización firmada."
ASIDE = "El acuerdo describe aspectos generales de movilidad, pero no acredita la firma. [7]"
TEXT = f"{LIMIT}. {ASIDE} {CHECK}"
BOUNDS = {7: (1, 1)}


def sealed():
    return seal_ranges({7: page("Aspectos generales de movilidad.")}, BOUNDS)


def proposal(text=TEXT, state="parcial", evidence=()):
    return dict(respuesta=text, estado=state, evidencia=list(evidence))


@pytest.mark.parametrize("text", [
    TEXT,
    TEXT.replace(". [7]", " [7]."),
    f"{LIMIT}: trata de movilidad y no menciona la autorización. [7] {CHECK}",
    f"{LIMIT}. La norma citada se refiere a un trámite general, "
    f"no acredita que se le haya concedido la beca. [7] {CHECK}",
])
def test_only_unrelated_topic_is_removed_with_its_marker(text):
    data = proposal(text)
    snapshot = deepcopy(data)
    rows = sealed()
    assert materialize_with_trace(data, rows, BOUNDS)[1]
    updated, changes = normalize_abstention(QUESTION, data, rows, BOUNDS)
    assert updated == proposal(f"{LIMIT}. {CHECK}", "abstencion")
    assert changes == [dict(code="omitted_unrelated_topic", aliases=[7])]
    assert not materialize_with_trace(updated, rows, BOUNDS)[1]
    assert snapshot == data
    assert normalize_abstention(QUESTION, updated, rows, BOUNDS) == (updated, [])


@pytest.mark.parametrize("text", [
    f"{LIMIT}. [{CHECK}]",
    f"{LIMIT}. {CHECK} [El pasaje no es pertinente para resolver la pregunta.]",
])
def test_only_typographic_brackets_removed(text):
    d = proposal(text, "abstencion")
    updated, changes = normalize_abstention(QUESTION, d, sealed(), BOUNDS)
    assert updated == proposal(text.replace("[", "").replace("]", ""), "abstencion")
    assert changes == [dict(code="unwrapped_support_note")]


@pytest.mark.parametrize("d", [
    proposal(evidence=[dict(n=7, inicio=1, fin=1)]),
    proposal(state="completa"),
    proposal(f"{LIMIT}. [7] {CHECK}"),
    proposal(f"{LIMIT}. [El envío se realizó ayer.] {CHECK}", "abstencion"),
    proposal(f"{LIMIT}. [Para verificarlo haría falta el registro [7].]", "abstencion"),
    proposal(TEXT.replace("movilidad", "movilidad por 10 días")),
    proposal(TEXT.replace("movilidad", "movilidad salvo para docentes")),
    proposal(TEXT.replace("movilidad", "movilidad que exige aval")),
    proposal(TEXT.replace("movilidad", "movilidad y derechos")),
    proposal(TEXT.replace("movilidad", "movilidad para la que se exige aval")),
    proposal(TEXT.replace("movilidad", "movilidad aprobada según el artículo")),
    proposal(TEXT.replace("movilidad", "movilidad que concede la beca")),
    proposal(TEXT.replace("[7]", "[7][8]")),
    proposal(TEXT.replace("[7]", "[07]")),
    proposal(TEXT.replace("[7]", "[7,8]")),
    proposal(TEXT.replace(LIMIT, "La autorización se firmó ayer")),
    proposal(TEXT.replace(LIMIT, LIMIT + ", pero ya aprobaron el viaje")),
    proposal(TEXT.replace(LIMIT, LIMIT + ". La solicitud debe enviarse al consejo")),
    proposal(TEXT.replace(CHECK, CHECK + " La solicitud debe enviarse al consejo.")),
    proposal(TEXT.replace(CHECK, "Se concedieron dos días hábiles para apelar.")),
])
def test_bad_or_substantive_reference_still_requires_verification(d):
    assert normalize_abstention(QUESTION, d, sealed(), BOUNDS) == (d, [])


@pytest.mark.parametrize("question", [
    "¿Cómo es el procedimiento?",
    "¿Firmaron mi autorización? ¿Qué sigue?",
    "¿Cuál es el plazo para firmar mi autorización?",
    "¿Qué establece el acuerdo?",
    "1) Mi autorización 2) La convocatoria",
])
def test_mixed_or_general_question_not_converted(question):
    d = proposal()
    assert normalize_abstention(question, d, sealed(), BOUNDS) == (d, [])


def test_changed_row_or_window_keeps_marker_for_validation():
    d = proposal()
    rows = sealed()
    assert normalize_abstention(QUESTION, d, rows, {7: (2, 3)}) == (d, [])
    rows[7]["version"] = 2
    assert normalize_abstention(QUESTION, d, rows, BOUNDS) == (d, [])


@pytest.mark.parametrize(("question", "hint"), [
    ("¿Tramitaron mi pago?", "comprobante"),
    ("¿Cuál fue mi puntaje?", "registro de evaluación"),
    ("¿Cuándo me notificaron?", "constancia de notificación"),
    ("¿Quién recibió mi entrega?", "comprobante de entrega"),
    ("¿Confirmaron mi nombramiento?", "acto de designación"),
])
def test_no_passages_suggests_one_possible_record_without_claiming_it_exists(question, hint):
    d = proposal("No es posible confirmar este dato.", "abstencion")
    answer, changes = normalize_abstention(question, d, {}, {})
    assert hint in answer["respuesta"] and "haría falta" in answer["respuesta"]
    assert answer["estado"] == "abstencion" and answer["evidencia"] == []
    assert changes == [dict(code="specified_missing_record")]
    assert normalize_abstention(question, answer, {}, {}) == (answer, [])
    assert normalize_abstention(question, d, sealed(), BOUNDS) == (d, [])


def test_mixed_topics_do_not_get_arbitrary_payment_advice():
    d = proposal("No es posible confirmar este dato.", "abstencion")
    assert normalize_abstention("¿Recibí la notificación de mi pago?", d, {}, {}) == (d, [])
