"""Cotejo de alias con pasajes sintéticos. Los casos no llaman a proveedores."""

from copy import deepcopy

import pytest
from test_source_passages import assessor_with
from test_source_sufficiency import coverage, request, selection, source

from pqrs_claro.citation_binding import bind_citations, bind_reader_citations
from pqrs_claro.models import DomainError
from pqrs_claro.source_assessment import _LocatedSourceSelection

TEXT = "La autorización requiere la firma del secretario."


def passage(page=1, text="El plazo depende de la convocatoria.", **changes):
    return source(**{
        "category": "institutional_norm", "title": "Reglamento de ejemplo",
        "is_latest": True, "location_kind": "page", "page": page,
        "chunk_id": f"doc:{page}:5:6", "quote": f"Anexo\n{text}",
        "line_start": 5, "line_end": 6, **changes,
    })


def answer(text="Se exige firma [1].", quote=TEXT):
    return dict(estado="completa", respuesta=text, evidencia=[dict(n=1, cita=quote)])


def test_rebind_references_without_mutating_text_or_correct_citations():
    rows = {1: passage(), 10: passage(10, "El registro se exige cada mes."), 2: passage(2, TEXT)}
    original = answer("Se exige firma [1]. El registro es mensual [10].", TEXT.replace(" ", "\n "))
    original["evidencia"].append(dict(n=10, cita="El registro se exige cada mes."))
    frozen = deepcopy((rows, original))
    adjusted = bind_citations(original, rows)
    assert (rows, original) == frozen
    assert adjusted["respuesta"] == "Se exige firma [2]. El registro es mensual [10]."
    assert [item["n"] for item in adjusted["evidencia"]] == [2, 10]
    assert adjusted["evidencia"][0]["cita"] == original["evidencia"][0]["cita"]
    assert bind_citations(adjusted, rows) == adjusted


@pytest.mark.parametrize("changes", [
    dict(source_id="other"), dict(document_id="other"), dict(version=3),
    dict(sha256="b"*64), dict(extraction_revision=2), dict(is_latest=False),
    dict(needs_review=True), dict(origin_case_id="b"), dict(case_id="b"),
    dict(collection_id="b"), dict(extraction_status="partial"), dict(validity="repealed"),
    dict(method="ocr"), dict(location_kind="section"), dict(line_end=42),
    dict(retrieval_metadata=dict(review_only=True)), dict(retrieval_metadata=dict(
        passage_confidence=dict(status="document_review_only"))),
])
def test_never_cross_identity_scope_or_review(changes):
    data = answer()
    assert bind_citations(data, {1: passage(), 2: passage(2, TEXT, **changes)}) == data


@pytest.mark.parametrize("data", [
    answer("Sin marcador."), answer("Se exige firma [1]. También [1]."), answer("Ver [1,2]"),
    answer("Se exige firma [1]. También [2]."), answer("Se exige firma [99]."),
    answer(quote="autoriza"), answer(quote="la firma"), answer(quote="la firma de la secretaria"),
    answer(quote=TEXT.replace("ó", "o")), answer(quote="La autorización requiere ..."),
    {**answer(), "estado": "abstencion"}, {**answer(), "evidencia": [dict(n=True, cita=TEXT)]},
])
def test_no_guessing_missing_ambiguous_or_partial_identifiers(data):
    assert bind_citations(data, {1: passage(), 2: passage(2, TEXT)}) == data


def test_no_merging_or_disambiguation_across_similar_passages():
    data = answer()
    rows = {1: passage(), 2: passage(2, TEXT)}
    assert bind_citations(data, {**rows, 3: passage(3, TEXT, version=2)}) == data
    assert bind_citations(data, {**rows, 2: passage(2, TEXT+" "+TEXT)}) == data
    assert bind_citations(data, {**rows, 1: passage(1, TEXT)}) == data
    assert bind_citations(data, {**rows, 1: passage(1, needs_review=True)}) == data
    both = answer("Se exige firma [1]. Debe firmar el secretario [2].")
    both["evidencia"].append(dict(n=2, cita=TEXT))
    assert bind_citations(both, rows) == both


@pytest.mark.parametrize(("literal", "actual"), [
    ("2 días a partir de la fecha", "12 días a partir de la fecha."),
    ("Los meses del trimestre", "Los meses del trimestreanterior"),
    ("El segundo semestre de 2026", "El segundo semestre de 20260"),
    ("El plazo será de 2 meses", "El plazo será de ² meses"),
])
def test_substrings_cannot_change_terms_or_numbers(literal, actual):
    data = answer(quote=literal)
    assert bind_citations(data, {1: passage(), 2: passage(2, actual)}) == data


def test_simultaneous_crossed_aliases_only_within_the_same_version():
    other = "La convocatoria tendrá dos periodos."
    rows = {1: passage(1, other), 2: passage(2, TEXT)}
    data = answer("Se exige firma [1]. Hay dos periodos [2].")
    data["evidencia"].append(dict(n=2, cita=other))
    result = bind_citations(data, rows)
    assert result["respuesta"] == "Se exige firma [2]. Hay dos periodos [1]."
    assert [e["n"] for e in result["evidencia"]] == [2, 1]
    rows[2]["version"] = 2
    assert bind_citations(data, rows) == data


def reading(claim=TEXT, start=2, end=2, alias="C1", supports=("C1", "C2")):
    item = coverage(claim=claim, use="rule")
    data = selection().model_dump()
    item["citations"] = [dict(chunk_id=alias, line_start=start, line_end=end)]
    data.update(coverage=[item], supports=[dict(
        chunk_id=k, role="rule", reason="Regla consultada.",
    ) for k in supports])
    return _LocatedSourceSelection.model_validate(data)


def test_native_reader_resolves_complete_verbatim_rule_and_preserves_review():
    source1, source2 = passage(), passage(2, TEXT)
    parsed = reading()
    assessor, calls = assessor_with(parsed)
    result = assessor.assess(request(description="¿Qué firma exige la regla?"), [source1, source2])
    assert len(calls) == 1 and parsed.coverage[0].citations[0].chunk_id == "C1"
    assert result["citation_bindings"] == [dict(
        previous_chunk_id=source1["chunk_id"], chunk_id=source2["chunk_id"],
        aspect_index=0, citation_index=0,
    )]
    assert result["sufficiency"]["coverage"][0]["citations"] == [
        dict(chunk_id=source2["chunk_id"], quote=TEXT),
    ]
    location, = result["citation_locations"]
    assert (location["page"], location["passage_line_start"]) == (2, 2)
    assert any(c["reason_code"] == "provenance" for c in result["checks"])


@pytest.mark.parametrize("options", [
    dict(claim="Necesita la firma del secretario."), dict(claim="la firma del secretario."),
    dict(start=5, end=5), dict(start=1, end=1), dict(start=1, end=2), dict(alias="C99"),
    dict(supports=("C1",)), dict(supports=("C2",)),
])
def test_native_requires_literal_and_current_selected_aliases(options):
    rows = {"C1": passage(), "C2": passage(2, TEXT)}
    original = reading(**options)
    assert bind_reader_citations(original, rows) == (original, [])


def test_native_keeps_explicit_roles_and_scope():
    rows = {"C1": passage(), "C2": passage(2, TEXT)}
    parsed = reading()
    parsed.supports[-1].role = "fact"
    assert bind_reader_citations(parsed, rows) == (parsed, [])
    assessor, calls = assessor_with(reading())
    with pytest.raises(DomainError, match="colección"):
        assessor.assess(request(), [passage(), passage(2, TEXT, collection_id="other")])
    assert calls == []


def test_native_does_not_rescue_an_oversized_original_or_override_an_explicit_alias():
    rows = {"C1": passage(text="a" * 10001), "C2": passage(2, TEXT)}
    parsed = reading()
    assert bind_reader_citations(parsed, rows) == (parsed, [])
    parsed.coverage[0].explanation = "C1 declara la regla aplicable."
    assert bind_reader_citations(parsed, {**rows, "C1": passage()}) == (parsed, [])
