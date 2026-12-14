"""Contrato de la entrega de vectores de E5 al índice RA."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import numpy as np
import pytest
from test_source_semantic import CountingModel, chunk

from pqrs_claro.source_semantic import MODEL_KEY, SemanticIndex


def test_partial_scope_keeps_positions_duplicates_and_current_text(tmp_path):
    teacher = chunk("t", "El docente")
    salary = chunk("s", "La nómina")
    hidden = chunk("hidden", "Otra colección", collection="otro")
    pending = chunk("pending", "Texto pendiente")
    cached = SemanticIndex(tmp_path, model_factory=lambda _: CountingModel())
    assert cached.prepare([teacher, salary, hidden])

    model = CountingModel()
    index = SemanticIndex(tmp_path, model_factory=lambda _: model, preparation_budget_seconds=0)
    assert not index.prepare([teacher, pending, salary])
    before = dict(index.diagnostics)
    warning = index.warning
    assert index.passage_vectors([hidden, pending]) is None
    duplicate = {**salary, "chunk_id": "otra-cita"}
    modified = {**teacher, "title": "Título corregido"}
    eligible = [pending, salary, modified, teacher, duplicate]
    positions, matrix = index.passage_vectors(eligible)
    np.testing.assert_array_equal(positions, [1, 3, 4])
    assert positions.dtype == np.int64
    assert matrix.dtype == np.float32 and matrix.flags.c_contiguous
    np.testing.assert_allclose(np.linalg.norm(matrix, axis=1), 1.0, atol=1e-6)
    np.testing.assert_array_equal(matrix[0], matrix[2])
    assert matrix[0, 2] > matrix[0, 1] and matrix[1, 1] > matrix[1, 2]
    assert model.calls == []
    assert index.diagnostics == {**before, "matrix_builds": 1}
    assert index.warning == warning and "parcial" in warning
    assert not index._matrices and index._last_matrix is None
    matrix[:] = 0
    subset, one = index.passage_vectors([teacher])
    np.testing.assert_array_equal(subset, [0])
    assert one[0, 1] > 0
    assert index.query_vector("docente") is not None
    assert model.calls == ["query: docente"]
    assert index.warning == warning


def test_export_does_not_load_or_encode_unprepared_documents(tmp_path):
    model = CountingModel()
    index = SemanticIndex(tmp_path, model_factory=lambda _: model)
    pieces = [chunk("a", "Texto")]
    assert index.passage_vectors(pieces) is None
    assert index.passage_vectors([]) is None
    assert index.query_vector("  ") is None
    assert not model.calls and not (tmp_path / "embeddings.sqlite").exists()
    assert index.prepare(pieces)
    warm = SemanticIndex(tmp_path, model_factory=lambda _: model)
    warm.use_document_vectors(index.prepared_document_vectors())
    assert warm.passage_vectors([chunk("b", "Otro")]) is None
    np.testing.assert_array_equal(warm.passage_vectors(pieces)[0], [0])
    assert len(model.calls) == 1


def test_legacy_vector_is_not_used_even_when_only_copy_available(tmp_path):
    pieces = [chunk("a", "Texto")]
    assert SemanticIndex(tmp_path, model_factory=lambda _: CountingModel()).prepare(pieces)
    with closing(sqlite3.connect(tmp_path / "embeddings.sqlite")) as db, db:
        db.execute("UPDATE embeddings SET model_key=?", (MODEL_KEY,))
    index = SemanticIndex(tmp_path, preparation_budget_seconds=0)
    assert not index.prepare(pieces)
    assert index.passage_vectors(pieces) is None
    assert index.diagnostics["cached"] == index.diagnostics["encoded"] == 0
    assert index.diagnostics["pending"] == 1


def test_query_vector_reuses_rank_and_batch_cache_without_exposing_it(tmp_path):
    model = CountingModel()
    index = SemanticIndex(tmp_path, model_factory=lambda _: model)
    pieces = [chunk("a", "El docente"), chunk("b", "La nómina")]
    assert index.prepare(pieces)
    _, matrix = index.passage_vectors(pieces)
    with ThreadPoolExecutor(max_workers=4) as workers:
        queries = list(workers.map(index.query_vector, ["docente"] * 10))
    assert model.calls.count("query: docente") == 1
    vector = queries[0]
    assert vector.dtype == np.float32 and vector.shape == (3,)
    assert np.linalg.norm(vector) == pytest.approx(1)
    scores = matrix @ vector
    vector[:] = 0
    np.testing.assert_array_equal(index.query_vector("docente"), queries[1])
    result = index.rank("docente", pieces)
    assert result[0]["semantic_score"] == pytest.approx(scores[0])
    index.rank_many(["docente", "nómina"], pieces)
    assert index.query_vector("nómina") is not None
    assert model.calls.count("query: nómina") == 1
    assert index.diagnostics["queries"] == 2


@pytest.mark.parametrize("broken", [[], [[1, 2]], [[np.nan, 0, 1]], [[0, 0, 0]]])
def test_invalid_query_disables_failed_channel_once(tmp_path, broken):
    pieces = [chunk("a", "El docente")]
    model = CountingModel()
    index = SemanticIndex(tmp_path, model_factory=lambda _: model)
    assert index.prepare(pieces)
    assert index.passage_vectors(pieces) is not None
    attempts = []

    def fail(texts, batch_size=1):
        attempts.append(texts)
        return broken

    model.embed = fail
    assert index.query_vector("docente") is None
    assert index.warning and "búsqueda por texto" in index.warning
    assert index.query_vector("otra") is None
    assert index.passage_vectors(pieces) is None
    assert index.rank("otra", pieces) == []
    assert attempts == [["query: docente"]]


def test_cancellation_prevents_access_to_prepared_caches(tmp_path):
    stop = threading.Event()
    index = SemanticIndex(tmp_path, model_factory=lambda _: CountingModel(), stop_event=stop)
    pieces = [chunk("a", "El docente")]
    assert index.prepare(pieces)
    assert index.query_vector("docente") is not None
    stop.set()
    assert index.passage_vectors(pieces) is None
    assert index.query_vector("docente") is None
    assert index.query_vector("nómina") is None
    assert index.diagnostics["queries"] == 1
