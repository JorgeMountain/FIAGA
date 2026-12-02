import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest

from pqrs_claro.source_semantic import (
    DEFAULT_CACHE_DIR,
    MODEL_FILE,
    MODEL_KEY,
    MODEL_REVISION,
    SemanticIndex,
)


class CountingModel:
    def __init__(self):
        self.calls = []

    def embed(self, texts, batch_size=32):
        self.calls.extend(texts)
        for text in texts:
            yield np.array([1.0, float("docente" in text), float("nómina" in text)])


def chunk(identity, text, collection="onman"):
    return {
        "chunk_id": identity,
        "source_id": identity,
        "title": "Antecedente",
        "quote": text,
        "collection_id": collection,
    }


def test_vectors_persist_and_only_changed_content_is_recomputed(tmp_path):
    first_model = CountingModel()
    original = chunk("a", "El docente")
    first = SemanticIndex(tmp_path, model_factory=lambda _: first_model)
    assert first.prepare([original])
    assert len(first_model.calls) == 1
    first.rank("docente", [original])
    first.rank("docente", [original])
    assert len(first_model.calls) == 2  # Un documento y una consulta, una sola vez.

    second_model = CountingModel()
    second = SemanticIndex(tmp_path, model_factory=lambda _: second_model)
    assert second.prepare([original])
    assert second_model.calls == []
    assert second.diagnostics["cached"] == 1
    assert second.prepare([{**original, "review_status": "reviewed"}])
    assert second_model.calls == []  # Revisión humana no altera el contenido del vector.
    assert second.prepare([{**original, "quote": "El docente actualizó su informe"}])
    assert len(second_model.calls) == 1


def test_model_revision_has_a_separate_cache_namespace(tmp_path):
    model = CountingModel()
    pieces = [chunk("a", "El docente")]
    assert SemanticIndex(tmp_path, model_factory=lambda _: model, model_key="v1").prepare(pieces)
    assert SemanticIndex(tmp_path, model_factory=lambda _: model, model_key="v2").prepare(pieces)
    assert len(model.calls) == 2


def test_changed_model_weights_rank_like_fresh_index_and_unchanged_weights_reuse(tmp_path):
    cached, fresh = tmp_path / "cached", tmp_path / "fresh"
    model_dir = cached / "models" / MODEL_REVISION
    weights = model_dir / MODEL_FILE
    weights.parent.mkdir(parents=True)
    weights.write_text("docente", encoding="utf-8")
    configs = ("config.json", "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json")
    for config in configs:
        (model_dir / config).write_text("{}", encoding="utf-8")

    class Model:
        def __init__(self, cache_dir):
            self.keyword = (cache_dir / "models" / MODEL_REVISION / MODEL_FILE).read_text("utf-8")

        def embed(self, texts, batch_size=32):
            for text in texts:
                relevant = text.startswith("query:") or self.keyword in text
                yield np.array([1.0, float(relevant)])

    pieces = [chunk("a", "El docente"), chunk("b", "La nómina")]

    def ordered(cache_dir):
        index = SemanticIndex(cache_dir, model_factory=Model)
        results = index.rank("¿Qué documento es pertinente?", pieces)
        assert index.warning is None and len(results) == len(pieces)
        return [item["chunk_id"] for item in results], index.diagnostics

    # Seed an old SQLite cache with usable vectors under the former, unversioned key.
    with closing(sqlite3.connect(cached / "embeddings.sqlite")) as conn, conn:
        conn.execute("CREATE TABLE embeddings(model_key TEXT, text_key TEXT, dimensions INTEGER, "
                     "vector BLOB, PRIMARY KEY(model_key, text_key))")
        for piece in pieces:
            text = f"{piece['title']}\n{piece['quote']}".encode("utf-8")
            conn.execute("INSERT INTO embeddings VALUES (?,?,?,?)",
                         (MODEL_KEY, hashlib.sha256(text).hexdigest(), 2,
                          np.array([0.0, 1.0], dtype="<f4").tobytes()))
    first, first_stats = ordered(cached)
    assert first == ["a", "b"] and first_stats["encoded"] == len(pieces)
    weights.write_text("nómina", encoding="utf-8")
    shutil.copytree(model_dir, fresh / "models" / MODEL_REVISION)
    expected, _ = ordered(fresh)
    changed, stats = ordered(cached)
    assert changed == expected == ["b", "a"]
    assert stats["encoded"] == len(pieces) and stats["cached"] == 0
    repeated, stats = ordered(cached)
    assert repeated == expected
    assert stats["encoded"] == 0 and stats["cached"] == len(pieces)


def test_cached_other_case_is_never_returned_or_used_to_expand_scope(tmp_path):
    model = CountingModel()
    hidden = chunk("private", "El docente", collection="otro-expediente")
    allowed = chunk("allowed", "La nómina", collection="onman")
    index = SemanticIndex(tmp_path, model_factory=lambda _: model)
    assert index.prepare([hidden, allowed])
    results = index.rank("docente", [allowed])
    assert [item["chunk_id"] for item in results] == ["allowed"]
    assert results[0]["quote"] == allowed["quote"]
    assert "semantic_score" in results[0]


def test_unavailable_model_exposes_warning_and_does_not_retry_per_question(tmp_path):
    attempts = []

    def unavailable(_):
        attempts.append(True)
        raise FileNotFoundError("modelo ausente")

    index = SemanticIndex(tmp_path, model_factory=unavailable)
    pieces = [chunk("a", "El docente")]
    assert index.rank("uno", pieces) == []
    assert index.rank("dos", pieces) == []
    assert index.warning and "búsqueda por texto" in index.warning
    assert len(attempts) == 1


def test_partial_index_can_resume_without_reencoding_committed_batches(tmp_path):
    class InterruptedModel(CountingModel):
        def embed(self, texts, batch_size=32):
            if self.calls:
                raise RuntimeError("interrupción")
            yield from super().embed(texts, batch_size=batch_size)

    pieces = [chunk("a", "El docente"), chunk("b", "La nómina")]
    interrupted = SemanticIndex(tmp_path, model_factory=lambda _: InterruptedModel(), batch_size=1)
    assert not interrupted.prepare(pieces)
    resumed_model = CountingModel()
    resumed = SemanticIndex(tmp_path, model_factory=lambda _: resumed_model, batch_size=1)
    assert resumed.prepare(pieces)
    assert resumed.diagnostics["cached"] == 1
    assert resumed.diagnostics["encoded"] == 1
    assert len(resumed_model.calls) == 1


def test_nan_embedding_disables_channel_instead_of_returning_arbitrary_candidates(tmp_path):
    class BrokenModel:
        def embed(self, texts, batch_size=32):
            return [np.array([np.nan, 1.0]) for _ in texts]

    index = SemanticIndex(tmp_path, model_factory=lambda _: BrokenModel())
    assert index.rank("docente", [chunk("a", "El docente")]) == []
    assert index.warning


@pytest.mark.skipif(
    not (DEFAULT_CACHE_DIR / "models" / MODEL_REVISION / MODEL_FILE).is_file(),
    reason="Modelo local no instalado; esta prueba nunca descarga archivos",
)
def test_real_multilingual_model_recovers_a_spanish_paraphrase(tmp_path, monkeypatch):
    """Control real de significado: palabras discriminantes distintas en pregunta/respuesta."""
    import socket

    from pqrs_claro.source_retrieval import tokenize
    from pqrs_claro.source_semantic import _load_model

    def network_forbidden(*args, **kwargs):
        raise AssertionError("La inferencia local no debe abrir conexiones de red")

    monkeypatch.setattr(socket.socket, "connect", network_forbidden)

    query = "¿Quién dictó el curso?"
    expected = chunk("teacher", "El responsable de la asignatura fue el profesor Carlos Ruiz.")
    assert not set(tokenize(query)).intersection(tokenize(expected["quote"]))
    index = SemanticIndex(tmp_path, model_factory=lambda _: _load_model(Path(DEFAULT_CACHE_DIR)))
    result = index.rank(
        query,
        [
            chunk("finance", "La devolución del dinero fue aprobada por el banco."),
            chunk("food", "El restaurante entregó los almuerzos del contrato."),
            expected,
        ],
        limit=1,
    )
    assert index.warning is None
    assert result[0]["chunk_id"] == "teacher"


@pytest.mark.skipif(
    not (DEFAULT_CACHE_DIR / "models" / MODEL_REVISION / MODEL_FILE).is_file(),
    reason="Modelo local no instalado; esta prueba nunca descarga archivos",
)
def test_real_tokenizer_change_ranks_like_a_fresh_index(tmp_path):
    from test_retrieval_passage_selection import passage

    from pqrs_claro.source_retrieval import RetrievalIndex, retrieve

    cached, fresh = tmp_path / "cached", tmp_path / "fresh"
    model_dir = cached / "models" / MODEL_REVISION
    shutil.copytree(DEFAULT_CACHE_DIR / "models" / MODEL_REVISION, model_dir,
                    ignore=shutil.ignore_patterns(".cache"))
    # This prefix occupies 265 tokens. Only the 512-token configuration sees the endings.
    prefix = "El comité estudia el expediente de la persona solicitante. " * 24
    pieces = [
        passage("a", 1, prefix + "La credencial de admisión se imprime desde el portal. " * 12),
        passage("b", 3, prefix + "La tarifa del parqueadero de bicicletas varía por hora. " * 12),
        passage("c", 5, prefix + "El laboratorio de robótica emplea motores y actuadores. " * 12),
    ]
    queries = ["impresión de la credencial", "tarifa del parqueadero", "laboratorio de robótica"]

    def run(cache_dir):
        index = SemanticIndex(cache_dir, threads=1)
        results = index.rank_many(queries, pieces, limit=len(pieces))
        assert index.warning is None
        assert all(len(rows) == len(pieces) for rows in results)
        lexical = RetrievalIndex(pieces)
        citations = []
        for query in queries:
            request = {"title": query, "case_id": "case", "allowed_collection_ids": ["public"]}
            rows = retrieve(request, pieces, index=lexical, semantic=index)
            assert rows
            citations.append([(row["chunk_id"], row["page"], row["quote"]) for row in rows])
        return [[row["chunk_id"] for row in rows] for rows in results], citations, index.diagnostics

    old_order, _, _ = run(cached)
    tokenizer = model_dir / "tokenizer_config.json"
    config = json.loads(tokenizer.read_text(encoding="utf-8"))
    assert config["model_max_length"] == 512
    config["model_max_length"] = 256
    tokenizer.write_text(json.dumps(config), encoding="utf-8")
    shutil.copytree(model_dir, fresh / "models" / MODEL_REVISION)
    expected, expected_citations, _ = run(fresh)
    assert expected != old_order
    changed, citations, stats = run(cached)
    assert changed == expected and citations == expected_citations
    assert stats["encoded"] == len(pieces) and stats["cached"] == 0
    reopened, citations, stats = run(cached)
    assert reopened == expected and citations == expected_citations
    assert stats["encoded"] == 0 and stats["cached"] == len(pieces)


def test_rank_many_matches_individual_rank_and_batches_query_embedding(tmp_path):
    class BatchCountingModel(CountingModel):
        def __init__(self):
            super().__init__()
            self.batches = []

        def embed(self, texts, batch_size=32):
            self.batches.append(list(texts))
            yield from super().embed(texts, batch_size=batch_size)

    pieces = [
        chunk("a", "El docente dictó la cátedra"),
        chunk("b", "La nómina mensual fue aprobada"),
        chunk("c", "El docente revisó la nómina"),
    ]
    model = BatchCountingModel()
    index = SemanticIndex(tmp_path, model_factory=lambda _: model)
    assert index.prepare(pieces)
    model.batches.clear()

    queries = ["docente", "  ", "nómina", "docente"]
    batched = index.rank_many(queries, pieces, limit=2)
    assert len(model.batches) == 1
    assert model.batches[0] == ["query: docente", "query: nómina"]
    for query, rows in zip(queries, batched, strict=True):
        assert rows == index.rank(query, pieces, limit=2)


def test_scope_key_cache_invalidates_on_content_mutation_or_scope_change(tmp_path):
    model = CountingModel()
    pieces = [chunk("a", "El docente"), chunk("b", "La nómina")]
    index = SemanticIndex(tmp_path, model_factory=lambda _: model)
    assert index.rank("nómina", pieces, limit=1)[0]["chunk_id"] == "b"

    pieces[0]["quote"] = "La nómina actualizada"
    pieces[1]["quote"] = "El docente retirado"
    assert index.rank("nómina", pieces, limit=1)[0]["chunk_id"] == "a"
    assert [row["chunk_id"] for row in index.rank("nómina", pieces[:1], limit=2)] == ["a"]
