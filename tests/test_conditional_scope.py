from copy import deepcopy

import pytest

from pqrs_claro.conditional_scope import qualify_conditions

QUESTION = "La secretaría recibió la petición. ¿Qué pasa si interviene la comisión?"
RULE = ("Si la petición corresponde a un trámite autorizado por la secretaría, la comisión "
        "de carrera decidirá el recurso dentro del plazo.")
TEXT = ("Como la petición corresponde a un trámite autorizado por la secretaría, "
        "la comisión de carrera decidirá el recurso dentro del plazo. [7]")


def draft(text=TEXT, rule=RULE):
    return dict(respuesta=text, evidencia=[dict(n=7, cita=rule)], estado="completa")


def test_same_actor_different_function_is_not_proof():
    answer = draft()
    snapshot = deepcopy(answer)
    updated, changes, issues = qualify_conditions(QUESTION, answer)
    assert updated["respuesta"] == TEXT.replace("Como ", "Si ")
    assert changes == [dict(code="condition_restored", n=7, start=0, end=4, original="Como")]
    assert not issues and updated["evidencia"] == snapshot["evidencia"]
    assert answer == snapshot
    assert qualify_conditions(QUESTION, updated) == (updated, [], [])


@pytest.mark.parametrize("answer", [
    draft(rule=RULE.replace("Si ", "Cuando ")),
    draft(text=TEXT.replace("Como", "Si")),
    draft(text=TEXT.replace("Como", "«Como")),
    draft(text=TEXT.replace("[7]", "[8]")),
    draft(text=TEXT.replace("[7]", "\nOtra norma. [7]")),
    draft(text=TEXT.replace("la comisión de carrera decidirá el recurso", "se aprobará la beca")),
    draft(rule=RULE.replace("la petición", "el contrato")),
    dict(draft(), estado="abstencion"),
])
def test_other_rule_or_clause_without_support_remains_unchanged(answer):
    assert qualify_conditions(QUESTION, answer) == (answer, [], [])


def test_explicit_question_premise_stays_intact():
    assert qualify_conditions(TEXT, draft()) == (draft(), [], [])


@pytest.mark.parametrize("answer", [
    draft(text=TEXT.replace("[7]", "[7][9]")),
    draft(rule=RULE.replace("decidirá", "no decidirá")),
    draft(rule=RULE.replace("corresponde", "no corresponde")),
    draft(rule=RULE.replace("corresponde", "de 2019 corresponde")),
    draft(text=TEXT.replace("corresponde", "negada corresponde")),
])
def test_negative_or_ambiguous_rule_never_rewritten(answer):
    assert qualify_conditions(QUESTION, answer) == (
        answer, [], [dict(code="ambiguous_condition", n=7)])


def test_separate_clauses_use_original_offsets():
    answer = draft(text=TEXT + "\n" + TEXT.replace("Como", "Dado que"))
    updated, changes, issues = qualify_conditions(QUESTION, answer)
    assert not issues and len(changes) == 2
    assert updated["respuesta"] == "\n".join([TEXT.replace("Como", "Si")] * 2)


def test_emphasis_is_not_proof_of_another_function():
    text = TEXT.replace("la secretaría", "la propia secretaría")
    updated, changes, issues = qualify_conditions(QUESTION, draft(text=text))
    assert updated["respuesta"] == text.replace("Como ", "Si ")
    assert changes[0]["n"] == 7 and not issues
    assert qualify_conditions(TEXT, draft(text=text)) == (draft(text=text), [], [])


def test_do_not_remove_substantive_ownership():
    text = TEXT.replace("trámite autorizado", "trámite propio autorizado")
    assert qualify_conditions(QUESTION, draft(text=text)) == (
        draft(text=text), [], [dict(code="ambiguous_condition", n=7)])
