"""La matriz es una pista local. La prueba no necesita pesos, GPU ni servicios de red."""

import json
import os
import sqlite3

import numpy as np
import pytest
from test_unified_local_retrieval import corpus  # noqa: F401

from pqrs_claro import corpus_vectors as cv
from pqrs_claro.config import Settings
from pqrs_claro.unified_retriever import UnifiedRetriever


class SemanticFixture:
    def encode(self, texts):
        vectors = np.zeros((len(texts), cv.DIM), dtype=np.float32)
        for i, text in enumerate(texts):
            lower = text.lower()
            for j, word in enumerate(("prórroga", "autonomía", "1300", "liquidado")):
                if word in lower:
                    vectors[i, j] = 1.0
            if "ampliación" in lower or "prorroga" in lower:
                vectors[i, 0] = 1
            if not vectors[i].any():
                vectors[i, 8] = 1
        return vectors


@pytest.fixture
def ready(corpus, tmp_path, monkeypatch):  # noqa: F811
    import shutil

    root = tmp_path / "corpus"
    root.mkdir()
    for name in cv.DB_NAMES:
        filename = name + ".sqlite"
        shutil.copyfile(corpus / filename, root / filename)
    models = cv._model_dir(tmp_path)
    models.mkdir(parents=True)
    for path in cv.ARTIFACTS:
        (models / path).write_bytes(b"prueba")
    model = SemanticFixture()
    monkeypatch.setattr(cv, "_encoder", lambda *_: model)
    info = cv.build_index(root, tmp_path, encoder=model)
    return root, tmp_path, info


def test_real_tables_and_derived_embeddings_are_scoped(ready):
    root, cache, info = ready
    assert info["total"] == sum(info["counts"].values())
    assert set(info["counts"]) == set(cv.LANES)
    docs = cv._documents(root)
    index = cv.CorpusVectorSearch(root, cache)
    assert index.available
    for lane, query in (
        ("documental", "ampliación"),
        ("tabular", "1300"),
        ("normative", "autonomía"),
    ):
        hits = index.search(query, allowed_ids=set(docs), lanes=[lane])
        assert hits and all(h["lane"] == lane and h["sha256"] == docs[h["doc_id"]][0] for h in hits)
        assert index.diagnostics["scored"] == info["counts"][lane]
    assert index.search("1300", allowed_ids=set()) == []
    assert index.search("1300", allowed_ids={"desconocido"}) == []
    assert index.diagnostics["scored"] == 0
    selected = {hits[0]["doc_id"]}
    assert all(hit["doc_id"] in selected for hit in index.search("autonomía", allowed_ids=selected))


def test_semantic_query_can_add_literal_proof_and_is_reversible(ready):
    root, cache, _ = ready
    params = dict(
        allowed_collection_ids=["dependencias-ascon"],
        lanes=("documental",),
        use_ai_planner=False,
        use_ai_reranker=False,
    )
    with UnifiedRetriever(root, vector_cache_dir=cache) as engine:
        result = engine.retrieve("ampliación", **params)
        assert result.diagnostics["vector_search"]["status"] == "ready"
        assert any("prorroga" in row["quote"].lower() for row in result.candidates)
        assert all(row["collection_id"] == "dependencias-ascon" for row in result.candidates)
        excluded = result.candidates[0]["sha256"]
        other = engine.retrieve("ampliación", input_sha=excluded, **params)
        assert not any(row["sha256"] == excluded for row in other.candidates)
    with UnifiedRetriever(root, vector_cache_dir=cache, use_vectors=False) as engine:
        assert (
            engine.retrieve("ampliación", **params).diagnostics["vector_search"]["status"]
            == "disabled"
        )


def test_later_corpus_change_invalidates_and_falls_back(ready):
    root, cache, _ = ready
    original = cv.index_signature(root, cache)
    with sqlite3.connect(root / "corpus_master.sqlite") as db:
        db.execute("UPDATE documents SET is_latest=0 WHERE lane='tabular'")
    assert original["status"] == "ready" and cv.index_signature(root, cache)["status"] == "stale"
    with UnifiedRetriever(root, vector_cache_dir=cache) as engine:
        first = engine.retrieve("Ley 30 de 1992", allowed_collection_ids=["normativa-z-p1"])
    with UnifiedRetriever(root, use_vectors=False) as engine:
        second = engine.retrieve("Ley 30 de 1992", allowed_collection_ids=["normativa-z-p1"])
    assert first.diagnostics["vector_search"]["status"] == "stale"
    assert first.candidates and first.candidates == second.candidates


@pytest.mark.parametrize("broken", ["vectors.f32", "keys.bin", "groups.json"])
@pytest.mark.parametrize("offset", [0, -4])
def test_modified_index_is_never_trusted(ready, broken, offset):
    root, cache, info = ready
    index = cv.CorpusVectorSearch(root, cache)
    ids = set(cv._documents(root))
    assert index.search("autonomía", allowed_ids=ids)
    file = root / "vector_index" / info["generation"] / broken
    previous = file.stat()
    with file.open("r+b") as stream:
        stream.seek(offset, os.SEEK_END if offset else os.SEEK_SET)
        stream.write(b"XXXX")
    # En Windows dos escrituras pueden compartir marca de tiempo. Forzar
    # esa colisión evita depender de la resolución del reloj del entorno.
    os.utime(file, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    assert cv._stat(file) == (previous.st_size, previous.st_mtime_ns)
    assert not index.search("autonomía", allowed_ids=ids)
    assert index.diagnostics["status"] == "invalid"


def test_large_map_guard_checks_both_ends_without_rehashing_the_matrix(tmp_path, monkeypatch):
    path = tmp_path / "matrix"
    size = 1024 * 1024
    path.write_bytes(bytes(size))
    monkeypatch.setattr(cv, "_digest", lambda _: pytest.fail("Relectura completa"))
    before = cv._map_guard(path, size)
    with path.open("r+b") as stream:
        stream.write(b"primero")
    changed = cv._map_guard(path, size)
    assert changed != before
    with path.open("r+b") as stream:
        stream.seek(-1, os.SEEK_END)
        stream.write(b"X")
    assert cv._map_guard(path, size) != changed


def test_model_missing_and_unknown_manifest_never_trigger_a_download(ready):
    root, cache, info = ready
    assert not cv.CorpusVectorSearch(root, cache / "otro").available
    target = root / "vector_index" / "current.json"
    info["generation"] = "../../otro"
    target.write_text(json.dumps(info), encoding="utf-8")
    assert cv.index_signature(root, cache)["status"] == "invalid"
    target.write_text("{", encoding="utf-8")
    assert not cv.CorpusVectorSearch(root, cache).available


def test_interrupted_publish_keeps_previous_snapshot(ready):
    root, cache, _ = ready
    before = cv.index_signature(root, cache)

    class Broken:
        def encode(self, texts):
            raise RuntimeError("interrupción")

    with pytest.raises(RuntimeError):
        cv.build_index(root, cache, encoder=Broken())
    assert cv.index_signature(root, cache) == before


def test_checked_model_refuses_unknown_weights(ready):
    _, cache, _ = ready
    with pytest.raises(ValueError, match="huella"):
        cv.Encoder(cache)


def test_feature_toggle(monkeypatch):
    monkeypatch.setenv("PQRS_CLARO_UNIFIED_VECTORS", "0")
    assert Settings.load().unified_vectors is False
    monkeypatch.setenv("PQRS_CLARO_UNIFIED_VECTORS", "mal")
    with pytest.raises(ValueError, match="UNIFIED_VECTORS"):
        Settings.load()


def test_duplicates_do_not_exhaust_search_before_diversification():
    scores = np.array([0.9] * 1000 + [0.85, 0.81, 0.7, 0.8, 0.0], dtype=np.float32)
    groups = [
        ("a", "tabular", "", 0, 1000),
        ("b", "documental", "", 1000, 3),
        ("c", "normative", "", 1003, 2),
    ]
    hits = list(cv._diverse_top(scores, groups, np.array([1000, 1003, 1005]), 6))
    assert [int(i) for i, _ in hits] == [0, 1, 2, 1000, 1001, 1003]


def test_header_can_promote_only_one_positive_authorized_row_per_sheet():
    matrix = np.eye(3, dtype=np.float32)
    schema = (
        [("yes", 0, 2, 0, 2), ("no", 2, 3, 2, 3), ("yes", 3, 4, 3, 4)],
        np.array([0, 1, 0, 0]),
        matrix,
        ["Prórroga", "Plazo", "Fecha"],
    )
    scores = np.array([0.10, 0.19, 0.36, 0], dtype=np.float32)
    matches = cv._route_sheets(schema, matrix[0], scores, {"yes"}, 4)
    assert list(matches) == [1]
    assert scores.tolist() == pytest.approx([0.10, 0.676, 0.36, 0])


def test_config_displays_public_vector_state_without_local_paths(ready):
    import shutil

    from fastapi.testclient import TestClient

    from pqrs_claro.app import create_app

    root, cache, info = ready
    data = cache / "app"
    shutil.copytree(cache / "models", data / "semantic" / "models")
    for enabled in (True, False):
        cfg = Settings(data_dir=data, corpus_dir=root, unified_vectors=enabled)
        with TestClient(create_app(cfg)) as client:
            result = client.get("/api/config").json()["corpus_vectors"]
            assert result == (
                dict(status="ready", model=cv.MODEL_KEY, total=info["total"])
                if enabled
                else {"status": "disabled"}
            )


def test_preload_shares_resources_and_rechecks_freshness(ready):
    root, cache, info = ready
    assert cv.preload_index(root, cache) == "ready"
    warm = cv._maps.cache_info()
    search = cv.CorpusVectorSearch(root, cache)
    assert search.search("autonomía", allowed_ids=set(cv._documents(root)))
    assert cv._maps.cache_info().hits > warm.hits
    assert search.diagnostics["generation"] == info["generation"]
    with sqlite3.connect(root / "corpus_master.sqlite") as db:
        db.execute("UPDATE documents SET is_latest=0 WHERE lane='documental'")
    assert cv.preload_index(root, cache) == "stale"
