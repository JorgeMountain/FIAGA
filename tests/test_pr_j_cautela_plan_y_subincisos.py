"""Pruebas sintéticas independientes para PR J: cautela «documenta», planificador y sub-incisos."""

from __future__ import annotations

import pytest
from test_answer_details import fixture as detail_fixture
from test_answer_details import word_range
from test_claim_attribution import audit, inquiry
from test_claim_grounding import record, verdict
from test_draft_engine import engine as draft_engine
from test_draft_engine import finding as draft_finding
from test_draft_engine import inquiry as draft_inquiry
from test_draft_engine import proposed_plan
from test_draft_engine import support as draft_support

from pqrs_claro.answer_coverage import materialize_detailed_units
from pqrs_claro.claim_grounding import _limitation
from pqrs_claro.models import DomainError
from pqrs_claro.request_requirements import build_requirements
from pqrs_claro.source_context import build_source_requests
from pqrs_claro.source_sufficiency import _normative_description_only

# =====================================================================
# 1. Cautela «El pasaje no documenta ...» (P06 A) + contrapruebas
# =====================================================================


def _limit(sid="T1"):
    return verdict(sid, [], "limitation")


@pytest.mark.parametrize(
    "text",
    [
        "El pasaje no documenta la realización de un pago concreto en ese período.",
        "Los pasajes no documentan el envío efectivo de la copia solicitada.",
        "El fragmento no documenta si se realizó el pago del servicio.",
        "La fuente no documenta el resultado de la verificación solicitada.",
    ],
)
def test_documenta_limitation_passes_with_limitation_verdict(text):
    assert _limitation(text)
    g = audit(record(True, text), inquiry())
    assert not g.validate([_limit()])[1]
    assert g.validate([verdict(ids=[], status="unsupported")])[1]
    assert g.validate([verdict(status="limitation")])[1]


@pytest.mark.parametrize(
    "text",
    [
        "La entidad no documenta la realización de un pago concreto.",
        "El pasaje no documenta el pago porque el contrato venció.",
        "El pasaje no documenta el pago por cuanto venció el plazo.",
        "El pasaje no documenta el pago, se realizó ayer.",
        "El pasaje no documenta el pago y certifica la entrega.",
        "El pasaje no documenta un pago de 2028.",
        "El pasaje no documenta «el pago».",
    ],
)
def test_documenta_limitation_blocks_external_facts_causes_and_numbers(text):
    g = audit(record(True, text), inquiry())
    assert g.validate([_limit(s["statement_id"]) for s in g.statements])[1]


# =====================================================================
# 2. Planificador: diagnóstico con palabras numeradas y rescate seguro
#    en el último intento ante autoridad mal recortada (P25 C)
# =====================================================================


def test_malformed_authority_error_reports_unit_lines_and_numbered_words():
    request, index, aliases, proposal = detail_fixture()
    key = next(iter(index))
    source_text = (
        "Los decanos y directores de las dependencias técnicas presentarán el plan.\n"
    )
    index[key]["quote"] = source_text
    citation = {"chunk_id": "S1", "line_start": 1, "line_end": 1}
    proposal.update(
        citations=[citation],
        details=[
            {
                "kind": "authority",
                "citation": citation,
                "members": [word_range(source_text, "decanos y")],
                "reason": "Autoridad que presenta el plan.",
            }
        ],
    )
    with pytest.raises(DomainError) as exc_info:
        materialize_detailed_units([proposal], request, index, aliases)
    msg = str(exc_info.value)
    assert "fragmento incompleto o conector" in msg
    assert "U1" in msg and "S1" in msg and "2–3" in msg
    assert "2=decanos 3=y 4=directores" in msg


def test_planner_recovers_on_final_retry_when_only_one_authority_detail_is_malformed():
    request = draft_inquiry(
        description="Indique qué autoridades presentan y aprueban el plan del observatorio."
    )
    request["request_requirements"] = build_requirements(request)
    quote = (
        "Artículo 1. Plan del observatorio.\n"
        "Los decanos y directores de las sedes técnicas presentarán el plan al Director General.\n"
    )
    src = draft_support(
        category="institutional_norm",
        role="rule",
        title="Acuerdo Superior 750 de 2022",
        quote=quote,
        line_start=1,
        line_end=2,
    )
    found = draft_finding(supports=[src], missing=[])
    bad_plan = proposed_plan()
    bad_plan["coverage_units"] = [
        {
            "requirement_id": "R1",
            "role": "required_answer",
            "claim": "Los decanos y directores presentan el plan al Director General.",
            "reason": "Responde quién presenta y aprueba el plan.",
            "citations": [{"chunk_id": "S1", "line_start": 2, "line_end": 2}],
            "details": [
                {
                    "kind": "authority",
                    "citation": {"chunk_id": "S1", "line_start": 2, "line_end": 2},
                    "members": [word_range(quote, "decanos y")],
                    "reason": "Autoridad mal recortada.",
                },
                {
                    "kind": "authority",
                    "citation": {"chunk_id": "S1", "line_start": 2, "line_end": 2},
                    "members": [word_range(quote, "Director General.")],
                    "reason": "Autoridad que aprueba.",
                },
            ],
            "no_details_reason": "",
        }
    ]
    # Simula 3 intentos consecutivos devolviendo el mismo recorte mal delimitado «decanos y».
    worker, calls = draft_engine(bad_plan, bad_plan, bad_plan)
    plan = worker.plan(request, found)
    assert len(calls) == 3
    assert "palabras recibidas" in calls[1]["input"]
    assert "decanos" in calls[1]["input"]
    # Conserva la unidad y la autoridad válida («Director General.») sin abortar el borrador.
    assert len(plan["coverage_units"]) == 1
    details = plan["coverage_units"][0]["details"]
    assert len(details) == 1
    assert "Director General" in details[0]["members"][0]["quote"]


def test_planner_fallback_preserves_unit_when_all_authority_details_were_malformed():
    request = draft_inquiry(description="Indique quién presenta el plan del observatorio.")
    request["request_requirements"] = build_requirements(request)
    quote = "Los decanos y directores de las sedes técnicas presentarán el plan.\n"
    src = draft_support(
        category="institutional_norm",
        role="rule",
        title="Acuerdo Superior 750 de 2022",
        quote=quote,
        line_start=1,
        line_end=1,
    )
    found = draft_finding(supports=[src], missing=[])
    bad_plan = proposed_plan()
    bad_plan["coverage_units"] = [
        {
            "requirement_id": "R1",
            "role": "required_answer",
            "claim": "Los decanos y directores de las sedes técnicas presentan el plan.",
            "reason": "Responde quién presenta el plan.",
            "citations": [{"chunk_id": "S1", "line_start": 1, "line_end": 1}],
            "details": [
                {
                    "kind": "authority",
                    "citation": {"chunk_id": "S1", "line_start": 1, "line_end": 1},
                    "members": [word_range(quote, "decanos y")],
                    "reason": "Autoridad mal recortada.",
                }
            ],
            "no_details_reason": "",
        }
    ]
    worker, calls = draft_engine(bad_plan, bad_plan, bad_plan)
    plan = worker.plan(request, found)
    assert len(calls) == 3
    assert len(plan["coverage_units"]) == 1
    assert plan["coverage_units"][0]["details"] == []
    assert plan["coverage_units"][0]["no_details_reason"]


# =====================================================================
# 3. Sub-incisos con líneas solapadas y continuación normativa (P28 A)
# =====================================================================


def _split_case(lines, req_specs):
    text = "\n".join(lines)
    requests = []
    for rid, ls, le, desc in req_specs:
        requests.append(
            {
                "id": rid,
                "label": f"Solicitud {rid}",
                "title": desc[:60],
                "description": desc,
                "parent_id": None,
                "source_refs": [
                    {
                        "page": 1,
                        "line_start": ls,
                        "line_end": le,
                        "quote": "\n".join(lines[ls - 1 : le]),
                    }
                ],
            }
        )
    case = {
        "id": "case_pr_j",
        "identification": {"requests": requests},
        "pages": [{"number": 1, "text": text, "method": "native", "needs_review": False}],
    }
    return {r["id"]: r for r in build_source_requests(case)}


def test_overlapping_subrequests_inherit_named_norms_from_additive_following_sentence():
    lines = [
        "Encabezado de petición",
        "",
        "¿Cuál es el mínimo de cupos del taller de Física y cuál el del taller de",
        "Química? Contrasten las resoluciones rectorales 91100 y 91200 e indiquen también",
        "la tarifa en salarios mínimos de cada una.",
    ]
    reqs = _split_case(
        lines,
        [
            ("P1", 3, 4, "Informar el mínimo de cupos del taller de Física."),
            ("P2", 4, 5, "Informar el mínimo de cupos del taller de Química."),
            (
                "P3",
                4,
                5,
                "Contrastar las resoluciones rectorales 91100 y 91200 e indicar la tarifa.",
            ),
        ],
    )
    assert _normative_description_only(reqs["P1"]) is True
    assert _normative_description_only(reqs["P2"]) is True
    assert _normative_description_only(reqs["P3"]) is True


@pytest.mark.parametrize(
    "lines,specs",
    [
        # Preguntas independientes no solapadas sin continuación aditiva: P1 NO hereda norma.
        (
            [
                "¿En el campus cuándo abre la cafetería?",
                "¿Cuánto duraba el taller del Acuerdo 842 de 2019?",
            ],
            [
                ("P1", 1, 1, "¿En el campus cuándo abre la cafetería?"),
                ("P2", 2, 2, "¿Cuánto duraba el taller del Acuerdo 842 de 2019?"),
            ],
        ),
        # Preguntas independientes incluso solapadas en la misma línea sin conector aditivo.
        (
            [
                "¿Cuándo abre la cafetería del campus? ¿Cuánto duraba el",
                "taller del Acuerdo 842 de 2019?",
            ],
            [
                ("P1", 1, 1, "¿Cuándo abre la cafetería del campus?"),
                ("P2", 1, 2, "¿Cuánto duraba el taller del Acuerdo 842 de 2019?"),
            ],
        ),
        # Si la continuación siguiente pide vigencia, P1 y P2 DEBEN conservar control de vigencia.
        (
            [
                "¿Cuál es el mínimo de cupos del taller de Física y cuál el de",
                "Química? Indiquen también si siguen vigentes las resoluciones 91100 y 91200.",
            ],
            [
                ("P1", 1, 2, "Informar el mínimo de cupos del taller de Física."),
                ("P2", 1, 2, "Informar el mínimo de cupos del taller de Química."),
            ],
        ),
        # Si la continuación siguiente pide aplicación personal, P1 DEBE conservar control.
        (
            [
                "¿Cuál es el mínimo de cupos del taller de Física y cuál el de",
                "Química? Indiquen también si cumplo los requisitos de la Resolución 91100.",
            ],
            [
                ("P1", 1, 2, "Informar el mínimo de cupos del taller de Física."),
                ("P2", 1, 2, "Informar el mínimo de cupos del taller de Química."),
            ],
        ),
    ],
)
def test_forward_continuation_never_leaks_across_independent_questions_or_validity_demands(
    lines, specs
):
    reqs = _split_case(lines, specs)
    assert _normative_description_only(reqs["P1"]) is False
