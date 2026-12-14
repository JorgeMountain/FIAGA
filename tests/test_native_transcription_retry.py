"""An explicit transcription doubt may trigger a blind, native-only reading."""

from copy import deepcopy

import pytest
from test_independent_support import assessed, example

from pqrs_claro.evidence_contract import apply_evidence_contract
from pqrs_claro.independent_support import assess_with_independent_support
from pqrs_claro.models import DomainError
from pqrs_claro.source_assessment import OpenAISourceAssessor, _SourceSelection

QUESTION = "¿Qué días estaba prevista la visita técnica para la convocatoria 2028-2?"
CLAIM = (
    "La Resolución Rectoral 083, identificada en el fragmento como el cronograma "
    "para 2028-2, señala que la visita técnica sería el 15 y 16 de marzo."
)
ANSWER = (
    "La guía para la convocatoria 2028-2 establecía que la visita técnica "
    "se efectuaría el 15 y el 16 de marzo de 2028."
)
QUOTE = "La visita técnica se efectuará el 15 y el 16 de marzo de 2028."


def readings(
    *, basis="unspecified", claim=CLAIM, answer=ANSWER, quote=QUOTE, question=QUESTION,
    scan="Cronograma 2028-2. Visita técnica: 15 y 16 de marzo.",
):
    request, (ocr, native) = example()
    request["id"] = "P16"
    request["description"] = request["request_requirements"][0]["text"] = question
    ocr.update(
        title="Resolución Rectoral 083 · 2027/11/12 · código 4573",
        quote=scan,
    )
    native.update(title="Guía para la convocatoria 2028-2", quote=quote)
    candidates = [ocr, native]
    preliminary = assessed(request, candidates, claim, selected=[ocr])
    selection = _SourceSelection.model_validate({
        "status": "needs_evidence", "summary": "Falta revisar la lectura.", "warnings": [],
        "supports": [{"chunk_id": ocr["chunk_id"], "reason": claim, "role": "historical_evidence"}],
        "coverage": preliminary["sufficiency"]["coverage"],
        "coverage_complete": False,
        "missing": [{
            "kind": "fact", "reason_code": "transcription", "stage": "evidence", "basis": basis,
            "source_chunk_ids": [ocr["chunk_id"]],
            "description": "Cotejar la transcripción OCR de las cifras del cronograma.",
            "affected_claim": claim,
            "why_unresolved": "La extracción OCR requiere revisión.",
        }],
        "requirement_checks": [{
            "requirement_id": "R1", "status": "pending", "coverage_indexes": [0],
            "missing_indexes": [0], "explanation": "Solo falta cotejar la transcripción.",
        }],
    })
    primary = OpenAISourceAssessor._materialize(selection, request, candidates)
    alternate = assessed(request, [native], answer)
    return request, candidates, primary, alternate


@pytest.mark.parametrize("basis", ["unspecified", "content_gap"])
def test_full_question_reassessed_without_lending_an_act_or_suggesting_a_date(basis):
    request, candidates, primary, alternate = readings(basis=basis)
    before = deepcopy((request, candidates, primary, alternate))
    reads, scope = [], []

    def read(current, rows):
        assert current == request and "_claims_to_verify" not in current
        reads.append(rows)
        return primary if len(reads) == 1 else alternate

    result = assess_with_independent_support(
        request, candidates, read, check_scope=lambda: scope.append(1)
    )
    assert reads == [candidates, candidates[1:]] and len(scope) == 2
    assert before == (request, candidates, primary, alternate)
    assert result["independent_read_status"] == "supported"
    result = apply_evidence_contract(request, result)
    assert result["status"] == "references_found" and not result["missing"]
    assert result["supports"] == alternate["supports"]
    assert result["sufficiency"] == alternate["sufficiency"]
    assert result["sufficiency"]["coverage"][0]["claim"] == ANSWER
    assert result["secondary_source_checks"] == [
        {**primary["missing"][0], "blocks_approval": False}
    ]
    assert result["secondary_source_checks"][0]["resolution"] == {"status": "open"}
    assert [d["selected_as_support"] for d in result["candidate_documents"]] == [False, True]


@pytest.mark.parametrize("change", [
    "act", "original", "private", "other_case", "revoked", "unreviewed", "copy", "superseded",
    "contradiction", "second_gap", "second_pending", "uncertainty", "uncited", "stale",
    "unlinked", "wrong_source", "no_attribution", "missing_fact", "not_transcription",
])
def test_other_obligations_and_out_of_scope_documents_never_trigger_a_retry(change):
    request, candidates, primary, _ = readings()
    sufficiency = primary["sufficiency"]
    gap, check = sufficiency["evaluated_gaps"][0], primary["missing"][0]
    ocr, native = candidates
    if change == "act":
        request["title"] = "¿Qué dispone la Resolución Rectoral 083?"
    elif change == "original":
        request["source_refs"] = [{"quote": "Cotejar con el original firmado."}]
    elif change == "private":
        native.update(category="case_evidence", case_id=request["case_id"])
    elif change == "other_case":
        native["case_id"] = "private"
    elif change == "revoked":
        request["allowed_collection_ids"] = []
    elif change == "unreviewed":
        native["review_status"] = "pending"
    elif change == "copy":
        native["sha256"] = ocr["sha256"]
    elif change == "superseded":
        native["validity"] = "superseded"
    elif change == "contradiction":
        gap["basis"] = check["basis"] = "contradiction"
    elif change == "second_gap":
        sufficiency["evaluated_gaps"].append(deepcopy(gap))
    elif change == "second_pending":
        request["request_requirements"].append({"id": "R2", "text": "Indique también el lugar."})
        sufficiency["requirement_checks"].append(
            {**sufficiency["requirement_checks"][0], "requirement_id": "R2"}
        )
    elif change == "uncertainty":
        sufficiency["uncertainties"] = [{"basis": "contradiction"}]
    elif change == "uncited":
        sufficiency["requirement_checks"][0]["coverage_indexes"] = []
    elif change == "stale":
        check["source_versions"][0]["version"] += 1
    elif change == "unlinked":
        sufficiency["requirement_checks"][0]["missing_indexes"] = []
    elif change == "wrong_source":
        check["linked_chunk_ids"] = [native["chunk_id"]]
    elif change == "no_attribution":
        sufficiency["attribution_only_allowed"] = False
    elif change == "missing_fact":
        check["affected_claim"] = gap["affected_claim"] = ""
    elif change == "not_transcription":
        check["reason_code"] = gap["reason_code"] = "fact_confirmation"

    reads = []

    def read(current, rows):
        reads.append(rows)
        return primary

    assert assess_with_independent_support(request, candidates, read) == primary
    assert reads == [candidates]


@pytest.mark.parametrize("changes", [
    {"answer": ANSWER.replace("15 y el 16", "16 y el 15")},
    {"answer": ANSWER.replace("2028-2", "2028-1")},
    {"answer": ANSWER.replace("visita técnica", "inscripción")},
    {"answer": ANSWER.replace("se efectuaría", "no se efectuaría")},
    {"answer": ANSWER.replace("se efectuaría", "se efectuó")},
    {"answer": ANSWER.replace("se efectuaría", "se reprogramó para")},
    {"answer": ANSWER.replace("visita técnica", "visita técnica virtual")},
    {"answer": ANSWER.replace("la visita", "según la Resolución Rectoral 083, la visita")},
    {"claim": CLAIM.replace("083", "045")},
    {"claim": CLAIM.replace("de marzo.", "de marzo de 2027.")},
    {"quote": QUOTE.replace("2028", "2027")},
    {"quote": QUOTE.replace(" de 2028", "")},
    {"quote": QUOTE.replace("se efectuará", "no se efectuará")},
    {"quote": QUOTE.replace("visita técnica", "inscripción")},
    {"quote": QUOTE.replace("visita técnica", "visita técnica exclusivamente virtual")},
    {"quote": QUOTE.replace("visita técnica", "inscripción técnica")},
])
def test_native_conflicts_and_unsupported_claims_keep_the_original_open_check(changes):
    request, candidates, primary, alternate = readings(**changes)
    results = iter([primary, alternate])
    result = assess_with_independent_support(request, candidates, lambda *_: next(results))
    assert result["independent_read_status"] == "insufficient"
    assert result["missing"] == primary["missing"] and "secondary_source_checks" not in result
    assert result["missing"][0]["blocks_approval"]


@pytest.mark.parametrize("change", [
    "occluded_date", "negative_passage", "different_year", "different_period",
    "incomplete", "invented_quote", "extra_claim", "another_obligation", "updated_version",
])
def test_claim_agreement_does_not_override_the_evidence_or_incomplete_coverage(change):
    request, candidates, primary, alternate = readings()
    if change in {"occluded_date", "negative_passage", "different_year", "different_period"}:
        quote = candidates[0]["quote"]
        revised = {
            "occluded_date": quote.replace("15", "14"),
            "negative_passage": quote.replace("Visita técnica", "No habrá visita técnica"),
            "different_year": quote.replace("marzo", "marzo de 2027"),
            "different_period": quote.replace("2028-2", "2028-1"),
        }[change]
        primary["supports"][0]["quote"] = candidates[0]["quote"] = revised
        primary["sufficiency"]["coverage"][0]["citations"][0]["quote"] = revised
    elif change == "incomplete":
        alternate["sufficiency"]["coverage_complete"] = False
    elif change == "invented_quote":
        alternate["sufficiency"]["coverage"][0]["citations"][0]["quote"] = ANSWER
    elif change == "extra_claim":
        alternate["sufficiency"]["coverage"].append(alternate["sufficiency"]["coverage"][0])
    elif change == "another_obligation":
        alternate["missing"] = [{"reason_code": "fact_confirmation"}]
    elif change == "updated_version":
        alternate["supports"][0]["version"] += 1
    results = iter([primary, alternate])
    result = assess_with_independent_support(request, candidates, lambda *_: next(results))
    assert result["independent_read_status"] == "insufficient"
    assert result["missing"] == primary["missing"] and "secondary_source_checks" not in result


@pytest.mark.parametrize(("original", "requested", "modes", "expected"), [
    ("Pregrado", "", "presencial o virtual", "supported"),
    ("Pregrado", "", "virtual para posgrado", "insufficient"),
    ("Presencial", "", "virtual", "insufficient"),
    ("Pregrado", "presencial", "virtual", "insufficient"),
    ("Pregrado", "virtual", "presencial o virtual", "supported"),
])
def test_incidental_options_are_distinct_from_requested_or_conflicting_conditions(
    original, requested, modes, expected,
):
    request, candidates, primary, alternate = readings(
        quote=QUOTE + f" La visita se ofrece en modalidad {modes}.",
        question=QUESTION.replace("técnica", f"técnica {requested}".strip()),
    )
    quote = f"{original}. " + candidates[0]["quote"]
    primary["supports"][0]["quote"] = candidates[0]["quote"] = quote
    primary["sufficiency"]["coverage"][0]["citations"][0]["quote"] = quote
    results = iter([primary, alternate])
    result = assess_with_independent_support(request, candidates, lambda *_: next(results))
    assert result["independent_read_status"] == expected
    assert bool(result["missing"]) == (expected == "insufficient")


@pytest.mark.parametrize(("places", "expected"), [(18, "supported"), (19, "insufficient")])
def test_figures_must_match_even_if_a_different_number_is_supported_natively(places, expected):
    request, candidates, primary, alternate = readings(
        question="¿Cuántas plazas había para el taller en 2028-2?",
        scan="El taller tenía 18 plazas para 2028-2.",
        claim="Según la Resolución Rectoral 083, el taller tenía 18 plazas para 2028-2.",
        quote=f"Para 2028-2 el taller tenía {places} plazas.",
        answer=f"La guía indica que el taller tenía {places} plazas para 2028-2.",
    )
    results = iter([primary, alternate])
    result = assess_with_independent_support(request, candidates, lambda *_: next(results))
    assert result["independent_read_status"] == expected
    assert bool(result["missing"]) == (expected == "insufficient")


def test_native_reader_failure_is_not_an_ocr_verification():
    request, candidates, primary, _ = readings()

    def read(current, rows):
        if rows == candidates:
            return primary
        raise DomainError("Lectura interrumpida.")

    result = assess_with_independent_support(request, candidates, read)
    assert result["independent_read_status"] == "error"
    assert result["missing"] == primary["missing"]
