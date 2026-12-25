"""Controles locales de identidad y ausencia de crédito por fugas de consulta."""

import pytest

from scripts import wave2_eval as ev


def test_identifiers_are_explicit_and_complete():
    assert ev._codes(
        "CO1.PCCNTR.123, co1.pccntr.123. CO1.REQ.123 CO1.PCCNTR.4A"
        " XCO1.PCCNTR.45 CO1.PCCNTR.6.7 CO1.PCCNTR. 19"
    ) == {"CO1.PCCNTR.123"}


def test_omit_repeated_request_without_inflating_rank():
    hit = {
        "sha256": "a",
        "source_id": "m",
        "quote": "valor total: 10",
        "chunk_id": "abc",
        "collection_id": "c",
    }
    matches = [{"accepted_source_ids": ["m"], "quote": "Valor total:"}]
    top = ev._top([None] * 5 + [hit], {"X": "include"}, matches, {"a": {"X"}})
    assert top["reference_ranks"] == [6]
    assert top["5"]["matrix_requirements"] == 0
    assert top["10"]["matrix_requirements"] == 1
    assert top["24"]["matrix_requirements"] == 1
    assert top["24"]["excerpt_ids"]["include"] == 0
    assert top["24"]["blocks_document_ids"]["include"] == 1


def test_union_and_change_preserve_classification_per_point():
    labels = {"P33": {"a": "include", "b": "pending"}, "P34": {"a": "include", "b": "include"}}
    members = {ev.BLOCKS[1]: {"doc1"}, ev.BLOCKS[2]: {"doc2"}, "total": {"doc1", "doc2"}}
    old = {"doc1": {"a"}, "doc2": {"a"}}
    new = {"doc1": {"a"}, "doc2": {"a", "b", "c"}}
    before = {"blocks": ev._coverage(members, old, old, labels), "control": 1}
    after = {"blocks": ev._coverage(members, new, old, labels), "control": 1}
    diff = ev._compare(before, after, labels)["total"]
    assert diff["inventory_positions_gained"]["P33"]["pending"] == 1
    assert diff["inventory_positions_gained"]["P34"]["include"] == 1
    assert diff["positions_without_review_gained"]["P34"]["include"] == 0
    assert after["blocks"]["total"]["matches"]["P33"]["outside"] == 1
    assert after["blocks"]["total"]["matches"]["P34"]["include"] == 2
    after["control"] = 0
    with pytest.raises(ValueError):
        ev._compare(before, after, labels)
