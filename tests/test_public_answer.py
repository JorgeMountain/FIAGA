from copy import deepcopy
from unittest.mock import Mock

import pytest

from pqrs_claro.draft_engine import OpenAIDraftEngine
from pqrs_claro.literal_ranges import seal_ranges
from pqrs_claro.models import DomainError
from pqrs_claro.public_answer import PublicAnswer, public_candidates, write_public_answer
from pqrs_claro.public_support import LineCheck
from pqrs_claro.targeted_citations import CitationPatch, repair_references
from tests.test_repair_aliases import FIRST, SECOND, THIRD, answer, row

REQUEST = dict(description="¿Se recibe por escrito?", case_id="case",
               allowed_collection_ids=["public"])
ITEMS = [row(1, FIRST), row(2, SECOND)]
VALID = dict(n=1, inicio=1, fin=1)
RANGE = dict(estado="completa", respuesta="Se exige escrito [1].", evidencia=[VALID])


def supported(n=1, verdict="sustentado"):
    return dict(controles=[dict(unidad=i, juicio=verdict, ajuste="") for i in range(1, n + 1)])


@pytest.fixture
def allowed(monkeypatch):
    monkeypatch.setattr("pqrs_claro.public_answer.diagnostic_eligible",
                        lambda r: r.get("visible", True))


def test_native_api_extracts_original_even_when_provider_does_not_send_text(allowed):
    engine = OpenAIDraftEngine.__new__(OpenAIDraftEngine)
    engine._call = Mock(side_effect=[RANGE, supported()])
    before = deepcopy(ITEMS)
    r = engine.write_public_answer(REQUEST, ITEMS, check_scope=lambda: None)
    assert r["answer"] == answer((1, FIRST), text=RANGE["respuesta"])
    assert r["locations"][0]["line_start"] == 1
    assert r["status"] == "needs_review" and not r["issues"] and not r["repair_called"]
    assert ITEMS == before
    assert engine._call.call_args_list[0].args[2] is PublicAnswer
    assert engine._call.call_args.args[2] is LineCheck


def test_empty_selection_does_not_manufacture_source():
    call = Mock(side_effect=[dict(estado="abstencion", respuesta="No consta.", evidencia=[]),
                             dict(afirma_hecho_o_regla=False, explica_limite=True,
                                  identifica_soporte_faltante=False)])
    r = write_public_answer(REQUEST, ITEMS, check_scope=lambda: None, call=call)
    assert r["issues"] == [dict(n=0, code="incomplete_abstention")]
    assert r["eligible_count"] == 0 and not r["locations"]
    assert call.call_args_list[0].args[1]["pasajes"] == []


@pytest.mark.parametrize("bad", [
    dict(collection_id="restricted"), dict(case_id="another"), dict(chunk_id=ITEMS[0]["chunk_id"]),
    dict(sha256="b"*64), dict(version=8),
])
def test_scope_and_version_errors_stop_before_provider(allowed, bad):
    call = Mock()
    with pytest.raises(DomainError):
        write_public_answer(REQUEST, [ITEMS[0], {**ITEMS[1], **bad}],
                            check_scope=lambda: None, call=call)
    call.assert_not_called()


def test_omit_ineligible_without_renumbering(allowed):
    assert list(public_candidates(REQUEST, [dict(ITEMS[0], visible=False), ITEMS[1]])) == [2]


def test_generation_rotates_during_response(allowed):
    checks = Mock(side_effect=[None, None, PermissionError()])
    call = Mock(return_value=RANGE)
    with pytest.raises(PermissionError):
        write_public_answer(REQUEST, ITEMS, check_scope=checks, call=call)
    call.assert_called_once()


def test_repair_uses_only_broken_passage_and_preserves_prose(allowed):
    text = "Se exige escrito [1] y registro [2]."
    call = Mock(side_effect=[
        dict(RANGE, respuesta=text, evidencia=[VALID, dict(n=2, inicio=2, fin=8)]),
        dict(parches=[dict(n=2, inicio=1, fin=1)]), supported(2),
    ])
    r = write_public_answer(REQUEST, ITEMS, check_scope=lambda: None, call=call)
    assert r["repair_called"] and not r["issues"]
    assert r["answer"] == answer((1, FIRST), (2, SECOND), text=text)
    assert call.call_args_list[1].args[2] is CitationPatch
    assert [p[0] for p in call.call_args_list[1].args[1]["pasajes"]] == [2]
    assert r["initial"]["evidencia"] == [dict(n=1, cita=FIRST)]
    assert [x["n"] for x in r["locations"]] == [1, 2]


@pytest.mark.parametrize("proposal", [[], [VALID], [dict(n=2, inicio=1, fin=10)]])
def test_no_repair_without_new_support(allowed, proposal):
    call = Mock(side_effect=[
        dict(RANGE, evidencia=[VALID, dict(n=1, inicio=2, fin=8)]),
        dict(parches=proposal),
    ])
    r = write_public_answer(REQUEST, ITEMS, check_scope=lambda: None, call=call)
    assert r["issues"] and r["answer"] == r["initial"]
    assert not r["actions"]


def test_preserve_other_citations_under_same_alias(allowed):
    call = Mock(side_effect=[
        dict(RANGE, evidencia=[VALID, dict(n=1, inicio=9, fin=9)]),
        dict(parches=[dict(n=1, inicio=2, fin=2)]), supported(),
    ])
    r = write_public_answer(REQUEST, [row(1, FIRST+"\n"+SECOND)], check_scope=lambda: None,
                            call=call)
    assert r["answer"]["evidencia"] == [
        dict(n=1, cita=FIRST+"\n"), dict(n=1, cita=SECOND),
    ]


def legacy(text, source, citation, patch=None):
    data = {1: row(1, source), 2: row(2, THIRD, document_id="another", source_id="other")}
    limits = {n: (1, r["line_end"]) for n, r in data.items()}
    call = Mock(return_value=dict(parches=patch or []))
    result = repair_references("Consulta", answer((1, citation), text=text),
                               seal_ranges(data, limits), limits, call, legacy=True)
    return result


def test_legacy_cannot_claim_a_partial_number():
    r = legacy("Se dan 20 días [1].", "Se dan 120 días para contestar.", "20 días para contestar.")
    assert r["issues"]


def test_legacy_fails_closed_on_other_document():
    r = legacy("La comisión resuelve [1].", FIRST, THIRD)
    assert not r["called"] and r["issues"][0]["code"] == "other_passage"


def test_cannot_silently_drop_negation_with_an_unrelated_patch():
    r = legacy("Pueden ampliarse los cupos [1].",
               "En ningún caso pueden ampliarse los cupos.\n" + SECOND,
               "pueden ampliarse los cupos.", [dict(n=1, inicio=2, fin=2)])
    assert r["issues"] and "ningún" in r["answer"]["evidencia"][0]["cita"]


def test_only_one_unambiguous_missing_marker():
    r = legacy("Se exige escrito.", FIRST, FIRST, [VALID])
    assert r["answer"]["respuesta"] == "Se exige escrito. [1]" and not r["issues"]
    assert r["answer"]["estado"] == "completa"


def test_no_marker_from_huge_number():
    r = legacy("Texto [" + "7"*6000 + "].", FIRST, FIRST)
    assert not r["called"] and r["issues"]
