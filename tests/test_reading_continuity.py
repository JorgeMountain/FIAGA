"""La relectura coteja las citas previas sin importar decisiones del modelo anterior."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from pqrs_claro.claim_grounding import _passages
from pqrs_claro.directed_search import supplement
from pqrs_claro.draft_engine import _supports
from pqrs_claro.draft_service import DraftService
from pqrs_claro.evidence_contract import apply_evidence_contract, normalize_item
from pqrs_claro.reading_continuity import keep_open_controls, preserve_passages
from pqrs_claro.review_engine import structural_checks
from pqrs_claro.review_service import ReviewService
from pqrs_claro.source_graph import build_source_graph
from pqrs_claro.source_sufficiency import POLICY_VERSION


def request():
    return dict(id="P1", case_id="A", allowed_collection_ids=["normas"],
                description="Alcance del reglamento",
                request_requirements=[dict(id="R1", text="Alcance")])


def row(key="articulo"):
    return dict(chunk_id=key, source_id="norma", document_id="doc", sha256="a" * 64,
                version=1, category="institutional_norm", method="native",
                extraction_status="ready", is_latest=True, validity="current",
                review_status="reviewed", collection_id="normas",
                quote="Primera disposición.\nSegunda disposición.\n", page=2,
                line_start=8, line_end=9)


def reading(source, line):
    text = source["quote"].splitlines(keepends=True)[line-1]
    coverage = dict(aspect="Ámbito", use="rule", claim="Paráfrasis del lector",
                    application=dict(status="not_requested"),
                    citations=[dict(chunk_id=source["chunk_id"], quote=text)])
    citation = dict(kind="coverage", aspect_index=0, citation_index=0,
                    chunk_id=source["chunk_id"], source_id=source["source_id"],
                    page=source["page"], chunk_line_start=8, chunk_line_end=9,
                    passage_line_start=line, passage_line_end=line)
    return dict(
        status="needs_evidence", request_id="P1", supports=[dict(source, role="rule")],
        citation_locations=[citation], analysis_diagnostic=dict(code="validated"),
        missing=[dict(reason_code="search_incomplete", blocks_approval=True)],
        sufficiency=dict(
            coverage=[coverage], policy_version=POLICY_VERSION, coverage_complete=False,
            normative_description_only=True, request_requirements=request()["request_requirements"],
            requirement_checks=[dict(requirement_id="R1", status="pending", coverage_indexes=[0])],
        ),
    )


def test_disjoint_lines_survive_supplement_without_forgetting_the_new_source():
    base, extra = row(), row("extra")
    first, second = reading(base, 1), reading(base, 2)
    second["supports"].append(dict(extra, role="rule"))
    originals = deepcopy((first, second))
    result = supplement(request(), first, [base], "reglamento", lambda *_: [extra],
                        lambda *_: second, None)
    assert result["second_search"]["status"] == "completed"
    assert result["second_search"]["revalidated_passages"] == 1
    assert result["second_search"]["added_supports"] == 1
    assert result["missing"] == second["missing"]
    assert result["revalidated_coverage_indexes"] == [1]
    assert result["sufficiency"]["coverage"][1]["claim"] == "Primera disposición.\n"
    check, = result["sufficiency"]["requirement_checks"]
    assert check["status"] == "pending" and check["coverage_indexes"] == [0, 1]
    sources = {s["chunk_id"]: s for s in result["supports"]}
    assert [p["start"] for _, p in _passages(result, sources)] == [2, 1]
    assert originals == (first, second)
    assert preserve_passages(request(), first, result, [base, extra]) is result


@pytest.mark.parametrize("change", [
    dict(quote="Cambiado\nSegunda disposición.\n"), dict(sha256="b"*64),
    dict(version=2), dict(extraction_revision="otra"), dict(is_latest=False),
    dict(case_id="B"), dict(collection_id="privada"), dict(validity="superseded"),
    dict(retrieval_metadata={"review_only": True}), dict(needs_review=True),
    dict(method="ocr"), dict(retrieval_metadata={"catalog_validity": "superseded"}),
])
def test_current_candidates_must_still_validate_every_passage(change):
    base = row()
    first, second = reading(base, 1), reading(base, 2)
    assert preserve_passages(request(), first, second, [dict(base, **change)]) is second


def test_same_document_is_not_enough_to_restore_an_unselected_article():
    base, article = row(), dict(row("otro"), page=3)
    first, second = reading(base, 1), reading(article, 2)
    assert preserve_passages(request(), first, second, [article]) is second
    merged = preserve_passages(request(), first, second, [base, article])
    assert [s["chunk_id"] for s in merged["supports"]] == ["otro", "articulo"]
    base["review_status"] = "pending"
    warned = preserve_passages(request(), reading(base, 1), second, [base, article])
    assert "p. 2, líneas 8–9" in warned["warnings"][0]
    assert {k: warned[k] for k in second} == second
    assert "Primera disposición" not in warned["warnings"][0]


def test_previous_contradiction_stays_open_only_for_unchanged_source():
    req = request()
    first, second = reading(row(), 1), reading(row(), 2)
    control = normalize_item(req, dict(
        kind="fact", stage="evidence", reason_code="fact_confirmation",
        basis="contradiction", description="Cotejar fechas",
        linked_chunk_ids=["articulo"], linked_source_ids=["norma"],
    ), [row()])
    first.update(checks=[control], missing=[control])
    second.update(status="references_found", checks=[], missing=[])
    restored = keep_open_controls(req, first, second, [row()])
    assert restored["status"] == "needs_evidence"
    assert restored["checks"] == restored["missing"] == [control]
    assert second["checks"] == []
    assert keep_open_controls(req, first, restored, [row()]) is restored
    for change in (dict(sha256="b"*64), dict(case_id="B"), dict(is_latest=False)):
        assert keep_open_controls(req, first, second, [dict(row(), **change)]) is second


def test_omitted_chunk_remains_available_only_for_its_original_control():
    req = request()
    base = dict(row(), source_id="otra_norma")
    other = row("otro")
    first, second = reading(base, 1), reading(other, 2)
    control = normalize_item(req, dict(
        kind="fact", stage="evidence", reason_code="fact_confirmation",
        basis="contradiction", description="Cotejar fechas",
        linked_chunk_ids=["articulo"], linked_source_ids=["otra_norma"],
    ), [base])
    first.update(checks=[control], missing=[control])
    second.update(status="references_found", checks=[], missing=[])
    restored = keep_open_controls(req, first, second, [base, other])
    for _ in range(2):
        assert "quote" not in restored["control_refs"][0]
        checked = apply_evidence_contract(req, restored)
        assert checked["checks"] == [control]
        assert checked["supports"] == second["supports"]
        assert checked["citation_locations"] == second["citation_locations"]
        restored = keep_open_controls(req, restored, second, [base, other])
    chunks = {"articulo": base, "otro": other}
    available = ReviewService._supports(req, checked, chunks)
    assert [s["chunk_id"] for s in available] == ["otro", "articulo"]
    assert available[-1]["check_only_for"] == [control["check_key"]]
    review = dict(available_supports=available, facts=[], paragraphs=[], pending=[])
    resolution = dict(action="resolved", pending_id=control["check_key"],
                      cited_chunk_ids=["articulo"], cited_fact_ids=[])
    ReviewService._check_references(review, [], [resolution])
    # La decisión conserva la referencia sin volverla evidencia para la redacción.
    decision = dict(control, resolution=resolution)
    reviewed = DraftService._reviewed_finding(checked, dict(review, pending=[decision]))
    assert reviewed["human_decisions"] == [decision]
    assert reviewed["supports"] == second["supports"]
    refreshed = dict(reviewed, supports=available)
    assert set(_supports(req, refreshed, review_coverage_refresh=True)) == {"otro"}
    with pytest.raises(ValueError):
        ReviewService._check_references(review, [], [dict(resolution, pending_id="otro")])
    paragraph = dict(text="Afirmación.", cited_chunk_ids=["articulo"], cited_fact_ids=[])
    with pytest.raises(ValueError):
        ReviewService._check_references(review, [paragraph], [])
    _, issues = structural_checks(dict(review, paragraphs=[paragraph]), request=req)
    assert any(item["code"] == "current_references" for item in issues)
    for change in (dict(quote="Distinto"), dict(case_id="B"), dict(version=2)):
        chunks["articulo"] = dict(base, **change)
        assert len(ReviewService._supports(req, checked, chunks)) == 1
        assert keep_open_controls(req, restored, second, list(chunks.values())) is second


@pytest.mark.parametrize("change", ["conflict", "role", "duplicate", "other_requirement", "use"])
def test_no_transfer_of_conflicts_attribution_or_ambiguous_locations(change):
    first, second = reading(row(), 1), reading(row(), 2)
    if change == "conflict":
        second["missing"][0]["basis"] = "contradiction"
    if change == "role":
        first["supports"][0]["role"] = "document"
    if change == "duplicate":
        first["citation_locations"] *= 2
    if change == "other_requirement":
        first["sufficiency"]["requirement_checks"][0]["requirement_id"] = "R2"
    if change == "use":
        second["sufficiency"]["coverage"][0]["use"] = "attributed_content"
    assert preserve_passages(request(), first, second, [row()]) is second


@pytest.mark.parametrize("changed", [None, "case_id", "description", "id", "reference_date"])
def test_explicit_refresh_rereads_and_checks_the_exact_request(tmp_path, changed):
    before = {"configurable": {"thread_id": "before"}}
    after = {"configurable": {"thread_id": "after"}}
    reads = []

    def assess(req, candidates):
        reads.append(req["id"])
        return reading(candidates[0], len(reads))

    inputs = {"request": request(), "chunks": []}
    reader = SimpleNamespace(assess=assess)
    with SqliteSaver.from_conn_string(str(tmp_path / "store.sqlite")) as saver:
        graph = build_source_graph(lambda *_: [row()], reader, saver, independent_ocr_read=False)
        graph.invoke(inputs, before)
        if changed:
            inputs["request"][changed] = "otro"
        graph = build_source_graph(lambda *_: [row()], reader, saver, prior_config=before,
                                   independent_ocr_read=False, recheck_only=True)
        finding = graph.invoke(inputs, after)["finding"]
    assert len(reads) == 2
    assert len(finding["citation_locations"]) == (1 if changed else 2)
