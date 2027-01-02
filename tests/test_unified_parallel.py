"""Equivalencia del buscador local con distintos órdenes de ejecución."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event, get_ident

import numpy as np
import pytest
from test_corpus_vectors import corpus, ready  # noqa: F401

from pqrs_claro import corpus_vectors as cv
from pqrs_claro.config import Settings
from pqrs_claro.storage import Conflict
from pqrs_claro.unified_retriever import UnifiedRetriever

QUERY = "Plazo y prórroga del pedido 4500134128"
SCOPE = ("dependencias-ascon",)


def _search(engine, scope=SCOPE, excluded=None):
    return engine.retrieve(
        QUERY,
        allowed_collection_ids=scope,
        lanes=("documental",),
        input_sha=excluded,
        use_ai_planner=False,
        use_ai_reranker=False,
    )


def test_switches_are_independent(monkeypatch):
    monkeypatch.setenv("PQRS_CLARO_UNIFIED_PARALLEL_FTS", "false")
    monkeypatch.setenv("PQRS_CLARO_UNIFIED_PARALLEL_VECTORS", "1")
    settings = Settings.load()
    assert not settings.unified_parallel_fts and settings.unified_parallel_vectors
    monkeypatch.setenv("PQRS_CLARO_UNIFIED_PARALLEL_VECTORS", "4")
    with pytest.raises(ValueError, match="UNIFIED_PARALLEL_VECTORS"):
        Settings.load()


def test_score_only_authorized_rows_bit_for_bit(monkeypatch):
    rng = np.random.default_rng(42)
    matrix = rng.standard_normal((1037, cv.DIM), dtype=np.float32)
    vector = rng.standard_normal(cv.DIM, dtype=np.float32)
    expected = np.zeros(len(matrix), dtype=np.float32)
    ranges = [(0, 1), (5, 754), (824, 829), (900, 1037)]
    count = sum(end - start for start, end in ranges)
    for start, end in ranges:
        np.einsum("ij,j->i", matrix[start:end], vector, out=expected[start:end])
    owner = get_ident()
    worker_ids = []
    parts = []
    score = cv._score_rows

    def record(matrix, vector, scores, part):
        worker_ids.append(get_ident())
        parts.append(part)
        score(matrix, vector, scores, part)

    monkeypatch.setattr(cv, "_score_rows", record)
    scores = np.zeros_like(expected)
    monkeypatch.setattr(cv, "_PARALLEL_MIN_ROWS", count)
    assert cv._score_allowed(matrix, vector, scores, iter(ranges), parallel=True) == count
    np.testing.assert_array_equal(scores.view(np.uint32), expected.view(np.uint32))
    assert owner not in worker_ids
    assert len(parts) == 4
    assert [i for part in sorted(parts) for a, b in part for i in range(a, b)] == [
        i for a, b in ranges for i in range(a, b)
    ]


def test_small_or_disabled_vector_search_skips_pool(monkeypatch):
    def unexpected(*args):
        pytest.fail("No se debe dividir este cálculo")

    monkeypatch.setattr(cv._VECTOR_POOL, "submit", unexpected)
    matrix = np.eye(8, dtype=np.float32)
    for enabled, lower_bound in ((False, 1), (True, 8)):
        monkeypatch.setattr(cv, "_PARALLEL_MIN_ROWS", lower_bound)
        scores = np.zeros(8, dtype=np.float32)
        assert cv._score_allowed(matrix, matrix[1], scores, [(0, 7)], parallel=enabled) == 7
        np.testing.assert_array_equal(scores, matrix[1])


def test_all_modes_preserve_full_candidates(ready, monkeypatch):  # noqa: F811
    root, cache, _ = ready
    monkeypatch.setattr(cv, "_PARALLEL_MIN_ROWS", 1)
    owner = get_ident()
    readers = []
    modes = []
    score = cv._score_allowed

    def record_mode(*args, parallel):
        modes.append(parallel)
        return score(*args, parallel=parallel)

    monkeypatch.setattr(cv, "_score_allowed", record_mode)
    read = UnifiedRetriever._read_block_ids

    def record(self, *args):
        readers.append(get_ident())
        return read(self, *args)

    monkeypatch.setattr(UnifiedRetriever, "_read_block_ids", record)
    expected = None
    for fts, vectors in ((False, False), (True, False), (False, True), (True, True)):
        readers.clear()
        modes.clear()
        with UnifiedRetriever(
            root, vector_cache_dir=cache, parallel_fts=fts, parallel_vectors=vectors
        ) as engine:
            result = _search(engine)
        assert result.diagnostics["vector_search"]["status"] == "ready"
        assert modes == [vectors]
        assert bool(readers) == fts and owner not in readers
        if expected is None:
            expected = result.candidates
            assert expected
        assert result.candidates == expected


def test_concurrent_requests_keep_permissions_and_exclusions(corpus):  # noqa: F811
    with UnifiedRetriever(corpus, use_vectors=False, parallel_fts=False) as serial:
        normal = _search(serial).candidates
        excluded = normal[0]["sha256"]
        requests = [(SCOPE, None), (SCOPE, excluded), (["normativa-z-p1"], None)] * 3
        expected = [_search(serial, *args).candidates for args in requests]
    assert not expected[2]
    assert all(row["sha256"] != excluded for row in expected[1])
    with UnifiedRetriever(corpus, use_vectors=False) as engine:
        with ThreadPoolExecutor(max_workers=3) as pool:
            tasks = [pool.submit(_search, engine, *args) for args in requests]
            assert [task.result().candidates for task in tasks] == expected


@pytest.mark.parametrize("stable", [True, False])
def test_sqlite_error_or_unstable_files_use_serial_path(corpus, monkeypatch, stable):  # noqa: F811
    tried = Event()

    def fail(*args):
        tried.set()
        raise sqlite3.OperationalError("ocupado")

    with UnifiedRetriever(corpus, use_vectors=False, parallel_fts=False) as serial:
        expected = _search(serial).candidates
    with UnifiedRetriever(corpus, use_vectors=False) as engine:
        monkeypatch.setattr(engine, "_read_block_ids", fail)
        if not stable:
            monkeypatch.setattr(engine, "_text_index_stamp", lambda: None)
        assert expected and _search(engine).candidates == expected
        assert tried.is_set() == stable


def test_discard_parallel_reads_if_index_changes(corpus, monkeypatch):  # noqa: F811
    changed = Event()
    with UnifiedRetriever(corpus, use_vectors=False) as engine:
        read = engine._read_block_ids

        def rotate(*args):
            rows = read(*args)
            changed.set()
            return rows

        monkeypatch.setattr(engine, "_read_block_ids", rotate)
        monkeypatch.setattr(engine, "_text_index_stamp", lambda: int(changed.is_set()))
        with pytest.raises(Conflict, match="índice documental"):
            _search(engine)


def test_first_read_of_published_wal_database(corpus, tmp_path):  # noqa: F811
    import shutil

    for name in ("corpus_master.sqlite", "corpus_text.sqlite"):
        shutil.copyfile(corpus / name, tmp_path / name)
    assert not list(tmp_path.glob("*-wal"))
    with UnifiedRetriever(tmp_path, use_vectors=False) as engine:
        assert _search(engine).candidates
