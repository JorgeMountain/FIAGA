"""Atribución de acto y artículo por enunciado en validación institucional."""

import pytest

from pqrs_claro.citation_identity import attribution_issue, check_attributions
from pqrs_claro.claim_grounding import _problem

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
    claim = "El artículo 5 del Acuerdo 121 fija el precio."
    answer = dict(
        respuesta=f"{claim} [3] Otra norma. [4]",
        evidencia=[dict(n=3, cita=QUOTE), dict(n=4, cita="Artículo 5. El precio.")],
    )
    rows = {3: dict(title=TITLE), 4: dict(title="Acuerdo 122")}
    units_single = [(0, len(claim), [3]), (len(claim) + 5, len(answer["respuesta"]), [4])]
    units_pair = [(0, len(claim), [3, 4])]
    assert check_attributions(answer, rows, units_single) == [
        dict(unit=1, n=3, code="wrong_article")
    ]
    assert check_attributions(
        dict(answer, respuesta=f"{claim} [3][4]"), rows, units_pair
    ) == [dict(unit=1, n=3, code="wrong_article")]


def test_institutional_location_cannot_turn_amount_into_act_or_article():
    evidence = [dict(locator="«" + TITLE + "» (página 1)", text=QUOTE)]
    assert _problem("Acuerdo 122", evidence) == "wrong_act"
    assert _problem("Artículo 122", evidence) == "wrong_article"
    assert _problem("Acuerdo 121", evidence) == "number_outside_lines"
    assert _problem("Artículo 4", evidence) is None
