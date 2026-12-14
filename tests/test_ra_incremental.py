"""Paridad de RA al cambiar títulos, textos, pertenencia al ámbito u orden físico."""

import gc
import weakref
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from pqrs_claro import source_ra_lexical as lexical
from pqrs_claro import source_ra_passages as passages
from pqrs_claro.source_ra import RAIndex


def row(key, quote, **changes):
    return {
        "source_id": key.split(".")[0],
        "chunk_id": key,
        "category": "institutional_norm",
        "quote": quote,
        "title": "Resolución",
        **changes,
    }


def assert_cold_parity(index):
    cold = RAIndex(index.rows)
    assert set(index.lexical.vocab) == set(cold.lexical.vocab)
    assert set(index.passages._vocab) == set(cold.passages._vocab)
    for term in cold.lexical.vocab:
        np.testing.assert_array_equal(index.lexical.score({term: 2}), cold.lexical.score({term: 2}))
    np.testing.assert_array_equal(index.passages._starts, cold.passages._starts)
    np.testing.assert_array_equal(index.passages._scale, cold.passages._scale)
    terms = cold.passages._vocab
    for term in terms:
        for following in (*terms, None):
            np.testing.assert_array_equal(
                index.passages._matches(term, following), cold.passages._matches(term, following)
            )
    texts = ["Plan de estudios\nDocencia y matrícula", "Sol luna", "Confirmar"]
    before, after = cold.prepare(texts), index.prepare(texts)
    np.testing.assert_array_equal(before.support, after.support)
    for text in texts:
        assert index.search(text, after) == cold.search(text, before)


def test_only_new_text_is_analyzed_and_only_current_scope_is_visible(monkeypatch):
    rows = [
        row("1", "Información retirada", title="Confidencial"),
        row("2.a", "Docencia y matrícula.\nArtículo 5. Plan de estudios."),
        row("2.b", "Sol luna " * 45),
        row("3", "Sol", category="historical_response"),
        row("4", "Matrícula"),
    ]
    previous = RAIndex(rows, np.ones((len(rows), 1), dtype=np.float32))
    ref = weakref.ref(previous)
    current = [
        row("3", "Sol", category="historical_attachment"),  # H pasa a P.
        row("5", "Luna sol", category="historical_response"),
        {**rows[2], "version": 5},
        rows[1],
        row("4", "Matrícula", title="Plan de estudios"),
    ]
    # Generar los conteos con el mismo analizador antes de registrar sus llamadas.
    prepared = {lexical.terms_key(current[1]): Counter(lexical.tokenize("Resolución\nLuna sol"))}
    calls, sections = [], []
    tokenize, analyze = lexical._tokenize, passages._analyzer()

    def observe(batch):
        calls.extend(batch)
        return tokenize(batch)

    def section(text):
        sections.append(text)
        return analyze(text)

    with monkeypatch.context() as patches:
        patches.setattr(lexical, "_tokenize", observe)
        patches.setattr(passages, "_analyzer", lambda: section)
        index = RAIndex(current, previous=previous, prepared_terms=prepared)
    assert calls == ["Plan de estudios\nMatrícula"]
    assert sections == ["Sol", "Matrícula"]
    assert index.lexical.diagnostics == {"computed": 1, "prepared_hits": 1, "reused": 3}
    assert not index.dense
    del previous
    gc.collect()
    assert ref() is None
    assert_cold_parity(index)


def test_updates_cannot_hide_mutations_and_large_counts_are_exact():
    rows = [row("1", "Sol"), row("2", "Luna " * 300), row("3", "Plan de estudios")]
    previous = RAIndex(rows)
    rows[0]["quote"] = "Docencia " * 600
    updated = RAIndex(rows, previous=previous)
    assert updated.lexical.diagnostics["reused"] == 2
    assert_cold_parity(updated)
    # Al borrar el pasaje más largo también cambia la normalización de los demás.
    assert_cold_parity(RAIndex(rows[1:], previous=updated))


def test_metadata_edits_do_not_recompute_postings_or_return_old_citations():
    previous = RAIndex([row("1", "Plan de estudios"), row("2", "Sol luna")])
    current = [{**r, "version": 3, "category": "historical_attachment"} for r in previous.rows]
    updated = RAIndex(current, previous=previous)
    assert updated.lexical.weights is previous.lexical.weights
    assert updated.passages._positions is previous.passages._positions
    assert updated.lexical.diagnostics["reused"] == 2
    assert_cold_parity(updated)


@pytest.mark.parametrize("key", ["no_text", "no_windows", "no_rows"])
def test_empty_ranges_and_reinstatement(key):
    rows = [
        row("1", "Sol"),
        row("2", "de la", title=""),
        row("3", "Luna", category="case_evidence"),
    ]
    subsets = {"no_text": rows[1:2], "no_windows": rows[2:], "no_rows": []}
    reduced = RAIndex(subsets[key], previous=RAIndex(rows))
    assert_cold_parity(reduced)
    assert_cold_parity(RAIndex(rows, previous=reduced))


def test_concurrent_updates_are_isolated():
    rows = [row(str(i), "Sol luna\nArtículo 1. Sol") for i in range(25)]
    previous = RAIndex(rows)

    def update(i):
        current = [*rows[i + 1 :], row("new", f"Matrícula {i}"), *rows[:i]]
        updated = RAIndex(current, previous=previous)
        assert updated.lexical.diagnostics["reused"] == len(rows) - 1
        assert_cold_parity(updated)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(update, range(6)))
    assert_cold_parity(previous)
