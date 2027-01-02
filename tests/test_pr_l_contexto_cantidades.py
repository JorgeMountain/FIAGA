"""La cifra debe conservar su significado, incluso con dictamen favorable."""

import pytest
from test_claim_grounding import _numeric_review, record, verdict

from pqrs_claro.claim_grounding import _problem, grounding
from pqrs_claro.draft_repair import repair_targets
from pqrs_claro.numeric_guide import with_numeric_guide

PAST = "El semestre pasado el mínimo era 08 alumnos."
NOW = "Este semestre el mínimo es 08 alumnos."
GROUPS = "El mínimo de Física es 08 alumnos y el de Química es 12 alumnos."
ADMISSION = "Se admiten ocho (08) alumnos."


def check(claim, *lines):
    return _problem(claim, [{"text": line} for line in lines])


@pytest.mark.parametrize("original,plain", [
    ("008 alumnos", "8 alumnos"),
    ("ocho alumnos", "8 alumnos"),
    ("ocho (008) alumnos", "8 alumnos"),
    ("tres alumnas", "3 alumnas"),
    ("treinta y ocho estudiantes", "38 estudiantes"),
    ("ocho días hábiles", "8 días hábiles"),
    ("012 cupos", "12 cupos"),
    ("doce (012) cupos", "12 cupos"),
])
def test_one_complete_count_in_the_same_sentence(original, plain):
    claim = f"Se requieren {plain}."
    source = f"Se requieren {original}."
    audit = _numeric_review(claim, source)
    assert not audit.validate()[1]
    assert not audit.validate([verdict()])[1]
    assert audit.validate([verdict(status="unsupported")])[1]
    paragraph = {"text": claim, "cited_chunk_ids": ["S1"]}
    context = {"draft": {"paragraphs": [paragraph]}, "statement_review": audit.prompt}
    guide = with_numeric_guide(context)["numeric_review"]
    assert guide["items"][0]["values"][0]["locations"] == [["L1", "S1", 1, 1]]


@pytest.mark.parametrize("source,claim", [
    ("Radicado 008.", "Radicado 8."),
    ("El código es 008.", "El código es 8."),
    ("La Resolución 00342 fija la tarifa.", "La Resolución 342 fija la tarifa."),
    ("La fecha es 08/2025.", "La fecha es 8/2025."),
    ("Se admiten 0,8 alumnos.", "Se admiten 8 alumnos."),
    ("Se admiten (008) alumnos.", "Se admiten 8 alumnos."),
    ("Se admiten siete (008) alumnos.", "Se admiten 8 alumnos."),
    ("Se admiten siete (008) alumnos.", "Se requieren ocho alumnos como mínimo."),
    ("Se admiten ciento ocho alumnos.", "Se admiten 8 alumnos."),
    ("Se admiten ocho y medio alumnos.", "Se admiten 8 alumnos."),
    ("Se admiten ocho alumnos.", "Se admiten nueve alumnos como mínimo."),
    ("Se admiten 008 alumnos.", "Se admiten 8 docentes."),
    ("Se admiten 008 alumnos.", "Se admiten 8 alumnos en otra sede."),
    ("Plazo de ocho días hábiles.", "Plazo de 8 días calendario."),
    ("Plazo de 008 días.", "El texto dice «8 días»."),
    ("La tasa es 008 por ciento.", "La tasa es 8 por ciento."),
])
def test_no_conversion_of_other_values_or_quotes(source, claim):
    assert check(claim, source)


@pytest.mark.parametrize("source,claim,issue", [
    (GROUPS, "El mínimo de Química es 08 alumnos.", "count_subject_mismatch"),
    (GROUPS, "El mínimo de Física es doce alumnos.", "count_subject_mismatch"),
    ("Física y Química exigen 08 y 12 alumnos, respectivamente.",
     "El mínimo de Química es 08 alumnos.", "count_subject_mismatch"),
    ("En Ingeniería Civil se exigen 08 alumnos y en Ingeniería Química se exigen 12 alumnos.",
     "En Ingeniería Química se exigen 08 alumnos.", "count_subject_mismatch"),
    (PAST, NOW, "count_period_mismatch"),
    (PAST, "Actualmente se exigen ocho alumnos.", "count_period_mismatch"),
    (PAST + " Este semestre el mínimo es 12 alumnos.", NOW, "count_period_mismatch"),
    (PAST + " La tarifa no se mantiene este semestre.", NOW, "count_period_mismatch"),
    (PAST + " Este semestre se conserva el mismo máximo.", NOW, "count_period_mismatch"),
    (ADMISSION, "El máximo es de 08 alumnos.", "count_bound_mismatch"),
    (ADMISSION, "El mínimo es de ocho alumnos.", "count_bound_mismatch"),
    ("El grupo tiene 08 alumnos.", "El mínimo es de 08 alumnos.", "count_bound_mismatch"),
    ("Se admiten hasta 08 alumnos.", "El mínimo es de 08 alumnos.", "count_bound_mismatch"),
    ("Se exigen no menos de 08 alumnos.", "El máximo es de 08 alumnos.", "count_bound_mismatch"),
])
def test_adverse_semantic_verdict_cannot_override_explicit_context(source, claim, issue):
    audit = _numeric_review(claim, source)
    errors = audit.validate([verdict()])[1]
    assert [e["code"] for e in errors] == [issue]
    assert repair_targets({"status": "needs_changes", "issues": errors},
                          {"paragraphs": [{}, {}]}) == [0]


@pytest.mark.parametrize("source,claim", [
    (GROUPS, "Para Química se necesitan al menos 12 alumnos."),
    ("Física y Química requieren 08 alumnos cada una.", "El mínimo de Química es 08 alumnos."),
    ("Química y Física requieren 08 y 12 alumnos, respectivamente.",
     "El mínimo de Química es 08 alumnos."),
    (PAST, "El mínimo del semestre anterior era 08 alumnos."),
    (PAST + " Este semestre se conserva el mismo mínimo.", NOW),
    ("Desde el semestre pasado se exigen 08 alumnos y la condición se mantiene este semestre.",
     "Este semestre se exigen 08 alumnos."),
    (PAST + " Este semestre el mínimo es 12 alumnos.", "Este semestre el mínimo es 12 alumnos."),
    ("Se exigen al menos 08 alumnos.", "El mínimo es de 08 alumnos."),
    ("Se admiten hasta 08 alumnos.", "El máximo es de 08 alumnos."),
    ("Se admiten 08 alumnos como máximo.", "El máximo es de 08 alumnos."),
    ("Se admiten 08 alumnos.", "Se admiten ocho alumnos."),
    ("La tarifa es de 08 salarios mínimos.", "La tarifa es de 08 SMMLV."),
    ("El mínimo es siete (008) alumnos.", "El texto dice «siete (008) alumnos»."),
])
def test_context_preserves_supported_answers(source, claim):
    assert check(claim, source) is None


def test_recheck_after_selecting_one_of_two_candidates():
    claim = "El mínimo de Química es 08 alumnos."
    lines = ["El mínimo de Física es 08 alumnos.", claim]
    row = record(True, claim)
    row["available_supports"][0]["quote"] = "\r\n".join(lines)
    citation = row["sufficiency"]["coverage"][0]["citations"][0]
    citation["quote"] = lines[0] + "\r\n"
    row["sufficiency"]["coverage"][0]["citations"].append(dict(citation, quote=lines[1]))
    row["citation_locations"].append(dict(
        row["citation_locations"][0], citation_index=1, passage_line_start=2, passage_line_end=2,
    ))
    audit = grounding(row, row["paragraphs"])
    assert not audit.validate()[1]
    assert not audit.validate([verdict(ids=["L2"])])[1]
    assert audit.validate([verdict(ids=["L1"])])[1][0]["code"] == "count_subject_mismatch"


@pytest.mark.parametrize("source,claim,caution", [
    (PAST, NOW, "El pasaje no documenta el mínimo de este semestre."),
    (ADMISSION, "El máximo es de 08 alumnos.",
     "El pasaje no precisa si la cifra es un mínimo o un máximo."),
])
def test_caution_preserves_data_but_does_not_excuse_a_false_claim(source, claim, caution):
    checks = [verdict(), verdict("T2", [], "limitation")]
    assert not _numeric_review(source + " " + caution, source).validate(checks)[1]
    assert _numeric_review(claim + " " + caution, source).validate(checks)[1]
