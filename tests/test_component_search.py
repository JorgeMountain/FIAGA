import pytest

from pqrs_claro.component_search import components, merge_components

ONE = "¿Qué instancia concede el permiso solicitado?"
TWO = "¿De cuántos días dispone para resolver la petición?"


@pytest.mark.parametrize("sep", ["1) {} 2) {}", "(1) {} (2) {}", "1. {}\n2. {}", "{} {}"])
def test_two_independent_components(sep):
    assert components(sep.format(ONE, TWO)) == (ONE, TWO)


@pytest.mark.parametrize("query", [
    ONE, "Se pagó el lunes 2. Dígame si está bien.",
    f"1) {ONE} 3) {TWO}", f"1) {ONE} 2) {ONE}", "1. Página 2. 2. Nota.",
    "El plazo de 2.5 días 1.4.5 no es válido.",
    " ".join([f"{i+1}) {ONE}" for i in range(5)]),
])
def test_cautious_split(query):
    assert not components(query)


def rows(prefix):
    return [dict(chunk_id=f"{prefix}{i}") for i in range(24)]


def test_both_heads_and_protected_global_controls_survive():
    original = rows("o")
    for i, flag in enumerate(("review_only", "coverage_priority", "explicit_article"), 12):
        original[i]["retrieval_metadata"] = {flag: True}
    result = merge_components(original, [rows("a"), rows("b")], 24)
    ids = {r["chunk_id"] for r in result}
    assert len(ids) == len(result) == 24
    assert {"a0", "b0", "o12", "o13", "o14", "o0"} <= ids


def test_one_copy_of_a_shared_piece_and_no_cross_version_merge():
    batch = rows("a")
    assert merge_components(batch, [batch, batch], 24) == batch
    with pytest.raises(ValueError, match="versiones"):
        merge_components(batch, [[{**batch[0], "needs_review": True}]], 24)
