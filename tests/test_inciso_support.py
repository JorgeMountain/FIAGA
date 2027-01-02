from unittest.mock import Mock

import pytest

from pqrs_claro.component_search import components, explicit_components
from pqrs_claro.public_support import (
    CoverageCheck,
    CoverageReserveCheck,
    NoteRecheck,
    check_lines,
)
from pqrs_claro.request_requirements import build_requirements

QUESTION = "Son dos modalidades. 1) ¿Cuánto dura el programa? 2) ¿Cuál es el horario nocturno?"
NOTE = "Una nota dice «Se puede entrar sin permiso». ¿Es compatible con el documento?"


def draft():
    return dict(
        respuesta="1) La duración es anual [2]. 2) El horario es nocturno [5].",
        estado="completa",
        evidencia=[dict(n=2, cita="Duración anual."), dict(n=5, cita="Horario nocturno.")],
    )


def verdict():
    return dict(
        controles=[dict(unidad=i, juicio="sustentado", ajuste="") for i in [1, 2]],
        apartados=[dict(apartado=i, estado="respondido", unidades=[i]) for i in [1, 2]],
        nota_segun_citas="no_aplica", nota_segun_respuesta="no_aplica",
    )


def test_short_enumeration_preserved_without_creating_an_empty_search():
    query = "Compare las líneas. 1) Dietética. 2) Nutrición."
    assert explicit_components(query) == ("Dietética.", "Nutrición.")
    assert not components(query)
    assert [r["text"] for r in build_requirements(dict(description=query))] == [
        "Compare las líneas. 1) Dietética.", "2) Nutrición.",
    ]


def test_shared_numbering_preserves_intro_and_inner_questions():
    query = "Solicitud. 1) ¿Quién firma? ¿Qué comunica? 2) ¿Cuándo se reúne el consejo?"
    parts = build_requirements(dict(description=query))
    assert [x["text"] for x in parts] == [
        "Solicitud. 1) ¿Quién firma?", "¿Qué comunica?", "2) ¿Cuándo se reúne el consejo?",
    ]
    assert " ".join(x["text"] for x in parts) == query


@pytest.mark.parametrize("query", [
    "Ver artículo 1. Considere el artículo 2. Verificar fechas.",
    "Pagar 1.500 pesos. No confundir con 2.000 pesos.",
    "1) Entregarlos 3) Recibirlos",
])
def test_ambiguous_boundaries_stay_together(query):
    assert build_requirements(dict(description=query)) == [dict(id="R1", text=query)]


def test_coverage_without_adding_another_provider_call():
    call = Mock(return_value=verdict())
    original = draft()
    result, pending, edits, log = check_lines(QUESTION, original, call)
    assert original == result and not pending and not edits
    assert log[1]["parts"] == [dict(part=2, status="respondido")]
    call.assert_called_once()
    _, payload, schema = call.call_args.args
    assert schema is CoverageCheck
    assert payload["apartados"][1]["solicitud"] == "2) ¿Cuál es el horario nocturno?"


@pytest.mark.parametrize(("updates", "issue"), [
    (dict(apartado=1), "incomplete_request_check"),
    (dict(unidades=[3]), "invalid_request_links"),
    (dict(unidades=[2, 2]), "invalid_request_links"),
    (dict(unidades=[]), "omitted_request"),
    (dict(estado="omitido"), "omitted_request"),
    (dict(estado="reserva"), "unresolved_request"),
])
def test_unit_support_cannot_replace_a_missing_component(updates, issue):
    check = verdict()
    check["apartados"][1].update(updates)
    assert check_lines(QUESTION, draft(), Mock(return_value=check))[1][0]["code"] == issue


def test_missing_schema_is_pending_and_lost_access_propagates():
    assert check_lines(QUESTION, draft(), Mock(return_value={"controles": []}))[1]
    with pytest.raises(PermissionError):
        check_lines(QUESTION, draft(), Mock(side_effect=PermissionError()))


def test_explicit_reservation_on_second_request_needs_no_extra_evidence():
    src = dict(estado="parcial", respuesta="La duración es anual [2]. Falta la agenda del curso.",
               evidencia=draft()["evidencia"][:1])
    check = verdict()
    check["controles"][1]["juicio"] = "limite"
    result = check_lines(QUESTION, src, Mock(return_value=check))
    assert result[1][0]["code"] == "unsupported_request"
    check["apartados"][1]["estado"] = "reserva"
    assert not check_lines(QUESTION, src, Mock(return_value=check))[1]


def test_reserve_all_requests_needs_an_explanation_for_each():
    src = dict(estado="abstencion", respuesta="Falta el programa detallado.", evidencia=[])
    check = dict(afirma_hecho_o_regla=False, explica_limite=True,
                 identifica_soporte_faltante=True, apartados_reservados=[1])
    call = Mock(return_value=check)
    assert check_lines(QUESTION, src, call)[1][0]["code"] == "incomplete_request_reservation"
    assert call.call_args.args[2] is CoverageReserveCheck
    check["apartados_reservados"].append(2)
    assert not check_lines(QUESTION, src, call)[1]


def contrast():
    src = dict(estado="completa", respuesta="Sí, coincide. No se permite entrar sin permiso [2].",
               evidencia=[dict(n=2, cita="No se permite entrar sin permiso.")])
    result = dict(controles=verdict()["controles"][:1], apartados=verdict()["apartados"][:1],
                  evidencias_sobre_nota="refutan_tesis", postura_del_borrador="acepta_la_nota",
                  unidad_de_contraste=1)
    return src, result


def test_contradictory_conclusion_blocks_a_supported_unit():
    src, v = contrast()
    call = Mock(return_value=v)
    assert check_lines(NOTE, src, call)[1] == [dict(n=0, code="contradictory_conclusion")]
    assert call.call_args.args[1]["nota"] == "Se puede entrar sin permiso"
    v.update(postura_del_borrador="omite", unidad_de_contraste=0)
    assert check_lines(NOTE, src, call)[1][0]["code"] == "missing_contrast"


@pytest.mark.parametrize("correct", [False, True])
def test_repair_rechecks_the_conclusion_and_leaves_out_control_id(correct):
    src, v = contrast()
    v["controles"][0].update(juicio="contradicho",
                              ajuste="1. No coincide. No se permite entrar sin permiso")
    _, final = contrast()
    if correct:
        final["postura_del_borrador"] = "rechaza_la_nota"
    call = Mock(side_effect=[v, final])
    answer, issues, edits, _ = check_lines(NOTE, src, call)
    assert call.call_count == 2 and call.call_args.args[2] is NoteRecheck
    if correct:
        assert not issues and edits
        assert answer["respuesta"] == "No coincide. No se permite entrar sin permiso [2]."
    else:
        assert answer == src and issues and not edits


def test_reject_wrong_unit_and_preserve_previous_coverage():
    src = dict(draft(), estado="parcial")
    first = verdict()
    first["controles"][1].update(juicio="insuficiente", ajuste="1) La jornada es de noche")
    call = Mock(return_value=first)
    assert check_lines(QUESTION, src, call)[1]
    call.assert_called_once()
    first["controles"][1]["ajuste"] = "La jornada es de noche"
    second = verdict()
    second["apartados"][0]["estado"] = "reserva"
    call = Mock(side_effect=[first, second])
    result, pending, edits, _ = check_lines(QUESTION, src, call)
    assert pending and result == src and not edits
    assert call.call_args.args[1]["unidades"][1]["texto"] == "2) La jornada es de noche"


@pytest.mark.parametrize("stance,claim,expected", [
    ("acepta_la_nota", "confirman_tesis", None),
    ("rechaza_la_nota", "refutan_tesis", None),
    ("acepta_en_parte", "mixtas", None),
    ("reserva", "insuficientes", "unresolved_contrast"),
    ("contradiccion_interna", "refutan_tesis", "contradictory_conclusion"),
    ("acepta_en_parte", "refutan_tesis", "contradictory_conclusion"),
    ("rechaza_la_nota", "confirman_tesis", "contradictory_conclusion"),
    ("omite", "insuficientes", "missing_contrast"),
])
def test_note_and_draft_have_different_axes(stance, claim, expected):
    src, v = contrast()
    v.update(postura_del_borrador=stance, evidencias_sobre_nota=claim)
    call = Mock(return_value=v)
    issues = check_lines(NOTE, src, call)[1]
    assert [i["code"] for i in issues] == ([expected] if expected else [])
    call.assert_called_once()


def test_contrast_must_link_a_real_supported_unit():
    src, v = contrast()
    v.update(postura_del_borrador="rechaza_la_nota", unidad_de_contraste=2)
    assert check_lines(NOTE, src, Mock(return_value=v))[1][0]["code"] == "missing_contrast"
    v["unidad_de_contraste"] = 1
    v["controles"][0]["juicio"] = "limite"
    codes = [r["code"] for r in check_lines(NOTE, src, Mock(return_value=v))[1]]
    assert "unsupported_contrast" in codes
