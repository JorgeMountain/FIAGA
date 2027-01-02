from copy import deepcopy
from unittest.mock import Mock

import pytest

from pqrs_claro.public_support import LineCheck, LineRecheck, ReserveCheck, check_lines


def draft(text="Se puede pedir [3]. El plazo es 90 días [5]."):
    return dict(respuesta=text, estado="completa", evidencia=[
        dict(n=3, cita="Puede solicitarse por escrito."),
        dict(n=5, cita="El plazo es 10 días.")])


def verdict(*rows):
    return dict(controles=[
        dict(unidad=n, juicio=v, ajuste=change) for n, (v, change) in enumerate(rows, 1)
    ])


OK = ("sustentado", "")
FIX = ("contradicho", "El plazo es 10 días")
ERROR = ("insuficiente", "")


def test_rechecks_only_with_original_quotations_and_preserves_other_parts():
    src = draft()
    snap = deepcopy(src)
    call = Mock(side_effect=[verdict(OK, FIX), verdict(OK, OK)])
    result, issues, edits, checks = check_lines("¿Cuál es el plazo?", src, call)
    assert not issues and len(checks) == 4
    assert edits == [dict(n=5, unit=2, code="claim_revised")]
    assert result == draft("Se puede pedir [3]. El plazo es 10 días [5].")
    assert src == snap
    for j, kind in enumerate([LineCheck, LineRecheck]):
        _, context, schema = call.call_args_list[j].args
        assert schema is kind and context["citas"] == src["evidencia"]
        assert "pasajes" not in context
        assert [x["fuentes"] for x in context["unidades"]] == [[3], [5]]


@pytest.mark.parametrize("bad", ["El plazo es 40 días", "[6] otra norma.", "hola@example.org", ""])
def test_rejects_unlinked_new_information(bad):
    call = Mock(return_value=verdict(OK, ("insuficiente", bad)))
    src = draft()
    result, pending, edits, _ = check_lines("Consulta", src, call)
    assert result == src and not edits and pending[0]["unit"] == 2
    call.assert_called_once()


@pytest.mark.parametrize("bad", [
    verdict(OK), verdict(ERROR, OK), verdict(OK, ("limite", "")), verdict(OK, OK, OK),
    verdict(OK, FIX),
])
def test_failed_second_check_cannot_displace_original(bad):
    src = draft()
    result, pending, edits, _ = check_lines(
        "Consulta", src, Mock(side_effect=[verdict(OK, FIX), bad]))
    assert pending and not edits and result == src


@pytest.mark.parametrize("indices", [[], [1], [2, 1], [1, 1], [1, 2, 3]])
def test_verdict_must_cover_every_unit_exactly_once(indices):
    call = Mock(return_value=dict(controles=[dict(unidad=i, juicio="sustentado", ajuste="")
                                              for i in indices]))
    assert check_lines("Consulta", draft(), call)[1][0]["code"] == "incomplete_support_check"


def test_several_markers_and_uncited_factual_tail():
    call = Mock(return_value=verdict(OK, OK))
    src = draft("Plazo de la solicitud [3][5]. Además, siempre se concede.")
    _, pending, _, log = check_lines("Consulta", src, call)
    assert pending == [dict(n=0, code="unsupported_claim", unit=2)]
    assert log[0]["aliases"] == [3, 5]


@pytest.mark.parametrize("fact,limit,record,blocked", [
    (False, True, True, False), (True, True, True, True),
    (False, False, True, True), (False, True, False, True),
])
def test_only_limit_may_have_no_evidence(fact, limit, record, blocked):
    src = dict(estado="abstencion", respuesta="Falta constancia del trámite.", evidencia=[])
    call = Mock(return_value=dict(afirma_hecho_o_regla=fact, explica_limite=limit,
                                  identifica_soporte_faltante=record))
    result, pending, _, _ = check_lines("Consulta", src, call)
    assert bool(pending) == blocked and result == src
    assert call.call_args.args[2] is ReserveCheck
    assert check_lines("Consulta", dict(src, estado="completa"), call)[1]


def test_empty_unlinked_marker_does_not_reach_provider():
    call = Mock()
    assert check_lines("Consulta", draft("[3] Texto [5]."), call)[1]
    call.assert_not_called()
