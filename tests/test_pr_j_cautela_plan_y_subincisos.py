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

from pqrs_claro.answer_coverage import detail_issues, materialize_detailed_units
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
        "El pasaje no documenta la fecha ni la hora.",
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
        "El pasaje no documenta el pago en virtud de que el contrato venció.",
        "El pasaje no documenta el pago por consiguiente el contrato venció.",
        "El pasaje no documenta el pago por ende el contrato venció.",
        "El pasaje no documenta el pago tras comprobar que el contrato venció.",
        "El pasaje no documenta el pago que la Tesorería efectuó ayer.",
        "El pasaje no documenta que el Rector autorizó el giro.",
        "El pasaje no documenta la copia cuya entrega confirmó el director.",
        "El pasaje no documenta el pago efectuado ayer por Tesorería.",
        "El pasaje no documenta el reintegro efectuado el viernes pasado.",
        "El pasaje no documenta el pago (el banco confirmó el giro).",
        "El pasaje no documenta el pago, se realizó ayer.",
        "El pasaje no documenta el pago y certifica la entrega.",
        "El pasaje no documenta un pago de 2028.",
        "El pasaje no documenta el pago de diez pesos.",
        "El pasaje no documenta el pago de veinticinco pesos.",
        "El pasaje no documenta el pago de dieciséis salarios mínimos.",
        "El pasaje no documenta el pago de treinta y un millones de pesos.",
        "El pasaje no documenta el pago —la Tesorería confirmó el giro—.",
        "El pasaje no documenta el pago -la entidad entregó la copia-.",
        "El pasaje no documenta el pago mediante el cual la Universidad canceló la deuda.",
        "El pasaje no documenta el pago pese a la confirmación del giro por la Tesorería.",
        "El pasaje no documenta el giro efectuado durante la sesión inaugural.",
        "El pasaje no documenta «el pago».",
        "El pasaje no documenta 'la entrega'.",
        "El pasaje no documenta ‘el pago’.",
    ],
)
def test_documenta_limitation_blocks_external_facts_clauses_quotes_and_quantities(text):
    g = audit(record(True, text), inquiry())
    assert g.validate([_limit(s["statement_id"]) for s in g.statements])[1]


# =====================================================================
# 2. Planificador: diagnóstico con palabras numeradas, recuperación
#    inequívoca dentro de la cita y aviso explícito sin ocultar errores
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


@pytest.mark.parametrize(
    "verb", ["presentarán", "presentan", "deben presentar", "radican", "someterán", "propondrán"]
)
def test_planner_recovers_full_authority_name_in_citation_and_preserves_lexical_obligation(verb):
    request = draft_inquiry(
        description="Indique qué autoridades presentan y aprueban el plan del observatorio."
    )
    request["request_requirements"] = build_requirements(request)
    quote = (
        "Artículo 1. Plan del observatorio.\n"
        f"Los decanos y directores de las sedes técnicas {verb} el plan al Director General.\n"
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
    worker, calls = draft_engine(bad_plan, bad_plan, bad_plan)
    plan = worker.plan(request, found)
    assert len(calls) == 3
    assert "palabras recibidas" in calls[1]["input"]
    # Recupera inequívocamente la denominación completa dentro de la misma cita:
    # conserva ambas obligaciones léxicas sin perder «decanos y directores...».
    details = plan["coverage_units"][0]["details"]
    quotes = [d["members"][0]["quote"] for d in details]
    assert quotes == ["decanos y directores de las sedes técnicas", "Director General."]
    # Un borrador que solo nombra al Director General sigue objetado por detail_issues.
    partial_draft = {
        "paragraphs": [
            {
                "text": "El plan se presenta al Director General.",
                "cited_chunk_ids": [src["chunk_id"]],
            }
        ],
        "pending": [],
    }
    issues = detail_issues(
        plan["coverage_units"],
        [
            {
                "detail_id": "U1-K2",
                "status": "answered",
                "pending_indexes": [],
                "explanation": "Nombra al Director General.",
                "evidence": [
                    {
                        "paragraph_index": 0,
                        "member_index": 1,
                        **word_range(partial_draft["paragraphs"][0]["text"], "Director General."),
                    }
                ],
            }
        ],
        partial_draft,
    )
    assert any(i["code"] == "detail_review_incomplete" for i in issues)


@pytest.mark.parametrize("length", [65, 1950, 2000])
def test_planner_unrecoverable_fragment_leaves_explicit_warning_even_with_other_valid_details(
    length,
):
    request = draft_inquiry(description="Indique qué autoridades intervienen en el plan.")
    request["request_requirements"] = build_requirements(request)
    quote = (
        "Los decanos y directores de las sedes técnicas presentarán el plan al Director General.\n"
    )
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
            "claim": "Los decanos y directores presentan el plan al Director General.",
            "reason": "R" * length,
            "citations": [{"chunk_id": "S1", "line_start": 1, "line_end": 1}],
            "details": [
                {
                    "kind": "authority",
                    "citation": {"chunk_id": "S1", "line_start": 1, "line_end": 1},
                    "members": [word_range(quote, "y")],
                    "reason": "Conector suelto irrecuperable.",
                },
                {
                    "kind": "authority",
                    "citation": {"chunk_id": "S1", "line_start": 1, "line_end": 1},
                    "members": [word_range(quote, "Director General.")],
                    "reason": "Autoridad válida.",
                },
            ],
            "no_details_reason": "",
        }
    ]
    worker, calls = draft_engine(bad_plan, bad_plan, bad_plan)
    plan = worker.plan(request, found)
    assert len(calls) == 3
    unit = plan["coverage_units"][0]
    assert [d["members"][0]["quote"] for d in unit["details"]] == ["Director General."]
    assert "Aviso de planificación" in unit["reason"] and "«y»" in unit["reason"]
    assert len(unit["reason"]) <= 2000
    assert unit["reason"].startswith("R")
    assert unit["reason"].endswith(
        "Verifique y conserve todas las autoridades de las citas literales."
    )


def test_planner_fallback_never_masks_structural_cardinality_range_or_contradiction_errors():
    request = draft_inquiry(description="Indique qué autoridades intervienen en el plan.")
    request["request_requirements"] = build_requirements(request)
    quote = (
        "Los decanos y directores de las sedes técnicas presentarán el plan al Director General.\n"
        "El consejo académico emite concepto.\n"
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
    cit1 = {"chunk_id": "S1", "line_start": 1, "line_end": 1}

    invalid_cases = [
        # 1. Dos miembros en una misma autoridad (cardinalidad inválida).
        (
            [
                {
                    "kind": "authority",
                    "citation": cit1,
                    "members": [
                        word_range(quote, "decanos y"),
                        word_range(quote, "Director General."),
                    ],
                    "reason": "Cardinalidad inválida.",
                }
            ],
            "",
        ),
        # 2. Miembro fuera de las líneas de su cita.
        (
            [
                {
                    "kind": "authority",
                    "citation": cit1,
                    "members": [word_range(quote, "El consejo")],
                    "reason": "Fuera de cita.",
                }
            ],
            "",
        ),
        # 3. Motivo contradictorio junto a un detalle mal formado.
        (
            [
                {
                    "kind": "authority",
                    "citation": cit1,
                    "members": [word_range(quote, "y")],
                    "reason": "Contradictorio.",
                }
            ],
            "No hay detalles.",
        ),
    ]
    for details, no_details_reason in invalid_cases:
        bad_plan = proposed_plan()
        bad_plan["coverage_units"] = [
            {
                "requirement_id": "R1",
                "role": "required_answer",
                "claim": "Regla del plan.",
                "reason": "Responde autoridades.",
                "citations": [{"chunk_id": "S1", "line_start": 1, "line_end": 2}],
                "details": details,
                "no_details_reason": no_details_reason,
            }
        ]
        worker, _ = draft_engine(bad_plan, bad_plan, bad_plan)
        with pytest.raises(DomainError):
            worker.plan(request, found)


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


def test_overlapping_subrequests_inherit_named_norms_from_distributive_following_sentence():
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


_DUAL_HEAD = (
    "¿Cuál es el mínimo de cupos de Física y cuál el de Química? "
    "Contrasten las resoluciones 91100 y 91200 e indiquen también"
)


@pytest.mark.parametrize(
    "lines,specs",
    [
        # Preguntas independientes con «también / por separado / en otro asunto».
        (
            [
                "¿Cuándo abre la cafetería del campus? Por separado, también solicito información",
                "sobre la duración del taller en el Acuerdo 842 de 2019.",
            ],
            [
                ("P1", 1, 1, "¿Cuándo abre la cafetería del campus?"),
                ("P2", 1, 2, "Duración del taller en el Acuerdo 842 de 2019."),
            ],
        ),
        (
            [
                "¿Cuándo abre la cafetería del campus? "
                "¿Qué beneficios contempla también el Acuerdo 842 de 2019?",
            ],
            [
                ("P1", 1, 1, "¿Cuándo abre la cafetería del campus?"),
                ("P2", 1, 1, "¿Qué beneficios contempla también el Acuerdo 842 de 2019?"),
            ],
        ),
        # Continuaciones con vigencia, sustitución, conflicto o aplicación personal/familiar.
        (
            [_DUAL_HEAD, "si siguen rigiendo."],
            [
                ("P1", 1, 1, "Informar el mínimo de cupos de Física."),
                ("P2", 1, 2, "Contrastar las resoluciones 91100 y 91200 y si siguen rigiendo."),
            ],
        ),
        (
            [_DUAL_HEAD, "si han sido sustituidas."],
            [
                ("P1", 1, 1, "Informar el mínimo de cupos de Física."),
                ("P2", 1, 2, "Contrastar si han sido sustituidas."),
            ],
        ),
        (
            [_DUAL_HEAD, "qué disposición prima si son incompatibles."],
            [
                ("P1", 1, 1, "Informar el mínimo de cupos de Física."),
                ("P2", 1, 2, "Indicar qué disposición prima si son incompatibles."),
            ],
        ),
        (
            [_DUAL_HEAD, "cuál se impone en caso de discrepancia."],
            [
                ("P1", 1, 1, "Informar el mínimo de cupos de Física."),
                ("P2", 1, 2, "Indicar cuál se impone en caso de discrepancia."),
            ],
        ),
        (
            [_DUAL_HEAD, "si podría solicitar la exención."],
            [
                ("P1", 1, 1, "Informar el mínimo de cupos de Física."),
                ("P2", 1, 2, "Indicar si podría solicitar la exención."),
            ],
        ),
        (
            [_DUAL_HEAD, "si mi hija tiene derecho a la exención."],
            [
                ("P1", 1, 1, "Informar el mínimo de cupos de Física."),
                ("P2", 1, 2, "Indicar si mi hija tiene derecho a la exención."),
            ],
        ),
    ],
)
def test_forward_continuation_never_leaks_across_topic_switches_or_sensitive_questions(
    lines, specs
):
    reqs = _split_case(lines, specs)
    assert _normative_description_only(reqs["P1"]) is False


@pytest.mark.parametrize(
    "topic", ["prima de servicios", "prima de Navidad", "prima técnica", "materia prima"]
)
def test_prima_as_a_noun_is_not_a_conflict_between_norms(topic):
    question = f"¿Qué indica el Acuerdo 842 de 2019 sobre la {topic}?"
    reqs = _split_case([question], [("P1", 1, 1, question)])
    assert _normative_description_only(reqs["P1"]) is True


@pytest.mark.parametrize(
    "conflict",
    ["cuál prima", "cuál de las dos prima", "si prima la primera", "qué resolución prima"],
)
def test_prima_as_a_verb_still_requires_a_conflict_check(conflict):
    text = f"Comparen las resoluciones 91100 y 91200 e indiquen {conflict}."
    reqs = _split_case([text], [("P1", 1, 1, text)])
    assert _normative_description_only(reqs["P1"]) is False


@pytest.mark.parametrize("transition", ["Cambiando de tema, ", ""])
@pytest.mark.parametrize(
    "question",
    [
        "¿Cuál es el horario de la cafetería del campus?",
        "¿Cuál es el horario de la cafetería y cuál el de la biblioteca?",
    ],
)
def test_distributive_reference_in_next_sentence_needs_a_linked_comparison(question, transition):
    lines = [
        f"{question} {transition}comparen las resoluciones rectorales",
        "91100 y 91200 sobre matrícula e indiquen la tarifa de cada una.",
    ]
    reqs = _split_case(
        lines,
        [("P1", 1, 1, question), ("P2", 1, 2, "Indicar la tarifa de cada resolución.")],
    )
    assert _normative_description_only(reqs["P1"]) is False


@pytest.mark.parametrize(
    "ending",
    [
        "si son todavía obligatorias",
        "si aún tienen fuerza obligatoria",
        "si mis hijos pueden solicitar la exención",
        "si mi hijo menor tiene derecho al descuento",
        "cuál tiene prioridad si difieren",
        "cuál se debe preferir en caso de discrepancia",
    ],
)
def test_sensitive_continuation_protects_both_requests_even_if_summary_omits_it(ending):
    lines = [
        "¿Cuál es el mínimo de cupos de Física y cuál el de Química? Contrasten las resoluciones",
        f"91100 y 91200 e indiquen la tarifa de cada una y {ending}.",
    ]
    reqs = _split_case(
        lines,
        [
            ("P1", 1, 1, "Informar el mínimo de cupos de Física."),
            ("P2", 1, 2, "Indicar la tarifa de las resoluciones 91100 y 91200."),
        ],
    )
    assert _normative_description_only(reqs["P1"]) is False
    assert _normative_description_only(reqs["P2"]) is False


def test_misaligned_source_ref_fails_closed_in_forward_inheritance():
    lines = [
        "¿Cuál es el mínimo de cupos de Física y cuál el de Química? Contrasten las resoluciones",
        "91100 y 91200 e indiquen también la tarifa de cada una.",
    ]
    reqs = _split_case(
        lines,
        [
            ("P1", 1, 1, "Informar el mínimo de cupos de Física."),
            ("P2", 1, 2, "Contrastar las resoluciones 91100 y 91200."),
        ],
    )
    reqs["P1"]["source_refs"][0]["quote"] = "Texto alterado fuera del original"
    assert _normative_description_only(reqs["P1"]) is False
