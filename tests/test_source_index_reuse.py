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


def test_ra_does_not_use_the_petition_itself_as_evidence_or_catalog_entry(fiaga, monkeypatch):
    app, client, _ = fiaga
    case = confirmed_case(app)
    original = app.state.library.add(
        "entrada.txt", b"PDF ficticio no procesado", title="Acta del comité de prácticas",
        category="institutional_norm", origin="Ficticio",
    )
    assert original["sha256"] == case["sha256"]
    permitted = upload_source(client).json()
    audit = Mock(wraps=source_service.catalog_audit)
    monkeypatch.setattr(source_service, "catalog_audit", audit)
    result = search(app, client, case)
    assert result["retrieval_engine"] == "RA"
    assert result["results"][0]["supports"][0]["source_id"] == permitted["id"]
    assert {s["id"] for s in audit.call_args.args[2]} == {permitted["id"]}
    assert {c["source_id"] for c in audit.call_args.kwargs["chunks"]} == {permitted["id"]}


def test_progress_retains_index_and_new_document_version_replaces_citations(fiaga, monkeypatch):
    app, client, reader = fiaga
    case = confirmed_case(app)
    version1 = upload_source(client, content="El comité de prácticas decidió un plazo de 11 días.")
    assert version1.status_code == 201
    lexical_queue = SourcePreparation(app.state.library)
    assert lexical_queue.process_one()
    library = app.state.library
    snapshot = Mock(wraps=library.snapshot)
    terms = Mock(wraps=library.prepared_terms_for_sources)
    progress = Mock(wraps=library.save_run_progress)
    monkeypatch.setattr(library, "snapshot", snapshot)
    monkeypatch.setattr(library, "prepared_terms_for_sources", terms)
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
    # El doble vectorial distingue nómina y docente. Así el control de revocación
    # no depende de cuál UUID resuelve un empate entre dos vectores idénticos.
    common = upload_source(client, title="Nómina", content="El reglamento publica la nómina.")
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


def test_local_search_uses_six_workers_independent_of_two_readers(fiaga, monkeypatch):
    app, client, _ = fiaga
    cases = [confirmed_case(app), confirmed_case(app)]
    identification = cases[0]["identification"]
    identification["requests"].extend(
        {**identification["requests"][0], "id": f"P{n}"} for n in range(2, 9)
    )
    cases[0] = app.state.store.update(cases[0]["id"], identification=identification,
                                      request_count=8)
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
            if active == 6:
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
        assert overlap.wait(5)
    finally:
        release.set()
    for case in cases:
        assert wait_search(app, client, case["id"])["status"] == "ready"
    assert calls == 9 and peak == 6


def test_global_style_reference_keeps_saved_searches(fiaga):
    app, client, reader = fiaga
    cases = [confirmed_case(app), confirmed_case(app)]
    assert upload_source(client).status_code == 201
    saved = [search(app, client, case) for case in cases]
    style = upload_source(client, category="previous_response", title="Oficio anterior",
                          content="Atentamente, Secretaría del comité.")
    assert style.status_code == 201, style.text
    source_id = style.json()["id"]
    assert any(item["id"] == source_id for item in app.state.library.catalog_sources())

    def assert_saved():
        for case, run in zip(cases, saved, strict=True):
            result = client.get(f"/api/cases/{case['id']}/sources").json()
            assert not result["stale"]
            assert search(app, client, case)["id"] == run["id"]
        assert reader.calls["P1"] == 2

    assert_saved()
    with app.state.library.connect() as conn:
        conn.execute("UPDATE sources SET body=json_set(body,'$.title','Otro oficio') WHERE id=?",
                     (source_id,))
        conn.execute("INSERT OR REPLACE INTO sources SELECT * FROM sources WHERE id=?",
                     (source_id,))
        conn.execute("DELETE FROM sources WHERE id=?", (source_id,))
    assert_saved()

    updated = upload_source(client, content="El comité confirmó los nuevos requisitos.")
    assert updated.status_code == 201
    for case in cases:
        assert client.get(f"/api/cases/{case['id']}/sources").json()["stale"]


def test_warm_search_keeps_compiled_terms_as_the_queue_advances(fiaga, monkeypatch):
    app, client, reader = fiaga
    case = confirmed_case(app)
    library = app.state.library
    queue = SourcePreparation(library)
    assert upload_source(client).status_code == 201
    assert queue.process_one()
    second = upload_source(client, title="Calendario de prácticas",
                           content="El comité de prácticas se reúne en junio.")
    assert second.status_code == 201
    diagnostics = []
    real_retrieve = source_service.retrieve

    def observe_retrieval(*args, **kwargs):
        result = real_retrieve(*args, **kwargs)
        diagnostics.append(dict(kwargs["index"].diagnostics))
        return result

    monkeypatch.setattr(source_service, "retrieve", observe_retrieval)
    first = search(app, client, case)
    assert diagnostics[-1]["computed"] > 0 and diagnostics[-1]["prepared_hits"] > 0
    assert queue.process_one()
    saved = search(app, client, case)
    assert saved["id"] == first["id"] and reader.calls["P1"] == 1

    with (
        patch.object(library, "snapshot", wraps=library.snapshot) as snapshot,
        patch.object(library, "prepared_terms_for_sources",
                     wraps=library.prepared_terms_for_sources) as terms,
        patch.object(source_semantic.SemanticIndex, "prepare", autospec=True,
                     side_effect=source_semantic.SemanticIndex.prepare) as vectors,
    ):
        renewed = search(app, client, case, retry=True)
        assert diagnostics[-1]["computed"] == 0
        assert diagnostics[-1]["reused"] >= 2
        assert renewed["results"][0]["supports"] == first["results"][0]["supports"]
        search(app, client, case, retry=True)
        terms.assert_not_called()
        snapshot.assert_not_called()
        vectors.assert_not_called()


def another_case(app, original, body=b"Segundo PDF del banco"):
    case = app.state.store.create("otro.pdf", body)
    return app.state.store.update(
        case["id"], status="confirmed", identification=original["identification"],
    )


def test_shared_scope_reuses_both_indexes_across_pdfs_but_not_the_reader(fiaga):
    app, client, reader = fiaga
    first = confirmed_case(app)
    other = another_case(app, first)
    assert first["sha256"] != other["sha256"]
    assert upload_source(client).status_code == 201
    a = search(app, client, first)
    assert a["retrieval_progress"]["matrix_builds"] == 1
    with patch.object(app.state.library, "snapshot", side_effect=AssertionError("relectura")):
        b = search(app, client, other)
    assert b["retrieval_progress"]["ra_cache_hit"]
    assert b["retrieval_progress"]["matrix_reused"]
    assert b["retrieval_progress"]["matrix_builds"] == 0
    assert a["id"] != b["id"] and a["index_generation"] != b["index_generation"]
    assert reader.calls["P1"] == 2


def test_changed_pdf_exclusion_never_uses_a_shared_document_as_its_own_source(fiaga):
    app, client, _ = fiaga
    case = confirmed_case(app)
    content = "El comité de prácticas autorizó la actividad."
    other = another_case(app, case, content.encode())
    source = upload_source(client, content=content).json()
    assert search(app, client, case)["results"][0]["supports"][0]["source_id"] == source["id"]
    different = search(app, client, other)
    assert not different["retrieval_progress"]["ra_cache_hit"]
    assert not different["results"][0]["supports"]
    restored = search(app, client, case, retry=True)
    assert restored["results"][0]["supports"][0]["source_id"] == source["id"]


def test_private_evidence_and_partial_vectors_do_not_cross_cases(fiaga):
    app, client, _ = fiaga
    case = confirmed_case(app)
    other = another_case(app, case)
    public = upload_source(client).json()
    private = upload_source(
        client, case_id=case["id"], category="case_evidence",
        content="Acta privada del comité de prácticas para una persona.",
    ).json()
    search(app, client, case)
    assert not app.state.sources._index_entry.shared
    result = search(app, client, other)
    assert not result["retrieval_progress"]["ra_cache_hit"]
    assert result["retrieval_progress"]["ra_reused_rows"] == 1
    assert result["results"][0]["supports"][0]["source_id"] == public["id"]
    assert all(c["source_id"] != private["id"] for c in app.state.sources._index_entry.chunks)


def test_shared_cache_does_not_hide_private_evidence_from_before_scope_tokens(fiaga):
    app, client, _ = fiaga
    case = confirmed_case(app)
    other = another_case(app, case)
    public = upload_source(client).json()
    private = upload_source(
        client, case_id=other["id"], category="case_evidence",
        content="El comité recibió el soporte privado de prácticas.",
    ).json()
    with app.state.library.connect() as conn:
        conn.execute("DELETE FROM retrieval_scope_revision WHERE owner=?", (other["id"],))
    search(app, client, case)
    assert app.state.sources._index_entry.shared
    result = search(app, client, other)
    assert not result["retrieval_progress"]["ra_cache_hit"]
    entry = app.state.sources._index_entry
    assert not entry.shared
    assert {row["source_id"] for row in entry.chunks} == {public["id"], private["id"]}


@pytest.mark.parametrize("phase", ["prepare", "retrieve"])
def test_changed_source_is_not_delivered_to_reader_during_search(fiaga, monkeypatch, phase):
    app, client, reader = fiaga
    case = confirmed_case(app)
    source = upload_source(client).json()
    module, name = ((source_service, "retrieve") if phase == "retrieve"
                    else (source_semantic.SemanticIndex, "prepare"))
    original = getattr(module, name)
    changed = threading.Event()

    def replace_source(*args, **kwargs):
        result = original(*args, **kwargs)
        with app.state.library.connect() as conn:
            conn.execute("UPDATE sources SET body=json_set(body,'$.title','Corregido') WHERE id=?",
                         (source["id"],))
        changed.set()
        return result

    monkeypatch.setattr(module, name, replace_source)
    app.state.sources.start(case["id"], case["version"])
    result = wait_search(app, client, case["id"])
    assert changed.is_set() and not reader.calls
    assert result["status"] == "stale" and result["stale"]
    assert app.state.library.latest_run(case["id"])["status"] == "error"


def test_only_changed_sources_are_split_after_an_update(fiaga):
    from pqrs_claro import source_library

    app, client, _ = fiaga
    case = confirmed_case(app)
    first = upload_source(client).json()
    second = upload_source(client, content="El comité resolvió los plazos.").json()
    queue = SourcePreparation(app.state.library)
    assert queue.process_one() and queue.process_one()
    search(app, client, case)
    new = upload_source(
        client, document_id=first["document_id"], content="Se revisan los plazos de prácticas.",
    ).json()
    with patch.object(source_library, "make_chunks", wraps=source_library.make_chunks) as split:
        result = search(app, client, case)
    assert [args.args[0]["id"] for args in split.call_args_list] == [new["id"]]
    assert result["retrieval_progress"]["ra_reused_rows"] == 1
    current = app.state.sources._index_entry
    assert {r["source_id"] for r in current.chunks} == {second["id"], new["id"]}


def test_restart_restores_compiled_index_with_no_reader_or_saved_questions(fiaga, monkeypatch):
    app, client, reader = fiaga
    case = confirmed_case(app)
    assert upload_source(client).status_code == 201
    before = search(app, client, case)
    service = app.state.sources
    path = service.settings.data_dir / "ra-index" / "compiled.ra"
    assert path.is_file()
    service._index_entry = None
    monkeypatch.setattr(source_service, "PRELOAD_MIN_SOURCES", 1)
    service.preload().result(timeout=10)
    info = client.get("/api/library/preparation").json()["ra"]
    assert info["resident"] and info["workers"] == 6
    assert info["preload"]["status"] == "ready" and info["preload"]["from_disk"]
    assert case["id"] not in str(info)
    assert reader.calls == {"P1": 1}
    after = search(app, client, case, retry=True)
    assert after["retrieval_progress"]["ra_cache_hit"]
    assert after["retrieval_progress"]["matrix_reused"]
    assert before["results"] == after["results"]
    service._index_entry = None
    path.write_bytes(b"truncated")
    rebuilt = search(app, client, case, retry=True)
    assert not rebuilt["retrieval_progress"]["ra_disk_hit"]
    assert rebuilt["results"] == before["results"]
    assert path.stat().st_size > len(b"truncated")


def test_large_index_defers_missing_vectors_only_with_a_live_worker(fiaga, monkeypatch):
    app, client, _ = fiaga
    case = confirmed_case(app)
    source = upload_source(client).json()
    queue = Mock()
    queue.thread.is_alive.return_value = True
    monkeypatch.setattr(source_service, "BACKGROUND_MIN_PASSAGES", 1)
    monkeypatch.setattr(app.state.sources, "semantic_preparation", queue)
    partial = search(app, client, case)
    assert partial["retrieval_progress"]["budget_exhausted"]
    assert partial["retrieval_progress"]["pending"] == 1
    assert partial["retrieval_progress"]["encoded"] == 0
    assert partial["retrieval_warning"]
    assert partial["results"][0]["supports"][0]["source_id"] == source["id"]
    queue.enqueue.assert_called_once()
    queue.thread.is_alive.return_value = False
    full = search(app, client, case, retry=True)
    assert full["retrieval_progress"]["ra_cache_hit"]
    assert full["retrieval_progress"]["complete"]
    assert full["retrieval_progress"]["encoded"] == 1
    assert not full["retrieval_warning"]


def test_updated_model_or_empty_budget_never_reuses_a_dense_matrix(fiaga, monkeypatch):
    from dataclasses import replace

    app, client, _ = fiaga
    case = confirmed_case(app)
    assert upload_source(client).status_code == 201
    assert search(app, client, case)["retrieval_progress"]["matrix_builds"] == 1
    service = app.state.sources
    monkeypatch.setattr(service, "settings", replace(service.settings, semantic_matrix_cache_mb=0))
    again = search(app, client, case, retry=True)
    assert again["retrieval_progress"]["matrix_hits"] == 0
    assert again["retrieval_progress"]["matrix_cache_bytes"] == 0
    assert again["retrieval_progress"]["matrix_builds"] == 1
    model_dir = service.settings.data_dir / "semantic" / "models" / source_semantic.MODEL_REVISION
    (model_dir / "tokenizer.json").write_bytes(b"new model")
    renewed = search(app, client, case, retry=True)
    assert not renewed["retrieval_progress"].get("matrix_reused")
    assert renewed["index_generation"] != again["index_generation"]
