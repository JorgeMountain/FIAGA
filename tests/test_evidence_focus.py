"""Ejemplos sintéticos de selección de contexto, sin lector remoto."""

from copy import deepcopy

import pytest

from pqrs_claro.evidence_focus import focus_passages, focused_lines

A = "¿Cuál es el plazo máximo para tramitar la licencia no remunerada?"
B = "¿Quién coordina la movilidad intercampus y asigna las bicicletas?"
MATCH = "El plazo máximo para tramitar la licencia no remunerada será de siete días."
UNRELATED = "Las inscripciones para canto coral se abrirán el próximo semestre."


def row(n, text, meta=None, **attrs):
    return {
        "source_id": f"d{n}", "document_id": f"d{n}", "title": f"Instrumento de prueba {n}",
        "version": 1, "sha256": str(n) * 64, "chunk_id": f"d{n}:1:1:1",
        "page": 1, "line_start": 1, "line_end": len(text.splitlines()),
        "category": "institutional_norm", "quote": text,
        "retrieval_metadata": meta or {}, **attrs,
    }


def rows():
    return {2: row(2, MATCH), 3: row(3, "Licencia y requisitos de trámite."),
            5: row(5, "Calendario."), 7: row(7, UNRELATED),
            12: row(12, "El jefe de movilidad intercampus asigna las bicicletas.")}


def test_excludes_digressions_without_renumbering_or_modifying_evidence():
    batch = rows()
    before = deepcopy(batch)
    selected = focus_passages(f"1) {A} 2) {B}", batch)
    assert list(selected) == [2, 3, 5, 12]
    assert all(batch[k] is value for k, value in selected.items())
    assert batch == before


def test_unmatched_semantic_component_has_no_safe_pruning():
    batch = rows()
    assert focus_passages(A + " ¿Qué cubren los aportes sindicales?", batch) == batch
    assert focus_passages("", batch) == batch
    assert focus_passages(A, {}) == {}


def test_lone_signal_and_hard_anchor_are_retained():
    batch = rows()
    batch[15] = row(15, "La resolución será notariada.")
    batch[16] = row(16, "Anexo adicional.", {"explicit_article": True})
    selected = focus_passages(A + " ¿Es notariada?", batch)
    assert {15, 16} <= set(selected)


@pytest.mark.parametrize(
    "flag", ["review_only", "conflict", "coverage_priority", "identity_conflict"]
)
def test_restrictions_are_not_erased_or_turned_into_permissions(flag):
    batch = rows()
    batch[11] = row(11, UNRELATED, {flag: True})
    selected = focus_passages(A, batch)
    assert selected[11] is batch[11] and selected[11]["retrieval_metadata"][flag] is True


def test_attached_exception_and_edition_remain_visible():
    batch = rows()
    batch[15] = row(15, "Sin embargo, existen supuestos especiales.", source_id="d2",
                    version=2)
    batch[17] = row(17, UNRELATED, title=batch[15]["title"], version=3)
    batch[18] = row(18, "Continuación del texto.", {"window_anchor": "d2:1:1:1"})
    assert {2, 15, 17, 18} <= set(focus_passages(A, batch))


def test_no_merging_two_versions_even_when_literal_matches():
    batch = rows()
    batch[18] = row(18, UNRELATED, title=batch[7]["title"], version=2)
    assert {7, 18} <= set(focus_passages(A, batch))


def long_page():
    sections = [f"ARTÍCULO {i}. " + (UNRELATED + " ") * 4 for i in range(1, 9)]
    sections[3] = "ARTÍCULO 4. " + MATCH
    return "\r\n".join(sections)


def test_inclusive_relative_lines_preserve_an_anchor_and_the_source():
    page = long_page()
    source = row(8, page, {"window_anchor": "d8:12:30:31", "window_kind": "same_page"},
                 page=12, line_start=25, line_end=32)
    before = deepcopy(source)
    lo, hi = focused_lines(A, source)
    assert 1 < lo <= 4 and 7 <= hi <= 8
    assert MATCH in "".join(page.splitlines(True)[lo-1:hi])
    assert source == before


def test_safe_focus_without_anchors_keeps_adjacent_context_and_complete_sentences():
    page = long_page()
    lo, hi = focused_lines(A, row(8, page))
    assert (lo, hi) == (3, 5)


@pytest.mark.parametrize("meta", [
    {"window_anchor": "wrong:1:1:5"}, {"window_anchor": "d8:1:1:99"},
    {"window_kind": "other_page"}, {"unit_id": "U"}, {"review_only": True},
    {"passage_confidence": {"status": "page_review"}},
])
def test_unverifiable_or_protected_windows_are_not_reduced(meta):
    assert focused_lines(A, row(8, long_page(), meta)) == (1, 8)


@pytest.mark.parametrize("attrs", [
    {"method": "ocr"}, {"needs_review": True}, {"category": "case_evidence"},
    {"is_latest": False}, {"case_id": "elsewhere"}, {"sheet_name": "Registro"},
])
def test_non_normative_risks_and_private_evidence_are_unchanged(attrs):
    assert focused_lines(A, row(8, long_page(), **attrs)) == (1, 8)


@pytest.mark.parametrize("prefix", [
    "a) Una primera condición.", "1. Un requisito.", "Contenido | importe | fecha",
    "Columna\timporte\tbeneficiario",
])
def test_tables_and_lists_remain_complete(prefix):
    assert focused_lines(A, row(1, prefix + "\n" + long_page())) == (1, 9)


def test_no_break_in_continuous_text():
    page = long_page().replace("ARTÍCULO", "Acápite")
    assert focused_lines(A, row(8, page)) == (1, 8)


def test_exception_is_not_dropped():
    page = long_page() + "\nARTÍCULO 9. Salvo que se demuestre fuerza mayor."
    _, hi = focused_lines(A, row(7, page))
    assert hi == 9


def test_inconclusive_query_cannot_shorten_a_page():
    assert focused_lines(B, row(8, long_page())) == (1, 8)


@pytest.mark.parametrize("condition", [
    "En ningún caso podrá solicitarse dos veces.",
    "No se admite la presentación tardía.",
    "Sin perjuicio de las actuaciones previas.",
    "La excepción se aplica en la sede sur.",
    "Se aplica desde el 20 de mayo de 2025.",
    "Vence el 2025-04-21.",
])
def test_temporal_and_negative_limitations_cannot_be_cut(condition):
    page = long_page() + "\nARTÍCULO 9. " + condition
    assert focused_lines(A, row(7, page))[1] == 9


def test_inconsistent_coordinates_disable_line_selection():
    assert focused_lines(A, row(8, long_page(), line_end=5)) == (1, 8)


def test_chained_anchors_are_independent_of_insertion_order():
    batch = rows()
    batch[20] = row(20, UNRELATED, {"window_anchor": "d21:1:1:1"})
    batch[21] = row(21, UNRELATED, {"window_anchor": "d2:1:1:1"})
    assert {2, 20, 21} <= set(focus_passages(A, batch))


def test_date_in_shared_preamble_survives_both_subqueries():
    batch = rows()
    batch[18] = row(18, "Las disposiciones rigen en 2042.")
    result = focus_passages(f"Durante 2042, indique 1) {A} 2) {B}", batch)
    assert {2, 12, 18} <= set(result)
