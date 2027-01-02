"""Pruebas sintéticas independientes para PR F:
1) Consulta descriptiva con use='rule' y application='not_requested' -> advertencia, no bloqueo.
2) Herencia de norma nombrada en sub-incisos divididos de un mismo párrafo completo.
3) Normalización de ceros a la izquierda en identificación de actos (citation_identity / grounding).
"""

from __future__ import annotations

import pytest

from pqrs_claro.citation_identity import attribution_issue
from pqrs_claro.claim_grounding import _norm_passage_meta, _problem
from pqrs_claro.source_context import build_source_requests
from pqrs_claro.source_sufficiency import (
    _normative_description_only,
    metadata_check_required,
)
from tests.test_normative_attribution import normative
from tests.test_source_sufficiency import coverage, materialize, missing, request, selection


def _rule_selection(item, *, application="not_requested", use="rule", **changes):
    cov = coverage(item, use=use)
    cov["application"] = {
        "status": application,
        "uncertainty_indexes": [0] if application == "unresolved" else [],
        "explanation": "Evaluación sintética de aplicación.",
    }
    extra = {}
    if application == "unresolved":
        extra["uncertainties"] = [
            {
                "requirement_ids": ["R1"],
                "coverage_indexes": [0],
                "basis": "content_gap",
                "affected_claim": "Aplicación de la regla al caso consultado.",
                "why_unresolved": "Falta confirmar la vigencia o condición aplicable.",
                "required_check": "Verificar vigencia y condición aplicable de la norma.",
            }
        ]
        extra["requirement_checks"] = [
            {
                "requirement_id": "R1",
                "status": "pending",
                "coverage_indexes": [0],
                "missing_indexes": [],
                "uncertainty_indexes": [0],
                "explanation": "Falta confirmar la vigencia o condición aplicable.",
            }
        ]
        extra["coverage_complete"] = False
    return selection(
        [item],
        supports=[
            {
                "chunk_id": item["chunk_id"],
                "role": "rule",
                "reason": "Pasaje normativo sintético.",
            }
        ],
        coverage=[cov],
        **extra,
        **changes,
    )


def _reviewed_norm(**changes):
    return {**normative(), "review_status": "reviewed", **changes}


def _build_split_case(lines: list[str], specs: list[dict]) -> list[dict]:
    requests = []
    for spec in specs:
        s_line, e_line = spec["lines"]
        quote = "\n".join(lines[s_line - 1 : e_line])
        requests.append(
            {
                "id": spec["id"],
                "label": spec.get("label", spec["id"]),
                "title": spec.get("title", spec["description"]),
                "description": spec["description"],
                "parent_id": spec.get("parent_id"),
                "source_refs": [
                    {"page": 1, "line_start": s_line, "line_end": e_line, "quote": quote}
                ],
            }
        )
    case = {
        "id": "caso-sintetico-subincisos",
        "identification": {"subject": "Consulta sintética", "requests": requests},
        "pages": [
            {
                "number": 1,
                "text": "\n".join(lines),
                "method": "native",
                "needs_review": False,
            }
        ],
    }
    return build_source_requests(case, allowed_collection_ids=["historia-ficticia"])


# ---------------------------------------------------------------------------
# 1. Descriptive normative query with use="rule" and application="not_requested"
# ---------------------------------------------------------------------------


def test_descriptive_norm_with_rule_use_and_not_requested_waives_only_catalog_validity():
    inquiry = request("¿Qué horario prevé el artículo 7 del Acuerdo 842 de 2019 para el taller?")
    item = _reviewed_norm()
    result = materialize(inquiry, [item], _rule_selection(item, application="not_requested"))
    assert result["status"] == "references_found"
    assert result["missing"] == []
    assert any(
        d["decision"] == "non_blocking_metadata" and d["original"]["reason_code"] == "validity"
        for d in result["gap_decisions"]
    )
    assert any("no acredita vigencia" in w.lower() for w in result["warnings"])
    assert result["sufficiency"]["normative_description_only"] is True
    assert result["sufficiency"]["source_uses"][item["source_id"]] == ["rule"]
    assert result["sufficiency"]["source_applications"][item["source_id"]] == ["not_requested"]
    # Si review_status es pending sin recibo de procedencia, solo se dispensa
    # validity; provenance sigue bloqueando con use="rule".
    unreviewed = normative()
    res_pending = materialize(
        inquiry, [unreviewed], _rule_selection(unreviewed, application="not_requested")
    )
    assert res_pending["status"] == "needs_evidence"
    assert [m["reason_code"] for m in res_pending["missing"]] == ["provenance"]


@pytest.mark.parametrize("application", ["supported", "unresolved"])
def test_descriptive_norm_with_rule_use_and_active_application_stays_blocked(application):
    inquiry = request("¿Qué horario prevé el artículo 7 del Acuerdo 842 de 2019 para el taller?")
    if application == "unresolved":
        inquiry["request_requirements"] = [{"id": "R1", "text": inquiry["description"]}]
    item = _reviewed_norm()
    result = materialize(inquiry, [item], _rule_selection(item, application=application))
    assert result["status"] == "needs_evidence"
    assert any(m["reason_code"] == "validity" for m in result["missing"])


@pytest.mark.parametrize(
    "question",
    [
        "¿El Acuerdo 842 de 2019 continúa vigente para el taller?",
        "¿Me aplica el artículo 7 del Acuerdo 842 de 2019 este semestre?",
        "¿Cuál norma prevalece entre el Acuerdo 842 y el Acuerdo 915?",
        "¿Se anuló el Acuerdo 842 de 2019?",
        "¿Tengo que cumplir el requisito del Acuerdo 842 de 2019 este año?",
        "¿Cumplo los requisitos del artículo 7 del Acuerdo 527 para acceder al beneficio?",
        "Según el artículo 7 del Acuerdo 527, ¿reúno los requisitos para obtener la beca?",
        "¿Soy elegible para el apoyo del Acuerdo 842 si mi promedio es 4,1?",
        "¿Quedé exento del requisito con el Acuerdo 842 de 2019?",
        "¿El Acuerdo 842 mantiene su eficacia?",
        "¿Sigo obligado a pagar la matrícula conforme al Acuerdo 842?",
        "¿El Acuerdo 842 me da derecho al reconocimiento del beneficio?",
        "¿Qué dice el artículo 7 del Acuerdo 527 y cumplo yo sus requisitos?",
        "El Acuerdo 527 exige 80 %. Acredité 85 %. ¿Cumplo el requisito?",
        "¿Se admite mi solicitud bajo el Acuerdo 842?",
        "¿Cumplí los requisitos del artículo 7 del Acuerdo 527 de 2017 para acceder al beneficio?",
        (
            "¿Cumpliría los requisitos del artículo 7 del Acuerdo 527 de 2017 "
            "para acceder al beneficio?"
        ),
        "¿Sería elegible para el beneficio del Acuerdo 527 de 2017 si aprobé dos cursos?",
        (
            "Mi hija aprobó dos cursos. ¿Cumple los requisitos del artículo 7 del "
            "Acuerdo 527 de 2017 para acceder al beneficio?"
        ),
        (
            "¿Cumple el solicitante los requisitos del artículo 7 del Acuerdo 527 de 2017 "
            "si acreditó dos cursos?"
        ),
        (
            "Indicar si el solicitante cumple los requisitos del artículo 7 del "
            "Acuerdo 527 de 2017."
        ),
        "¿He cumplido los requisitos del Acuerdo 842 de 2019?",
        "¿Fui exento del pago según el Acuerdo 842 de 2019?",
    ],
)
def test_non_descriptive_norm_with_rule_use_and_not_requested_stays_blocked(question):
    inquiry = request(question)
    item = _reviewed_norm()
    result = materialize(inquiry, [item], _rule_selection(item, application="not_requested"))
    assert result["status"] == "needs_evidence"
    assert any(m["reason_code"] == "validity" for m in result["missing"])


@pytest.mark.parametrize(
    "question",
    [
        "¿Cumplo los requisitos del artículo 7 del Acuerdo 527 para acceder al beneficio?",
        "¿Cumplí los requisitos del artículo 7 del Acuerdo 527 para acceder al beneficio?",
        "¿Cumpliría los requisitos del artículo 7 del Acuerdo 527 para acceder al beneficio?",
        "¿Sería elegible para el beneficio del Acuerdo 527 si aprobé dos cursos?",
        (
            "Mi hija aprobó dos cursos. ¿Cumple los requisitos del artículo 7 del "
            "Acuerdo 527 para acceder al beneficio?"
        ),
        (
            "¿Cumple el solicitante los requisitos del artículo 7 del Acuerdo 527 "
            "si acreditó dos cursos?"
        ),
    ],
)
def test_personal_eligibility_with_expired_validity_period_stays_blocked(question):
    inquiry = request(question)
    inquiry["reference_date"] = "2026-12-15"
    item = _reviewed_norm(
        validity="current", validity_from="2017-01-01", validity_until="2018-12-31"
    )
    result = materialize(inquiry, [item], _rule_selection(item, application="not_requested"))
    assert result["status"] == "needs_evidence"
    assert any(m["reason_code"] == "validity" for m in result["missing"])


@pytest.mark.parametrize(
    "question",
    [
        "¿Qué requisitos describía el artículo 7 del Acuerdo 527 de 2017?",
        "Transcriba el artículo 7 del Acuerdo 527 de 2017.",
        (
            "Según el Acuerdo 842 de 2019, ¿qué beneficio recibe un estudiante "
            "si cumple los requisitos del artículo 7?"
        ),
    ],
)
def test_descriptive_requirement_questions_remain_unblocked_with_warning(question):
    inquiry = request(question)
    inquiry["reference_date"] = "2026-12-15"
    item = _reviewed_norm(
        validity="current", validity_from="2017-01-01", validity_until="2018-12-31"
    )
    result = materialize(inquiry, [item], _rule_selection(item, application="not_requested"))
    assert result["status"] == "references_found"
    assert result["missing"] == []
    assert any("no acredita vigencia" in w.lower() for w in result["warnings"])


@pytest.mark.parametrize(
    "reason,basis",
    [
        ("validity", "content_gap"),
        ("validity", "contradiction"),
        ("transcription", "unreadable"),
        ("provenance", "content_gap"),
    ],
)
def test_descriptive_rule_waiver_never_hides_material_gaps(reason, basis):
    inquiry = request("¿Qué horario prevé el artículo 7 del Acuerdo 842 de 2019 para el taller?")
    item = normative()
    result = materialize(
        inquiry,
        [item],
        _rule_selection(item, application="not_requested", missing=[missing(reason, basis)]),
    )
    assert result["status"] == "needs_evidence"
    assert any(m["basis"] == basis for m in result["missing"])


def test_descriptive_rule_waiver_never_waives_provenance_repealed_or_missing_application():
    item = normative()
    cov = {
        "source_uses": {item["source_id"]: ["rule"]},
        "source_applications": {item["source_id"]: ["not_requested"]},
        "normative_description_only": True,
        "attribution_only_allowed": True,
    }
    assert not metadata_check_required(item, cov, "validity")
    assert metadata_check_required(item, cov, "provenance")
    assert metadata_check_required(item, cov, "issued_version")
    assert metadata_check_required({**item, "validity": "repealed"}, cov, "validity")
    assert metadata_check_required({**item, "validity": "superseded"}, cov, "validity")
    # Sin source_applications explícito no se dispensa use="rule".
    assert metadata_check_required(
        item,
        {
            "source_uses": {item["source_id"]: ["rule"]},
            "normative_description_only": True,
            "attribution_only_allowed": True,
        },
        "validity",
    )
    # Con mezcla de not_requested y supported/unresolved no se dispensa.
    assert metadata_check_required(
        item,
        {**cov, "source_applications": {item["source_id"]: ["not_requested", "supported"]}},
        "validity",
    )


# ---------------------------------------------------------------------------
# 2. Split sub-requests inheriting a named norm from the same aligned paragraph
# ---------------------------------------------------------------------------


def test_split_subrequest_inherits_named_norm_from_own_verified_quote():
    lines = [
        "Solicitud de información sobre el taller de botánica.",
        "¿Qué condición adicional exige el artículo 4 del Acuerdo 842 de 2019",
        "y a qué laboratorio se adscribe el taller?",
    ]
    p1, p2 = _build_split_case(
        lines,
        [
            {
                "id": "P1",
                "description": (
                    "Indicar qué condición adicional exige el artículo 4 del Acuerdo 842 de 2019."
                ),
                "lines": (2, 3),
            },
            {
                "id": "P2",
                "description": "Indicar a qué laboratorio se adscribe el taller de botánica.",
                "lines": (2, 3),
            },
        ],
    )
    assert _normative_description_only(p1)
    assert _normative_description_only(p2)
    item = _reviewed_norm()
    req_checks = [
        {
            "requirement_id": req["id"],
            "status": "supported",
            "coverage_indexes": [0],
            "missing_indexes": [],
            "uncertainty_indexes": [],
            "explanation": "El pasaje identifica el laboratorio de adscripción.",
        }
        for req in p2["request_requirements"]
    ]
    res = materialize(
        p2,
        [item],
        _rule_selection(item, application="not_requested", requirement_checks=req_checks),
    )
    assert res["status"] == "references_found"
    assert res["missing"] == []


def test_split_subrequest_inherits_named_norm_across_overlapping_lines():
    lines = [
        "Consulta sobre tarifas del taller.",
        "Para el taller de cerámica, ¿las resoluciones rectorales 9101 y 9102",
        "fijaron el mismo valor en las modalidades virtual y presencial?",
        "Indiquen en cada una cómo se calcula el cupo mínimo de participantes.",
    ]
    p1, p2, p3 = _build_split_case(
        lines,
        [
            {
                "id": "P1",
                "description": (
                    "Indicar si las resoluciones rectorales 9101 y 9102 fijaron el mismo valor."
                ),
                "lines": (2, 3),
            },
            {
                "id": "P2",
                "description": "Indicar cómo se calcula el cupo mínimo en modalidad virtual.",
                "lines": (3, 4),
            },
            {
                "id": "P3",
                "description": "Indicar cómo se calcula el cupo mínimo en modalidad presencial.",
                "lines": (3, 4),
            },
        ],
    )
    assert _normative_description_only(p1)
    assert _normative_description_only(p2)
    assert _normative_description_only(p3)


def test_split_subrequest_inherits_across_anaphoric_next_line_same_paragraph():
    lines = [
        "Consulta sobre tarifas del taller.",
        "¿Las resoluciones rectorales 9101 y 9102 fijaron el mismo valor?",
        "Indiquen en cada una cómo se calcula el cupo mínimo.",
    ]
    p1, p2 = _build_split_case(
        lines,
        [
            {
                "id": "P1",
                "description": (
                    "Indicar si las resoluciones rectorales 9101 y 9102 fijaron el mismo valor."
                ),
                "lines": (2, 2),
            },
            {
                "id": "P2",
                "description": "Indicar cómo se calcula el cupo mínimo.",
                "lines": (3, 3),
            },
        ],
    )
    assert _normative_description_only(p1)
    assert _normative_description_only(p2)


@pytest.mark.parametrize(
    "lines,specs",
    [
        # 1) Si el mismo párrafo compartido pregunta por vigencia, P2 falla cerrado.
        (
            [
                "Consulta sobre el taller.",
                "¿El Acuerdo 842 de 2019 sigue vigente y a qué laboratorio se adscribe el taller?",
            ],
            [
                {
                    "id": "P1",
                    "description": "Indicar si el Acuerdo 842 sigue vigente.",
                    "lines": (2, 2),
                },
                {
                    "id": "P2",
                    "description": "Indicar a qué laboratorio se adscribe.",
                    "lines": (2, 2),
                },
            ],
        ),
        # 2) Si la línea anterior solapada pregunta por derogación/anulación, P2 falla cerrado.
        (
            [
                "Consulta sobre el taller.",
                "¿Se anuló el Acuerdo 842 de 2019 para las modalidades virtual",
                "y presencial? Indiquen en dicha norma cómo se calcula el cupo.",
            ],
            [
                {"id": "P1", "description": "Indicar si se anuló el Acuerdo 842.", "lines": (2, 3)},
                {"id": "P2", "description": "Indicar cómo se calcula el cupo.", "lines": (3, 3)},
            ],
        ),
        # 3) Dos preguntas separadas sin solapamiento ni anáfora NO heredan la norma.
        (
            [
                "Consulta general.",
                "¿Qué horario prevé el Acuerdo 842 de 2019?",
                "¿Qué requisitos exige la inscripción al observatorio?",
            ],
            [
                {
                    "id": "P1",
                    "description": "Indicar el horario del Acuerdo 842.",
                    "lines": (2, 2),
                },
                {
                    "id": "P2",
                    "description": "Indicar los requisitos de inscripción.",
                    "lines": (3, 3),
                },
            ],
        ),
        # 4) Dos ítems numerados distintos NO heredan aunque el segundo diga «en dicha norma».
        (
            [
                "Consulta numerada.",
                "1. ¿Qué horario prevé el Acuerdo 842 de 2019?",
                "2. Indiquen en dicha norma cómo se calcula el cupo.",
            ],
            [
                {"id": "P1", "description": "Indicar el horario del Acuerdo 842.", "lines": (2, 2)},
                {"id": "P2", "description": "Indicar cómo se calcula el cupo.", "lines": (3, 3)},
            ],
        ),
        # 5) Dos ítems numerados o literales en una misma línea (con o sin punto) NO heredan.
        (
            [
                "Consulta en línea.",
                "1. ¿Qué horario prevé el Acuerdo 842 de 2019? 2. ¿Cuál es el cupo mínimo?",
            ],
            [
                {"id": "P1", "description": "Indicar el horario del Acuerdo 842.", "lines": (2, 2)},
                {"id": "P2", "description": "Indicar cuál es el cupo mínimo.", "lines": (2, 2)},
            ],
        ),
        (
            [
                "Consulta en línea sin punto.",
                "1. Horas del taller del Acuerdo 842 de 2019 2. Horario del museo",
            ],
            [
                {"id": "P1", "description": "Informar las horas del taller.", "lines": (2, 2)},
                {"id": "P2", "description": "Informar el horario del museo.", "lines": (2, 2)},
            ],
        ),
        (
            [
                "Consulta con literales en línea.",
                "a) Horas del taller del Acuerdo 842 de 2019 b) Horario del museo",
            ],
            [
                {"id": "P1", "description": "Informar las horas del taller.", "lines": (2, 2)},
                {"id": "P2", "description": "Informar el horario del museo.", "lines": (2, 2)},
            ],
        ),
        # 6) Artículo «en el» o pronombre «en él» referido a otro sujeto NO heredan la norma.
        (
            [
                "Consulta general.",
                "¿Cuánto duraba el taller del Acuerdo 842 de 2019?",
                "¿En el campus cuándo abre la cafetería?",
            ],
            [
                {"id": "P1", "description": "Indicar cuánto duraba el taller.", "lines": (2, 2)},
                {
                    "id": "P2",
                    "description": "Precisar el horario de la cafetería en el campus.",
                    "lines": (3, 3),
                },
            ],
        ),
        (
            [
                "Consulta general.",
                "¿Cuánto duraba el taller del Acuerdo 842 de 2019?",
                "La biblioteca tiene un café. ¿Qué horario hay en él?",
            ],
            [
                {"id": "P1", "description": "Indicar cuánto duraba el taller.", "lines": (2, 2)},
                {
                    "id": "P2",
                    "description": "Precisar el horario del café en la biblioteca.",
                    "lines": (3, 3),
                },
            ],
        ),
        # 7) Dos preguntas independientes en la misma línea sin anáfora normativa NO heredan.
        (
            [
                "Consulta en línea.",
                "¿Cuánto duraba el taller del Acuerdo 842 de 2019? ¿A qué hora abre la cafetería?",
            ],
            [
                {"id": "P1", "description": "Indicar cuánto duraba el taller.", "lines": (2, 2)},
                {
                    "id": "P2",
                    "description": "Indicar a qué hora abre la cafetería.",
                    "lines": (2, 2),
                },
            ],
        ),
    ],
)
def test_split_subrequest_inheritance_fails_closed_on_validity_or_separate_questions(lines, specs):
    _, p2 = _build_split_case(lines, specs)
    assert not _normative_description_only(p2)


@pytest.mark.parametrize(
    "desc",
    [
        "Indicar el horario del taller del Acuerdo 842 de 2019.",
        "Indicar qué horario señala el Acuerdo 842 de 2019 para el taller.",
    ],
)
@pytest.mark.parametrize(
    "original_line",
    [
        "¿Sigue vigente el Acuerdo 842 de 2019 y cuál es el horario del taller?",
        "¿Se derogó el Acuerdo 842 de 2019 y cuál es el horario del taller?",
        "¿Me aplica el Acuerdo 842 de 2019 y cuál es el horario del taller?",
        "¿Prevalece el Acuerdo 842 de 2019 sobre el 843 y cuál es el horario del taller?",
        "Según el Acuerdo 842 de 2019, ¿puedo validar el curso y cuál es el horario del taller?",
    ],
)
def test_summarized_named_or_attributed_description_cannot_hide_original_validity_demand(
    desc, original_line
):
    lines = ["Consulta sobre el taller.", original_line]
    _, p2 = _build_split_case(
        lines,
        [
            {"id": "P1", "description": "Primer punto.", "lines": (2, 2)},
            {"id": "P2", "description": desc, "lines": (2, 2)},
        ],
    )
    assert not _normative_description_only(p2)


def test_parent_separated_by_blank_line_cannot_hide_validity_cue_in_child():
    lines = [
        "Acuerdo 842 de 2019",
        "",
        "¿Sigue vigente y qué horario tiene?",
    ]
    _, child = _build_split_case(
        lines,
        [
            {"id": "P1", "description": "Acuerdo 842 de 2019", "lines": (1, 1)},
            {
                "id": "P1.1",
                "parent_id": "P1",
                "description": "Indicar el horario del taller.",
                "lines": (3, 3),
            },
        ],
    )
    assert not _normative_description_only(child)


def test_later_sibling_validity_question_never_contaminates_earlier_descriptive_request():
    lines = [
        "¿Qué horario señala el Acuerdo 842 de 2019?",
        "¿Sigue vigente?",
    ]
    p1, p2 = _build_split_case(
        lines,
        [
            {
                "id": "P1",
                "description": "Indicar qué horario señala el Acuerdo 842 de 2019 para el taller.",
                "lines": (1, 1),
            },
            {"id": "P2", "description": "¿Sigue vigente?", "lines": (2, 2)},
        ],
    )
    assert _normative_description_only(p1)
    assert not _normative_description_only(p2)


def test_split_subrequest_inheritance_fails_closed_when_truncated_or_unaligned():
    lines = [
        "Consulta sobre el taller.",
        "¿Qué condición exige el artículo 4 del Acuerdo 842 de 2019",
        "y a qué laboratorio se adscribe el taller?",
    ]
    _, p2 = _build_split_case(
        lines,
        [
            {"id": "P1", "description": "Condición del Acuerdo 842.", "lines": (2, 3)},
            {"id": "P2", "description": "Laboratorio de adscripción.", "lines": (2, 3)},
        ],
    )
    assert _normative_description_only(p2)
    truncated = {**p2, "context": {**p2["context"], "truncated": True}}
    assert not _normative_description_only(truncated)
    doc_trunc = {
        **p2,
        "context": {
            **p2["context"],
            "document_context": {**p2["context"]["document_context"], "truncated": True},
        },
    }
    assert not _normative_description_only(doc_trunc)
    wrong_target = {**p2, "context": {**p2["context"], "target_request_id": "P1"}}
    assert not _normative_description_only(wrong_target)


def test_parent_named_norm_cannot_override_validity_cue_in_child_original_quote():
    lines = [
        "Respecto del Acuerdo 842 de 2019:",
        "¿El acuerdo sigue vigente y cuál es el horario del taller?",
    ]
    _, child = _build_split_case(
        lines,
        [
            {"id": "P1", "description": "Respecto del Acuerdo 842 de 2019:", "lines": (1, 1)},
            {
                "id": "P1.1",
                "parent_id": "P1",
                "description": "Indicar el horario del taller.",
                "lines": (2, 2),
            },
        ],
    )
    assert not _normative_description_only(child)


# ---------------------------------------------------------------------------
# 3. Leading-zero normalization in citation_identity & claim_grounding
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title,claim,expected",
    [
        (
            "Acuerdo Académico 0376 · 2010/05/20 · prueba sintética",
            "El artículo 6 del Acuerdo Académico 376 fija 80 % de asistencia.",
            None,
        ),
        (
            "Acuerdo Académico 0427 · 2013/06/12 · prueba sintética",
            "El Acuerdo Académico 427 señala la regla de calificaciones.",
            None,
        ),
        (
            "Resolución Rectoral 00342 de 2018 · prueba sintética",
            "La Resolución Rectoral 342 de 2018 establece el horario.",
            None,
        ),
        (
            "Acuerdo Académico 376 · 2010/05/20 · prueba sintética",
            "El artículo 6 del Acuerdo Académico 0376 fija 80 % de asistencia.",
            None,
        ),
        # Diferencias reales de número, año, clase o subtipo siguen siendo wrong_act.
        (
            "Acuerdo Académico 0376 · 2010/05/20 · prueba sintética",
            "El artículo 6 del Acuerdo Académico 377 fija 80 % de asistencia.",
            "wrong_act",
        ),
        (
            "Acuerdo Académico 0376 · 2010/05/20 · prueba sintética",
            "El artículo 6 del Acuerdo Académico 3760 fija 80 % de asistencia.",
            "wrong_act",
        ),
        (
            "Acuerdo Académico 0376 · 2010/05/20 · prueba sintética",
            "El artículo 6 del Acuerdo Superior 376 fija 80 % de asistencia.",
            "wrong_act",
        ),
        (
            "Acuerdo Académico 0376 · 2010/05/20 · prueba sintética",
            "El artículo 6 del Acuerdo Académico 376 de 2011 fija 80 % de asistencia.",
            "wrong_act",
        ),
    ],
)
def test_leading_zero_act_normalization_in_attribution_issue(title, claim, expected):
    quote = "Artículo 6. Se exige 80 % de asistencia."
    assert attribution_issue(claim, [(title, quote)]) == expected


def test_leading_zero_act_also_grounds_norm_meta_and_header_match():
    source = {
        "category": "institutional_norm",
        "is_latest": True,
        "validity": "unknown",
        "line_start": 1,
        "title": "Acuerdo Académico 0376 · 2010/05/20 · prueba sintética",
        "quote": "ACUERDO ACADÉMICO 376 DE 2010\nArtículo 6. Se exige 80 % de asistencia.",
    }
    passage = "Artículo 6. Se exige 80 % de asistencia."
    meta = _norm_passage_meta(source, passage, start=2)
    assert "_norm_act" in meta
    evidence = [{"locator": f"«{source['title']}» (página 1)", "text": passage, **meta}]
    assert (
        _problem(
            "El artículo 6 del Acuerdo Académico 376 exige 80 % de asistencia.",
            evidence,
        )
        is None
    )
    assert (
        _problem("El artículo 6 del Acuerdo Académico 377 exige 80 % de asistencia.", evidence)
        == "wrong_act"
    )
    assert (
        _problem("El artículo 6 del Acuerdo Académico 3760 exige 80 % de asistencia.", evidence)
        == "wrong_act"
    )
