"""El escrito delimita la pregunta y las cautelas no acreditan hechos."""

from copy import deepcopy

import pytest
import test_draft_engine as drafts
import test_review_engine as reviews
from langgraph.checkpoint.memory import InMemorySaver
from test_claim_grounding import LINE, OUTSIDE, record, verdict
from test_evidence_partial import make_case

from pqrs_claro.claim_grounding import grounding
from pqrs_claro.evidence_partial import COPY_CONDITION, COPY_PENDING, evidence_partial
from pqrs_claro.review_graph import build_review_graph

QUESTION = "¿Existe autorización para la obra, sí o no?\nEn caso afirmativo, remita copia del acto."


def inquiry(quote=QUESTION):
    loc = dict(page=2, line_start=3, line_end=2 + len(quote.splitlines()))
    ref = dict(**loc, quote=quote)
    original = dict(
        purpose="scope_only_not_evidence", origin="original_petition", status="available",
        question_ranges=[dict(**loc, request_id="P1")],
        excerpts=[dict(**ref, method="native", needs_review=False)],
        unverified_request_reference_count=0,
    )
    return reviews.inquiry(
        source_refs=[ref], description=QUESTION,
        context=dict(origin="same_petition", target_request_id="P1", document_context=original),
    )


def conditional():
    row = record(True, f"{LINE} {COPY_CONDITION} {COPY_PENDING}")
    row["pending"] = [reviews.pending(kind="fact")]
    return row


def audit(row, req):
    return grounding(row, row["paragraphs"], request=req)


def test_scope_and_caution_are_visible_but_neither_is_a_source():
    a = audit(conditional(), inquiry())
    assert a.needs_model
    assert [s["statement_id"] for s in a.prompt["statements"]] == ["T1"]
    assert list(a.prompt["passages"]) == ["L1"]
    assert [s["origin"] for s in a.prompt["verified_context"]] == [
        "request_scope", "procedural_caution"
    ]
    assert "autorización" not in str(a.prompt)
    checks, issues = a.validate([verdict()])
    assert not issues
    assert [c["code"] for c in checks] == [
        "claim_grounded", "claim_request_scope", "claim_procedural_caution"
    ]
    assert "página 2, líneas 3–4" in checks[1]["description"]
    for votes in ([], [verdict("T2")], [verdict(), verdict("T3")],
                  [verdict(ids=["L2"])], [verdict(status="uncertain")]):
        assert a.validate(votes)[1]


@pytest.mark.parametrize("change", [
    "no_refs", "summary", "unverified", "other_request", "other_case", "overlap", "range",
    "other_target", "other_origin", "wrong_line", "repeated", "review", "ocr", "boolean",
])
def test_scope_requires_the_original_unambiguous_lines_of_the_same_point(change):
    req = inquiry()
    ctx = req["context"]
    original = ctx["document_context"]
    ref = req["source_refs"][0]
    piece = original["excerpts"][0]
    ranges = original["question_ranges"]
    if change == "no_refs":
        req["source_refs"] = []
    elif change == "summary":
        original["excerpts"] = []
    elif change == "unverified":
        original["unverified_request_reference_count"] = 1
    elif change == "other_request":
        req["id"] = "P2"
    elif change == "other_case":
        req["case_id"] = "otro"
    elif change == "overlap":
        ranges.append({**ranges[0], "request_id": "P2", "line_start": 4})
    elif change == "range":
        ranges[0]["line_end"] = 5
    elif change == "other_target":
        ctx["target_request_id"] = "P2"
    elif change == "other_origin":
        original["origin"] = "attachment"
    elif change == "wrong_line":
        piece["quote"] = QUESTION.replace("afirmativo", "negativo")
    elif change == "repeated":
        original["excerpts"].append(deepcopy(piece))
    elif change == "review":
        piece["needs_review"] = True
    elif change == "ocr":
        piece["method"] = "ocr"
    elif change == "boolean":
        ref["page"] = True
    a = audit(conditional(), req)
    assert a.validate()[1][0]["code"] == "scope_unverified"
    assert a.validate([verdict(), verdict("T3", [], "limitation")])[1]


@pytest.mark.parametrize("text", [
    "Remita copia del acto.", "En caso afirmativo, no remita copia.",
    "No solicito que en caso afirmativo se remita copia.",
    "En caso afirmativo, remita copia salvo que sea reservada.",
    "En caso afirmativo, indique si se perdió la copia.",
    "En caso afirmativo, remita la fecha de la copia.",
    "En caso afirmativo, remita copia. Además, entregue copia de las actas.",
])
def test_summary_cannot_invent_or_invert_conditions(text):
    assert audit(conditional(), inquiry(text)).validate()[1][0]["code"] == "scope_unverified"


def test_literal_request_is_neither_a_paraphrase_nor_a_receipt():
    req = inquiry(OUTSIDE)
    literal = f"La petición pide «{OUTSIDE}»."
    row = record(True, f"{LINE} {literal}")
    assert not audit(row, req).validate([verdict()])[1]
    row["paragraphs"][0]["text"] += f" {OUTSIDE}"
    assert audit(row, req).validate()[1][0]["code"] == "number_outside_lines"
    row["paragraphs"][0]["text"] = literal
    assert audit(row, req).validate([])[1]
    row["paragraphs"][0]["text"] = f"{LINE} La solicitud pide «{COPY_CONDITION}»."
    assert audit(row, inquiry()).validate()[1][0]["code"] == "scope_unverified"


def test_edited_caution_or_closed_gap_requires_a_new_verdict():
    row = conditional()
    row["pending"][0]["resolution"] = {"action": "resolved"}
    assert audit(row, inquiry()).validate([verdict()])[1]
    row = conditional()
    row["paragraphs"][0]["text"] += " La entidad realizó el giro."
    assert audit(row, inquiry()).validate([verdict()])[1]
    row = conditional()
    row["citation_locations"] = []
    assert audit(row, inquiry()).validate()[1][0]["code"] == "missing_passage"


def test_review_uses_the_original_question_and_revalidates_it_before_approval():
    row = record(True, f"{LINE} {COPY_CONDITION}")
    worker, _ = reviews.engine(reviews.provider_result(claim_checks=[verdict()]))
    assert worker.assess(inquiry(), row)["status"] == "passed"

    class Permissive:
        def assess(self, request, review):
            return dict(status="passed", issues=[], local_checks=[], claim_checks=[verdict()])

    state = build_review_graph(Permissive(), InMemorySaver()).invoke(
        dict(request=inquiry("Remita copia."), review=row, input_hash="a" * 64),
        {"configurable": {"thread_id": "scope"}},
    )
    assert state["assessment"]["status"] == "needs_changes"
    assert "scope_unverified" in {v["code"] for v in state["assessment"]["issues"]}
    assert not state.get("__interrupt__")


def contract():
    row, finding = make_case(
        "Solicito copia del convenio entre Minera Ejemplo y la Fundación Central.",
        "CONVENIO DE COOPERACIÓN ENTRE MINERA EJEMPLO Y LA FUNDACIÓN CENTRAL",
        doc_family="contract_record",
    )
    req = row["request_snapshot"]
    return req, finding, evidence_partial(req, finding, row["pending"])["draft"]


def test_exact_heading_and_identity_cautions_avoid_one_call_without_approving():
    req, finding, draft = contract()
    before = deepcopy(draft)
    worker, calls = drafts.engine()
    checks, issues = worker.check_partial(req, finding, draft)
    assert not issues and not calls
    assert [c["code"] for c in checks] == [
        "claim_located_quote", "claim_procedural_caution", "claim_procedural_caution"
    ]
    assert "líneas internas 1–1" in checks[0]["description"]
    assert before == draft and draft["pending"] and draft["status"] == "needs_evidence"


@pytest.mark.parametrize("damage", [
    "identity", "amount", "heading", "old", "ocr", "manual", "scope", "location", "foreign",
    "reordered", "extra_reference",
])
def test_no_local_clearance_for_modified_or_unverifiable_heading(damage):
    req, finding, draft = contract()
    part = draft["paragraphs"][0]
    source = finding["supports"][0]
    if damage == "identity":
        part["text"] = part["text"].replace("no confirma", "confirma")
    elif damage == "amount":
        part["text"] += " " + OUTSIDE
    elif damage == "heading":
        part["text"] = part["text"].replace("CENTRAL", "REGIONAL")
    elif damage == "old":
        source["is_latest"] = False
    elif damage == "ocr":
        source["method"] = "ocr"
    elif damage == "manual":
        source["origin_selection"] = "candidate"
    elif damage == "scope":
        source["collection_id"] = "private"
    elif damage == "location":
        finding["citation_locations"][0]["page"] = 2
    elif damage == "foreign":
        finding["case_id"] = "otro"
    elif damage == "reordered":
        first, second, third = part["text"].split(". ")
        part["text"] = f"{first}. {third} {second}."
    elif damage == "extra_reference":
        part["cited_chunk_ids"].append("unknown")
    a = grounding(finding, draft["paragraphs"], request=req)
    assert a.needs_model and not a.local
    assert a.validate([])[1]
