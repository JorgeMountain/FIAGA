import pytest
from test_retrieval_passage_selection import passage

from pqrs_claro.source_retrieval import (
    RetrievalIndex,
    _collapse_exact_duplicate_copies,
    _PassageGroups,
    _rescue_uncovered_requirements,
    retrieve,
)


def rescue(*, slots, parent_selected=False, standalone=False, other_pages=0):
    request = {"request_requirements": [
        {"id": "R1", "text": "¿Quién inmoviliza los equipos de agitación en los laboratorios?"},
        {"id": "R2", "text": "¿Cuál es el costo de la inscripción?"},
    ]}
    parent = passage("regla", 2, "Inmovilización de los equipos de agitación en los laboratorios.")
    rule = "La técnica principal asume la operación y firma el registro."
    if standalone:
        rule = (
            "La técnica principal inmoviliza los equipos de agitación "
            "en los laboratorios y firma el registro."
        )
    child = passage("regla", 3, rule)
    cost = passage("tarifa", 1, "El costo de la inscripción es de $ 30.000 pesos.")
    current = [{**cost, "retrieval_channel": "document_content"}]
    for index in range(5):
        current.append(passage(
            f"otra-{index}", 1, "Contenido general del archivo.",
            retrieval_channel="lexical" if index < slots else "document_content",
        ))
    if parent_selected:
        current.append({**parent, "retrieval_channel": "lexical"})
    for index in range(other_pages):
        current.append(passage(
            "regla", index + 10, "Detalle de otro capítulo.", retrieval_channel="document_content",
        ))
    pool = [*current, child]
    if not parent_selected:
        pool.append(parent)
    result = _rescue_uncovered_requirements(
        request, current, limit=len(current), passages=_PassageGroups(pool),
        index=RetrievalIndex(pool), statistics=None, semantic=None,
        named_ids=set(), located={"regla"},
    )
    assert len({row["chunk_id"] for row in result}) == len(result) == len(current)
    assert "tarifa:1" in {row["chunk_id"] for row in result}
    return {row["chunk_id"]: row for row in result}


@pytest.mark.parametrize(("slots", "other_pages", "expect_pair"), [
    (2, 0, True),
    (1, 0, False),
    (2, 6, True),
    (2, 7, False),
])
def test_dependent_rule_reserves_both_passages_or_neither(slots, other_pages, expect_pair):
    selected = rescue(slots=slots, other_pages=other_pages)
    assert ("regla:3" in selected) is expect_pair
    assert ("regla:2" in selected) is expect_pair
    if expect_pair:
        assert selected["regla:3"]["adjacent_to"] == "regla:2"


def test_selected_heading_is_reused_and_protected_for_dependent_rule():
    selected = rescue(slots=1, parent_selected=True)
    assert selected["regla:2"]["retrieval_channel"] == "lexical"
    assert selected["regla:3"]["adjacent_to"] == "regla:2"


def test_self_contained_rule_can_use_the_only_slot():
    selected = rescue(slots=1, standalone=True)
    assert "regla:2" not in selected
    assert "regla:3" in selected
    assert "adjacent_to" not in selected["regla:3"]


def test_retrieve_keeps_the_exact_repeated_heading_preceding_the_rule():
    part_a = "¿Quién inmoviliza los equipos de agitación en los laboratorios?"
    part_b = "¿Cuál es el costo de la inscripción?"
    request = {
        "id": "consulta", "title": f"{part_a} {part_b}", "description": f"{part_a} {part_b}",
        "allowed_collection_ids": ["public"],
        "request_requirements": [{"id": "R1", "text": part_a}, {"id": "R2", "text": part_b}],
    }
    heading = "Inmovilización de los equipos de agitación en los laboratorios. " * 5
    rows = [
        passage("regla", 1, heading),
        passage("regla", 3, heading),
        passage("regla", 4, "La técnica principal asume la operación y firma el registro."),
        passage("tarifa", 1, "El costo de la inscripción es de $ 30.000 pesos."),
    ]
    selected = {row["chunk_id"]: row for row in retrieve(request, rows, limit=4)}
    assert selected["regla:4"]["adjacent_to"] == "regla:3"
    assert selected["regla:3"]["quote"] == rows[1]["quote"]


def test_copy_canonicalization_preserves_original_coordinates_for_a_dependent_pair():
    texts = {
        1: "Contenido del índice general de secciones. " * 8,
        3: "Apartado sobre la inmovilización del equipo de laboratorio. " * 6,
        4: "La técnica principal firma el registro y dispone la medida. " * 6,
    }
    copy = [passage("copia", n, text, sha256="igual", method="ocr") for n, text in texts.items()]
    native = [passage("original", n, text, sha256="igual") for n, text in texts.items()]
    child = {**copy[2], "retrieval_channel": "requirement_rescue", "adjacent_to": "copia:3"}
    selected = _collapse_exact_duplicate_copies(
        [native[0], copy[0], copy[1], child], passages=_PassageGroups([*native, *copy])
    )
    by_id = {row["chunk_id"]: row for row in selected}
    assert set(by_id) == {"original:1", "copia:3", "copia:4"}
    assert by_id["copia:4"]["adjacent_to"] == "copia:3"
    assert by_id["original:1"]["duplicate_exact_sources"][0]["source_id"] == "copia"
