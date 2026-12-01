"""Casos de períodos coordinados y alcance temporal común del escrito original."""

import pytest
from test_validity_coverage import _norm_chunk, _request, _rule_selection, _validity_missing

from pqrs_claro.request_requirements import SourceRequirementCheck
from pqrs_claro.source_assessment import OpenAISourceAssessor
from pqrs_claro.source_context import build_source_requests
from pqrs_claro.source_validity import extract_date_intervals


@pytest.mark.parametrize(
    "period,required",
    [
        ("las vigencias 2025 y 2027", True),
        ("las vigencias de 2025 y 2027", True),
        ("los periodos 2024, 2025 y 2027", True),
        ("las vigencias 2024 y 2025", False),
        ("las vigencias 2025 y 2026-1", False),
        ("del 1 al 20 de diciembre de 2017", True),
        ("entre el 1 de diciembre y el 20 de diciembre de 2017", True),
        ("del 13 al 20 de diciembre de 2017", False),
        ("los días 14 y 15 de diciembre de 2017", False),
        ("desde el 20 de noviembre hasta el 15 de diciembre de 2017", True),
        ("del 28 de junio de 2026 al 2 de julio", True),
    ],
)
def test_all_dates_of_the_requested_period_affect_the_materialized_check(period, required):
    req = _request(description=f"¿Qué plazo de liquidación se aplicaba para {period}?",
                   reference_date="2026-05-15")
    result = OpenAISourceAssessor._materialize(_rule_selection(), req, [_norm_chunk()])
    assert bool(_validity_missing(result)) is required


def test_range_across_new_year_inherits_the_preceding_year_for_december():
    bounds = extract_date_intervals("del 29 de diciembre al 4 de enero de 2020")
    assert [(first.isoformat(), last.isoformat()) for first, last, _ in bounds] == [
        ("2019-12-29", "2020-01-04")
    ]


@pytest.mark.parametrize(
    "scope,position,refs,required",
    [
        ("Todas las preguntas se refieren a contratos que se liquidan en julio de 2026.",
         0, "aligned", True),
        ("Todas las peticiones corresponden a julio de 2026.", 1, "aligned", True),
        ("Todas las peticiones corresponden a julio de 2026.", 2, "aligned", True),
        ("Asunto del escrito\nTodas las consultas abarcan las operaciones realizadas\n"
         "durante julio de 2026.", 0, "missing", True),
        ("Todas las consultas corresponden a junio de 2026\nMedellín, julio de 2028",
         0, "aligned", False),
        ("Para todas las preguntas, el período es julio de 2026.", 2, "unaligned", True),
        ("Período consultado: junio de 2026.", 0, "aligned", False),
        ("Mi petición se refiere al Acuerdo Superior 419 del 29 de abril de 2014.",
         0, "aligned", False),
        ("Sin declaración temporal común.", 0, "missing", False),
        ("Sin declaración temporal común.", 0, "unaligned", False),
        ("Sin declaración temporal común.", 0, "missing_sibling", False),
    ],
)
def test_common_date_scope_uses_original_statements_and_excludes_sibling_questions(
    scope, position, refs, required
):
    inquiry = "¿Cuál es el plazo máximo para liquidar un contrato?"
    sibling = "2. Para el período 2028, solicito copia de los informes."
    lines = [inquiry, sibling]
    lines[position:position] = scope.splitlines()
    requests = []
    for n, text in enumerate([inquiry, sibling], 1):
        number = lines.index(text) + 1
        references = [{"page": 1, "line_start": number, "line_end": number,
                       "quote": "Texto desalineado" if refs == "unaligned" else text}]
        if refs == "missing" or (n == 2 and refs == "missing_sibling"):
            references = []
        requests.append({"id": f"P{n}", "label": str(n), "title": text, "description": text,
                         "source_refs": references})
    case = {
        "id": "case-1",
        "received_at": "2026-05-15T12:00:00-05:00",
        "pages": [{"number": 1, "text": "\n".join(lines),
                   "method": "native", "needs_review": False}],
        "identification": {
            "subject": "Solicitud sobre contratación",
            "requests": requests,
        },
    }
    req = build_source_requests(case)[0]
    selection = _rule_selection().model_copy(update={
        "requirement_checks": [
            SourceRequirementCheck(requirement_id=r["id"], status="supported",
                                   coverage_indexes=[0], missing_indexes=[],
                                   explanation="Cubierto por el artículo citado.")
            for r in req["request_requirements"]
        ],
    })
    result = OpenAISourceAssessor._materialize(selection, req, [_norm_chunk()])
    assert bool(_validity_missing(result)) is required
