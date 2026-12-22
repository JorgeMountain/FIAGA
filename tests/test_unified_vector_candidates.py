"""Fusión híbrida sin red. Sustituye solo el cálculo de distancias, usa los SQLite reales."""

import shutil
import sqlite3
from contextlib import closing

import pytest

from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.unified_retriever import UnifiedRetriever
from tests.test_unified_local_retrieval import corpus as corpus  # noqa: F401

_DOCS = "dependencias-ascon"
_NORMS = "normativa-z-p1"
_QUERY = "xilófono"
_LANES = ("documental", "normative", "tabular")


class _Index:
    def __init__(self, hits):
        self.hits = hits
        self.calls = []
        self.available = True
        self.diagnostics = {"status": "ready"}

    def search(self, query, *, allowed_ids, lanes, limit):
        self.calls.append((query, allowed_ids, lanes, limit))
        # Una implementación rota podría devolver resultados no solicitados.
        return self.hits


def _lookup(db, sql, *params):
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        result = conn.execute(sql, params).fetchone()
        assert result is not None
        return result


def _hit(corpus, lane="documental", name="Minuta 4500134128", *, number=1, score=0.68):
    doc_id, sha = _lookup(
        corpus / "corpus_master.sqlite",
        "SELECT d.doc_id,d.sha256 FROM documents d JOIN document_locations l "
        "ON d.doc_id=l.doc_id WHERE l.original_filename LIKE ?",
        name + "%",
    )
    if lane == "documental":
        (key,) = _lookup(
            corpus / "corpus_text.sqlite",
            "SELECT block_id FROM document_blocks WHERE doc_id=? AND page_no=? ORDER BY seq",
            doc_id,
            number,
        )
    elif lane == "normative":
        (key,) = _lookup(
            corpus / "normativa_estructurada.sqlite",
            "SELECT unit_id FROM norm_units WHERE doc_id=? AND article_number=?",
            doc_id,
            str(number),
        )
    else:
        sheet, n = _lookup(
            corpus / "tabular_store.sqlite",
            "SELECT s.sheet_index, r.excel_row_num FROM workbook_sheets s JOIN sheet_rows r "
            "ON r.sheet_id=s.sheet_id WHERE s.doc_id=? ORDER BY r.excel_row_num",
            doc_id,
        )
        key = f"{sheet}:{n}"
    return dict(doc_id=doc_id, sha256=sha, key=key, lane=lane, score=score)


@pytest.fixture
def hits(corpus):  # noqa: F811
    return [
        _hit(corpus, score=0.68),
        _hit(corpus, "normative", "Ley 30", score=0.66),
        _hit(corpus, "tabular", "Matriz", score=0.65),
    ]


def _search(corpus, index, query=_QUERY, **kwargs):
    with UnifiedRetriever(corpus, vector_search=index) as engine:
        return engine.retrieve(query, **kwargs)


def test_semantic_only_general_query_recovers_all_lanes_and_literal_spans(corpus, hits):  # noqa: F811
    index = _Index(hits)
    result = _search(corpus, index)
    assert result.plan.lanes == ("documental",)
    assert index.calls[0][2] == _LANES
    assert result.diagnostics["vector_search"]["added"] == 3, result.diagnostics
    candidates = result.candidates
    assert [c["retrieval_metadata"]["lane"] for c in candidates] == list(_LANES)
    assert all(c["retrieval_metadata"]["fusion"] == "vector" for c in candidates)
    assert candidates[1]["retrieval_metadata"]["article_number"] == "1"
    assert [c["semantic_score"] for c in candidates] == [h["score"] for h in hits]
    _, canonical = UnifiedCorpusBridge(corpus).resolve_selected(
        [h["doc_id"] for h in hits],
        None,
        [_NORMS, _DOCS],
        chunk_ids=[c["chunk_id"] for c in candidates],
        verify_sha=True,
    )
    assert {c["chunk_id"]: c["quote"] for c in candidates} == {
        c["chunk_id"]: c["quote"] for c in canonical
    }


def test_filter_collections_input_and_lanes_before_ranking_and_on_read(corpus, hits):  # noqa: F811
    index = _Index(hits)
    result = _search(corpus, index, allowed_collection_ids=[_DOCS], input_sha=hits[0]["sha256"])
    ids = index.calls[-1][1]
    assert hits[0]["doc_id"] not in ids and hits[1]["doc_id"] not in ids
    assert [c["source_id"] for c in result.candidates] == [hits[2]["doc_id"]]
    result = _search(corpus, index, lanes=("normative",))
    assert index.calls[-1][2] == ("normative",)
    assert [c["source_id"] for c in result.candidates] == [hits[1]["doc_id"]]
    empty = _search(corpus, index, allowed_collection_ids=["restringido-pii"])
    assert not empty.candidates and len(index.calls) == 2


@pytest.mark.parametrize(
    "condition",
    [
        "sensitivity='restricted_pii'",
        "is_latest=0",
        "catalog_validity='superseded'",
        "extract_status='error'",
        "sensitivity='case_private', case_id='otro'",
    ],
)
def test_live_catalog_overrides_stale_index(corpus, tmp_path, hits, condition):  # noqa: F811
    path = tmp_path / "copy"
    shutil.copytree(corpus, path)
    with closing(sqlite3.connect(path / "corpus_master.sqlite")) as conn:
        conn.execute("UPDATE documents SET " + condition + " WHERE doc_id=?", (hits[0]["doc_id"],))
        conn.commit()
    index = _Index([hits[0]])
    assert not _search(path, index, case_id="actual").candidates
    assert hits[0]["doc_id"] not in index.calls[-1][1]
    if "case_private" in condition:
        assert _search(path, index, case_id="otro").candidates[0]["case_id"] == "otro"


def test_crossed_keys_changed_digests_and_invalid_numbers_are_excluded(corpus, hits):  # noqa: F811
    fake = _hit(corpus, name="Prorroga A")
    bad = [dict(hit, sha256="0" * 64) for hit in hits]
    bad.extend(
        [
            dict(hits[0], key=fake["key"]),
            dict(hits[2], key="1:-1"),
            dict(hits[0], score=float("nan")),
            dict(hits[1], key="obsolete"),
        ]
    )
    result = _search(corpus, _Index(bad))
    assert result.diagnostics["vector_search"]["verified_hits"] == 0
    assert not result.candidates


def test_exact_id_future_date_and_other_contract_cannot_gain_vector_rank(corpus):  # noqa: F811
    hits = [
        _hit(corpus, name=name)
        for name in ("Prorroga 4500134199", "Prorroga A", "Prorroga B", "Liquidacion ASCON")
    ]
    result = _search(
        corpus, _Index(hits), "Plazo del pedido 4500134128 de ASCON25-734 al 30 de abril de 2025"
    )
    boosted = [c for c in result.candidates if c.get("semantic_score")]
    assert len(boosted) == 1, result.diagnostics
    assert boosted[0]["filename"].startswith("Prorroga A")
    assert boosted[0]["retrieval_metadata"]["fusion"] == "hybrid"


def test_lexical_fallback_on_unavailable_index_and_failure(corpus, hits):  # noqa: F811
    query = "avance"
    index = _Index(hits)
    with UnifiedRetriever(corpus, use_vectors=False, vector_search=index) as engine:
        expected = engine.retrieve(query).candidates
    assert expected and not index.calls
    index.available = False
    index.diagnostics = {"status": "stale"}
    assert _search(corpus, index, query).candidates == expected
    assert not index.calls
    index.available = True

    def fail(*args, **kwargs):
        raise RuntimeError("ejemplo privado")

    index.search = fail
    fallback = _search(corpus, index, query)
    assert fallback.candidates == expected
    assert fallback.diagnostics["vector_search"]["status"] == "fallback"
    assert "privado" not in str(fallback.diagnostics)


def test_rrf_uses_agreement_plus_new_passage_and_keeps_explicit_caps(corpus):  # noqa: F811
    query = "avance"
    with UnifiedRetriever(corpus, use_vectors=False) as engine:
        lexical = engine.retrieve(query, limit=20).candidates
    assert len(lexical) > 3
    name = lexical[-1]["filename"]
    hits = [_hit(corpus, name=name), _hit(corpus, "tabular", "Matriz", score=0.65)]
    result = _search(corpus, _Index(hits), query, limit=5)
    assert result.candidates[0]["source_id"] == hits[0]["doc_id"]
    assert hits[1]["doc_id"] in {c["source_id"] for c in result.candidates}
    hits = [_hit(corpus, name="Acta 4500134250", number=i) for i in range(1, 4)]
    assert len(_search(corpus, _Index(hits)).candidates) == 2
    assert len(_search(corpus, _Index(hits), max_per_doc=1).candidates) == 1


def test_explicit_norms_keep_priority_with_unrelated_vectors(corpus, hits):  # noqa: F811
    q = "Artículos 1, 2, 3 y 4 del Acuerdo Superior 10 de 1994 y artículo 1 de la Ley 30 de 1992"
    result = _search(corpus, _Index(hits), q, limit=5)
    articles = {
        (c["filename"].split()[0], c["retrieval_metadata"]["article_number"])
        for c in result.candidates
    }
    assert articles == {("Acuerdo", str(i)) for i in range(1, 5)} | {("Ley", "1")}


def test_dismiss_weak_similarity_and_inapplicable_normative_lane(corpus, hits):  # noqa: F811
    weak = [dict(hit, score=0.17) for hit in hits]
    unrelated = _search(corpus, _Index(weak))
    assert not unrelated.candidates
    assert unrelated.diagnostics["vector_search"]["min_cosine"] == 0.20
    index = _Index(hits)
    result = _search(corpus, index, "¿Quién contrató el pedido 4500134128?")
    assert "normative" not in index.calls[-1][2]
    assert hits[1]["doc_id"] not in index.calls[-1][1]
    assert not any(
        c.get("semantic_score") and c["category"].endswith("_norm") for c in result.candidates
    )
    combined = _search(corpus, index, "Pedido 4500134128 y normativa legal aplicable")
    assert "normative" in index.calls[-1][2]
    assert any(
        c.get("semantic_score") and c["category"].endswith("_norm") for c in combined.candidates
    )


@pytest.mark.parametrize("field", ["literal_text", "source_id", "document_id"])
def test_reject_norm_unit_of_different_edition(corpus, tmp_path, hits, field):  # noqa: F811
    path = tmp_path / "copy"
    shutil.copytree(corpus, path)
    hit = hits[1]
    with closing(sqlite3.connect(path / "normativa_estructurada.sqlite")) as conn:
        if field == "document_id":
            conn.execute(
                "UPDATE norm_documents SET document_id='otro' WHERE doc_id=?", (hit["doc_id"],)
            )
        else:
            conn.execute(
                f"UPDATE norm_unit_segments SET {field}='otro' WHERE unit_id=?", (hit["key"],)
            )
        conn.commit()
    result = _search(path, _Index([hit]), "Artículo 1 de la Ley 30 de 1992", lanes=("normative",))
    assert result.diagnostics["vector_search"]["verified_hits"] == 0
    assert all(c["retrieval_metadata"]["unit_id"] != hit["key"] for c in result.candidates)


def test_header_requires_a_value_on_the_selected_row(corpus, hits):  # noqa: F811
    hit = dict(hits[2], header="Columna sin valor", header_cosine=0.9, row_cosine=0.1)
    assert not _search(corpus, _Index([hit])).candidates
    hit["row_cosine"] = 0.3
    candidate = _search(corpus, _Index([hit])).candidates[0]
    assert candidate["semantic_score"] == 0.3
    assert "header_cosine" not in candidate["retrieval_metadata"]
    hit["header"] = next(iter(candidate["retrieval_metadata"]["row_data"]))
    boosted = _search(corpus, _Index([hit])).candidates[0]
    assert boosted["semantic_score"] == hit["score"]
    assert boosted["retrieval_metadata"]["header_cosine"] == 0.9


def test_vector_only_child_keeps_parent_contract_context(corpus, hits):  # noqa: F811
    from pqrs_claro.source_search import UnifiedSearchSession

    parent = dict(id="P1", title="Pedido 4500134128", allowed_collection_ids=[_DOCS])
    child = dict(parent, id="P2", title=_QUERY, parent_id="P1")
    with UnifiedRetriever(corpus, vector_search=_Index([hits[2]])) as engine:
        session = UnifiedSearchSession([], [parent, child], engine, corpus_eligible_count=1)
        result = session.retrieve(child)
    assert result[0]["retrieval_channel"].endswith("_parent")
    assert "4500134128" in result[0]["quote"]
    assert session.diagnostics["vector_search"]["P2"]["status"] == "ready"


def test_exact_pdf_article_survives_fusion_without_a_structured_unit():
    def block(quote, title="Acuerdo_Superior_004_julio_22_de_2008"):
        return dict(title=title, quote=quote, retrieval_metadata=dict(lane="normative"))

    rows = [
        block("Objeto\nArtículo 9. Se establece un deber."),
        block("Artículo 9. Objeto", "Acuerdo Superior 4 de 2007"),
        block("Artículo 9. Objeto", "Resolución Rectoral 4 de 2008"),
        block("Según el artículo 9 de la norma"),
        block("Artículo 19. Se establece un deber."),
        block("Artículo 9. Objeto", "Modifica Acuerdo Superior 04 de 2008"),
    ]
    UnifiedRetriever.protect_literal_articles("Artículo 9 del Acuerdo Superior 4 de 2008", rows)
    assert [i for i, c in enumerate(rows) if c["retrieval_metadata"].get("coverage_priority")] == [
        0
    ]
