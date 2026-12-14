"""Contratos de concurrencia de RA con peticiones y lectores locales simulados."""

from collections import Counter
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextvars import ContextVar
from threading import Event, Lock
from unittest.mock import Mock

import pytest

from pqrs_claro.ra_parallel import MAX_PARALLEL_SEARCHES, ParallelSearch


def questions(n, case="A"):
    return [
        dict(id=f"P{i}", case_id=case, allowed_collection_ids=["shared"],
             description="Pregunta", source_refs=[{"page": 1}])
        for i in range(1, n + 1)
    ]


def test_completed_checkpoints_do_not_start_any_search():
    executor = Mock()
    with ParallelSearch(executor, questions(9), Mock()):
        pass
    executor.submit.assert_not_called()
    executor.shutdown.assert_not_called()


def test_six_concurrent_searches_continue_without_waiting_for_readers():
    qs = questions(18)
    scope = ContextVar("test_scope")
    calls = Counter()
    lock = Lock()
    full, release, finished = Event(), Event(), Event()
    active = peak = 0

    def locate(q):
        nonlocal active, peak
        with lock:
            calls[q["id"]] += 1
            active += 1
            peak = max(peak, active)
            if active == 6:
                full.set()
        try:
            assert release.wait(10)
            return [{"source_id": q["id"], "context": scope.get()}]
        finally:
            with lock:
                active -= 1
                if len(calls) == len(qs) and not active:
                    finished.set()

    def reader(batch):
        scope.set("escrito")
        return batch.get({**qs[-1], "request_intent": {}}, [])

    with (
        ThreadPoolExecutor(max_workers=12) as searches,
        ThreadPoolExecutor(max_workers=2) as readers,
        ParallelSearch(searches, qs, locate) as batch,
    ):
        first, duplicate = readers.submit(reader, batch), readers.submit(reader, batch)
        try:
            assert full.wait(10)
            assert "P18" in calls
        finally:
            release.set()
        assert finished.wait(10)
        assert first.result() == duplicate.result()
        first.result()[0].clear()
        for q in qs:
            assert batch.get(q) == [{"source_id": q["id"], "context": "escrito"}]
        assert peak == MAX_PARALLEL_SEARCHES == 6
        assert calls == Counter(q["id"] for q in qs)


def test_isolated_results_and_exceptions_with_one_shared_executor():
    a, b = questions(3), questions(3, "B")

    def locate(q):
        if q["case_id"] == "A" and q["id"] == "P2":
            raise ValueError("Fallo aislado")
        q["source_refs"][0]["page"] = 2
        return [q]

    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_SEARCHES) as executor:
        with ParallelSearch(executor, b, locate) as other:
            with ParallelSearch(executor, a, locate) as batch:
                assert batch.get(a[0])[0]["case_id"] == "A"
                assert other.get(b[0])[0]["case_id"] == "B"
                with pytest.raises(ValueError, match="aislado"):
                    batch.get(a[1])
                assert batch.get(a[2])[0]["id"] == "P3"
                assert batch.get(a[0])[0]["source_refs"][0]["page"] == 2
                assert a[0]["source_refs"][0]["page"] == 1
            assert other.get(b[1])[0]["case_id"] == "B"
            with pytest.raises(CancelledError):
                batch.get(a[0])
        assert executor.submit(lambda: 42).result() == 42


def test_changed_inputs_or_scopes_cannot_consume_a_prefetched_list():
    q, other = questions(2)
    with ThreadPoolExecutor(max_workers=2) as executor:
        for invalid in [q, {**other, "case_id": "B"}, {**other, "allowed_collection_ids": []}]:
            with pytest.raises(ValueError):
                ParallelSearch(executor, [q, invalid], Mock())
        with ParallelSearch(executor, [q], lambda _: []) as batch:
            assert batch.get(q) == []
            for field, value in (
                ("id", "P2"), ("description", "Otra"), ("case_id", "B"),
                ("allowed_collection_ids", []), ("parent_id", "P5"),
            ):
                with pytest.raises(ValueError):
                    batch.get({**q, field: value})
            q["source_refs"][0]["page"] = 12
            with pytest.raises(ValueError):
                batch.get(q)


def test_change_while_waiting_cannot_redirect_evidence():
    q, = questions(1)
    entered, release = Event(), Event()

    def locate(snapshot):
        entered.set()
        assert release.wait(10)
        return [snapshot]

    with ThreadPoolExecutor(2) as executor, ParallelSearch(executor, [q], locate) as batch:
        waiting = executor.submit(batch.get, q)
        try:
            assert entered.wait(10)
            q["case_id"] = "B"
        finally:
            release.set()
        with pytest.raises(ValueError):
            waiting.result(timeout=10)


def test_permission_revoked_after_prefetch_blocks_delivery_and_stops_session():
    qs = questions(2)
    revoked = Event()
    ready = Event()

    def check():
        if revoked.is_set():
            raise PermissionError("Retirada")

    def locate(q):
        if q["id"] == "P2":
            ready.set()
        return [q]

    with ThreadPoolExecutor(max_workers=2) as executor:
        with ParallelSearch(executor, qs, locate, check_scope=check) as batch:
            assert batch.get(qs[0]) == [qs[0]]
            assert ready.wait(10)
            revoked.set()
            with pytest.raises(PermissionError):
                batch.get(qs[1])
            revoked.clear()
            with pytest.raises(CancelledError):
                batch.get(qs[0])


def test_close_cancels_waiting_tasks_and_drains_only_the_active_search():
    qs = questions(12)
    entered, cancelled, release = Event(), Event(), Event()
    calls = []

    class ObservedExecutor(ThreadPoolExecutor):
        def submit(self, *args, **kwargs):
            future = super().submit(*args, **kwargs)
            future.add_done_callback(lambda f: cancelled.set() if f.cancelled() else None)
            return future

    def locate(q):
        calls.append(q["id"])
        entered.set()
        assert release.wait(10)
        return [q]

    with ObservedExecutor(1) as executor, ThreadPoolExecutor(2) as readers:
        batch = ParallelSearch(executor, qs, locate)
        result = readers.submit(batch.get, qs[0])
        try:
            assert entered.wait(10)
            closing = readers.submit(batch.close)
            assert cancelled.wait(10)
            assert not closing.done()
        finally:
            release.set()
        closing.result(timeout=10)
        assert calls == ["P1"]
        with pytest.raises(CancelledError):
            result.result(timeout=10)
