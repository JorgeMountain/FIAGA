"""Persistencia del único índice de texto compartido. Datos sintéticos, sin servidor."""

import hashlib
from pathlib import Path

import numpy as np
import pytest

from pqrs_claro import source_compiled_cache as cache
from pqrs_claro import source_ra_lexical, source_ra_passages
from pqrs_claro.source_ra import RAIndex


def row(name, quote, **changes):
    return {
        "source_id": "norma-privacidad-" + name,
        "chunk_id": name + ":1:1:6",
        "collection_id": "coleccion-seleccionada",
        "quote": quote,
        "title": "Reglamento de prácticas",
        "category": "institutional_norm",
        "case_id": None,
        **changes,
    }


@pytest.fixture
def rows():
    return [
        row("A", "Matrícula de estudiantes.\nArtículo 7. Reglas para el semestre."),
        row("B", "Trámite especial", category="historical_response"),
        row("C", "Sol luna " * 300, title="Resolución", category="historical_attachment"),
    ]


def compare(index, rows):
    cold = RAIndex(rows)
    assert index.rows is rows
    for left, right in [(index.lexical, cold.lexical), (index.passages, cold.passages)]:
        assert left._postings.vocab == right._postings.vocab
        for name in ("offsets", "positions", "values"):
            np.testing.assert_array_equal(
                getattr(left._postings, name), getattr(right._postings, name)
            )
    np.testing.assert_array_equal(index.lexical.weights, cold.lexical.weights)
    np.testing.assert_array_equal(index.passages._scale, cold.passages._scale)
    texts = ["Reglamento\nMatrícula semestre", "Sol luna", "Trámite"]
    cold_input, restored_input = cold.prepare(texts), index.prepare(texts)
    np.testing.assert_array_equal(cold_input.support, restored_input.support)
    for text in texts:
        assert cold.search(text, cold_input) == index.search(text, restored_input)


def test_round_trip_uses_current_metadata_and_keeps_incremental_updates(
    tmp_path, rows, monkeypatch
):
    key = "clave-privada-de-control"
    directory = tmp_path / "index"
    cold = RAIndex(rows)
    vectors = np.array([[0.6, 0.8], [0, 1], [1, 0]], dtype=np.float32)
    dense = cold.with_vectors(np.arange(len(rows)), vectors)
    text = "Consulta privada de ejemplo"
    prepared = dense.prepare([text])
    dense.search(text, prepared, vectors[0])
    assert cache.save_compiled(directory, key, dense)
    (path,) = directory.iterdir()
    data = path.read_bytes()
    for private in (
        text,
        key,
        rows[0]["quote"],
        rows[0]["title"],
        rows[0]["source_id"],
        rows[0]["collection_id"],
        rows[0]["chunk_id"],
    ):
        assert private.encode() not in data
    assert vectors.tobytes() not in data
    assert cache.save_compiled(tmp_path / "lexical", key, cold)
    assert (tmp_path / "lexical" / path.name).read_bytes() == data

    current = [{**r, "review_status": "reviewed"} for r in rows]

    def reject(*args):
        pytest.fail("No se debe volver a analizar el texto de una fila guardada.")

    with monkeypatch.context() as patches:
        patches.setattr(source_ra_lexical, "_tokenize", reject)
        patches.setattr(source_ra_passages, "_analyzer", lambda: reject)
        restored = cache.load_compiled(directory, key, current)
    assert restored is not None and restored.dense == {}
    assert restored.lexical.diagnostics["reused"] == len(rows)
    compare(restored, current)
    with pytest.raises(ValueError):
        restored.search(text, prepared)
    revised = [*current[1:], row("D", "Plan de estudios y matrícula")]
    changed = RAIndex(revised, previous=restored)
    assert changed.lexical.diagnostics["reused"] == 2
    assert cache.save_compiled(directory, "nueva", changed)
    assert [p for p in directory.iterdir()] == [path]
    assert cache.load_compiled(directory, key, current) is None
    updated = cache.load_compiled(directory, "nueva", revised)
    assert updated is not None
    for text in ["Plan de estudios", "Sol luna", "Trámite"]:
        fresh = RAIndex(revised)
        assert fresh.search(text, fresh.prepare([text])) == updated.search(
            text, updated.prepare([text])
        )


@pytest.mark.parametrize(
    "selection",
    [[], [row("E", "de la", title="")], [row("F", "Correo", category="historical_response")]],
)
def test_empty_vocabulary_and_zero_windows(tmp_path, selection):
    assert cache.save_compiled(tmp_path, "v", RAIndex(selection))
    compare(cache.load_compiled(tmp_path, "v", selection), selection)


def test_identity_and_order_are_checked_even_with_the_same_key(tmp_path, rows):
    assert cache.save_compiled(tmp_path, "v", RAIndex(rows))
    assert cache.load_compiled(tmp_path, "other", rows) is None
    for changed in (list(reversed(rows)), rows[1:], rows + [row("X", "Trámite")]):
        assert cache.load_compiled(tmp_path, "v", changed) is None
    for edit in (
        {"quote": "Matrícula distinta"},
        {"title": "Otro título"},
        {"source_id": "otra"},
        {"chunk_id": "otra"},
        {"collection_id": "otra"},
        {"version": 2},
        {"page": 99},
        {"category": "national_norm"},
        {"category": "historical_attachment"},
        {"sha256": "cambio"},
        {"validity": "superseded"},
        {"is_latest": False},
    ):
        changed = [{**rows[0], **edit}, *rows[1:]]
        assert cache.load_compiled(tmp_path, "v", changed) is None


def test_private_material_and_stale_in_memory_rows_are_never_written(tmp_path, rows):
    assert cache.load_compiled(tmp_path, "v", rows) is None
    private = row("X", "Soporte individual", case_id="caso-1")
    for forbidden in (
        private,
        {**private, "case_id": None, "category": "case_evidence"},
        {**private, "case_id": None, "category": "archive_only"},
    ):
        assert not cache.save_compiled(tmp_path, "v", RAIndex([*rows, forbidden]))
    cold = RAIndex(rows)
    rows[0]["quote"] = "Modificado después de construir el índice"
    assert not cache.save_compiled(tmp_path, "v", cold)
    rows.pop()
    assert not cache.save_compiled(tmp_path, "v", cold)
    assert not list(tmp_path.iterdir())


def test_corruption_invalid_lengths_and_trailing_bytes_are_cache_misses(tmp_path, rows):
    assert cache.save_compiled(tmp_path, "v", RAIndex(rows))
    (path,) = tmp_path.iterdir()
    original = path.read_bytes()
    invalid = bytearray(original)
    offset = len(cache._header("v")) + hashlib.sha256().digest_size
    invalid[offset : offset + 8] = b"\xff" * 8
    damaged = bytearray(original)
    damaged[-1] ^= 17
    for raw in (b"", damaged, original[:-40], original + b"!", invalid, b"\x80\x04malformed"):
        path.write_bytes(raw)
        assert cache.load_compiled(tmp_path, "v", rows) is None


def test_failed_atomic_replace_preserves_old_file(tmp_path, rows, monkeypatch):
    assert cache.save_compiled(tmp_path, "v", RAIndex(rows))

    def unavailable(source, destination):
        assert Path(source).parent == Path(destination).parent == tmp_path
        raise PermissionError("archivo en uso")

    monkeypatch.setattr(cache.os, "replace", unavailable)
    assert not cache.save_compiled(tmp_path, "next", RAIndex(rows[1:]))
    assert len(list(tmp_path.iterdir())) == 1
    compare(cache.load_compiled(tmp_path, "v", rows), rows)
