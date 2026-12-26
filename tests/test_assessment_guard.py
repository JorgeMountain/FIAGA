"""Entradas sintéticas por la misma materialización local de una lectura remota."""

from copy import deepcopy

import pytest

from pqrs_claro.assessment_guard import risk_flags, route
from pqrs_claro.request_requirements import build_requirements
from pqrs_claro.source_assessment import OpenAISourceAssessor, _SourceSelection
from pqrs_claro.source_passages import diagnostic


def point(description="Indique la fecha de cierre."):
    request = dict(id="p", case_id="exp", description=description, allowed_collection_ids=[])
    return {**request, "request_requirements": build_requirements(request)}


def source(**changes):
    return {
        "source_id": "doc-v3", "document_id": "doc", "chunk_id": "doc-3",
        "sha256": "a" * 64, "version": 3, "extraction_revision": 1,
        "title": "Calendario", "filename": "Calendario.pdf", "category": "case_evidence",
        "case_id": "exp", "validity": "not_applicable", "review_status": "reviewed",
        "is_latest": True, "method": "native", "needs_review": False,
        "extraction_status": "ready", "page": 2, "line_start": 4, "line_end": 5,
        "quote": "Calendario académico\nFecha de cierre: 12 de abril de 2025.",
        **changes,
    }


def read(request, candidate, *, role="fact", use="attributed_content", claim=None, line=2):
    quote = candidate["quote"].splitlines(True)[line - 1]
    cid = candidate["chunk_id"]
    selection = _SourceSelection(
        status="references_found", summary="Lectura del pasaje indicado.",
        missing=[], warnings=[], coverage_complete=True,
        supports=[dict(chunk_id=cid, role=role, reason="Contiene el pasaje pedido.")],
        coverage=[dict(
            aspect="Contenido", use=use, claim=claim or quote.strip(),
            citations=[dict(chunk_id=cid, quote=quote)],
            explanation="Transcripción del dato pedido.",
            application=dict(status="not_requested", explanation="Lectura literal.",
                             uncertainty_indexes=[]),
        )],
        requirement_checks=[dict(requirement_id="R1", status="supported", coverage_indexes=[0],
                                 explanation="Se responde con el pasaje.")],
    )
    result = OpenAISourceAssessor._materialize(selection, request, [candidate])
    result["analysis_diagnostic"] = diagnostic("validated", attempts=1)
    result["citation_locations"] = [dict(
        kind="coverage", aspect_index=0, citation_index=0, chunk_id=cid,
        source_id=candidate["source_id"], page=candidate["page"],
        chunk_line_start=candidate["line_start"], chunk_line_end=candidate["line_end"],
        passage_line_start=line, passage_line_end=line)]
    return result


def test_exact_date_and_immutable_decision():
    request, s = point(), source()
    assert not route(request, [s])
    result = read(request, s)
    before = deepcopy((request, s, result))
    assert not risk_flags(request, [s], result)
    assert before == (request, s, result)


def test_copy_requires_header_identity_and_future_delivery():
    request = point("Remita copia del Acta 52 de 2024.")
    s = source(title="Acta 52 de 2024", quote="Acta 52 de 2024\nTexto del acta.")
    assert not route(request, [s])
    assert route(request, [dict(s, quote="Mención del Acta 52 de 2024")])
    assert route(request, [dict(s, quote="Acta 52 de 2023")])
    result = read(request, s, role="document", use="document_delivery", line=1)
    assert not risk_flags(request, [s], result)
    result.update(checks=[], actions=[])
    assert risk_flags(request, [s], result) == ["controls"]


def test_article_requires_literal_number_without_legal_application():
    request = point("¿Qué dice el artículo 5 del Acuerdo 23?")
    s = source(category="institutional_norm", case_id=None, validity="current",
               title="Acuerdo 23", quote="Acuerdo 23\nArtículo 5. La sesión será pública.")
    assert not route(request, [s])
    result = read(request, s, role="rule", use="rule")
    assert not risk_flags(request, [s], result)
    result["sufficiency"]["coverage"][0]["application"]["status"] = "supported"
    assert risk_flags(request, [s], result)
    assert route(request, [dict(s, validity="unknown")])
    assert route(request, [dict(s, quote="Artículo 15. Texto distinto.")])
    assert route(point("¿Qué dice el artículo 5 aplicable a mi caso?"), [s])


def test_cell_requires_exact_row_sheet_column_and_verified_value():
    request = point("Indique el valor de la hoja Costos fila 23.")
    meta = dict(lane="tabular", sheet_id="x1", excel_row_num=23, sheet_name="Costos",
                row_data={"Valor": "$ 4.250", "Código": "A"})
    s = source(filename="inventario.xlsx", retrieval_metadata=meta,
               line_start=23, line_end=23, location_kind="section",
               quote="Hoja: Costos (fila Excel 23)\nValor: $ 4.250 | Código: A")
    assert not route(request, [s])
    result = read(request, s, claim="Valor: $ 4.250")
    assert not risk_flags(request, [s], result)
    for claim in ["Valor: $ 4.25", "Valor: 4250 USD", "Código: A", "Total: $ 4.250"]:
        result["sufficiency"]["coverage"][0]["claim"] = claim
        assert risk_flags(request, [s], result)
    for description in ("Valor de la hoja Costos fila 2", "Valor de la hoja Costos",
                        "Valor de la hoja Costos2000 fila 23",
                        "Suma del valor de la hoja Costos fila 23"):
        assert route(point(description), [s])
    assert route(request, [dict(s, retrieval_metadata={**meta, "row_example": True})])
    assert route(request, [dict(s, retrieval_metadata={**meta, "row_data": {"Valor": "$ 0"}})])


@pytest.mark.parametrize("description", [
    "Indique la fecha de cierre y cuál es el valor acordado.",
    "¿Cuál es la fecha de cierre vigente?", "¿Cuándo se pagó a Tesorería?",
    "Indique el nombre de quien continúa en el cargo.",
    "Indique la fecha de la prórroga del contrato.", "¿Cuál fue la fecha del giro?",
    "¿Qué dice el artículo 5 para mi caso?", "Explique el valor.",
    "Remita copia del acta.", "Compare la fecha del otrosí y del contrato.",
])
def test_complex_requests_never_use_low_effort(description):
    assert route(point(description), [source()])


@pytest.mark.parametrize("changes", [
    {"case_id": "otro"}, {"collection_id": "cerrada"}, {"is_latest": False}, {"sha256": "a"},
    {"extraction_status": "partial"}, {"method": "ocr"}, {"needs_review": True},
    {"review_status": "pending"}, {"related_source_ids": ["otro"]},
    {"retrieval_metadata": {"partial_extract": True}},
    {"retrieval_metadata": {"review_only": True}},
    {"quote": "Fecha de cierre: 12 de abril de 2025 o 13 de mayo de 2025."},
])
def test_ineligible_and_additional_sources(changes):
    assert route(point(), [source(**changes)])
    assert route(point(), [source(), source(**changes)])


@pytest.mark.parametrize("changes", [
    {"request_requirements": []}, {"case_id": ""}, {"access_limited": True},
    {"_claims_to_verify": [{"claims": ["cotejo"]}]}, {"context": {"truncated": True}},
    {"context": {"ancestors": [{"description": "Otra condición"}]}},
    {"catalog_matches": [{"source_id": "otro"}]}, {"search_audit": {"retrieval_error": "X"}},
    {"_field_review": {"fields": {"amount": {"state": "conciliar"}}}},
    {"_field_review": {"matrix": {"date_conflicts": 1}}},
])
def test_incomplete_or_dependent_scope_is_not_eligible(changes):
    assert route({**point(), **changes}, [source()])


@pytest.mark.parametrize("path, value", [
    (("request_id",), "otro"), (("status",), "needs_evidence"),
    (("missing",), [{"kind": "document"}]), (("warnings",), ["conflicto"]),
    (("checks",), [{"blocks_approval": True}]), (("citation_locations",), []),
    (("citation_locations", 0, "page"), 3), (("citation_locations", 0, "chunk_line_start"), 1),
    (("citation_locations", 0, "passage_line_start"), 1),
    (("citation_locations", 0, "citation_index"), False),
    (("citation_locations", 0, "passage_line_end"), 3),
    (("supports", 0, "sha256"), "b" * 64), (("supports", 0, "case_id"), "otro"),
    (("sufficiency", "coverage_complete"), False), (("sufficiency", "requirement_checks"), []),
    (("sufficiency", "requirement_checks", 0, "coverage_indexes"), [False]),
    (("sufficiency", "uncertainties"), [{"basis": "contradiction"}]),
    (("sufficiency", "coverage", 0, "citations", 0, "quote"), "12 de abril de 2025"),
    (("sufficiency", "coverage", 0, "claim"), "Fecha de cierre: 12 de mayo de 2025."),
    (("sufficiency", "coverage", 0, "claim"), "Fecha de cierre: 21 de abril de 2025."),
    (("sufficiency", "coverage", 0, "claim"), "Sin fecha de cierre: 12 de abril de 2025."),
    (("sufficiency", "coverage", 0, "explanation"), "Cierre en 12 de mayo de 2025."),
    (("sufficiency", "coverage", 0, "explanation"), "Monto de $ 125.457."),
    (("sufficiency", "coverage", 0, "explanation"), "Persiste una contradicción."),
])
def test_any_doubt_rejects_fast_result(path, value):
    request, s = point(), source()
    result = read(request, s)
    target = result
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert risk_flags(request, [s], result)


def test_malformed_result_is_rejected_without_echoing_content():
    assert route(point(), []) == ["candidate_count"]
    assert risk_flags(point(), [source()], {"secret": "prueba"}) == ["invalid_result"]
