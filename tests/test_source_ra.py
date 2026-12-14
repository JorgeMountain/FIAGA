"""Contratos de la ruta RA de la aplicación, sin conexiones ni modelos remotos."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from pqrs_claro.source_ra import RAIndex, channel
from pqrs_claro.source_search import SearchSession, authorized_rows, retrieve
from pqrs_claro.source_semantic import SemanticIndex


def row(key, category="institutional_norm", **options):
    return {
        "source_id": str(key),
        "chunk_id": f"{key}:1:1:1",
        "page": 1,
        "line_start": 1,
        "line_end": 1,
        "version": 1,
        "category": category,
        "title": "Calendario",
        "quote": "Reglas de matrícula para el semestre.",
        "sha256": str(key),
        "case_id": None,
        "collection_id": "shared",
        "is_latest": True,
        "needs_review": True,
        "validity": "unknown",
        **options,
    }


def request(**options):
    return {
        "case_id": "case",
        "allowed_collection_ids": ["shared"],
        "id": "P1",
        "description": "Indique las reglas de matrícula.",
        "title": "Matrícula",
        **options,
    }


def test_case_and_pool_use_the_same_ra_retriever():
    from pqrs_claro import pool_drafts, source_service

    assert source_service.retrieve is pool_drafts.retrieve is retrieve
    assert source_service.SearchSession is SearchSession
    assert pool_drafts.ParallelSearch is source_service.ParallelSearch


@pytest.mark.parametrize("capacity", [0, 1, 2])
def test_reuse_scores_within_one_written_only_preserves_ranking(monkeypatch, capacity):
    from pqrs_claro import source_ra

    rows = [row(1), row(2, quote="Procedimiento de devolución.")]
    index = RAIndex(rows)
    queries = ["Matrícula", "Devolución", "Matrícula"]
    initial = index.prepare(queries)
    expected = [index.search(q, initial) for q in queries]
    score = index.lexical.score
    calls = []

    def count(words):
        calls.append(words)
        return score(words)

    monkeypatch.setattr(index.lexical, "score", count)
    budget = capacity * len(rows) * np.dtype("float32").itemsize
    monkeypatch.setattr(source_ra, "_WRITTEN_SCORE_BYTES", budget)
    prepared = index.prepare(queries)
    assert len(prepared.scores) == capacity
    assert sum(s.nbytes for s in prepared.scores.values()) <= budget
    assert all(not s.flags.writeable for s in prepared.scores.values())
    np.testing.assert_array_equal(initial.support, prepared.support)
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(lambda q: index.search(q, prepared), queries)) == expected
    assert len(calls) == (6, 3, 2)[capacity]
    another = index.prepare(["Matrícula"])
    assert another.scores is not prepared.scores
    assert len(calls) == (7, 4, 3)[capacity]
    with pytest.raises(ValueError, match="índice autorizado"):
        RAIndex(rows).search("Matrícula", prepared)


def test_scope_before_bm25_dense_and_support():
    rows = [
        row(1),
        row(2, "case_evidence", case_id="case"),
        row(3, case_id="other"),
        row(4, collection_id="other"),
        row(5, is_latest=False),
        row(6, extraction_status="unsupported"),
        row(7, validity="superseded"),
        row(8, "archive_only"),
        row(9, "historical_attachment", collection_id=None),
        row(10, sha256="petition"),
    ]
    selected = authorized_rows(rows, "case", ["shared"], "petition")
    assert selected == rows[:2]
    q = request()
    with pytest.raises(ValueError, match="ámbito"):
        SearchSession(rows, [q], None)
    with pytest.raises(ValueError, match="solicitudes"):
        SearchSession(selected, [], None)
    session = SearchSession(selected, [q], None)
    assert session.compiled.lexical.size == 2
    assert [c["retrieval_channel"] for c in retrieve(q, selected, index=session)] == [
        "ra_N",
        "ra_E",
    ]
    with pytest.raises(ValueError):
        retrieve(request(allowed_collection_ids=[]), selected, index=session)
    with pytest.raises(ValueError):
        retrieve(request(case_id="other"), selected, index=session)
    with pytest.raises(ValueError):
        retrieve(q, rows, index=session)
    with pytest.raises(ValueError):
        authorized_rows([rows[0], rows[0]], "case", ["shared"], "petition")


def test_empty_subquestion_uses_only_its_explicit_parent_in_the_same_session():
    rows = [row(1)]
    parent = request()
    child = request(
        id="P2", title="Confirmación", description="Confirmar su nombre.", parent_id="P1"
    )
    sibling = {**child, "id": "P3", "parent_id": None}
    independent = {**parent, "id": "P4", "parent_id": "P1"}
    session = SearchSession(rows, [parent, child, sibling, independent], None)
    assert session.find(child) == [{**rows[0], "retrieval_channel": "ra_N_parent"}]
    assert session.find(sibling) == []
    assert session.find(independent)[0]["retrieval_channel"] == "ra_N"
    assert session.find(parent)[0]["retrieval_channel"] == "ra_N"
    assert SearchSession(rows, [child], None).find(child) == []
    with pytest.raises(ValueError):
        session.find({**sibling, "parent_id": "P1"})


def test_channels_preserve_status():
    p = row(1, "historical_attachment", title="Resolución de prueba")
    assert channel(p) == "P"
    assert channel(row(2, "historical_attachment", title="Acta")) == "D"
    assert channel(row(3, "historical_attachment", historical_group="Serie 12")) == "P"
    assert channel(row(4, "historical_response")) == "H"
    result = SearchSession([p], [request()], None).find(request())[0]
    assert result == {**p, "retrieval_channel": "ra_P"}
    assert "allowed_roles" not in result


def test_full_ra_refill_and_cutoff_ties():
    rows = [row(i) for i in range(80)]
    rows += [row(i, "historical_attachment", title="Resolución") for i in range(80, 110)]
    rows += [row(i, "historical_attachment", title="Acta") for i in range(110, 120)]
    rows += [row(i, "historical_petition") for i in range(120, 135)]
    matrix = np.tile(np.array([[1, 0]], dtype=np.float32), (len(rows), 1))
    index = RAIndex(rows, matrix)
    text = "Calendario\nMatrícula"
    prepared = index.prepare([text])
    with ThreadPoolExecutor(max_workers=6) as pool:
        lists = list(pool.map(lambda _: index.search(text, prepared, matrix[0]), range(12)))
    assert all(group == lists[0] for group in lists)
    hits = lists[0]
    assert len({c["chunk_id"] for c in hits}) == 24
    assert Counter(channel(c) for c in hits) == Counter(N=12, P=8, D=2, H=2)
    assert [c["source_id"] for c in hits[:8]] == ["0", "80", "1", "2", "81", "3", "110", "120"]
    with pytest.raises(ValueError):
        index.search("Otra", prepared, matrix[0])
    with pytest.raises(ValueError):
        RAIndex(rows[:1]).search(text, prepared)


def test_no_rows_and_only_history():
    q = request()
    assert SearchSession([], [q], None).find(q) == []
    rows = [row(1, "historical_response")]
    session = SearchSession(rows, [q], None)
    assert retrieve(q, rows, index=session, limit=0) == []
    assert len(session.find(q)) == 1


def test_partial_vectors_do_not_hide_lexical_candidates():
    rows = [row(i) for i in range(5)]
    matrix = np.array([[0.0, 1.0], [1.0, 0.0]], dtype=np.float32)
    index = RAIndex(rows, matrix, positions=[1, 4])
    results = index.search("matrícula", index.prepare(["matrícula"]), matrix[0])
    assert {c["source_id"] for c in results} == {str(i) for i in range(5)}
    with pytest.raises(ValueError):
        RAIndex(rows, matrix, positions=[1, 1])
    with pytest.raises(ValueError):
        RAIndex(rows, matrix, positions=[0, 5])


def test_semantic_memory_failure_retains_ra_lexical(monkeypatch, tmp_path):
    q = request()
    rows = [row(1)]
    semantic = SemanticIndex(tmp_path)
    semantic.diagnostics["prepared"] = 1
    monkeypatch.setattr(semantic, "passage_vectors", lambda _: ([0], np.ones((1, 1))))
    session = SearchSession(rows, [q], semantic)

    def no_memory(*args):
        raise MemoryError

    monkeypatch.setattr(session.compiled, "with_vectors", no_memory)
    for _ in range(2):
        assert session.find(q)[0]["source_id"] == "1"
    assert semantic.warning


def test_identical_passages_use_only_explicit_matching_period():
    rows = [row(1), row(2)]
    labels = {"1": {"period": "2024-1"}, "2": {"period": "2026/2"}}
    q = request(description="Reglas de matrícula de 2026-2")
    index = SearchSession(rows, [q], None)
    assert [r["source_id"] for r in retrieve(q, rows, index=index, sector_labels=labels)] == [
        "2",
        "1",
    ]
    assert [r["source_id"] for r in retrieve(q, rows, index=index)] == ["1", "2"]
