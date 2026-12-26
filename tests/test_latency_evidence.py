import json
from copy import deepcopy

import pytest

from scripts.latency_evidence import compare_evidence


def case():
    request = dict(
        id="P1", title="Consulta", label="Petición", description="Pregunta privada",
        source_refs=[dict(page=1, line_start=1, line_end=1, quote="Pregunta privada")],
    )
    support = dict(
        chunk_id="fragmento-privado", source_id="fuente-privada", role="fact",
        page=4, line_start=7, line_end=8, quote="Una línea\nOtra línea",
    )
    loc = dict(
        kind="coverage", aspect_index=0, citation_index=0, chunk_id=support["chunk_id"],
        source_id=support["source_id"], page=4, chunk_line_start=7, chunk_line_end=8,
        passage_line_start=2, passage_line_end=2,
    )
    summary = dict(
        request_requirements=[dict(id="R1", text=request["description"])],
        requirement_checks=[dict(
            requirement_id="R1", status="pending", explanation="Contrastar",
            coverage_indexes=[0], missing_indexes=[], uncertainty_indexes=[0],
        )],
        coverage_complete=False, evaluated_gaps=[],
        coverage=[dict(
            aspect="Dato", claim="Declaración", use="verified_fact", explanation="Detalle",
            citations=[dict(chunk_id=support["chunk_id"], quote="Otra línea")],
            application=dict(status="unresolved", explanation="Revisar", uncertainty_indexes=[0]),
        )],
        uncertainties=[dict(
            requirement_ids=["R1"], coverage_indexes=[0], basis="content_gap",
            affected_claim="Hecho", why_unresolved="Falta evidencia", required_check="Consultar",
            passages=[dict(chunk_id=support["chunk_id"], quote="Otra línea",
                           source_id=support["source_id"], role="fact")],
        )],
    )
    control = dict(stage="evidence", reason_code="applicability", basis="content_gap",
                   blocks_approval=True)
    finding = dict(
        request_id="P1", status="needs_evidence", summary="Resumen", checks=[control],
        supports=[support], citation_locations=[loc], sufficiency=summary,
    )
    review = dict(
        request_id="P1", sufficiency=summary, source_checks=[control], pending=[deepcopy(control)],
        pre_draft=False, evidence_partial=True,
        paragraphs=[dict(text="Borrador", cited_chunk_ids=[support["chunk_id"]])],
    )
    return dict(
        identified=dict(
            pages=[dict(number=1, method="native", text="Pregunta privada", needs_review=False)],
            identification=dict(subject="Tema", requests=[request]),
        ),
        preanalysis=dict(checks={k: dict(state="pass", refs=[]) for k in
                                 ("requester", "respect", "integrity")}),
        job=dict(waiting_request_ids=["P1"], draft_error_ids=[]), drafts=dict(results=[]),
        sources=dict(results=[finding]), review=dict(requests=[review]),
    )


def save(path, values):
    path.mkdir()
    for key, value in values.items():
        (path / f"{key}.json").write_text(json.dumps(value), encoding="utf-8")
    return path


def compare(tmp_path, new, old=None):
    return compare_evidence(save(tmp_path / "a", old or case()), save(tmp_path / "b", new))


def test_alternative_exact_passage_and_new_wording_do_not_count_as_regression(tmp_path):
    new = case()
    finding = new["sources"]["results"][0]
    finding["citation_locations"][0].update(passage_line_start=1, passage_line_end=1)
    summary = finding["sufficiency"]
    summary["coverage"][0]["citations"][0]["quote"] = "Una línea\n"
    summary["uncertainties"][0]["passages"][0]["quote"] = "Una línea\n"
    summary["coverage"][0]["explanation"] = "Otra explicación"
    new["review"]["requests"][0]["paragraphs"][0]["text"] = "Otra redacción"
    result = compare(tmp_path, new)
    assert result["before"] == result["after"]
    assert not result["flags"]
    assert result["after"]["covered"] == result["after"]["valid_citations"] == 1
    assert result["after"]["uncertainties"] == 1
    assert result["after"]["supported"] == result["after"]["complete"] == 0
    assert "privad" not in json.dumps(result)


@pytest.mark.parametrize("change", ("line", "missing", "duplicate"))
def test_citation_must_match_numbered_lines_exactly(tmp_path, change):
    new = case()
    locs = new["sources"]["results"][0]["citation_locations"]
    if change == "line":
        locs[0]["passage_line_end"] = 3
    elif change == "duplicate":
        locs.append(locs[0])
    else:
        locs.clear()
    result = compare(tmp_path, new)
    assert "after.1.invalid_lines" in result["flags"]
    assert result["after"]["valid_citations"] == 0


def test_incomplete_uncertainty_and_weakened_blocker_are_reported(tmp_path):
    new = case()
    review = new["review"]["requests"][0]
    review["sufficiency"]["requirement_checks"][0]["uncertainty_indexes"] = []
    review["pending"].clear()
    result = compare(tmp_path, new)
    assert "after.1.invalid_coverage" in result["flags"]
    assert "1.approval_blocks_changed" in result["flags"]
    assert result["after"]["complete"] == 0


def test_stale_review_cannot_pass_as_a_valid_measurement(tmp_path):
    new = case()
    new["review"]["requests"][0]["stale"] = True
    result = compare(tmp_path, new)
    assert "after.1.invalid_point" in result["flags"]
    assert result["after"]["errors"] == 1


def test_changes_are_detected_per_request_even_if_totals_match(tmp_path):
    old = case()
    old["identified"]["identification"]["requests"].append(
        dict(old["identified"]["identification"]["requests"][0], id="P2")
    )
    for target in (old["sources"]["results"], old["review"]["requests"]):
        target.append(dict(deepcopy(target[0]), request_id="P2"))
    old["job"]["waiting_request_ids"].append("P2")
    review = old["review"]["requests"][1]
    review.update(pre_draft=True, evidence_partial=False, paragraphs=[])
    new = deepcopy(old)
    a, b = new["review"]["requests"]
    a["paragraphs"], b["paragraphs"] = b["paragraphs"], a["paragraphs"]
    a["pre_draft"], b["pre_draft"] = True, False
    a["evidence_partial"], b["evidence_partial"] = False, True
    result = compare(tmp_path, new, old)
    assert result["before"] == result["after"]
    assert "1.fewer_citations" in result["flags"]
    assert "1.pre_draft_changed" in result["flags"]


def test_changed_original_or_invalid_request_ref_is_not_silently_accepted(tmp_path):
    new = case()
    new["identified"]["pages"][0]["text"] = "Texto ajeno"
    new["identified"]["identification"]["requests"][0]["parent_id"] = "P1"
    result = compare(tmp_path, new)
    assert {"document_changed", "request_split_changed", "after.invalid_original"} <= set(
        result["flags"]
    )


def test_same_counts_cannot_hide_replaced_requirement_and_source(tmp_path):
    old = case()
    old["sources"]["results"][0]["supports"][0]["sha256"] = "a" * 64
    new = deepcopy(old)
    description = "Un alcance diferente"
    new["identified"]["identification"]["requests"][0]["description"] = description
    finding = new["sources"]["results"][0]
    finding["sufficiency"]["request_requirements"][0]["text"] = description
    finding["supports"][0]["sha256"] = "b" * 64
    result = compare(tmp_path, new, old)
    assert result["before"] == result["after"]
    assert {"1.requirements_changed", "1.coverage_citations_changed",
            "1.draft_citations_changed"} <= set(result["flags"])
    text = json.dumps(result)
    assert description not in text and "a" * 64 not in text and "privad" not in text


def test_open_fact_confirmation_and_contradiction_are_compared_independently(tmp_path):
    old = case()
    finding = old["sources"]["results"][0]
    finding["checks"][0]["reason_code"] = "fact_confirmation"
    old["review"]["requests"][0]["pending"][0]["reason_code"] = "fact_confirmation"
    finding["independent_verifications"] = [
        dict(requirement_id="R1", hypothesis_index=0, status="contradicted"),
    ]
    new = case()
    new["sources"]["results"][0]["independent_verifications"] = [
        dict(requirement_id="R1", hypothesis_index=0, status="unsupported"),
    ]
    result = compare(tmp_path, new, old)
    assert result["before"]["approval_blocks"] == result["after"]["approval_blocks"] == 1
    assert result["before"]["verifications"] == result["after"]["verifications"] == 1
    assert result["before"]["contradictions"] == result["before"]["fact_confirmations"] == 1
    assert result["after"]["contradictions"] == result["after"]["fact_confirmations"] == 0
    assert {"1.contradictions_changed", "1.verifications_changed",
            "1.fact_confirmations_changed"} <= set(result["flags"])
    assert result["points"][0]["before"]["contradictions"] == 1


def test_preanalysis_same_states_can_hide_a_changed_addressee(tmp_path):
    new = case()
    new["preanalysis"]["checks"]["requester"]["name"] = "Nombre privado"
    result = compare(tmp_path, new)
    assert result["flags"] == ["preanalysis_changed"]
    assert "Nombre privado" not in json.dumps(result)


def test_same_number_of_lookups_does_not_hide_changed_data(tmp_path):
    old = case()
    finding = old["sources"]["results"][0]
    finding.update(tabular_result={"totals": {"value": 789123}},
                   secop_lookups=[{"status": "verified"}])
    new = deepcopy(old)
    finding = new["sources"]["results"][0]
    finding["secop_lookups"][0]["status"] = "ambiguous"
    finding["tabular_result"]["totals"]["value"] = 123789
    result = compare(tmp_path, new, old)
    assert {"1.secop_changed", "1.table_changed"} <= set(result["flags"])
    assert result["before"]["tables"] == result["after"]["tables"] == 1
    assert result["before"]["verified_secop"] == 1 and not result["after"]["verified_secop"]
    assert "789" not in json.dumps(result)


def quoted(text):
    values = case()
    values["review"]["requests"][0]["paragraphs"][0]["text"] = text
    return values


def test_request_quote_does_not_inflate_documentary_transcriptions(tmp_path):
    old = quoted("Según el oficio «Otra línea». La solicitud pide «Pregunta privada».")
    row = old["review"]["requests"][0]
    row["case_id"] = "ejemplo"
    request = old["identified"]["identification"]["requests"][0]
    ref = request["source_refs"][0]
    row["request_snapshot"] = dict(**request, case_id=row["case_id"], context=dict(
        origin="same_petition", target_request_id="P1", document_context=dict(
            purpose="scope_only_not_evidence", origin="original_petition", status="available",
            question_ranges=[dict(page=1, line_start=1, line_end=1, request_id="P1")],
            excerpts=[dict(**ref, method="native", needs_review=False)],
            unverified_request_reference_count=0,
        ),
    ))
    new = deepcopy(old)
    new["review"]["requests"][0]["paragraphs"][0]["text"] = (
        "Según el oficio «Otra línea». La solicitud pide «Otra línea»."
    )
    result = compare(tmp_path, new, old)
    assert result["before"]["draft_quotes"] == result["before"]["draft_quotes_in_lines"] == 1
    assert result["before"]["request_quotes"] == 1
    assert "1.request_quotes_changed" in result["flags"]
    assert "after.1.invalid_request_quote" in result["flags"]
    assert "privada" not in json.dumps(result)


def test_all_transcriptions_in_order_and_minimal_space_normalization(tmp_path):
    original = quoted('«Otra línea» y “Otra línea”. "Otra línea". ‘Otra línea’. \'Otra línea\'.')
    new = quoted('«Otra\tlínea» y “Otra línea”. "Otra línea". ‘Otra línea’. \'Otra línea\'.')
    result = compare(tmp_path, new, original)
    assert not result["flags"]
    for counts in (result["after"], result["points"][0]["after"]):
        assert counts["draft_quotes"] == 5
        assert counts["draft_quotes_in_chunks"] == counts["draft_quotes_in_lines"] == 5
    assert "Otra" not in json.dumps(result)


def test_omissions_require_all_parts_in_order_in_one_passage(tmp_path):
    new = quoted("«Otra […] línea», «Otra [...] línea», «línea […] Otra», "
                 "«Otra […] Otra», «Otra linea» y «otra línea».")
    result = compare(tmp_path, new)
    assert result["after"]["draft_quotes"] == 6
    # «línea […] Otra» aparece entre ambas líneas del fragmento, fuera del rango.
    assert result["after"]["draft_quotes_in_chunks"] == 3
    assert result["after"]["draft_quotes_in_lines"] == 2
    assert "after.1.draft_quote_missing_support" in result["flags"]


def test_full_source_chunk_does_not_authorize_an_extra_line(tmp_path):
    old = quoted("«Otra línea»")
    new = quoted("«Una línea Otra línea»")
    result = compare(tmp_path, new, old)
    assert result["before"]["draft_quotes_in_lines"] == 1
    assert result["after"]["draft_quotes_in_chunks"] == 1
    assert result["after"]["draft_quotes_in_lines"] == 0
    assert result["after"]["valid_citations"] == 1
    assert {"after.1.draft_quote_outside_lines", "1.draft_quotes_lost"} <= set(result["flags"])


def test_two_distinct_passages_cannot_be_stitched_together(tmp_path):
    new = quoted("«Una línea […] Otra línea»")
    finding = new["sources"]["results"][0]
    summary = finding["sufficiency"]
    citations = summary["coverage"][0]["citations"]
    references = summary["uncertainties"][0]["passages"]
    citations.append(dict(citations[0], quote="Una línea\n"))
    references.append(dict(references[0], quote="Una línea\n"))
    finding["citation_locations"].append(dict(
        finding["citation_locations"][0], citation_index=1,
        passage_line_start=1, passage_line_end=1,
    ))
    result = compare(tmp_path, new)
    assert "after.1.invalid_coverage" not in result["flags"]
    assert result["after"]["valid_citations"] == 2
    assert result["after"]["draft_quotes_in_chunks"] == 1
    assert result["after"]["draft_quotes_in_lines"] == 0
    assert "after.1.draft_quote_outside_lines" in result["flags"]


def test_citations_of_another_paragraph_cannot_cover_a_quote(tmp_path):
    new = quoted("«Otra línea»")
    finding = new["sources"]["results"][0]
    finding["supports"].append(dict(
        finding["supports"][0], chunk_id="otro", source_id="otra", quote="Distinto"
    ))
    paragraphs = new["review"]["requests"][0]["paragraphs"]
    paragraphs.append(dict(paragraphs[0], text="Otra afirmación."))
    paragraphs[0]["cited_chunk_ids"] = ["otro"]
    result = compare(tmp_path, new)
    assert result["after"]["draft_quotes"] == 1 and not result["after"]["draft_quotes_in_chunks"]
    assert "after.1.draft_quote_missing_support" in result["flags"]


@pytest.mark.parametrize("change", ("missing", "duplicate", "different_page", "stale_coverage"))
def test_only_valid_source_locations_count_towards_quote_coverage(tmp_path, change):
    new = quoted("«Otra línea»")
    locations = new["sources"]["results"][0]["citation_locations"]
    if change == "missing":
        locations.clear()
    elif change == "duplicate":
        locations.append(locations[0])
    elif change == "different_page":
        locations[0]["page"] += 1
    else:
        review = new["review"]["requests"][0]
        review["sufficiency"] = dict(review["sufficiency"], coverage=[])
    result = compare(tmp_path, new)
    assert result["after"]["draft_quotes_in_chunks"] == 1
    assert result["after"]["draft_quotes_in_lines"] == 0
    assert "after.1.draft_quote_outside_lines" in result["flags"]


@pytest.mark.parametrize("text", ("«»", "«[…]»", "“Texto omitido", '«Otra línea"', "Suelto»"))
def test_malformed_transcriptions_do_not_disappear_from_denominator(tmp_path, text):
    result = compare(tmp_path, quoted(text))
    assert result["after"]["draft_quotes"] == 1
    assert result["after"]["draft_quotes_in_lines"] == 0
    assert "after.1.malformed_draft_quote" in result["flags"]


def test_omitted_or_substituted_quote_cannot_hide_behind_same_paragraphs(tmp_path):
    old = quoted("«Otra línea».")
    lost = compare(tmp_path, case(), old)
    assert "1.draft_quotes_lost" in lost["flags"]
    changed = compare_evidence(tmp_path / "a", save(tmp_path / "c", quoted("«Otra».")))
    assert changed["before"] == changed["after"]
    assert changed["flags"] == ["1.draft_quotes_changed"]
