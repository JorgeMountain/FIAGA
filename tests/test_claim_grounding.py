"""Comprobar citas locales y decisiones semánticas con datos inventados."""

import json
from copy import deepcopy

import pytest
import test_draft_engine as drafts
import test_review_engine as reviews
from langgraph.checkpoint.memory import InMemorySaver

from pqrs_claro.claim_grounding import grounding
from pqrs_claro.review_engine import structural_checks
from pqrs_claro.review_graph import build_review_graph
from pqrs_claro.review_service import input_hash

LINE = "La matrícula requiere aval del comité para 2025."
OUTSIDE = "La tesorería pagó $3.000 en 2026."


def record(review=False, text=LINE):
    helper = reviews if review else drafts
    s = helper.support(quote=LINE + "\r\n" + OUTSIDE)
    key = s["chunk_id"]
    loc = dict(kind="coverage", aspect_index=0, citation_index=0, source_id=s["source_id"],
               chunk_id=key, page=1, chunk_line_start=1, chunk_line_end=2,
               passage_line_start=1, passage_line_end=1)
    evidence = dict(
        sufficiency=dict(coverage=[dict(use="attributed_content",
                                        citations=[dict(chunk_id=key, quote=LINE + "\r\n")])]),
        citation_locations=[loc],
    )
    if review:
        return reviews.review(available_supports=[s], paragraphs=[reviews.paragraph(text=text)],
                              **evidence)
    return drafts.finding(supports=[s], **evidence)


def verdict(sid="T1", ids=None, status="supported"):
    return dict(statement_id=sid, passage_ids=["L1"] if ids is None else ids,
                status=status, explanation="Cotejo de prueba.")


def _numeric_review(statement, evidence):
    row = record(True, statement)
    row["available_supports"][0]["quote"] = evidence + "\r\n" + OUTSIDE
    row["sufficiency"]["coverage"][0]["citations"][0]["quote"] = evidence + "\r\n"
    return grounding(row, row["paragraphs"])


@pytest.mark.parametrize("statement, evidence", [
    ("El descuento es del 8 %.", "El descuento es del (8%)."),
    ("La tasa es 2,5%.", "La tasa es 2,5\u00a0%."),
    ("El valor es $1.350.000 COP.", "El valor es $ 1.350.000,00."),
    ("El valor es $1.350.000.", "El valor es $1.350.000.00."),
    ("El valor es $7.500,15.", "El valor es COP 7500,15."),
    ("Es el 9 de mayo de 2023.", "Es el 2023-05-09."),
    ("Es el 2024-02-29.", "Es el 29 de febrero del 2024."),
])
def test_format_equivalence_is_bidirectional_and_still_needs_semantic_support(
    statement, evidence,
):
    for text, passage in ((statement, evidence), (evidence, statement)):
        audit = _numeric_review(text, passage)
        assert not audit.validate([verdict()])[1]
        assert audit.validate([verdict(status="contradicted")])[1]


@pytest.mark.parametrize("statement, evidence", [
    ("8 %", "8"),
    ("8", "8 %"),
    ("8 %", "18 %"),
    ("-8 %", "8 %"),
    ("$400", "$400,01"),
    ("$400", "-$400"),
    ("$400", "400"),
    ("$400", "$400 USD"),
    ("$400 COP", "US$400"),
    ("$400.000", "$400,000"),
    ("$400.000", "$400.00.0"),
    ("$400.000", "Contrato 400.000"),
    ("Acto 400000", "Acto 400.000"),
    ("2023-02-29", "29 de febrero de 2023"),
    ("5 de junio de 2024", "2024-05-06"),
    ("27 de enero de 2025", "27 de febrero de 2025 y 2 de enero de 2025"),
    ("Artículo 12", "12 de octubre de 2026"),
    ("Artículo 2026", "2026-07-10"),
])
def test_values_keep_their_type_sign_precision_and_date_parts(statement, evidence):
    audit = _numeric_review(statement, evidence)
    assert audit.validate([verdict()])[1][0]["code"] == "number_outside_lines"


def test_equivalent_value_still_requires_literal_quotes_and_selected_lines():
    audit = _numeric_review("«8 %»", "8%")
    assert audit.validate([verdict()])[1][0]["code"] == "quote_outside_lines"
    audit = _numeric_review("Se pagaron $ 3.000,00.", "Se pagaron $10.000.")
    assert audit.validate([verdict()])[1][0]["code"] == "number_outside_lines"
    row = record(True, "Tasa del 8 %.")
    row["available_supports"].append(reviews.support(
        origin_selection="candidate", chunk_id="rate", quote="Tasa del 8%"))
    row["paragraphs"][0]["cited_chunk_ids"].append("rate")
    audit = grounding(row, row["paragraphs"])
    assert audit.validate([verdict(ids=["L1"])])[1][0]["code"] == "number_outside_lines"
    assert not audit.validate([verdict(ids=["L2"])])[1]


def test_only_lines_in_this_paragraph_and_in_the_original_order():
    original = record(True)
    for text in ["«La matrícula […] para 2025».", "“aval del comité”", '"La matrícula"']:
        original["paragraphs"][0]["text"] = text
        assert structural_checks(original)[1] == []
    for text in [f"«{OUTSIDE}»", "«para 2025 […] matrícula»", "«La matrícula requiere» «faltante»",
                 "«aval pendiente", "«[…]»", "En 2026 se exige el aval."]:
        original["paragraphs"][0]["text"] = text
        assert structural_checks(original)[1][0]["paragraph_index"] == 0


@pytest.mark.parametrize("damage", ["other", "empty", "duplicate", "page", "boolean", "quote",
                                     "role", "start", "end", "kind"])
def test_location_must_match_literal_source_and_must_be_unique(damage):
    row = record(True)
    loc = row["citation_locations"][0]
    if damage == "duplicate":
        row["citation_locations"].append(deepcopy(loc))
    elif damage == "empty":
        row["citation_locations"] = []
    elif damage == "quote":
        row["sufficiency"]["coverage"][0]["citations"][0]["quote"] = OUTSIDE
    elif damage == "role":
        row["sufficiency"]["coverage"][0]["use"] = "verified_fact"
    else:
        loc.update(dict(other=dict(source_id="foreign"), page=dict(page=2),
                        boolean=dict(citation_index=False), start=dict(passage_line_start=2),
                        end=dict(chunk_line_end=50), kind=dict(kind="declaration"))[damage])
    assert structural_checks(row)[1][0]["code"] == "missing_passage"


def test_readers_with_diagnostics_or_inciso_checks_cannot_omit_locations():
    row = record(True)
    del row["citation_locations"]
    for diagnostic in ({}, None, {"code": "validated"}):
        audit = grounding(dict(row, analysis_diagnostic=diagnostic), row["paragraphs"])
        assert audit.validate([verdict()])[1][0]["code"] == "missing_passage"
    row["sufficiency"]["requirement_checks"] = [{"status": "supported"}]
    audit = grounding(row, row["paragraphs"])
    assert audit.validate([verdict()])[1][0]["code"] == "missing_passage"


def test_paragraph_cannot_borrow_another_paragraphs_manual_source_or_fact():
    row = record(True)
    row["available_supports"].append(reviews.support(
        origin_selection="candidate", chunk_id="additional", quote=OUTSIDE))
    row["facts"] = [reviews.fact()]
    row["paragraphs"].append(reviews.paragraph(
        text=OUTSIDE, cited_chunk_ids=["additional"], cited_fact_ids=["fact-1"]))
    audit = grounding(row, row["paragraphs"])
    assert [r["allowed_passage_ids"] for r in audit.statements] == [["L1"], ["L2", "L3"]]
    assert audit.validate([verdict(), verdict("T2", ["L2"])])[1] == []
    assert audit.validate([verdict(ids=["L2"]), verdict("T2", ["L2"])])[1]
    assert audit.validate([verdict(), verdict("T2", ["L3"])])[1]


def test_every_statement_requires_a_verdict_including_an_uncited_second_claim():
    row = record(True, LINE + " El pago fue realizado.")
    audit = grounding(row, row["paragraphs"])
    for votes in ([verdict()], [verdict(), verdict()],
                  [verdict(), verdict("T2", ["L2"])],
                  [verdict(), verdict("T2", [], "limitation")],
                  [verdict(), verdict("T2", status="contradicted")],
                  [verdict(), verdict("T2"), verdict("T3")]):
        assert audit.validate(votes)[1]
    row["paragraphs"][0]["text"] = "La autorización individual sigue pendiente."
    audit = grounding(row, row["paragraphs"])
    assert not audit.validate([verdict(ids=[], status="limitation")])[1]


def test_qualification_cannot_mask_a_separate_claim_or_authorize_uncited_material():
    row = record(True, "La validación queda pendiente pero se hizo el pago.")
    row["facts"] = [reviews.fact()]
    audit = grounding(row, row["paragraphs"])
    assert list(audit.prompt["passages"]) == ["L1"]
    assert len(audit.statements) == 2
    assert audit.validate([verdict(ids=[], status="limitation")])[1][0][
        "code"] == "claim_incomplete"


def test_source_metadata_is_not_a_new_fact_or_a_permitted_change_to_a_locator():
    from pqrs_claro.claim_grounding import source_label

    row = record(True)
    locator = source_label(row["available_supports"][0])
    row["paragraphs"][0]["text"] = f"Según {locator}, {LINE}"
    assert not grounding(row, row["paragraphs"]).validate([verdict()])[1]
    row["paragraphs"][0]["text"] = f"Según {locator.replace('1', '9')}, {LINE}"
    assert grounding(row, row["paragraphs"]).validate([verdict()])[1]


def test_local_ranges_do_not_expand_when_a_draft_quotes_nearby_text():
    evidence = record()
    checks, calls = drafts.run(text=f"El oficio histórico indica «{OUTSIDE}».",
                               source_finding=evidence, check=drafts.proposed_check(
                                   claim_checks=[verdict()]))[2:]
    assert checks["status"] == "needs_changes"
    assert "quote_outside_lines" in {i["code"] for i in checks["issues"]}
    assert len(calls) == 3
    planner = json.loads(calls[0]["input"])["finding"]["supports"][0]
    assert planner["authorized_ranges"] == [[1, 1]]
    assert len(planner["numbered_lines"]) == 2
    assert json.loads(calls[1]["input"])["authorized_passages"]["L1"]["text"] == LINE + "\r\n"
    assert json.loads(calls[2]["input"])["statement_review"]["statements"][0][
        "allowed_passage_ids"] == ["L1"]


def test_one_semantic_call_for_partial_and_no_publication_on_an_incomplete_check():
    original = record()
    partial = {"paragraphs": [dict(text=f"«{LINE}»", cited_chunk_ids=[
        original["supports"][0]["chunk_id"]])]}
    worker, calls = drafts.engine({"claim_checks": [verdict()]}, {"claim_checks": []})
    good, issues = worker.check_partial(drafts.inquiry(), original, partial)
    assert not issues and good[0]["passed"]
    assert OUTSIDE not in calls[0]["input"]
    assert worker.check_partial(drafts.inquiry(), original, partial)[1]
    partial["paragraphs"][0]["text"] = f"«{OUTSIDE}»"
    assert worker.check_partial(drafts.inquiry(), original, partial)[1] and len(calls) == 2


def test_human_edit_and_change_of_ranges_require_new_checks():
    row = record(True)
    worker, calls = reviews.engine(reviews.provider_result(claim_checks=[verdict()]))
    assert worker.assess(reviews.inquiry(), row)["status"] == "passed"
    previous = input_hash(row)
    row["citation_locations"][0]["passage_line_end"] = 2
    assert previous != input_hash(row)
    row["paragraphs"][0]["text"] = f"«{OUTSIDE}»"
    assert worker.assess(reviews.inquiry(), row)["status"] == "needs_changes"
    assert len(calls) <= 2


def test_review_graph_rejects_incomplete_provider_assurance_even_without_local_issues():
    class Permissive:
        def assess(self, request, review):
            return dict(status="passed", issues=[], local_checks=[])

    state = build_review_graph(Permissive(), InMemorySaver()).invoke(
        dict(request=reviews.inquiry(), review=record(True), input_hash="a" * 64),
        {"configurable": {"thread_id": "test-grounding"}},
    )
    assert state["assessment"]["status"] == "needs_changes"
    assert state["assessment"]["issues"][0]["code"] == "claim_incomplete"
    assert not state.get("__interrupt__")
