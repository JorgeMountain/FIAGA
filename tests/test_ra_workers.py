"""Shared and thread-local OpenMP settings must both stay at one during retrieval."""

import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest
from test_source_ra import row

from pqrs_claro import source_ra


@pytest.mark.parametrize("shared", [True, False])
def test_dense_workers_never_restore_a_parallel_limit(monkeypatch, shared):
    q = "Matrícula"
    matrix = np.eye(32, dtype=np.float32)
    index = source_ra.RAIndex([row(i) for i in range(32)], matrix)
    prepared = index.prepare([q])
    expected = index.search(q, prepared, matrix[0])
    state = threading.local()
    limits, calls = {}, []
    first, done = threading.Event(), threading.Event()
    entered = threading.Barrier(6, timeout=15)

    def key():
        return 0 if shared else threading.get_ident()

    def set_limit(n):
        limits[key()] = n
        calls.append(n)

    def get_limit():
        return limits.get(key(), 16)

    select = index._select

    def overlap(*args):
        if state.number == 0:
            first.set()
        entered.wait()
        if state.number:
            assert done.wait(15)
        assert get_limit() == 1
        return select(*args)

    def search(i):
        state.number = i
        if i:
            assert first.wait(15)
        result = index.search(q, prepared, matrix[0])
        if i == 0:
            done.set()
        return result

    monkeypatch.setattr(source_ra.faiss, "omp_set_num_threads", set_limit)
    monkeypatch.setattr(source_ra.faiss, "omp_get_max_threads", get_limit)
    monkeypatch.setattr(index, "_select", overlap)
    with ThreadPoolExecutor(max_workers=6) as pool:
        for _ in range(3):
            first.clear()
            done.clear()
            assert list(pool.map(search, range(6))) == [expected] * 6
    assert calls == [1] * 6
    assert all(n == 1 for n in limits.values())
