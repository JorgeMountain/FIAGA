"""El diagnóstico diferencia alertas de extracción sin levantar revisiones de página."""

import json
import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest

from pqrs_claro.passage_confidence import diagnostic_eligible
from tests import test_passage_confidence as fixtures
from tests.test_passage_confidence import inspect, mixed, write

corpus = fixtures.corpus
sample = fixtures.sample


def _proof(row):
    return row["retrieval_metadata"]["passage_confidence"]


@pytest.mark.parametrize(("method", "action", "risk"), [
    ("native", "compare_original", False),
    ("ocr", "verify_ocr", True),
])
def test_whole_document_flag_does_not_clear_a_readable_page(corpus, method, action, risk):
    engine, row = corpus
    mixed(engine, row, "ready")
    write(engine.text_db,
          "UPDATE document_pages SET needs_review=1, method=? WHERE page_no=1", method)
    row["method"] = method
    flagged, = inspect(engine, row)
    proof = _proof(flagged)
    assert not diagnostic_eligible(flagged)
    assert proof["status"] == "page_review" and proof["review_scope"] == "all_pages"
    assert proof["extraction_risk"] is risk and proof["literal"]
    assert proof["review_action"] == action
    code = f"{method}_page_review"
    assert code in proof["review_reasons"]
    assert dict(reason=code, line_start=row["line_start"],
                line_end=row["line_end"]) in proof["review_ranges"]


def test_other_page_warning_preserves_existing_controls(corpus):
    engine, row = corpus
    mixed(engine, row)
    result, = inspect(engine, row)
    proof = _proof(result)
    assert diagnostic_eligible(result) and result["needs_review"]
    assert proof["review_scope"] == "some_pages" and proof["review_action"] == "none"
    assert not proof["review_reasons"] and not proof["review_ranges"]
    proof["review_scope"] = "none"
    assert not diagnostic_eligible(result)


def test_damaged_text_reextract_and_untrusted_edits_refresh(corpus):
    engine, row = corpus
    write(engine.text_db, "UPDATE document_pages SET line_count=0 WHERE doc_id=?", row["source_id"])
    damaged, = inspect(engine, row)
    assert not diagnostic_eligible(damaged)
    assert _proof(damaged)["review_action"] == "reextract"
    assert _proof(damaged)["review_reasons"] == ["invalid_page_counts"]
    changed, = inspect(engine, dict(row, quote="Otro contenido."))
    assert not diagnostic_eligible(changed)
    assert _proof(changed)["review_action"] == "refresh_source"
    assert "literal_mismatch" in _proof(changed)["review_reasons"]


def _window(engine, anchor):
    sid, number, end = anchor["source_id"], anchor["page"], anchor["line_end"]
    with closing(sqlite3.connect(engine.text_db)) as db:
        text, = db.execute("SELECT literal_text FROM document_pages WHERE doc_id=? AND page_no=?",
                           (sid, number)).fetchone()
    lines = text.splitlines()
    assert end < len(lines)
    write(engine.norm_db,
          "UPDATE norm_unit_segments SET needs_review=1 WHERE source_id=? AND line_start>?",
          sid, end)
    meta = {"window_anchor": anchor["chunk_id"], "window_kind": "same_page", "lane": "normative"}
    return dict(anchor, quote="\n".join(lines), chunk_id=f"{sid}:{number}:1:{len(lines)}",
                line_start=1, line_end=len(lines), retrieval_metadata=meta)


def test_restore_only_exact_integral_anchor_outside_suspect_segment(corpus):
    engine, anchor = corpus
    wide = _window(engine, anchor)
    before = deepcopy(wide)
    result, = inspect(engine, wide)
    assert wide == before and diagnostic_eligible(result)
    assert result["chunk_id"] == anchor["chunk_id"] and result["quote"] == anchor["quote"]
    discarded = _proof(result)["discarded_window"]
    assert discarded["chunk_id"] == wide["chunk_id"]
    assert discarded["review_ranges"] == [
        dict(reason="segment_review", line_start=anchor["line_end"] + 1,
             line_end=wide["line_end"])
    ]
    assert diagnostic_eligible(json.loads(json.dumps(result, sort_keys=True)))
    discarded["review_ranges"].clear()
    assert not diagnostic_eligible(result)


@pytest.mark.parametrize("guard", [
    "page", "anchor", "wrong_page", "arbitrary", "unit_edition", "control", "permission",
])
def test_reject_doubtful_window_without_cutting_through_it(corpus, guard):
    engine, anchor = corpus
    wide = _window(engine, anchor)
    meta = wide["retrieval_metadata"]
    if guard == "permission":
        assert not inspect(engine, wide, allowed_collection_ids=[])
        return
    if guard == "page":
        write(engine.text_db, "UPDATE document_pages SET needs_review=1")
    elif guard == "anchor":
        write(engine.norm_db, "UPDATE norm_unit_segments SET needs_review=1")
    elif guard == "unit_edition":
        write(engine.norm_db, "UPDATE norm_documents SET extraction_revision='other'")
    elif guard == "wrong_page":
        meta["window_kind"] = "other_page"
    elif guard == "arbitrary":
        meta["window_anchor"] = f"{anchor['source_id']}:{anchor['page']}:2:3"
    else:
        meta["review_only"] = True
    result, = inspect(engine, wide)
    assert not diagnostic_eligible(result)
    assert "discarded_window" not in _proof(result)
    assert result["chunk_id"] == wide["chunk_id"] and result["quote"] == wide["quote"]
    if guard == "control":
        assert _proof(result)["review_action"] == "check_restrictions"
