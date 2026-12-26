"""Un parcial solo transcribe el pasaje comprobado y enlazado a su inciso."""

from copy import deepcopy

import pytest
from test_evidence_partial import ACT, ARTICLE, make_case

from pqrs_claro.evidence_partial import evidence_partial

QUERY = "¿Qué autorización requiere el estudiante según el artículo 15 del Reglamento de Pregrado?"


def norm(text, question=QUERY):
    return make_case(
        question, text, category="institutional_norm", role="rule", doc_family="norm",
        title="Reglamento de Pregrado", validity="current",
    )


def cite(finding, *ranges):
    source = finding["supports"][0]
    template = finding["citation_locations"][0]
    lines = source["quote"].splitlines(True)
    finding["citation_locations"] = [
        dict(template, citation_index=i, passage_line_start=a, passage_line_end=b)
        for i, (a, b) in enumerate(ranges)
    ]
    finding["sufficiency"]["coverage"][0]["citations"] = [
        dict(chunk_id=source["chunk_id"], quote="".join(lines[a-1:b])) for a, b in ranges
    ]


def partial(row, finding):
    return evidence_partial(row["request_snapshot"], finding, row["pending"])


def test_missing_final_line_cannot_be_completed_from_another_range_or_the_chunk():
    text = ARTICLE.replace("académico.", "\nacadémico.") + "\n\nUna regla independiente."
    row, finding = norm(text)
    cite(finding, (1, 1), (4, 4))
    assert not partial(row, finding)
    cite(finding, (1, 2), (4, 4))
    result = partial(row, finding)
    paragraph, = result["draft"]["paragraphs"]
    assert ARTICLE.rstrip(".") in paragraph["text"]
    assert "regla independiente" not in paragraph["text"]


def test_no_appointment_header_or_date_borrowed_from_an_uncited_line():
    row, finding = make_case()
    cite(finding, (2, 2))
    assert not partial(row, finding)
    cite(finding, (1, 1), (2, 2))
    assert not partial(row, finding)
    row, finding = make_case(text=ACT.replace("Designar", "No designar"))
    assert not partial(row, finding)


def test_the_article_heading_must_be_part_of_the_same_citation():
    row, finding = norm(ARTICLE.replace("15. ", "15.\n"))
    cite(finding, (2, 2))
    assert not partial(row, finding)


def test_keeps_the_cited_exception_and_the_conditional_obligation():
    exception = "La exigencia no se aplica a estudiantes con matrícula de honor."
    text = ARTICLE + "\r\n" + exception + "\r\n\r\nOtro contenido no citado."
    row, finding = norm(text, QUERY + " En caso afirmativo, remita copia del acto.")
    cite(finding, (1, 2))
    row["pending"].append(dict(kind="document", reason_code="applicability", stage="fulfillment"))
    original = deepcopy((row, finding))
    paragraph, = partial(row, finding)["draft"]["paragraphs"]
    assert f"«{ARTICLE} {exception.rstrip('.')}»" in paragraph["text"]
    assert "Otro contenido" not in paragraph["text"]
    assert "condicionada a una respuesta afirmativa" in paragraph["text"]
    assert original == (row, finding)


@pytest.mark.parametrize("issue", [
    "duplicate_location", "duplicate_chunk", "page", "bool_index", "unknown_requirement",
    "cross_requirement", "uncertainty", "gap", "wrong_offset", "orphan", "no_text",
])
def test_reject_ambiguous_indexes_or_unsupported_scope(issue):
    row, finding = norm(ARTICLE, QUERY + " ¿Cuál es la fecha de registro?")
    summary = finding["sufficiency"]
    if issue == "duplicate_location":
        finding["citation_locations"].append(deepcopy(finding["citation_locations"][0]))
    elif issue == "orphan":
        finding["citation_locations"].append(dict(finding["citation_locations"][0], aspect_index=3))
    elif issue == "no_text":
        summary["request_requirements"][0].pop("text")
    elif issue == "duplicate_chunk":
        finding["supports"].append(deepcopy(finding["supports"][0]))
    elif issue == "page":
        finding["citation_locations"][0]["page"] = True
    elif issue == "bool_index":
        summary["requirement_checks"][0]["coverage_indexes"] = [False]
    elif issue == "unknown_requirement":
        summary["requirement_checks"][0]["requirement_id"] = "R99"
    elif issue == "cross_requirement":
        summary["requirement_checks"][0]["coverage_indexes"] = []
    elif issue == "uncertainty":
        summary["uncertainties"] = [dict(basis="contradiction")]
    elif issue == "gap":
        summary["evaluated_gaps"] = [dict(basis="contradiction")]
    else:
        finding["citation_locations"][0]["chunk_line_start"] = 2
    assert not partial(row, finding)


def test_one_paragraph_only_cites_the_chunk_it_used_regardless_of_input_order():
    heading = "CONTRATO DE SERVICIOS ENTRE MINERA EJEMPLO Y LA UNIVERSIDAD DE PRUEBA"
    row, f = make_case(
        "Copia del contrato entre Minera Ejemplo y la Universidad de Prueba para Medellín.",
        heading, doc_family="contract_record",
    )
    original = f["supports"][0]
    other = dict(original, chunk_id="s:2:1:1", page=2, quote="Cláusula sin encabezado.")
    f["supports"].append(other)
    citations = f["sufficiency"]["coverage"][0]["citations"]
    citations.append(dict(chunk_id=other["chunk_id"], quote=other["quote"]))
    locations = f["citation_locations"]
    locations.append(dict(locations[0], chunk_id=other["chunk_id"], page=2, citation_index=1))
    before = partial(row, f)
    paragraph, = before["draft"]["paragraphs"]
    assert paragraph["cited_chunk_ids"] == [original["chunk_id"]]
    assert heading in paragraph["text"]
    f["supports"].reverse()
    citations.reverse()
    locations.reverse()
    for i, loc in enumerate(locations):
        loc["citation_index"] = i
    assert partial(row, f) == before


@pytest.mark.parametrize("change", [
    {"retrieval_metadata": {"row_example": True}},
    {"retrieval_metadata": {"lane": "tabular"}},
    {"tabular_query": {"count": 7}},
    {"secop_inventory": {"count": 1}},
    {"sap_citation": {"field": "audit"}},
])
def test_generated_tables_and_external_receipts_are_not_free_text_sources(change):
    row, finding = make_case(**change)
    assert not partial(row, finding)
