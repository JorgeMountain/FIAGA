from contextlib import closing
from copy import deepcopy

import pytest

from pqrs_claro.corpus_master import open_corpus_master
from pqrs_claro.corpus_text import open_corpus_text
from pqrs_claro.page_rescue import recover_pages
from pqrs_claro.passage_confidence import assess_passages, diagnostic_eligible
from tests.test_evidence_windows import OPTIONS
from tests.test_evidence_windows import norm as norm

TOPIC = "¿Cuándo se publica la disposición transitoria y qué disposiciones contrarias deroga?"


def anchor(norm):
    retriever, row = norm
    first, = assess_passages(retriever, [row], **OPTIONS)
    assert diagnostic_eligible(first)
    return retriever, first


def test_recover_distant_page_with_provenance(norm):
    search, first = anchor(norm)
    source = deepcopy(first)
    rows, count = recover_pages(search, [TOPIC], [first], 2, **OPTIONS)
    assert count == 1 and first == source and rows[0] == first
    second = rows[1]
    assert second["page"] == 3 and "Disposición transitoria" in second["quote"]
    assert second["retrieval_metadata"]["window_anchor"] == first["chunk_id"]
    assert diagnostic_eligible(second)
    for field in ("source_id", "sha256", "version", "collection_id", "extraction_revision"):
        assert first[field] == second[field]
    assert recover_pages(search, [TOPIC], rows, 24, **OPTIONS) == (rows, 0)


@pytest.mark.parametrize("warning", ["page", "alias", "provenance", "query", "review"])
def test_rescue_requires_an_authorized_clean_anchor_and_page(norm, warning):
    search, first = anchor(norm)
    query = TOPIC
    if warning == "page":
        with closing(open_corpus_text(search.text_db)) as db, db:
            db.execute("UPDATE document_pages SET needs_review=1 WHERE page_no=3")
    elif warning == "alias":
        with closing(open_corpus_master(search.master_db)) as db, db:
            db.execute("UPDATE document_locations SET sensitivity_override='case_private'")
    elif warning == "provenance":
        first["quote"] += "!"
    elif warning == "query":
        query += " Radicado ABC123456789"
    else:
        first["retrieval_metadata"]["review_only"] = True
    assert recover_pages(search, [query], [first], 24, **OPTIONS) == ([first], 0)


def test_revoked_permissions_or_input_document_stop_rescue(norm):
    search, first = anchor(norm)
    for option in [dict(input_sha=first["sha256"]), dict(allowed_collection_ids=[])]:
        with pytest.raises(ValueError, match="ejemplar"):
            recover_pages(search, [TOPIC], [first], 24, **{**OPTIONS, **option})


def test_never_evict_case_or_protected_tail(norm):
    search, first = anchor(norm)
    for guard in ({"case_id": "local"}, {"needs_review": True},
                  {"category": "historical_attachment"}, {"validity": "superseded"},
                  {"review_status": "approved"}, {"quote": "Se corrige la disposición."},
                  {"retrieval_metadata": {"coverage_priority": True}},
                  {"retrieval_metadata": {"explicit_article": True}}):
        tail = {**first, "chunk_id": "tail", **guard}
        rows = [first, tail]
        assert recover_pages(search, [TOPIC], rows, 2, **OPTIONS) == (rows, 0)
    assert recover_pages(search, [TOPIC], [first], 1, **OPTIONS) == ([first], 0)


def test_complete_first_lines_after_explicit_article_break(norm):
    search, first = anchor(norm)
    first["retrieval_metadata"]["explicit_article"] = True
    rows, count = recover_pages(search, ["Artículo 8. ¿Transporte y reembolso?"], [first],
                                24, **OPTIONS)
    assert count == 1 and rows[1]["page"] == 2
    assert rows[1]["line_start"] == 1 and "Recibo de transporte" in rows[1]["quote"]
    assert "explicit_article" not in rows[1]["retrieval_metadata"]


def test_replace_only_redundant_tail_keep_distinct_component(norm):
    search, first = anchor(norm)
    with closing(open_corpus_text(search.text_db)) as db:
        text, = db.execute("SELECT literal_text FROM document_pages WHERE page_no=2").fetchone()
    second = dict(first, quote=text.splitlines()[0], page=2, line_start=1, line_end=1,
                  chunk_id=f"{first['source_id']}:2:1:1", validity=first["validity"])
    second, = assess_passages(search, [second], **OPTIONS)
    assert diagnostic_eligible(second)
    rows = [first, second]
    # Con dos apartados, el segundo resultado aporta una prueba exclusiva.
    assert recover_pages(search, [TOPIC, "transporte y reembolso"], rows, 2, **OPTIONS) == (rows, 0)
    completed, count = recover_pages(search, [TOPIC], rows, 2, **OPTIONS)
    assert count == 1 and completed[0] == first and completed[1]["page"] == 3
