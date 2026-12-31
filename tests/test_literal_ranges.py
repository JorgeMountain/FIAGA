"""Pruebas sintéticas de atribución por línea, sin lectura ni generación remota."""

import hashlib
from copy import deepcopy

import pytest

from pqrs_claro.literal_ranges import (
    materialize_ranges,
    materialize_with_trace,
    seal_ranges,
)

TEXT = ("El expediente está completo.\r\n"
        "En ningún caso\r\n"
        "el valor podrá superar el costo de reproducción.\r\n"
        "Salvo el trámite urgente, rige el plazo general.\r\n"
        "ARTÍCULO 2. La oficina custodia el archivo.")


def source(text=TEXT, **updates):
    row = dict(chunk_id="C:2:11:15", document_id="D", source_id="C", page=2,
               version=2, sha256="f"*64, needs_review=False, line_start=11,
               line_end=10+len(text.splitlines()), quote=text, extraction_revision=9,
               is_latest=True, review_status="reviewed", extraction_status="ready")
    return {**row, **updates}


def draft(start=3, end=3, n=4, text="La oficina limita el precio [4]."):
    return dict(estado="completa", respuesta=text, evidencia=[dict(n=n, inicio=start, fin=end)])


def codes(*args):
    return [e["code"] for e in materialize_ranges(*args)[1]]


def test_verified_trailing_blank_line_is_not_an_extra_citable_line():
    passage = source("El plazo es de dos días.\n", line_end=12, chunk_id="C:2:11:12",
                     retrieval_metadata={"passage_confidence": {
                         "status": "clean", "literal": True, "public_norm": True,
                     }})
    sealed = seal_ranges({4: passage})
    result, errors, loc = materialize_with_trace(draft(1, 1), sealed)
    assert not errors and result["evidencia"][0]["cita"] == passage["quote"]
    assert loc[0]["line_end"] == 11
    assert codes(draft(1, 2), sealed) == ["invalid_passage_range"]
    assert codes(draft(1, 1), {4: passage}) == ["invalid_metadata"]
    for change in (dict(retrieval_metadata={}), dict(chunk_id="C:2:11:13"),
                   dict(quote=passage["quote"].rstrip())):
        assert codes(draft(1, 1), seal_ranges({4: {**passage, **change}})) == ["invalid_metadata"]


def test_keep_exact_negation_and_exception_inside_sent_window():
    answer = draft()
    rows = {4: source()}
    limits = {4: (2, 4)}
    sealed = seal_ranges(rows, limits)
    original = deepcopy((sealed, answer))
    result, issues, trace = materialize_with_trace(answer, sealed, limits)
    assert not issues and (sealed, answer) == original
    expected = "".join(TEXT.splitlines(True)[1:4])
    assert result == {**answer, "evidencia": [{"n": 4, "cita": expected}]}
    info, = trace
    assert (info["inicio"], info["fin"]) == (2, 4)
    assert (info["line_start"], info["line_end"]) == (12, 14)
    assert (info["selected_start"], info["selected_end"]) == (3, 3)
    assert info["page"] == 2 and info["sha256"] == "f"*64 and info["version"] == 2
    assert info["quote_sha256"] == hashlib.sha256(expected.encode()).hexdigest()


@pytest.mark.parametrize("window", [(3, 4), (1, 3), (3, 3)])
def test_no_expansion_past_model_window(window):
    result, issues = materialize_ranges(draft(), {4: source()}, {4: window})
    assert result["evidencia"] == []
    assert issues == [{"n": 4, "code": "incomplete_context"}]


@pytest.mark.parametrize("window", [
    (1, 2), (4, 5), (0, 10), (3, 1), None, [1], ("1", 4), (True, 4), (1, 9),
])
def test_unknown_or_outside_window_never_defaults_to_all(window):
    assert codes(draft(), {4: source()}, {4: window}) == ["outside_window"]
    assert codes(draft(), {4: source()}, {}) == ["outside_window"]


@pytest.mark.parametrize(("first", "last"), [
    (0, 3), (4, 2), (1, 6), (True, 3), (1, 3.0), ("2", 4), (None, 2), (2, []),
])
def test_never_clip_or_coerce(first, last):
    assert codes(draft(first, last), {4: source()}) == ["invalid_passage_range"]


@pytest.mark.parametrize("changed", [
    {"version": 3}, {"sha256": "4"*64}, {"source_id": "other"}, {"collection_id": "new"},
    {"page": 3}, {"quote": TEXT.replace("ningún", "algún")}, {"extraction_revision": 10},
])
def test_sealed_view_rejects_drift(changed):
    rows = seal_ranges({4: source()})
    rows[4].update(changed)
    assert codes(draft(), rows) == ["changed_passage"]


def test_seal_covers_window_and_alias_even_for_identical_text():
    sealed = seal_ranges({4: source()}, {4: (1, 5)})
    assert codes(draft(), sealed, {4: (2, 4)}) == ["changed_passage"]
    swapped = {3: sealed[4]}
    assert codes(draft(n=3, text="Texto [3]."), swapped) == ["changed_passage"]


@pytest.mark.parametrize("changed", [
    {"version": True}, {"line_start": 10}, {"line_end": 16}, {"line_start": -1},
    {"sha256": None}, {"document_id": ""}, {"is_latest": False}, {"source_id": []},
    {"needs_review": True}, {"review_status": "rejected"}, {"retrieval_metadata": "invalid"},
    {"retrieval_metadata": {"passage_confidence": {"page_review": True}}},
    {"retrieval_metadata": {"review_only": True}},
])
def test_reject_invalid_or_unverified_passage(changed):
    assert codes(draft(), {4: source(**changed)}) == ["invalid_metadata"]


def test_document_alert_stays_visible_and_anonymization_is_not_reversed():
    row = source(TEXT.replace("valor", "[identificador]"), needs_review=True,
                 extraction_status="partial", retrieval_metadata={"passage_confidence": {
                     "status": "document_review_only", "other_page_review": True, "literal": True,
                     "page_review": False, "fragment_review": False, "extraction_risk": False,
                 }})
    result, issues, trace = materialize_with_trace(draft(), {4: row})
    assert not issues and "[identificador]" in result["evidencia"][0]["cita"]
    assert trace[0]["needs_review"] is row["needs_review"] is True


def test_bad_alias_does_not_drop_good_citation_or_echo_sensitive_payload():
    answer = draft(text="Texto [4] y contexto [8].")
    answer["evidencia"].append(dict(n="SECRETO", inicio=3, fin=4))
    result, errors = materialize_ranges(answer, {4: source(), 8: source()})
    assert len(result["evidencia"]) == 1
    assert errors == [dict(n=0, code="unknown_candidate"), dict(n=8, code="missing_evidence")]


def test_multiple_ranges_per_marker_preserve_independent_sentences():
    answer = draft()
    answer["evidencia"].extend([dict(n=4, inicio=2, fin=4), dict(n=4, inicio=5, fin=5)])
    result, errors, trace = materialize_with_trace(answer, {4: source()})
    assert len(result["evidencia"]) == 2
    assert result["evidencia"][-1]["cita"] == TEXT.splitlines()[-1]
    assert len(trace) == 3 and not errors


def test_abstaining_without_sources_does_not_create_one():
    answer = dict(estado="abstencion", respuesta="No consta.", evidencia=[])
    assert materialize_ranges(answer, {}) == (answer, [])
    assert codes({**answer, "estado": "completa"}, {}) == ["missing_evidence"]


def test_invalid_marker_and_unreferenced_evidence():
    assert codes(draft(text="Texto [04]."), {4: source()}) == ["invalid_marker", "missing_marker"]
    assert codes(draft(n=7, text="Texto [7]."), {4: source()}) == ["unknown_candidate"]
    assert codes(draft(), {True: source()}) == ["invalid_answer"]


@pytest.mark.parametrize("text", [
    "En ningún caso", "Se admite salvo", "Solo si se comprueba la solicitud,",
    "excederá el valor aprobado.", "Excepto para el turno nocturno.",
])
def test_dangling_clause_is_not_evidence(text):
    assert codes(draft(1, 1), {4: source(text)}) == ["incomplete_context"]


def test_blank_and_oversize_ranges_are_not_valid():
    assert codes(draft(1, 1), {4: source("  ")}) == ["empty_passage"]
    assert codes(draft(1, 1), {4: source("A"*10001)}) == ["passage_too_long"]
