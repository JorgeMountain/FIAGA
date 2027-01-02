"""Reparar solo el vínculo documental en ejemplos sintéticos."""

from copy import deepcopy

import pytest

from pqrs_claro.repair_aliases import repair_aliases

FIRST = "Se recibe la solicitud por escrito."
SECOND = "El registro se realiza en la oficina."
THIRD = "La comisión resuelve la petición por mayoría."


def row(page, quote, **extra):
    return {
        "source_id": "D", "version": 1, "document_id": "doc", "extraction_revision": "rev2",
        "sha256": "a" * 64, "collection_id": "public", "category": "institutional_norm",
        "page": page, "line_start": 1, "line_end": len(quote.splitlines()),
        "chunk_id": f"D:{page}:1:{len(quote.splitlines())}", "method": "native",
        "is_latest": True, "location_kind": "page", "needs_review": False,
        "extraction_status": "ready", "title": "Acuerdo de ejemplo", "quote": quote, **extra,
    }


def answer(*parts, text="Se exige escrito y registro [1][2]."):
    return dict(estado="completa", respuesta=text,
                evidencia=[dict(n=n, cita=quote) for n, quote in parts])


def test_consolidate_two_citations_and_preserve_text_and_input():
    rows = {1: row(1, FIRST + "\n" + SECOND), 2: row(2, THIRD)}
    draft = answer((1, FIRST), (2, SECOND))
    frozen = deepcopy((rows, draft))
    result, trace = repair_aliases(draft, rows)
    assert frozen == (rows, draft)
    assert result == answer((1, FIRST), (1, SECOND), text="Se exige escrito y registro [1].")
    assert trace == [dict(code="alias_rebound", n=2, to=1)]
    assert repair_aliases(result, rows) == (result, [])


def test_all_quotes_for_one_marker_must_share_a_destination():
    rows = {2: row(2, THIRD), 10: row(10, FIRST + " " + SECOND)}
    draft = answer((2, FIRST), (2, SECOND), text="Escrito [2].\nRegistro [2].")
    result, trace = repair_aliases(draft, rows)
    assert result["respuesta"] == "Escrito [10].\nRegistro [10]."
    assert [e["n"] for e in result["evidencia"]] == [10, 10]
    assert trace == [dict(code="alias_rebound", n=2, to=10)]
    split = {**rows, 10: row(10, FIRST), 11: row(11, SECOND)}
    assert repair_aliases(draft, split) == (draft, [])
    mixed = {2: row(2, FIRST), 10: row(10, SECOND)}
    assert repair_aliases(draft, mixed) == (draft, [])


@pytest.mark.parametrize("change", [
    dict(source_id="other"), dict(version=2), dict(document_id="other"), dict(case_id="outside"),
    dict(sha256="b"*64), dict(collection_id="other"), dict(is_latest=False),
    dict(extraction_revision="rev1"), dict(needs_review=True), dict(extraction_status="partial"),
    dict(review_status="rejected"), dict(retrieval_metadata=dict(review_only=True)),
    dict(title="Otro documento"), dict(role="claim"), dict(verification_status="pending"),
    dict(retrieval_metadata={"passage_confidence": {"status": "document_review_only"}}),
])
@pytest.mark.parametrize("changed", [1, 2])
def test_no_rebinding_across_boundary_or_with_warning(change, changed):
    rows = {1: row(1, FIRST + " " + SECOND), 2: row(2, THIRD)}
    rows[changed].update(change)
    draft = answer((1, FIRST), (2, SECOND))
    assert repair_aliases(draft, rows) == (draft, [])


def test_ambiguity_and_unresolved_destination_prevent_repair():
    rows = {1: row(1, FIRST + " " + SECOND), 2: row(2, THIRD)}
    draft = answer((1, FIRST), (2, SECOND))
    for text in [SECOND, "Más detalles. " + SECOND]:
        assert repair_aliases(draft, {**rows, 3: row(3, text)}) == (draft, [])
    unresolved = answer((1, "No se encuentra la prueba."), (2, SECOND))
    assert repair_aliases(unresolved, rows) == (unresolved, [])


@pytest.mark.parametrize("text", [
    "La página 2 menciona el registro [2].", "Ver pág. 2 [2].", "Sin marcador.",
    "Ver [2,3].", "El artículo exige registro [99].", "Ver [2][10].",
    "Ver [2](https://ejemplo.invalid)", "Véase p. 2 [2].", "Uno [2]. Dos [2].",
])
def test_do_not_guess_explicit_coordinates_or_invent_missing_references(text):
    rows = {1: row(1, FIRST + " " + SECOND), 2: row(2, THIRD)}
    draft = answer((2, SECOND), text=text)
    assert repair_aliases(draft, rows) == (draft, [])


@pytest.mark.parametrize("whole, part", [
    ("En ningún caso la oficina podrá rechazar la solicitud.",
     "la oficina podrá rechazar la solicitud."),
    ("En  ningún caso la oficina\r\npodrá rechazar la solicitud.",
     "la oficina podrá rechazar la solicitud."),
    ("La comisión no podrá exigir una firma adicional.", "podrá exigir una firma adicional."),
    ("Se requiere la firma, salvo autorización previa.", "Se requiere la firma"),
    ("Únicamente la autoridad regional podrá resolver.", "la autoridad regional podrá resolver."),
])
def test_restore_missing_qualification_and_require_independent_check(whole, part):
    rows = {1: row(1, FIRST + "\n" + whole + " " + SECOND)}
    draft = answer((1, part), text="La oficina puede actuar [1].")
    result, trace = repair_aliases(draft, rows)
    assert result["evidencia"] == [dict(n=1, cita=whole)]
    assert result["respuesta"] == draft["respuesta"]
    assert trace == [dict(code="context_restored", n=1, review_required=True)]
    assert repair_aliases(result, rows) == (result, [])


def test_no_inference_from_a_truncated_sensitive_or_ambiguous_source():
    part = "la oficina podrá rechazar la solicitud"
    draft = answer((1, part), text="La oficina puede actuar [1].")
    for text in ["En ningún caso " + part, "No consta [identificador] y " + part + ".",
                 "Hoy " + part + ". En ningún caso " + part + ".",
                 "En ningún caso " + part + ". Hoy " + part + "."]:
        result, trace = repair_aliases(draft, {1: row(1, text)})
        assert result == draft
        assert trace == [dict(code="context_review", n=1, review_required=True)]


def test_no_carryover_of_unrelated_negative_or_number_substring():
    draft = answer((1, SECOND), text="Registro [1].")
    rows = {1: row(1, "La oficina no tiene otro registro. " + SECOND)}
    assert repair_aliases(draft, rows) == (draft, [])
    draft = answer((1, "2 días para entregar la prueba."), text="Plazo [1].")
    rows[2] = row(2, "12 días para entregar la prueba.")
    assert repair_aliases(draft, rows) == (draft, [])


def test_swap_uses_original_labels_in_one_pass():
    draft = answer((1, SECOND), (2, FIRST), text="Registro [1]. Escrito [2].")
    rows = {1: row(1, FIRST), 2: row(2, SECOND)}
    result, trace = repair_aliases(draft, rows)
    assert result["respuesta"] == "Registro [2]. Escrito [1]."
    assert len(trace) == 2


def test_an_unresolved_end_of_chain_invalidates_only_its_own_aliases():
    rows = {1: row(1, FIRST), 2: row(2, SECOND), 3: row(3, THIRD),
            4: row(4, "Se autoriza a la dirección."),
            5: row(5, "La petición debe tener fecha.")}
    draft = answer((1, SECOND), (2, THIRD), (3, "No consta ese texto en la página."),
                   (4, rows[5]["quote"]), text="Referencias [1][2][3]. Fecha [4].")
    result, trace = repair_aliases(draft, rows)
    assert result["respuesta"] == "Referencias [1][2][3]. Fecha [5]."
    assert trace == [dict(code="alias_rebound", n=4, to=5)]
