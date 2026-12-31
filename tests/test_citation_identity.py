"""Atribución por enunciado y ampliación condicionada al rango visible."""

import pytest

from pqrs_claro.citation_identity import attribution_issue, check_attributions
from pqrs_claro.claim_grounding import _problem
from pqrs_claro.line_support import extend_support, masked_passage
from pqrs_claro.literal_ranges import materialize_with_trace, seal_ranges
from pqrs_claro.public_support import _units
from tests.test_citation_context import cite, draft
from tests.test_line_support import public

TITLE = "Acuerdo Académico 121 · 2024/02/29 · prueba"
QUOTE = "Artículo 4. Se ofrecen 122 créditos."


@pytest.mark.parametrize("text,expected", [
    ("El Acuerdo Académico 122 exige 122 créditos.", "wrong_act"),
    ("El Acuerdo 121 de 2023 regula la matrícula.", "wrong_act"),
    ("La Resolución 121 fija los requisitos.", "wrong_act"),
    ("Según el Acuerdo Superior 121 se ofrecen 122 créditos.", "wrong_act"),
    ("El artículo 122 exige 122 créditos.", "wrong_article"),
    ("El artículo 4 del Acuerdo 121 ofrece 122 créditos.", None),
    ("El pasaje no permite confirmar el contenido del Acuerdo 122.", None),
])
def test_explicit_identity(text, expected):
    assert attribution_issue(text, [(TITLE, QUOTE)]) == expected


def test_amendments_need_explicit_reference_and_separate_semantic_check():
    text = "El Acuerdo 119 perdió vigencia."
    assert attribution_issue(text, [(TITLE, "Se deroga el Acuerdo 119.")]) is None
    assert attribution_issue(text, [(TITLE, "Se deroga el Acuerdo 1190.")]) == "wrong_act"


def test_never_borrow_article_from_different_marker_or_act():
    answer = dict(respuesta="El artículo 5 del Acuerdo 121 fija el precio. [3] Otra norma. [4]",
                  evidencia=[dict(n=3, cita=QUOTE), dict(n=4, cita="Artículo 5. El precio.")])
    rows = {3: dict(title=TITLE), 4: dict(title="Acuerdo 122")}
    for text in (answer["respuesta"], "El artículo 5 del Acuerdo 121 fija el precio. [3][4]"):
        assert check_attributions(dict(answer, respuesta=text), rows, _units(text)) == [
            dict(unit=1, n=3, code="wrong_article")]


def test_institutional_location_cannot_turn_amount_into_act_or_article():
    evidence = [dict(locator="«" + TITLE + "» (página 1)", text=QUOTE)]
    assert _problem("Acuerdo 122", evidence) == "wrong_act"
    assert _problem("Artículo 122", evidence) == "wrong_article"
    assert _problem("Acuerdo 121", evidence) == "number_outside_lines"
    assert _problem("Artículo 4", evidence) is None


RULE = ("Parágrafo 1. Cuando una oficina central de registro municipal de visitantes no exista, "
        "las autoridades administrativas regionales designarán un delegado.\n")
NEXT = "Artículo 20. El trámite será gratuito.\nContacto secretaria@example.org"
CONDITION = ("Si una oficina central de registro municipal de visitantes no existe, "
             "las autoridades administrativas regionales designan un delegado. [7]")


def _expand(text=CONDITION, rule=RULE, *, modify=False, lo=1):
    raw = public(rule + NEXT)
    n = 1 + rule.count("\n")
    proposal = draft(text, cite(7, n, n))
    bounds = {7: (lo, n + 1)}
    sealed = seal_ranges({7: masked_passage(raw)}, bounds)
    if modify:
        raw["version"] += 1
    result, actions = extend_support(proposal, sealed, bounds, originals={7: raw})
    if actions:
        answer, issues, trace = materialize_with_trace(result, sealed, bounds)
        assert not issues and trace[-1]["line_start"] == 1
        assert answer["respuesta"] == text and answer["evidencia"][-1]["cita"] == rule
    return actions


def test_full_conditional_paragraph_without_reading_hidden_footer():
    assert _expand() == [dict(code="linked_lines_added", n=7, inicio=1, fin=1)]


@pytest.mark.parametrize("kwargs", [
    dict(text=CONDITION.replace("no existe", "existe")),
    dict(text=CONDITION.replace("designan", "no designan")),
    dict(text=CONDITION.replace("un delegado", "2 delegados")),
    dict(text=CONDITION.replace("designan", "según el artículo 20 designan")),
    dict(text=CONDITION.replace("[7]", "[7][8]")),
    dict(rule=RULE + RULE), dict(lo=2), dict(modify=True),
    dict(rule=RULE.replace("delegado.", "delegado de secretaria@example.org.")),
])
def test_do_not_expand_with_ambiguity_or_changed_context(kwargs):
    assert not _expand(**kwargs)
