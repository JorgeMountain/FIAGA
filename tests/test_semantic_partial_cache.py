"""Un índice parcial reutiliza huellas, pero relee el estado real de la caché."""

import sqlite3
from contextlib import closing

import numpy as np
import pytest

from pqrs_claro import source_semantic
from pqrs_claro.retrieval_generation import install_vector_table
from pqrs_claro.source_ra import RAIndex
from pqrs_claro.source_semantic import SemanticIndex, _document_text, _text_key


def piece(i):
    return {
        "source_id": str(i), "chunk_id": f"{i}:1:1:1", "category": "institutional_norm",
        "title": "Acuerdo de prueba", "quote": f"Texto de la convocatoria {i}.",
    }


def key(row):
    return _text_key(_document_text(row))


def store(path, items, model="actual"):
    with closing(sqlite3.connect(path / "embeddings.sqlite")) as db, db:
        install_vector_table(db)
        db.executemany(
            "INSERT OR REPLACE INTO embeddings VALUES (?,?,?,?)",
            [(model, key(row), len(v), np.asarray(v, dtype="<f4").tobytes()) for row, v in items],
        )


def read(path, pieces, previous=None, model="actual"):
    index = SemanticIndex(
        path, vector_key=model, preparation_budget_seconds=0,
        model_factory=lambda _: pytest.fail("No se puede cargar el modelo con presupuesto cero"),
        document_keys=previous.partial_keys if previous else None,
    )
    assert not index.prepare(pieces)
    return index


@pytest.mark.parametrize("width", [3, 13, 96, 384, 768])
def test_float32_vectors_match_individual_normalization_byte_for_byte(tmp_path, width):
    pieces = [piece(i) for i in range(406)]
    rng = np.random.default_rng(827)
    raw = rng.standard_normal((404, width), dtype=np.float32)
    raw[2] = raw[0]  # empate con dos claves diferentes
    store(tmp_path, zip(pieces, raw))
    index = read(tmp_path, pieces)
    positions, actual = index.passage_vectors(pieces)
    expected = np.stack([SemanticIndex._normalize(v) for v in raw])
    np.testing.assert_array_equal(positions, np.arange(len(raw)))
    assert actual.tobytes() == expected.tobytes()
    assert index.diagnostics["cached"] == 404
    assert index.diagnostics["pending"] == 2
    assert index.prepared_document_vectors() is None
    if width == 384:
        text = "Fechas de la convocatoria"
        query = SemanticIndex._normalize(raw[0])
        baseline = RAIndex(pieces, expected, positions=positions)
        optimized = RAIndex(pieces, actual, positions=positions)
        assert baseline.search(text, baseline.prepare([text]), query) == optimized.search(
            text, optimized.prepare([text]), query
        )


def test_reused_keys_see_external_insert_replacement_deletion_model_change_and_lost_db(
    tmp_path, monkeypatch,
):
    a, b, c, pending, hidden = [piece(i) for i in range(5)]
    rows = [a, b, c, pending, a]
    store(tmp_path, [(a, [1, 0]), (c, [1, 0]), (hidden, [0, 1])])
    first = read(tmp_path, rows)
    assert first.partial_keys is not None
    assert first.diagnostics["total"] == 4 and first.diagnostics["prepared"] == 2
    assert key(hidden) not in first._vectors
    store(tmp_path, [(a, [0, 1]), (b, [1, 0])])
    store(tmp_path, [(c, [-1, 0])], model="otro")
    path = tmp_path / "embeddings.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM embeddings WHERE model_key='actual' AND text_key=?", (key(c),))

    def unexpected(_):
        pytest.fail("No repetir el SHA de un cuerpo idéntico y en el mismo orden")

    monkeypatch.setattr(source_semantic, "_text_key", unexpected)
    second = read(tmp_path, rows, first)
    positions, vectors = second.passage_vectors(rows)
    np.testing.assert_array_equal(positions, [0, 1, 4])
    np.testing.assert_array_equal(vectors, [[0, 1], [1, 0], [0, 1]])
    assert second.diagnostics["cached"] == 2 and second.diagnostics["pending"] == 2
    changed = read(tmp_path, rows, second, model="otro")
    np.testing.assert_array_equal(changed.passage_vectors(rows)[0], [2])
    path.unlink()
    lost = read(tmp_path, rows, changed)
    assert lost.diagnostics["cached"] == 0 and lost.passage_vectors(rows) is None
    assert lost.diagnostics["budget_exhausted"] and "parcial" in lost.warning


def test_edited_rows_or_smaller_scope_cannot_use_previous_keys(tmp_path):
    a, b, pending = [piece(i) for i in range(3)]
    store(tmp_path, [(a, [1, 0]), (b, [0, 1])])
    previous = read(tmp_path, [a, b, pending])
    a["quote"] = "Un texto completamente nuevo"
    for rows, positions in [([a, b, pending], [1]), ([b, a, pending], [0]), ([pending, b], [1])]:
        fresh = read(tmp_path, rows, previous)
        locations, vectors = fresh.passage_vectors(rows)
        np.testing.assert_array_equal(locations, positions)
        np.testing.assert_array_equal(vectors, [[0, 1]])
    b["title"] = "Título corregido"
    assert read(tmp_path, [a, b, pending], previous).passage_vectors([a, b, pending]) is None


def test_mixed_invalid_vectors_are_skipped_and_broken_data_falls_back(tmp_path):
    a, b, c, pending = [piece(i) for i in range(4)]
    rows = [a, b, c, pending]
    store(tmp_path, [(a, [1, 0]), (b, [0, 0]), (c, [np.nan, 1])])
    first = read(tmp_path, rows)
    assert first.diagnostics["prepared"] == 1
    np.testing.assert_array_equal(first.passage_vectors(rows)[0], [0])
    with closing(sqlite3.connect(tmp_path / "embeddings.sqlite")) as db, db:
        db.execute("UPDATE embeddings SET vector=? WHERE text_key=?", (b"x", key(c)))
    failed = read(tmp_path, rows, first)
    assert failed.warning and "no está disponible" in failed.warning
    assert failed.partial_keys is None and failed.passage_vectors(rows) is None
