"""Reuse the FIAGA search index without reusing answers or crossing case permissions."""

import os
import threading
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient
from test_history_import import confirmed_case
from test_source_semantic import CountingModel
from test_source_service_api import FakeSourceAssessor, start_search, upload_source, wait_search

from pqrs_claro import source_semantic, source_service
from pqrs_claro.app import create_app
from pqrs_claro.config import Settings
from pqrs_claro.source_preparation import SourcePreparation


@pytest.fixture
def fiaga(tmp_path, monkeypatch):
    reader = FakeSourceAssessor()
    app = create_app(Settings(data_dir=tmp_path, model="local", source_concurrency=2),
                     source_assessor=reader, interface="recorrido")
    with TestClient(app) as client:
        # Advance the real lexical queue explicitly so its scheduling is deterministic in CI.
        app.state.library_preparation.close()
        app.state.semantic_preparation.close()
        model_dir = tmp_path / "semantic" / "models" / source_semantic.MODEL_REVISION
        for filename in (source_semantic.MODEL_FILE, "config.json", "tokenizer.json",
                         "tokenizer_config.json", "special_tokens_map.json"):
            path = model_dir / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"local model fixture")
        monkeypatch.setattr(source_semantic, "_load_model", lambda *a, **kw: CountingModel())
        yield app, client, reader


def search(app, client, case, *, retry=False):
    # This is the service entry point called by FIAGA's preparation workflow.
    app.state.sources.start(case["id"], case["version"], retry_analysis=retry)
    result = wait_search(app, client, case["id"])
    assert result["status"] == "ready" and not result["stale"], result
    return result


def test_progress_retains_index_and_new_document_version_replaces_citations(fiaga, monkeypatch):
    app, client, reader = fiaga
    case = confirmed_case(app)
    version1 = upload_source(client, content="El comité de prácticas decidió un plazo de 11 días.")
    assert version1.status_code == 201
    lexical_queue = SourcePreparation(app.state.library)
    assert lexical_queue.process_one()
    library = app.state.library
    snapshot = Mock(wraps=library.snapshot)
    terms = Mock(wraps=library.prepared_terms)
    progress = Mock(wraps=library.save_run_progress)
    monkeypatch.setattr(library, "snapshot", snapshot)
    monkeypatch.setattr(library, "prepared_terms", terms)
    monkeypatch.setattr(library, "save_run_progress", progress)

    first = search(app, client, case)
    snapshot.assert_called_once()
    assert progress.call_count >= 2
    assert first["results"][0]["supports"][0]["source_id"] == version1.json()["id"]
    progress.reset_mock()
    real_prepare = source_semantic.SemanticIndex.prepare
    with patch.object(source_semantic.SemanticIndex, "prepare", autospec=True,
                      side_effect=real_prepare) as prepare_vectors:
        second = search(app, client, case, retry=True)
        prepare_vectors.assert_not_called()
    assert second["id"] != first["id"] and reader.calls["P1"] == 2
    assert second["results"][0]["supports"] == first["results"][0]["supports"]
    assert progress.call_count >= 2
    snapshot.assert_called_once()
    terms.assert_called_once()

    version2 = upload_source(client, document_id=version1.json()["document_id"],
                             content="El comité de prácticas decidió un plazo de 28 días.")
    assert version2.status_code == 201 and version2.json()["version"] == 2
    assert lexical_queue.process_one()
    assert client.get(f"/api/cases/{case['id']}/sources").json()["stale"]
    renewed = search(app, client, case)
    assert snapshot.call_count == 2
    assert terms.call_count == 2
    citation, = renewed["results"][0]["supports"]
    assert citation["source_id"] == version2.json()["id"]
    assert citation["version"] == 2 and "28 días" in citation["quote"]


def test_warm_index_checks_original_bytes_even_with_unchanged_file_metadata(fiaga):
    app, client, reader = fiaga
    case = confirmed_case(app)
    source = upload_source(client)
    assert source.status_code == 201
    assert SourcePreparation(app.state.library).process_one()
    first = search(app, client, case)
    original = app.state.library.original(source.json()["id"])
    stat = original.stat()
    original.write_bytes(b"X" * stat.st_size)
    os.utime(original, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    response = client.post(f"/api/cases/{case['id']}/sources/search",
                           json={"version": case["version"]})
    assert response.status_code == 422 and "original" in response.text.lower()
    assert reader.calls["P1"] == 1
    assert app.state.library.latest_run(case["id"])["id"] == first["id"]


def test_withdrawal_during_warm_read_hides_results_and_rebuilds_with_remaining_sources(
    fiaga, monkeypatch
):
    app, client, reader = fiaga
    case = confirmed_case(app)
    path = f"/api/cases/{case['id']}"
    library = app.state.library
    collection = "actas-reservadas"
    library.save_collection({"id": collection, "title": "Actas reservadas"})
    restricted = library.add(
        "acta.txt", b"El comite de practicas decide aprobar la plaza ZETA.",
        title="Decisión del comité de prácticas", category="institutional_norm",
        origin="Ficticio", collection_id=collection)
    allowed = client.put(path + "/source-collections", json={"collection_ids": [collection]})
    assert allowed.is_success
    common = upload_source(client, content="El reglamento publica la lista de requisitos.")
    assert common.status_code == 201
    lexical_queue = SourcePreparation(library)
    assert lexical_queue.process_one() and lexical_queue.process_one()
    snapshot = Mock(wraps=library.snapshot)
    monkeypatch.setattr(library, "snapshot", snapshot)
    first = search(app, client, case)
    assert first["results"][0]["supports"][0]["source_id"] == restricted["id"]
    reader.block_once = True
    try:
        app.state.sources.start(case["id"], case["version"], retry_analysis=True)
        assert reader.entered.wait(5)
        snapshot.assert_called_once()
        assert client.put(path + "/source-collections", json={"collection_ids": []}).is_success
        for params in ({}, {"compact": True}):
            hidden = client.get(path + "/sources", params=params).json()
            assert hidden["scope_revoked"] and hidden["stale"]
            assert hidden["results"] == hidden["shared_checks"] == []
        original = client.get(f"/api/sources/{restricted['id']}/original",
                              params={"case_id": case["id"]})
        assert original.status_code == 404
    finally:
        reader.release.set()
    assert wait_search(app, client, case["id"])["results"] == []
    scoped = search(app, client, case)
    assert snapshot.call_count == 2
    assert {s["source_id"] for r in scoped["results"] for s in r["supports"]} == {
        common.json()["id"]}


def test_two_cases_and_multiple_questions_search_locally_one_at_a_time(fiaga, monkeypatch):
    app, client, _ = fiaga
    cases = [confirmed_case(app), confirmed_case(app)]
    identification = cases[0]["identification"]
    identification["requests"].append({**identification["requests"][0], "id": "P2"})
    cases[0] = app.state.store.update(cases[0]["id"], identification=identification,
                                      request_count=2)
    assert upload_source(client).status_code == 201
    assert SourcePreparation(app.state.library).process_one()
    retrieval = source_service.retrieve
    active = calls = peak = 0
    lock = threading.Lock()
    entered, release, overlap = threading.Event(), threading.Event(), threading.Event()

    def observed_retrieval(*args, **kwargs):
        nonlocal active, calls, peak
        with lock:
            active += 1
            calls += 1
            peak = max(peak, active)
            if active > 1:
                overlap.set()
        try:
            entered.set()
            assert release.wait(10)
            return retrieval(*args, **kwargs)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(source_service, "retrieve", observed_retrieval)
    try:
        start_search(client, cases[0])
        assert entered.wait(5)
        start_search(client, cases[1])
        assert not overlap.wait(0.2)
    finally:
        release.set()
    for case in cases:
        assert wait_search(app, client, case["id"])["status"] == "ready"
    assert calls == 3 and peak == 1
