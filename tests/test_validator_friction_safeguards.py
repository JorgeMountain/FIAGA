"""Pruebas independientes (normas sintéticas) para validadores internos de borrador."""

from __future__ import annotations

import pytest
from test_answer_details import fixture as detail_fixture
from test_answer_details import word_range
from test_claim_attribution import inquiry as petition_inquiry
from test_claim_grounding import verdict
from test_draft_engine import engine as draft_engine
from test_draft_engine import finding as draft_finding
from test_draft_engine import inquiry as draft_inquiry
from test_draft_engine import proposed_plan
from test_draft_engine import support as draft_support

from pqrs_claro.answer_coverage import (
    _contains_identity,
    authority_hints,
    detail_issues,
    materialize_detailed_units,
)
from pqrs_claro.claim_grounding import _limitation, grounding
from pqrs_claro.models import DomainError
from pqrs_claro.request_requirements import build_requirements

# =====================================================================
# Batería A · answer_coverage: preposiciones, contracciones y fragmentos
# =====================================================================


def _authority_case(source_text, member_text, draft_text, selected_text):
    request, index, aliases, proposal = detail_fixture()
    key = next(iter(index))
    index[key]["quote"] = source_text
    lines_count = len(source_text.splitlines())
    citation = {"chunk_id": "S1", "line_start": 1, "line_end": lines_count}
    proposal.update(
        citations=[citation],
        details=[
            {
                "kind": "authority",
                "citation": citation,
                "members": [word_range(source_text, member_text)],
                "reason": "Identifica la autoridad competente.",
            }
        ],
    )
    units = materialize_detailed_units([proposal], request, index, aliases)
    draft = {"paragraphs": [{"text": draft_text, "cited_chunk_ids": [key]}], "pending": []}
    checks = [
        {
            "detail_id": "U1-K1",
            "status": "answered",
            "pending_indexes": [],
            "explanation": "El borrador conserva la autoridad.",
            "evidence": [
                {"paragraph_index": 0, "member_index": 1, **word_range(draft_text, selected_text)}
            ],
        }
    ]
    return units, checks, draft


@pytest.mark.parametrize(
    "source_text,member_text,draft_text,selected_text",
    [
        (
            "La prórroga será autorizada por el Decano del programa.\n",
            "por el Decano",
            "La autorización de la prórroga corresponde al Decano del programa.",
            "al Decano",
        ),
        (
            "La prórroga será autorizada por el Decano del programa.\n",
            "por el Decano",
            "El Decano autoriza la prórroga.",
            "Decano",
        ),
        (
            "La decisión la adopta el Decano previa revisión.\n",
            "el Decano",
            "La decisión corresponde al Decano previa revisión.",
            "Decano",
        ),
        (
            "La decisión la adopta el Decano previa revisión.\n",
            "el Decano",
            "Con concepto del Decano se adopta la decisión.",
            "Decano",
        ),
        (
            "El trámite se radica ante la Secretaría de Laboratorio.\n",
            "ante la Secretaría de Laboratorio",
            "La Secretaría de Laboratorio recibe el trámite.",
            "Secretaría de Laboratorio",
        ),
        (
            "Requiere autorización previa del Consejo Superior Universitario.\n",
            "del Consejo Superior Universitario",
            "El Consejo Superior Universitario otorga la autorización previa.",
            "Consejo Superior Universitario",
        ),
        (
            "Con concepto del Vicerrector Administrativo se aprueba la prórroga.\n",
            "del Vicerrector Administrativo",
            "El Vicerrector Administrativo emite el concepto previo.",
            "Vicerrector Administrativo",
        ),
        (
            "El estudio de costos de la Vicerrectoría Administrativa define el cupo.\n",
            "de la Vicerrectoría Administrativa",
            "La Vicerrectoría Administrativa realiza el estudio de costos.",
            "Vicerrectoría Administrativa",
        ),
        (
            "Se paga a favor de la Contraloría General de Antioquia.\n",
            "de la Contraloría General de Antioquia",
            "La destinataria es la Contraloría General de Antioquia.",
            "Contraloría General de Antioquia",
        ),
        (
            "Se presenta con la recomendación de los respectivos consejos de las\n"
            "unidades académicas.\n",
            "recomendación de los respectivos consejos de las\nunidades académicas.",
            "Se presenta con la recomendación de los respectivos consejos de las "
            "unidades académicas; luego decide el Comité.",
            "recomendación de los respectivos consejos",
        ),
        (
            "Se presenta con la recomendación de los respectivos consejos de las\n"
            "unidades académicas.\n",
            "recomendación de los respectivos consejos de las\nunidades académicas.",
            "Se presenta con la recomendación de los respectivos consejos de las "
            "unidades académicas; luego decide el Comité.",
            "respectivos consejos de las unidades académicas;",
        ),
    ],
)
def test_authority_tolerates_leading_preposition_and_el_contractions(
    source_text, member_text, draft_text, selected_text
):
    units, checks, draft = _authority_case(source_text, member_text, draft_text, selected_text)
    assert detail_issues(units, checks, draft) == []
    hints = authority_hints(draft["paragraphs"], units)
    assert hints or _contains_identity(member_text, draft_text)


@pytest.mark.parametrize(
    "draft_text,selected_text",
    [
        ("La prórroga corresponde al Vicerrector del programa.", "al Vicerrector"),
        ("La prórroga corresponde a la instancia competente.", "la instancia competente"),
        ("La prórroga corresponde al Consejo de Facultad.", "Consejo de Facultad"),
    ],
)
def test_authority_still_blocks_substituted_or_generic_organs(draft_text, selected_text):
    units, checks, draft = _authority_case(
        "La prórroga será autorizada por el Decano del programa.\n",
        "por el Decano",
        draft_text,
        selected_text,
    )
    issues = detail_issues(units, checks, draft)
    assert any(i["code"] == "answer_detail_omitted" for i in issues)


@pytest.mark.parametrize(
    "draft_text,selected_text",
    [
        (
            "Se presenta con la recomendación de los respectivos consejos; "
            "luego decide el Comité.",
            "recomendación de los respectivos consejos",
        ),
        (
            "Se presenta con la recomendación de los respectivos consejos; "
            "de las unidades académicas decide el Comité.",
            "recomendación de los respectivos consejos",
        ),
        (
            "Se presenta con la recomendación de los respectivos consejos "
            "de la sede central.",
            "recomendación de los respectivos consejos",
        ),
        (
            "Se presenta con los respectivos consejos de las unidades académicas; "
            "luego decide el Comité.",
            "respectivos consejos de las unidades académicas;",
        ),
        (
            "Se exige recomendación previa; los respectivos consejos de las "
            "unidades académicas deciden el trámite.",
            "respectivos consejos de las unidades académicas",
        ),
    ],
)
def test_authority_right_expansion_fails_closed_when_tail_missing_or_across_break(
    draft_text, selected_text
):
    units, checks, draft = _authority_case(
        "Se presenta con la recomendación de los respectivos consejos de las\n"
        "unidades académicas.\n",
        "recomendación de los respectivos consejos de las\nunidades académicas.",
        draft_text,
        selected_text,
    )
    issues = detail_issues(units, checks, draft)
    assert any(i["code"] == "answer_detail_omitted" for i in issues)


@pytest.mark.parametrize(
    "bad_fragment",
    [
        "y",
        "de Cerámica y",
        "de las sedes regionales presentarán",
        "del",
        "Comité de",
    ],
)
def test_malformed_authority_fragments_are_rejected_at_materialization(bad_fragment):
    request, index, aliases, proposal = detail_fixture()
    key = next(iter(index))
    source_text = (
        "El Comité de Cerámica y los jefes de las sedes regionales "
        "presentarán el plan del comité.\n"
    )
    index[key]["quote"] = source_text
    citation = {"chunk_id": "S1", "line_start": 1, "line_end": 1}
    proposal.update(
        citations=[citation],
        details=[
            {
                "kind": "authority",
                "citation": citation,
                "members": [word_range(source_text, bad_fragment)],
                "reason": "Fragmento mal delimitado.",
            }
        ],
    )
    with pytest.raises(DomainError, match="fragmento incompleto o conector"):
        materialize_detailed_units([proposal], request, index, aliases)


def test_out_of_range_detail_member_reports_exact_valid_word_bounds_and_recovers_in_plan():
    request = draft_inquiry(description="Indique qué comité aprueba el manual del vivero.")
    request["request_requirements"] = build_requirements(request)
    quote = (
        "Artículo 1. Disposición general del vivero.\n"
        "El Comité de Botánica aprueba el manual de préstamo.\n"
    )
    src = draft_support(
        category="institutional_norm",
        role="rule",
        title="Acuerdo 740 de 2022",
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
            "claim": "El Comité de Botánica aprueba el manual.",
            "citations": [{"chunk_id": "S1", "line_start": 2, "line_end": 2}],
            "reason": "Responde la autoridad.",
            "details": [
                {
                    "kind": "authority",
                    "citation": {"chunk_id": "S1", "line_start": 2, "line_end": 2},
                    # Palabras 1..2 pertenecen a la línea 1, fuera de línea 2.
                    "members": [{"word_start": 1, "word_end": 2}],
                    "reason": "Identifica la autoridad.",
                }
            ],
            "no_details_reason": "",
        }
    ]
    good_plan = proposed_plan()
    good_plan["coverage_units"] = [
        {
            **bad_plan["coverage_units"][0],
            "details": [
                {
                    "kind": "authority",
                    "citation": {"chunk_id": "S1", "line_start": 2, "line_end": 2},
                    "members": [word_range(quote, "Comité de Botánica")],
                    "reason": "Identifica la autoridad.",
                }
            ],
        }
    ]
    # Falla dos veces con rango fuera de pasaje y se recupera en el 3er intento acotado.
    worker, calls = draft_engine(bad_plan, bad_plan, good_plan)
    plan = worker.plan(request, found)
    assert len(calls) == 3
    assert plan["coverage_units"][0]["details"][0]["members"][0]["quote"] == "Comité de Botánica"
    assert "admiten las palabras" in calls[1]["input"]


# =====================================================================
# Batería B · document_delivery: identified_copy y cautelas de no entrega
# =====================================================================


def _copy_record(
    paragraph_text,
    *,
    availability="identified_copy",
    role="document",
    use="document_delivery",
    is_latest=True,
    collection_id="normas-sinteticas",
    request_description=(
        "Entregar copia digital simple de la Resolución Rectoral 88101 de marzo de 2024."
    ),
):
    req = {
        "id": "P2",
        "case_id": "caso-copia-sintetico",
        "title": "Copia simple",
        "description": request_description,
        "allowed_collection_ids": ["normas-sinteticas"],
        "context": {},
    }
    quote = (
        "RESOLUCIÓN RECTORAL 88101\n"
        "12 de marzo de 2024\n"
        "Por la cual se fijan las tarifas del observatorio astronómico.\n"
    )
    src = {
        "source_id": "doc_88101",
        "document_id": "doc_88101",
        "chunk_id": "doc_88101:1:1:3",
        "version": 1,
        "sha256": "c" * 64,
        "is_latest": is_latest,
        "category": "institutional_norm",
        "case_id": None,
        "collection_id": collection_id,
        "title": "Resolución Rectoral 88101 de 2024",
        "filename": "resolucion_88101.pdf",
        "role": role,
        "validity": "unknown",
        "review_status": "pending",
        "method": "native",
        "needs_review": False,
        "page": 1,
        "line_start": 1,
        "line_end": 3,
        "quote": quote,
    }
    rec = {
        "request_id": "P2",
        "case_id": "caso-copia-sintetico",
        "available_supports": [src],
        "supports": [src],
        "sufficiency": {
            "coverage": [
                {
                    "aspect": "Copia de la resolución",
                    "claim": "El archivo está localizado.",
                    "use": use,
                    "citations": [{"chunk_id": src["chunk_id"], "quote": quote}],
                    "explanation": "Identifica el archivo.",
                }
            ],
            "document_states": {
                "doc_88101": {
                    "availability": availability,
                    "authentication_requested": False,
                    "authenticity": "not_inferred_from_availability",
                    "delivery": "pending",
                }
            },
        },
        "citation_locations": [
            {
                "kind": "coverage",
                "aspect_index": 0,
                "citation_index": 0,
                "source_id": "doc_88101",
                "chunk_id": src["chunk_id"],
                "page": 1,
                "chunk_line_start": 1,
                "chunk_line_end": 3,
                "passage_line_start": 1,
                "passage_line_end": 3,
            }
        ],
    }
    paragraphs = [{"text": paragraph_text, "cited_chunk_ids": [src["chunk_id"]]}]
    return req, rec, paragraphs


def test_identified_copy_surfaces_availability_and_accepts_non_delivery_cautions():
    text = (
        "Se localizó el archivo conservado de la Resolución Rectoral 88101, "
        "de 12 de marzo de 2024, que fija las tarifas del observatorio astronómico. "
        "El archivo permite preparar la copia digital simple solicitada; "
        "esto no significa que ya haya sido entregada."
    )
    req, rec, paras = _copy_record(text)
    audit = grounding(rec, paras, request=req)
    assert "L1" in audit.identified_copies
    assert audit.prompt["identified_copy_passages"]["L1"]["availability"] == "identified_copy"
    assert audit.prompt["identified_copy_passages"]["L1"]["delivery"] == "pending"
    # T2 ("El archivo permite preparar...") queda atribuido localmente por FIAGA.
    local_codes = {k: v.code for k, v in audit.local.items()}
    assert "identified_copy_availability" in local_codes.values()
    # T1 (respaldado por L1) y T3 (cautela de no entrega) validan sin falsos rechazos.
    votes = []
    for st in audit.statements:
        if st["statement_id"] in audit.local:
            continue
        if "no significa" in st["text"]:
            votes.append(verdict(st["statement_id"], ids=[], status="limitation"))
        else:
            votes.append(verdict(st["statement_id"], ids=["L1"], status="supported"))
    checks, issues = audit.validate(votes)
    assert issues == []
    assert all(c["passed"] for c in checks)


@pytest.mark.parametrize(
    "caution,expected",
    [
        ("esto no significa que ya haya sido entregada.", True),
        ("no se afirma que ya haya sido entregada.", True),
        ("pero no informa que la copia haya sido entregada.", True),
        ("ello no implica que la copia haya sido certificada.", True),
        ("lo anterior no significa que el documento esté autenticado.", True),
        ("La copia ya fue entregada.", False),
        ("esto no significa que haya sido entregada porque se extravió.", False),
        ("no se afirma que haya sido entregada y se pagó la tarifa.", False),
    ],
)
def test_non_delivery_cautions_stay_strictly_bounded(caution, expected):
    assert _limitation(caution) is expected


@pytest.mark.parametrize(
    "kwargs",
    [
        {"availability": "candidate_only"},
        {"role": "rule"},
        {"use": "attributed_content"},
        {"is_latest": False},
        {"collection_id": "otra-coleccion"},
        {"request_description": "Explique qué tarifas fija la Resolución Rectoral 88101."},
    ],
)
def test_identified_copy_never_activates_without_verified_delivery_contract(kwargs):
    text = "El archivo permite preparar la copia digital simple solicitada."
    req, rec, paras = _copy_record(text, **kwargs)
    audit = grounding(rec, paras, request=req)
    assert audit.identified_copies == {}
    assert "identified_copy_passages" not in audit.prompt
    assert not audit.local


@pytest.mark.parametrize(
    "forbidden",
    [
        "El archivo permite preparar la copia certificada solicitada.",
        "El archivo permite preparar la copia oficial firmada.",
        "El archivo ya fue entregado al peticionario.",
        "El archivo permite preparar la copia simple y acredita su autenticidad.",
    ],
)
def test_identified_copy_never_clears_delivery_or_certification_claims(forbidden):
    req, rec, paras = _copy_record(forbidden)
    audit = grounding(rec, paras, request=req)
    assert not audit.local


# =====================================================================
# Batería C · claim_grounding: encabezados normativos y vigencia presupuestal
# =====================================================================


def _norm_grounding(
    *,
    title,
    chunk_quote,
    passage_line_start,
    passage_line_end,
    statement_text,
    category="institutional_norm",
    origin_selection=None,
    is_latest=True,
    request=None,
):
    lines = chunk_quote.splitlines(keepends=True)
    passage_quote = "".join(lines[passage_line_start - 1 : passage_line_end])
    src = {
        "source_id": "norm_syn_1",
        "document_id": "norm_syn_1",
        "chunk_id": "norm_syn_1:4:1:10",
        "version": 1,
        "sha256": "d" * 64,
        "is_latest": is_latest,
        "category": category,
        "case_id": None,
        "collection_id": "normas-sinteticas",
        "title": title,
        "filename": "norma_sintetica.pdf",
        "role": "rule",
        "validity": "unknown",
        "method": "native",
        "needs_review": False,
        "page": 4,
        "line_start": 1,
        "line_end": len(lines),
        "quote": chunk_quote,
    }
    if origin_selection:
        src["origin_selection"] = origin_selection
    rec = {
        "request_id": (request or {}).get("id", "P1"),
        "case_id": (request or {}).get("case_id", "caso-norma"),
        "available_supports": [src],
        "supports": [src],
        "sufficiency": {
            "coverage": [
                {
                    "aspect": "Regla normativa",
                    "claim": "Contenido de la regla.",
                    "use": "attributed_content",
                    "citations": [{"chunk_id": src["chunk_id"], "quote": passage_quote}],
                    "explanation": "Pasaje literal.",
                }
            ]
        },
        "citation_locations": [
            {
                "kind": "coverage",
                "aspect_index": 0,
                "citation_index": 0,
                "source_id": "norm_syn_1",
                "chunk_id": src["chunk_id"],
                "page": 4,
                "chunk_line_start": 1,
                "chunk_line_end": len(lines),
                "passage_line_start": passage_line_start,
                "passage_line_end": passage_line_end,
            }
        ],
    }
    paras = [{"text": statement_text, "cited_chunk_ids": [src["chunk_id"]]}]
    return grounding(rec, paras, request=request)


def test_enclosing_article_and_verified_norm_header_ground_typed_references():
    chunk = (
        "ACUERDO SUPERIOR 730\n"
        "15 de marzo de 2021\n"
        "Artículo 14. Préstamos especiales del observatorio.\n"
        "Parágrafo 2. El plazo máximo de devolución es de 10 días hábiles.\n"
    )
    audit = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=chunk,
        passage_line_start=4,
        passage_line_end=4,
        statement_text=(
            "El parágrafo 2 del artículo 14 del Acuerdo Superior 730 de 2021 "
            "fija un plazo máximo de 10 días hábiles."
        ),
    )
    assert "L1" not in audit.prompt["passages"] or "_norm_act" not in audit.prompt["passages"]["L1"]
    _, issues = audit.validate([verdict("T1", ids=["L1"], status="supported")])
    assert issues == []


def test_multipage_norm_and_budget_scope_year_ground_typed_refs_only():
    chunk = (
        "Artículo 29. Reporte anual de equipos.\n"
        "Parágrafo 1. El reporte deberá entregarse antes del 15 de marzo.\n"
    )
    audit = _norm_grounding(
        title="Acuerdo Superior 845 · 2019/08/10 · código 991122 · Estatuto de Laboratorios",
        chunk_quote=chunk,
        passage_line_start=2,
        passage_line_end=2,
        statement_text=(
            "En el parágrafo 1 del artículo 29 del Acuerdo Superior 845, "
            "el reporte debe entregarse antes del 15 de marzo."
        ),
    )
    assert audit.validate([verdict("T1", ids=["L1"], status="supported")])[1] == []

    budget_chunk = "Artículo 8. El fondo de laboratorios se cubre con recursos propios.\n"
    budget_title = (
        "Acuerdo Superior 910 de 2025 (2025-11-20) — "
        "Por el cual se aprueba el Presupuesto General para la vigencia 2026"
    )
    audit_budget = _norm_grounding(
        title=budget_title,
        chunk_quote=budget_chunk,
        passage_line_start=1,
        passage_line_end=1,
        statement_text=(
            "En relación con el presupuesto de 2026 consultado, el artículo 8 "
            "indica que el fondo de laboratorios se cubre con recursos propios."
        ),
    )
    assert audit_budget.validate([verdict("T1", ids=["L1"], status="supported")])[1] == []

    # Declaración pura de período consultado con año verificado en el original de la petición.
    req = petition_inquiry(
        "En el presupuesto de la Universidad para 2026, ¿con qué recursos se cubre el fondo?"
    )
    audit_decl = _norm_grounding(
        title=budget_title,
        chunk_quote=budget_chunk,
        passage_line_start=1,
        passage_line_end=1,
        statement_text="El período consultado es el presupuesto de la Universidad para 2026.",
        request=req,
    )
    assert audit_decl.statements[0].get("request_periods")
    assert audit_decl.validate([verdict("T1", ids=[], status="limitation")])[1] == []


@pytest.mark.parametrize(
    "bad_statement,expected_codes",
    [
        # Nunca convertir el número del acto o del artículo en una cantidad sustantiva.
        ("El plazo es de 14 días hábiles.", {"number_outside_lines"}),
        ("Se autorizaron 730 equipos para el observatorio.", {"number_outside_lines"}),
        ("Se pagaron $730 en 2021.", {"number_outside_lines"}),
        # Acto, subtipo o año incorrectos siguen estrictamente bloqueados.
        (
            "El parágrafo 2 del artículo 14 del Acuerdo Superior 731 fija 10 días.",
            {"wrong_act", "number_outside_lines"},
        ),
        (
            "El parágrafo 2 del artículo 14 del Acuerdo Académico 730 fija 10 días.",
            {"wrong_act", "number_outside_lines"},
        ),
        (
            "El parágrafo 2 del artículo 14 del Acuerdo Superior 730 de 2020 fija 10 días.",
            {"wrong_act", "number_outside_lines"},
        ),
        (
            "El parágrafo 2 del artículo 13 del Acuerdo Superior 730 fija 10 días.",
            {"wrong_article", "number_outside_lines"},
        ),
        # Cita textual entre comillas sigue exigiendo presencia literal en el pasaje.
        (
            "El texto dice literalmente «Acuerdo Superior 730» y fija 10 días.",
            {"quote_outside_lines"},
        ),
    ],
)
def test_norm_header_never_hides_wrong_numbers_wrong_acts_or_nonliteral_quotes(
    bad_statement, expected_codes
):
    chunk = (
        "ACUERDO SUPERIOR 730\n"
        "15 de marzo de 2021\n"
        "Artículo 14. Préstamos especiales del observatorio.\n"
        "Parágrafo 2. El plazo máximo de devolución es de 10 días hábiles.\n"
    )
    audit = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=chunk,
        passage_line_start=4,
        passage_line_end=4,
        statement_text=bad_statement,
    )
    _, issues = audit.validate([verdict("T1", ids=["L1"], status="supported")])
    assert issues
    assert {i["code"] for i in issues} & expected_codes


@pytest.mark.parametrize(
    "bad_statement",
    [
        "En 2026 se ejecutó el mantenimiento de equipos.",
        "En relación con el presupuesto de 2027 consultado, el artículo 8 cubre el fondo.",
    ],
)
def test_budget_scope_year_never_authorizes_factual_year_or_other_year(bad_statement):
    audit = _norm_grounding(
        title=(
            "Acuerdo Superior 910 de 2025 (2025-11-20) — "
            "Por el cual se aprueba el Presupuesto General para la vigencia 2026"
        ),
        chunk_quote="Artículo 8. El fondo de laboratorios se cubre con recursos propios.\n",
        passage_line_start=1,
        passage_line_end=1,
        statement_text=bad_statement,
    )
    _, issues = audit.validate([verdict("T1", ids=["L1"], status="supported")])
    assert any(i["code"] == "number_outside_lines" for i in issues)


def test_non_normative_source_never_receives_norm_header_metadata():
    audit = _norm_grounding(
        title="Acuerdo Superior 730 de 2021",
        chunk_quote="Artículo 14. Regla.\nParágrafo 2. Plazo de 10 días.\n",
        passage_line_start=2,
        passage_line_end=2,
        statement_text="El artículo 14 del Acuerdo Superior 730 fija 10 días.",
        category="historical_response",
    )
    assert audit.passage_meta == {}
    _, issues = audit.validate([verdict("T1", ids=["L1"], status="supported")])
    assert any(i["code"] == "number_outside_lines" for i in issues)


def test_two_cited_documents_never_cross_attribute_or_crash_identified_copy():
    req, rec, _ = _copy_record("placeholder")
    src_a = rec["supports"][0]
    quote_b = (
        "RESOLUCIÓN RECTORAL 99202\n"
        "20 de abril de 2024\n"
        "Por la cual se reglamentan los laboratorios de física.\n"
    )
    src_b = {
        **src_a,
        "source_id": "doc_99202",
        "document_id": "doc_99202",
        "chunk_id": "doc_99202:1:1:3",
        "sha256": "e" * 64,
        "title": "Resolución Rectoral 99202 de 2024",
        "filename": "resolucion_99202.pdf",
        "quote": quote_b,
    }
    rec["supports"] = [src_a, src_b]
    rec["available_supports"] = [src_a, src_b]
    rec["sufficiency"]["coverage"].append(
        {
            "aspect": "Otro archivo candidato",
            "claim": "El archivo es solo candidato.",
            "use": "document_delivery",
            "citations": [{"chunk_id": src_b["chunk_id"], "quote": quote_b}],
            "explanation": "Candidato.",
        }
    )
    rec["sufficiency"]["document_states"]["doc_99202"] = {
        "availability": "candidate_only",
        "authentication_requested": False,
        "authenticity": "not_inferred_from_availability",
        "delivery": "pending",
    }
    rec["citation_locations"].append(
        {
            "kind": "coverage",
            "aspect_index": 1,
            "citation_index": 0,
            "source_id": "doc_99202",
            "chunk_id": src_b["chunk_id"],
            "page": 1,
            "chunk_line_start": 1,
            "chunk_line_end": 3,
            "passage_line_start": 1,
            "passage_line_end": 3,
        }
    )
    # Probar ambos órdenes de citación: [identified_copy, candidate_only] y viceversa.
    for cited in ([src_a["chunk_id"], src_b["chunk_id"]], [src_b["chunk_id"], src_a["chunk_id"]]):
        paras = [
            {
                "text": "El archivo permite preparar la copia digital simple solicitada.",
                "cited_chunk_ids": cited,
            }
        ]
        audit = grounding(rec, paras, request=req)
        # Solo L1 (de doc_88101) puede aparecer en identified_copies; jamás L2 (doc_99202).
        assert list(audit.identified_copies.keys()) == ["L1"]
        assert audit.identified_copies["L1"]["source"] == "S1"
        # Con 2 documentos citados, "El archivo" es ambiguo: no se despeja localmente.
        assert not audit.local


def test_prose_mentioned_norm_never_replaces_enclosing_act_or_couples_with_article():
    chunk = (
        "Artículo 12. De conformidad con la Ley 80 de 1993 y el Decreto 111 de 1996,\n"
        "las adquisiciones del observatorio siguen el reglamento interno.\n"
        "Parágrafo 1. La entrega se efectúa en 5 días según la Ley 80 de 1993.\n"
    )
    # 1. La mención en prosa de "Ley 80 de 1993" en la línea 1 no reemplaza al Acuerdo 730.
    audit_ok = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=chunk,
        passage_line_start=3,
        passage_line_end=3,
        statement_text="El parágrafo 1 del artículo 12 del Acuerdo Superior 730 fija 5 días.",
    )
    assert audit_ok.passage_meta["L1"]["_norm_act"] == ("acuerdo", "superior", "730", "2021")
    assert audit_ok.validate([verdict("T1", ids=["L1"], status="supported")])[1] == []

    # 2. Acoplar el artículo 12 del Acuerdo 730 a la Ley 80 mencionada en el texto se bloquea.
    audit_bad = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=chunk,
        passage_line_start=3,
        passage_line_end=3,
        statement_text="El parágrafo 1 del artículo 12 de la Ley 80 de 1993 fija 5 días.",
    )
    _, issues = audit_bad.validate([verdict("T1", ids=["L1"], status="supported")])
    assert any(i["code"] in {"wrong_act", "number_outside_lines"} for i in issues)

    # 3. Si el encabezado aislado en línea 1 contradice el título, falla cerrado (sin _norm_act).
    conflict_chunk = (
        "ACUERDO SUPERIOR 999\n"
        "Artículo 12. Regla.\n"
        "Parágrafo 1. Plazo de 5 días.\n"
    )
    audit_conflict = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=conflict_chunk,
        passage_line_start=3,
        passage_line_end=3,
        statement_text="El Acuerdo Superior 999 fija 5 días.",
    )
    assert "_norm_act" not in audit_conflict.passage_meta.get("L1", {})
    _, conflict_issues = audit_conflict.validate([verdict("T1", ids=["L1"], status="supported")])
    assert conflict_issues


@pytest.mark.parametrize("article_num", [12, 18])
def test_quantity_matching_article_number_never_grounds_misattributed_article(article_num):
    chunk = (
        f"Artículo {article_num}. Reglas del observatorio.\n"
        f"Parágrafo 1. La entrega se efectúa en {article_num} días según la Ley 80 de 1993.\n"
    )
    # Acoplar el artículo del Acuerdo 730 a la Ley 80 debe fallar incluso si el plazo coincide.
    audit_bad = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=chunk,
        passage_line_start=2,
        passage_line_end=2,
        statement_text=(
            f"El artículo {article_num} de la Ley 80 de 1993 fija {article_num} días."
        ),
    )
    _, issues = audit_bad.validate([verdict("T1", ids=["L1"], status="supported")])
    assert any(i["code"] in {"wrong_act", "number_outside_lines"} for i in issues)

    # Sin número de acto en el título, la capa numérica (claim_origins) sigue bloqueándolo.
    audit_notitle = _norm_grounding(
        title="Reglamento Interno del Observatorio",
        chunk_quote=chunk,
        passage_line_start=2,
        passage_line_end=2,
        statement_text=(
            f"El artículo {article_num} de la Ley 80 de 1993 fija {article_num} días."
        ),
    )
    _, notitle_issues = audit_notitle.validate([verdict("T1", ids=["L1"], status="supported")])
    assert any(i["code"] == "number_outside_lines" for i in notitle_issues)

    # Sentido inverso: un número de artículo en el texto jamás respalda un plazo o cantidad.
    audit_reverse = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=f"Artículo {article_num}. Regla general sin plazo numérico.\n",
        passage_line_start=1,
        passage_line_end=1,
        statement_text=f"El artículo {article_num} fija un plazo de {article_num} días.",
    )
    _, rev_issues = audit_reverse.validate([verdict("T1", ids=["L1"], status="supported")])
    assert any(i["code"] == "number_outside_lines" for i in rev_issues)

    # Referencia plural legítima ("artículos 7 y 8") sigue pasando cuando ambos artículos constan.
    plural_chunk = "Artículo 7. Plan general.\nArtículo 8. Planes de unidades.\n"
    audit_plural = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=plural_chunk,
        passage_line_start=1,
        passage_line_end=2,
        statement_text="Los artículos 7 y 8 del Acuerdo Superior 730 regulan ambos planes.",
    )
    assert audit_plural.validate([verdict("T1", ids=["L1"], status="supported")])[1] == []


@pytest.mark.parametrize("art,days", [(12, 18), (18, 12)])
def test_singular_article_followed_by_and_deadline_is_never_parsed_as_article_list(art, days):
    quote = (
        f"La oficina concede 5 días según el artículo {art} y {days} días "
        "para la segunda solicitud.\n"
    )
    # 1. El plazo de `days` días SÍ está en el texto y debe aceptarse.
    audit_ok = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=quote,
        passage_line_start=1,
        passage_line_end=1,
        statement_text=f"La oficina concede {days} días para la segunda solicitud.",
    )
    assert audit_ok.validate([verdict("T1", ids=["L1"], status="supported")])[1] == []

    # 2. Convertir ese plazo en «artículo {days}» debe seguir bloqueado.
    audit_bad = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=quote,
        passage_line_start=1,
        passage_line_end=1,
        statement_text=f"El artículo {days} establece el plazo de la segunda solicitud.",
    )
    _, issues = audit_bad.validate([verdict("T1", ids=["L1"], status="supported")])
    assert any(i["code"] == "number_outside_lines" for i in issues)


@pytest.mark.parametrize("days", [5, 12])
def test_expanded_quote_with_heading_still_blocks_attributing_article_to_mentioned_norm(days):
    chunk = (
        "Artículo 12. Reglas del observatorio.\n"
        f"Parágrafo 1. La entrega se efectúa en {days} días según la Ley 80 de 1993.\n"
    )
    # Citar encabezado + parágrafo (líneas 1–2) NO legitima «artículo 12 de la Ley 80».
    audit_bad = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=chunk,
        passage_line_start=1,
        passage_line_end=2,
        statement_text=f"El artículo 12 de la Ley 80 de 1993 fija {days} días.",
    )
    _, issues = audit_bad.validate([verdict("T1", ids=["L1"], status="supported")])
    assert any(i["code"] == "wrong_act" for i in issues)

    # Incluso si el encabezado y la mención aparecen en la misma línea.
    same_line = f"Artículo 12. La entrega se efectúa en {days} días según la Ley 80 de 1993.\n"
    audit_same = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=same_line,
        passage_line_start=1,
        passage_line_end=1,
        statement_text=f"El artículo 12 de la Ley 80 de 1993 fija {days} días.",
    )
    _, same_issues = audit_same.validate([verdict("T1", ids=["L1"], status="supported")])
    assert any(i["code"] == "wrong_act" for i in same_issues)

    # Remisión real explícita en el cuerpo («el artículo 12 de la Ley 80 de 1993») SÍ se permite.
    real_xref = (
        "Artículo 12. Para entregas en 5 días se aplicará el artículo 12 de la Ley 80 de 1993.\n"
    )
    audit_xref = _norm_grounding(
        title="Acuerdo Superior 730 de 2021 (2021-03-15) — Reglamento del Observatorio",
        chunk_quote=real_xref,
        passage_line_start=1,
        passage_line_end=1,
        statement_text="El artículo 12 de la Ley 80 de 1993 aplica para las entregas en 5 días.",
    )
    assert audit_xref.validate([verdict("T1", ids=["L1"], status="supported")])[1] == []



