"""Pruebas de las citas de página con un corpus sintético y autorizaciones reales."""

from contextlib import closing
from copy import deepcopy

import pytest

from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog, open_corpus_master
from pqrs_claro.corpus_text import extract_corpus_text, open_corpus_text
from pqrs_claro.evidence_windows import expand_windows, load_pages
from pqrs_claro.unified_retriever import UnifiedRetriever
from tests.test_corpus_extraction import _make_text_pdf

OPTIONS = {"case_id": "local", "input_sha": None,
           "allowed_collection_ids": ("normativa-z-p1",)}
QUERY = "Indique las condiciones para la movilidad y el reembolso de transporte."


@pytest.fixture
def norm(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    _make_text_pdf(source / "Acuerdo_Superior_617_de_2018.pdf", [
        "ACUERDO SUPERIOR 617 de 2018\nArtículo 8. Condiciones de movilidad.\n"
        "El estudiante requiere permiso previo de la unidad académica.\n"
        "La solicitud se radicará antes de finalizar el semestre con los siguientes anexos:",
        "1. Recibo de transporte para el reembolso del estudiante.\n"
        "2. Carta con el aval de la institución receptora y fecha de inicio.\n"
        "Art. 9. Se verificará la inscripción de los aspirantes para cada periodo.",
        "Disposición transitoria del Acuerdo Superior. Esta norma rige a partir de su\n"
        "publicación en el medio institucional y deroga disposiciones contrarias.\n"
        "Se comunicará a las dependencias pertinentes para su cumplimiento.",
    ])
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    master = corpus / "corpus_master.sqlite"
    text = corpus / "corpus_text.sqlite"
    with CorpusCatalog(master) as catalog:
        ingest_local_folder(catalog, source, root_id="local", label="Normas",
                            collection_id=OPTIONS["allowed_collection_ids"][0],
                            sensitivity="public_norm", lane_hint="normative")
    extract_corpus_text(master, text, workers=1)
    with UnifiedRetriever(corpus, use_vectors=False) as retriever:
        with closing(open_corpus_master(master)) as db, closing(open_corpus_text(text)) as pages:
            did, = db.execute("SELECT doc_id FROM documents").fetchone()
            doc = retriever._authorize_doc_ids(db, {did}, case_id="local", input_sha=None,
                                               allowed_collections=frozenset(
                                                   OPTIONS["allowed_collection_ids"]))
            bid = pages.execute(
                "SELECT block_id FROM document_blocks WHERE page_no=1 LIMIT 1"
            ).fetchone()[0]
            r, = retriever._materialize_blocks(pages, [bid], doc, {bid: 1}, None, "local")
            lines = pages.execute(
                "SELECT literal_text FROM document_pages WHERE page_no=1"
            ).fetchone()[0].splitlines()
        r.update(line_start=2, line_end=2, quote=lines[1], chunk_id=f"{did}:1:2:2")
        yield retriever, r


def test_window_round_trip_and_order(norm):
    search, r = norm
    r["retrieval_metadata"].update(unit_id="unit", article_number="8")
    original = deepcopy(r)
    windows = expand_windows(search, QUERY, [r], **OPTIONS)
    assert [row["page"] for row in windows] == [1, 2]
    assert r == original
    assert all("article_number" not in row["retrieval_metadata"] for row in windows)
    assert all(row["retrieval_metadata"]["window_anchor"] == r["chunk_id"] for row in windows)
    assert "requiere permiso" in windows[0]["quote"]
    assert "Recibo de transporte" in windows[1]["quote"]
    ids = [w["chunk_id"] for w in windows]
    _, restored = UnifiedCorpusBridge(search.corpus_dir).resolve_selected(
        [r["source_id"]], "local", OPTIONS["allowed_collection_ids"], chunk_ids=ids,
    )
    assert len(restored) == 2
    for candidate in windows:
        same, = [x for x in restored if x["chunk_id"] == candidate["chunk_id"]]
        for field in ("source_id", "sha256", "version", "extraction_revision", "quote", "page",
                      "line_start", "line_end", "method", "needs_review"):
            assert same[field] == candidate[field]
    assert expand_windows(search, QUERY, windows, **OPTIONS) == windows
    assert len(expand_windows(search, QUERY, [r], limit=1, **OPTIONS)) == 1
    other = {**r, "source_id": "other", "chunk_id": "other:1:2:2",
             "category": "historical_attachment"}
    merged = expand_windows(search, QUERY, [r, other], limit=3, **OPTIONS)
    assert merged == [*windows, other]
    assert expand_windows(search, QUERY, [r, other], limit=2, **OPTIONS) == [windows[0], other]
    listed = expand_windows(search, "¿Cuáles son las condiciones de movilidad?", [r], **OPTIONS)
    assert [x["page"] for x in listed] == [1, 2]
    auth, pages = load_pages(search, [r], **OPTIONS)
    assert set(auth) == {r["source_id"]}
    assert list(pages) == [(r["source_id"], 1)]


def test_reauthorize_before_expanding_or_loading(norm):
    search, r = norm
    for denied in (dict(input_sha=r["sha256"]), dict(allowed_collection_ids=[])):
        options = {**OPTIONS, **denied}
        assert load_pages(search, [r], **options) == ({}, {})
        with pytest.raises(ValueError):
            expand_windows(search, QUERY, [r], **options)
    for wrong in (dict(quote="Texto no coincidente"), dict(sha256="a"*64),
                  dict(chunk_id="unrelated:1:2:2")):
        with pytest.raises(ValueError):
            expand_windows(search, QUERY, [{**r, **wrong}], **OPTIONS)


def test_untrusted_pages_are_not_extended(norm):
    search, r = norm
    with closing(open_corpus_text(search.text_db)) as pages, pages:
        pages.execute("UPDATE document_pages SET needs_review=1 WHERE page_no=2")
    expanded, = expand_windows(search, QUERY, [r], **OPTIONS)
    assert expanded["page"] == 1
    with closing(open_corpus_text(search.text_db)) as pages, pages:
        pages.execute("UPDATE document_pages SET needs_review=1 WHERE page_no=1")
    assert expand_windows(search, QUERY, [r], **OPTIONS) == [r]


def test_global_warning_preserved_and_explicit_articles_respected(norm):
    search, r = norm
    with closing(open_corpus_master(search.master_db)) as db, db:
        db.execute("UPDATE documents SET needs_review=1")
    r["needs_review"] = True
    expanded = expand_windows(search, QUERY, [r], **OPTIONS)
    assert len(expanded) == 2 and all(x["needs_review"] for x in expanded)
    for key in ("review_only", "explicit_article", "coverage_priority"):
        original = deepcopy(r)
        original["retrieval_metadata"][key] = True
        assert expand_windows(search, QUERY, [original], **OPTIONS) == [original]


def test_restrictive_alias_or_replaced_text_cannot_enlarge_an_anchor(norm):
    search, r = norm
    with closing(open_corpus_master(search.master_db)) as db, db:
        db.execute("UPDATE document_locations SET sensitivity_override='case_private'")
    assert expand_windows(search, QUERY, [r], **OPTIONS) == [r]
    with closing(open_corpus_master(search.master_db)) as db, db:
        db.execute("UPDATE document_locations SET sensitivity_override='public_norm'")
    with closing(open_corpus_text(search.text_db)) as pages, pages:
        pages.execute("UPDATE document_text_meta SET sha256='otro-documento'")
    assert expand_windows(search, QUERY, [r], **OPTIONS) == [r]


def test_long_page_keeps_original_lines_and_no_duplicate_quote(norm):
    search, r = norm
    lines = ["Entrada completa del reglamento de movilidad de estudiantes."] * 150
    lines[75] = "Confirmación del plazo para atender las solicitudes."
    with closing(open_corpus_text(search.text_db)) as pages, pages:
        body = "\n".join(lines)
        pages.execute("UPDATE document_pages SET literal_text=?,char_count=?,line_count=? "
                      "WHERE page_no=1", (body, len(body), len(lines)))
    anchor = {**r, "quote": lines[75], "line_start": 76, "line_end": 76,
              "chunk_id": f"{r['source_id']}:1:76:76"}
    result, = expand_windows(search, "plazo de solicitudes", [anchor, anchor], **OPTIONS)
    assert result["line_start"] < 76 < result["line_end"]
    assert result["quote"] == "\n".join(lines[result["line_start"]-1:result["line_end"]])
    assert len(result["quote"]) <= 4000


def test_partial_document_preserves_alerts_and_rejects_incomplete_pages(norm):
    search, r = norm
    with closing(open_corpus_master(search.master_db)) as db, db:
        db.execute("UPDATE documents SET extract_status='partial', needs_review=1")
    with closing(open_corpus_text(search.text_db)) as pages, pages:
        pages.execute("UPDATE document_text_meta SET any_page_needs_review=1")
        pages.execute("UPDATE document_pages SET needs_review=1 WHERE page_no=3")
    r.update(extraction_status="partial", needs_review=True)
    expanded = expand_windows(search, QUERY, [r], **OPTIONS)
    assert [row["page"] for row in expanded] == [1, 2]
    assert all(x["needs_review"] and x["extraction_status"] == "partial" for x in expanded)
    with closing(open_corpus_text(search.text_db)) as pages, pages:
        pages.execute("UPDATE document_pages SET char_count=0 WHERE page_no=1")
    assert expand_windows(search, QUERY, [r], **OPTIONS) == [r]
