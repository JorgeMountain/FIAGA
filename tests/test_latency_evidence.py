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
