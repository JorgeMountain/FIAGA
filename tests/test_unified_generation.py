"""Publicación de un índice real durante una búsqueda, sin red ni pesos externos."""

import os
import shutil
import sqlite3
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_corpus_vectors import SemanticFixture, corpus, ready  # noqa: F401
from test_pool_progress import stored_automatic_case
from test_pool_service import setup_pool  # noqa: F401

from pqrs_claro import corpus_vectors as cv
from pqrs_claro import pool_drafts, pool_progress, source_service
from pqrs_claro.config import Settings
from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.ra_parallel import ParallelSearch
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.tabular_answers import FieldPreparation


@pytest.fixture
def search(ready, monkeypatch):  # noqa: F811
    root, cache, _ = ready
    data = cache / "app"
    semantic = data / "semantic"
    shutil.copytree(cache / "models", semantic / "models")
    bridge = UnifiedCorpusBridge(root)
    library = SourceLibrary(data, None, corpus=bridge)
    library.link_collections("A", ["normativa-z-p1"])
    requests = [dict(id="P1", title="Autonomía", description="Autonomía según la Ley 30 de 1992")]
    case = dict(id="A", version=1, status="confirmed", sha256="a" * 64, pages=[],
                request_count=1, identification={"requests": requests})
    cases = SimpleNamespace(assert_open=lambda _: None, get=lambda _: deepcopy(case))
    settings = Settings(data_dir=data, corpus_dir=root, retrieval_mode="unified_v2",
                        unified_ai_planner=False, unified_ai_reranker=False, source_concurrency=1)
    log = SimpleNamespace(found=[], read=[], case=case, after_search=lambda: None)

    def assess(request, candidates):
        log.read.append((request["id"], {c["test_generation"] for c in candidates}))
        return dict(request_id=request["id"], status="no_matches", supports=[],
                    summary="Control de versión", warnings=[], missing=[])

    reader = SimpleNamespace(assess=assess, reader_cache_key="test-generation")
    retrieve = source_service.retrieve

    def observe(request, *args, **kwargs):
        generation = log.generation()
        rows = retrieve(request, *args, **kwargs)
        log.found.append((request["id"], generation))
        log.after_search()
        return [dict(row, test_generation=generation) for row in rows]

    monkeypatch.setattr(source_service, "retrieve", observe)
    monkeypatch.setattr(pool_drafts, "retrieve", observe)
    service = source_service.SourceService(settings, cases, library, assessor=reader)
    with closing(service):
        def run(**options):
            service.start("A", 1, **options)
            service.pool.submit(lambda: None).result(timeout=30)
            return library.latest_run("A"), service.get("A")

        log.service, log.run = service, run
        log.rotate = lambda: cv.build_index(root, semantic, encoder=SemanticFixture())
        log.generation = lambda: cv.index_signature(root, semantic).get("generation")
        yield log


def test_stable_generation_reads_once_then_reuses(search):
    original = search.generation()
    saved, visible = search.run()
    assert saved["status"] == visible["status"] == "ready"
    assert search.run()[0]["id"] == saved["id"]
    assert search.found == [("P1", original)]
    assert search.read == [("P1", {original})]


def test_rotation_after_retrieval_restarts_before_delivery(search):
    original = search.generation()
    search.after_search = lambda: search.rotate() if len(search.found) == 1 else None
    saved, visible = search.run()
    current = search.generation()
    assert current != original
    assert search.read == [("P1", {current})]
    assert search.found == [("P1", original), ("P1", current)]
    assert saved["status"] == visible["status"] == "ready"
    assert not visible["stale"]
    assert saved["generation_retries"] == 1
    assert saved["vector_index"]["generation"] == current
    assert search.run()[0]["id"] == saved["id"]
    assert len(search.read) == 1


def test_repeated_rotation_aborts_without_publishing(search):
    search.after_search = search.rotate
    saved, visible = search.run()
    assert search.read == []
    assert len(search.found) == 2
    assert saved["status"] == "error" and "índice" in saved["error"]
    assert saved["results"] == visible["results"] == saved["shared_checks"] == []
    assert saved["completed_count"] == 0


def test_revocation_takes_priority_over_rotation(search):
    def revoke():
        search.service.library.link_collections("A", [])
        search.rotate()

    search.after_search = revoke
    saved, visible = search.run()
    assert visible["scope_revoked"] and saved["status"] == "error"
    assert not search.read and len(search.found) == 1
    assert saved["results"] == visible["results"] == []


def test_vector_disabled_ignores_new_index_but_detects_corpus_change(search):
    service = search.service
    service.settings = replace(service.settings, unified_vectors=False)
    search.after_search = search.rotate
    saved, visible = search.run()
    assert saved["status"] == visible["status"] == "ready"
    assert len(search.found) == len(search.read) == 1
    path = service.library.corpus.text_db

    def update_corpus():
        if len(search.found) == 2:
            stamp = path.stat().st_mtime_ns + 2_000_000_000
            os.utime(path, ns=(stamp, stamp))

    search.after_search = update_corpus
    saved, visible = search.run(retry_analysis=True)
    assert len(search.found) == 3 and len(search.read) == 2
    assert saved["status"] == visible["status"] == "ready"
    assert saved["corpus_fingerprint"] == service.library.corpus.fingerprint()


def test_rotation_during_field_preview_cannot_reach_assessor(search, monkeypatch):
    original = search.generation()
    preview = FieldPreparation.preview

    def rotate(*args, **kwargs):
        outcome = preview(*args, **kwargs)
        if search.generation() == original:
            search.rotate()
        return outcome

    monkeypatch.setattr(FieldPreparation, "preview", rotate)
    saved, _ = search.run()
    assert original != search.generation()
    assert search.read == [("P1", {search.generation()})]
    assert saved["status"] == "ready"


def test_incomplete_replacement_never_silently_downgrades(search):
    pointer = search.service.library.corpus.corpus_dir / "vector_index" / "current.json"
    search.after_search = pointer.unlink
    saved, visible = search.run()
    assert not search.read and len(search.found) == 1
    assert saved["status"] == "error" and not visible["results"]


def test_uncheckpointed_corpus_change_invalidates_a_lexical_search(search):
    service = search.service
    service.settings = replace(service.settings, unified_vectors=False)
    with closing(sqlite3.connect(service.library.corpus.text_db)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("PRAGMA user_version=1")
        guard = service.watch_catalog("A", service.library.retrieval_generation("A"))
        guard()
        db.execute("PRAGMA user_version=2")
        with pytest.raises(ValueError, match="índice"):
            guard()


def test_prefetched_result_and_followup_are_invalidated(search):
    service = search.service
    state = service.library.retrieval_generation("A")
    check = service.watch_catalog("A", state)
    request = {"id": "P1", "case_id": "A", "allowed_collection_ids": state["scope"]}
    with ParallelSearch(service.search_workers, [request], lambda *a: [1],
                        check_scope=check) as batch:
        assert batch.get(request) == batch.followup(request, "detalle") == [1]
        search.rotate()
        with pytest.raises(ValueError, match="índice"):
            batch.get(request)
        with pytest.raises(ValueError, match="índice"):
            batch.followup(request, "detalle")


def preparation(search, monkeypatch):
    from test_draft_service_api import FakeDraftEngine

    service = search.service
    draft = pool_drafts.PoolDrafts(
        service.settings, service.cases, None, service,
        SimpleNamespace(engine=FakeDraftEngine(pending=True)),
    )
    identified = []

    def read(case, stack):
        identified.append(case["id"])
        case["identification"]["subject"] = "Consulta"
        case["identification"]["requests"][0].update(label="1", source_refs=[])
        case["reading"] = {}
        return case, {"requester": {}}, {}

    monkeypatch.setattr(draft, "_read", read)
    return draft, identified


def test_pool_restarts_without_repeating_identification(search, monkeypatch):
    draft, identified = preparation(search, monkeypatch)
    search.after_search = lambda: search.rotate() if len(search.found) == 1 else None
    result = draft.initial("A")
    assert len(result["requests"]) == 1
    assert identified == ["A"]
    assert len(search.found) == 2
    assert search.read == [("P1", {search.generation()})]


def test_discard_partial_pool_results_even_on_second_rotation(
    search, monkeypatch, setup_pool,  # noqa: F811
):
    draft, identified = preparation(search, monkeypatch)
    pool, cid = setup_pool
    stored_automatic_case(pool, cid)
    original = draft._read

    def read(case, stack):
        result = original(case, stack)
        requests = case["identification"]["requests"]
        pool_progress.report_requests(requests)
        pool_progress.report_step("identification", "done", result={"requests": requests})
        return result

    def save(progress, **kwargs):
        pool.record_progress(cid, "preparing", 1, "worker", progress, **kwargs)
        if (kwargs.get("output") or [None])[0] == "drafting":
            search.rotate()

    monkeypatch.setattr(draft, "_read", read)
    with pool_progress.observe_progress("preparing", save):
        with pytest.raises(ValueError, match="índice"):
            draft.initial("A")
    state = pool.get(cid)
    assert identified == ["A"] and len(search.read) == 2
    assert state["requests"][0]["id"] == "P1"
    assert "source_summary" not in state["requests"][0]
    assert "answer" not in state["requests"][0]
    assert state["progress"]["requests"][0]["sources"] == "pending"


def test_secop_commit_cannot_relabel_results_with_a_new_vector_index(search, monkeypatch):
    service = search.service
    saved, _ = search.run()
    original = saved["fingerprint"]
    case = {**search.case, "allowed_collection_ids": saved["allowed_collection_ids"]}
    secop = SimpleNamespace(staged=[SimpleNamespace(duplicate=False, source={"id": "test"})])
    monkeypatch.setattr(service.library, "store_batch", lambda _: search.rotate())
    with pytest.raises(ValueError, match="índice"):
        service._publish_secop(case, saved, secop, lambda: None)
    assert saved["fingerprint"] == original
    assert service.get("A")["stale"]


def add_second_request(search):
    search.case["request_count"] = 2
    search.case["identification"]["requests"].append(
        dict(id="P2", title="Ley 30", description="Educación superior según la Ley 30 de 1992")
    )


def test_targeted_refresh_drops_other_findings_from_previous_generation(search):
    add_second_request(search)
    previous, _ = search.run()
    assert previous["status"] == "ready"
    search.read.clear()
    search.rotate()
    current = search.generation()
    saved, visible = search.run(target_request_ids=["P1"])
    assert not saved["retained_untargeted"]
    assert search.read == [("P1", {current}), ("P2", {current})]
    assert visible["status"] == "ready"


def test_rotation_after_first_read_discards_all_results_and_checkpoints(search, monkeypatch):
    add_second_request(search)
    reader = search.service.assessor
    assess = reader.assess
    original = search.generation()

    def rotate_once(request, candidates):
        finding = assess(request, candidates)
        if len(search.read) == 1:
            search.rotate()
        return finding

    monkeypatch.setattr(reader, "assess", rotate_once)
    saved, visible = search.run()
    current = search.generation()
    assert current != original
    assert search.read == [("P1", {original}), ("P1", {current}), ("P2", {current})]
    assert saved["completed_count"] == 2 and visible["status"] == "ready"
    assert [r["request_id"] for r in saved["results"]] == ["P1", "P2"]
    assert all(r["status"] != "error" for r in saved["results"])
