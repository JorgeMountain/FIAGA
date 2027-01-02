"""Comprobaciones de visibilidad sobre un corpus sintético y sin inferencia remota."""

import shutil
import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest

from pqrs_claro.passage_confidence import assess_passages, diagnostic_eligible
from pqrs_claro.unified_retriever import UnifiedRetriever
from tests.test_unified_retriever import _build_full_synthetic_corpus


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    path = _build_full_synthetic_corpus(tmp_path_factory.mktemp("confidence"))
    with UnifiedRetriever(path, use_vectors=False) as retriever:
        candidates = retriever.retrieve(
            "¿Qué establece el Artículo 1 del Acuerdo Superior 10 de 1994 sobre prórrogas?",
            limit=10, use_ai_planner=False, use_ai_reranker=False,
        ).candidates
    row = next(r for r in candidates if r["retrieval_metadata"].get("unit_id"))
    return path, row


@pytest.fixture
def corpus(tmp_path, sample):
    path, row = sample
    copy = shutil.copytree(path, tmp_path / "corpus")
    with UnifiedRetriever(copy, use_vectors=False) as engine:
        yield engine, deepcopy(row)


def write(path, sql, *values):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(sql, values)
        conn.commit()


def mixed(engine, row, status="partial"):
    sid = row["source_id"]
    row.update(needs_review=True, extraction_status=status)
    write(engine.master_db,
          "UPDATE documents SET needs_review=1, page_count=2, extract_status=? WHERE doc_id=?",
          status, sid)
    write(engine.text_db,
          "UPDATE document_text_meta SET any_page_needs_review=1, page_count=2 WHERE doc_id=?", sid)
    write(engine.text_db,
          "INSERT INTO document_pages VALUES (?,2,'ocr',1,8,1,'[Dudoso]')", sid)
    write(engine.norm_db,
          "UPDATE norm_documents SET extraction_status=?, any_page_needs_review=1 WHERE doc_id=?",
          status, sid)


def inspect(engine, row, **changes):
    scope = dict(case_id="case", input_sha=None, allowed_collection_ids=[row["collection_id"]])
    return assess_passages(engine, [row], **{**scope, **changes})


@pytest.mark.parametrize("status", ["ready", "partial"])
def test_diagnostic_uses_exact_native_page_without_clearing_document_checks(corpus, status):
    engine, row = corpus
    clean, = inspect(engine, row)
    assert diagnostic_eligible(clean) and not diagnostic_eligible(row)
    mixed(engine, row, status)
    original = deepcopy(row)
    result, = inspect(engine, row)
    assert row == original
    assert result["needs_review"] and result["extraction_status"] == status
    assert result["review_status"] == row["review_status"] == "pending"
    proof = result["retrieval_metadata"]["passage_confidence"]
    assert proof["document_review"] and proof["other_page_review"] and not proof["page_review"]
    assert proof["document_partial"] == (status == "partial")
    assert proof["status"] == "document_review_only" and diagnostic_eligible(result)
    for change in (dict(sha256="a"*64), dict(quote="Alterada"), dict(version=2),
                   dict(case_id="extra"), dict(needs_review=False)):
        assert not diagnostic_eligible({**result, **change})
    result["retrieval_metadata"]["review_only"] = True
    assert not diagnostic_eligible(result)


@pytest.mark.parametrize("db,sql", [
    ("master_db", "UPDATE documents SET error_code='ocr_page_limit'"),
    ("master_db", "UPDATE documents SET page_count=3"),
    ("master_db", "UPDATE document_locations SET sensitivity_override='case_private'"),
    ("master_db", "UPDATE collections SET default_sensitivity='restricted_pii'"),
    ("text_db", "UPDATE document_pages SET needs_review=0 WHERE page_no=2"),
    ("text_db", "UPDATE document_pages SET needs_review=1 WHERE page_no=1"),
    ("text_db", "UPDATE document_pages SET method='ocr' WHERE page_no=1"),
    ("text_db", "UPDATE document_pages SET char_count=0 WHERE page_no=1"),
    ("text_db", "UPDATE document_pages SET line_count=1 WHERE page_no=1"),
    ("text_db", "UPDATE document_text_meta SET extractor_version='other'"),
    ("text_db", "UPDATE document_text_meta SET sha256='other'"),
    ("norm_db", "UPDATE norm_unit_segments SET needs_review=1"),
    ("norm_db", "UPDATE norm_documents SET version=2"),
])
def test_public_diagnostic_never_bypasses_local_warnings(corpus, db, sql):
    engine, row = corpus
    mixed(engine, row)
    write(getattr(engine, db), sql)
    assert not any(map(diagnostic_eligible, inspect(engine, row)))


def test_page_window_does_not_hide_segment_review(corpus):
    engine, row = corpus
    del row["retrieval_metadata"]["unit_id"]
    row["retrieval_metadata"]["window_kind"] = "same_page"
    assert diagnostic_eligible(inspect(engine, row)[0])
    write(engine.norm_db, "UPDATE norm_unit_segments SET needs_review=1")
    current, = inspect(engine, row)
    assert current["retrieval_metadata"]["passage_confidence"]["fragment_review"]
    assert not diagnostic_eligible(current)


def test_reauthorize_and_check_range_against_page(corpus):
    engine, row = corpus
    assert not inspect(engine, row, allowed_collection_ids=[])
    assert not inspect(engine, row, input_sha=row["sha256"])
    assert not inspect(engine, dict(row, sha256="0"*64))
    for change in (dict(quote="Cita alterada"), dict(line_end=1000), dict(method="ocr"),
                   dict(needs_review=True), dict(extraction_revision="new")):
        assert not diagnostic_eligible(inspect(engine, dict(row, **change))[0])
    row["retrieval_metadata"]["partial_extract"] = True
    assert not diagnostic_eligible(inspect(engine, row)[0])
    write(engine.master_db, "UPDATE documents SET is_latest=0")
    assert not inspect(engine, row)
