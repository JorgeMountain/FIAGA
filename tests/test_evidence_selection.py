"""Stable request-local aliases and citations with synthetic sources and no network."""

import json
from copy import deepcopy
from itertools import permutations

import pytest
from test_assessment_guard import point, source
from test_document_availability_dimensions import selected
from test_source_passages import assessor_with

from pqrs_claro.evidence_selection import order_candidates, reader_fields
from pqrs_claro.models import DomainError
from pqrs_claro.request_requirements import validate_requirement_checks
from pqrs_claro.source_assessment import (
    OpenAISourceAssessor,
    _LocatedSourceSelection,
    _SourceSelection,
)
from pqrs_claro.source_documents import delivery_document_target


def document(key="a", **changes):
    return source(**{
        "source_id": key, "document_id": key, "chunk_id": key + "-1", "sha256": key * 64,
        "title": "Acta 52 de 2024", "filename": key + ".pdf", "page": 1,
        "line_start": 1, "line_end": 2, "quote": "Acta 52 de 2024\nCierre del préstamo.",
        **changes,
    })


def test_every_requirement_has_a_turn_and_no_candidate_is_removed():
    request = point("Remita copia del Acta 52 de 2024; indique el plazo de matrícula.")
    original = document("c")
    mention = document("a", quote="Se menciona el Acta 52 de 2024.")
    passage = document("b", title="Calendario", quote="Plazo de matrícula de siete días.")
    other = document("d", title="Reglamento", quote="La matrícula requiere revisión.")
    target = delivery_document_target(request)
    for items in permutations([mention, other, original, passage]):
        result = order_candidates(request, items, target)
        assert result[:2] == [original, passage]
        assert len(result) == 4 and set(map(id, result)) == set(map(id, items))


def test_volatile_ranks_do_not_bias_equal_evidence_or_remove_caveats():
    request = point("Indique el plazo de matrícula.")
    meta = dict(partial_extract=True, row_example=True, object_scope="initial")
    a = document("a", retrieval_score=1.0, semantic_score=0.9, retrieval_metadata=dict(
        meta, ai_rerank_reason="Opcional", fusion="vector", vector_rank=1, rrf_score=.9))
    b = document("b", retrieval_score=40.0, retrieval_metadata=meta)
    before = deepcopy((a, b))
    for order in ([a, b], [b, a]):
        assert order_candidates(request, order, {}) == [a, b]
    assert reader_fields(a)["retrieval_metadata"] == meta
    assert not {"retrieval_score", "semantic_score"}.intersection(reader_fields(a))
    assert before == (a, b)
    scanned = dict(a, method="ocr", needs_review=True)
    assert order_candidates(request, [scanned, b], {}) == [b, scanned]


def test_composite_number_beats_partial_matches_without_suppressing_them():
    request = point("Indique el plazo del registro ZX-42-2025.")
    exact = document("b", quote="ZX-42-2025, veinte días.")
    similar = document("a", quote="El plazo del registro ZX-42-2025-1 fue otro.")
    assert order_candidates(request, [similar, exact], {}) == [exact, similar]


def test_legacy_aliases_keep_input_order_and_missing_hash_is_not_an_identity():
    request = point("Remita copia del Acta 52 de 2024.")
    a, b = document("a"), document("b")
    del a["sha256"]
    target = delivery_document_target(request)
    assert order_candidates(request, [a, b], target) == [b, a]
    assert order_candidates(request, [a, b], None) == [a, b]
    del request["request_requirements"]
    assert order_candidates(request, [a, b], target) == [a, b]
    reader, calls = assessor_with(proposal(reverse=True))
    result = reader.assess(request, [a, b])
    assert json.loads(calls[0]["input"])["candidates"][0]["source_id"] == "a"
    assert result["sufficiency"]["requirement_checks"] == []
    assert [s["source_id"] for s in result["supports"]] == ["a", "b"]
    assert not any(m["reason_code"] == "source_identity" for m in result["missing"])


def proposal(reverse=False):
    ids = ["C2", "C1"] if reverse else ["C1", "C2"]
    return _LocatedSourceSelection(
        status="references_found", summary="Dos pasajes de cierre.",
        missing=[], warnings=[], coverage_complete=True,
        supports=[dict(chunk_id=k, role="fact", reason="Consta en la fuente.") for k in ids],
        coverage=[dict(
            aspect="Cierre", use="attributed_content", claim="Cierre del préstamo.",
            citations=[dict(chunk_id=k, line_start=2, line_end=2) for k in ids],
            explanation="Cierre mencionado en cada pasaje.",
            application=dict(status="not_requested", explanation="Transcripción literal.",
                             uncertainty_indexes=[]),
        )],
        requirement_checks=[dict(requirement_id="R1", status="supported", coverage_indexes=[0],
                                 explanation="Los dos documentos abordan el cierre.")],
    )


def test_reordering_retrieval_and_model_choices_preserves_aliases_and_exact_ranges():
    request = point("Indique el cierre del préstamo.")
    a, b = document("a"), document("b")
    reader, calls = assessor_with(proposal(), proposal(reverse=True))
    first = reader.assess(request, [a, b])
    other = reader.assess(request, [b, a])
    assert calls[0]["input"] == calls[1]["input"]
    assert not any("reasoning" in call for call in calls)
    assert json.loads(calls[0]["input"])["candidates"][0]["source_id"] == "a"
    assert first == other
    for i, (location, support) in enumerate(zip(
        first["citation_locations"], first["supports"], strict=True
    )):
        ref = first["sufficiency"]["coverage"][0]["citations"][i]
        assert location["citation_index"] == i
        assert location["chunk_id"] == ref["chunk_id"] == support["chunk_id"]
        assert location["passage_line_start"] == location["passage_line_end"] == 2
        assert ref["quote"] == support["quote"].splitlines()[1]


def test_out_of_scope_or_review_only_cannot_influence_preference():
    reader, calls = assessor_with(proposal())
    request = point("Indique el cierre del préstamo.")
    with pytest.raises(DomainError, match="no vinculado"):
        reader.assess(request, [document("a"), document("b", case_id="different")])
    assert not calls
    excluded = document("a", retrieval_metadata={"review_only": True}, quote="Solo interno.")
    result = reader.assess(request, [excluded, document("c"), document("b")])
    assert "Solo interno" not in calls[0]["input"]
    assert [s["source_id"] for s in result["supports"]] == ["b", "c"]


def test_distinct_copies_keep_both_candidates_and_block_only_the_copy_requirement():
    request = point("Remita copia del Acta 52 de 2024; indique el cierre del préstamo.")
    a, b = document("a"), document("b", quote="Acta 52 de 2024\nOtra versión.")
    selection = selected(a).model_dump()
    selection["coverage"].append({
        **selection["coverage"][0], "use": "attributed_content", "claim": "Cierre del préstamo.",
    })
    selection["requirement_checks"] = [
        dict(requirement_id=r["id"], status="supported", coverage_indexes=[i],
             explanation="Pasaje ubicado.")
        for i, r in enumerate(request["request_requirements"])
    ]
    original = _SourceSelection.model_validate(selection)
    result = OpenAISourceAssessor._materialize(original, request, [a, b])
    assert result["status"] == "needs_evidence"
    assert len(result["candidate_documents"]) == 2
    assert [s["source_id"] for s in result["supports"]] == ["a"]
    check, = [m for m in result["missing"] if m["reason_code"] == "source_identity"]
    assert check["linked_source_ids"] == ["a", "b"] and check["blocks_approval"]
    summary = result["sufficiency"]
    assert not summary["coverage_complete"]
    first, second = summary["requirement_checks"]
    assert first["status"] == "pending" and first["coverage_indexes"] == [0]
    assert second["status"] == "supported" and second["coverage_indexes"] == [1]
    gap, = first["missing_indexes"]
    assert summary["evaluated_gaps"][gap]["reason_code"] == "source_identity"
    updated = _SourceSelection.model_validate({
        **selection, "coverage_complete": False, "missing": summary["evaluated_gaps"],
        "requirement_checks": summary["requirement_checks"],
    })
    assert validate_requirement_checks(request, updated)
    assert original.coverage_complete
    for other in (dict(b, quote=a["quote"], sha256=a["sha256"]),
                  dict(b, quote="El correo menciona el Acta 52 de 2024.")):
        result = OpenAISourceAssessor._materialize(original, request, [a, other])
        assert result["sufficiency"]["coverage_complete"]
        assert all(m["reason_code"] != "source_identity" for m in result["missing"])
