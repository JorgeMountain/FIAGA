"""Conteos de una misma norma, referencias y transcripciones con discrepancias."""

import pytest
from test_claim_grounding import _numeric_review, record, verdict

from pqrs_claro.claim_grounding import _problem, grounding
from pqrs_claro.draft_repair import repair_targets
from pqrs_claro.numeric_guide import with_numeric_guide

STUDENTS = "El número mínimo de estudiantes sin exenciones deberá ser ocho (08)."
FEE = "Fijar en ocho (8) salarios mínimos el valor de cada semestre."
STATEMENT = "El mínimo es de 8 estudiantes sin exenciones."


def check(statement, *lines):
    return _problem(statement, [{"text": line} for line in lines])


@pytest.mark.parametrize("spelling", ["08", "8", "ocho (08)"])
def test_case_82_accepts_a_documented_count(spelling):
    audit = _numeric_review(f"El mínimo es {spelling} alumnos.", "El mínimo es ocho (08) alumnos.")
    assert not audit.validate()[1]
    assert not audit.validate([verdict()])[1]
    assert audit.validate([verdict(status="unsupported")])[1]


@pytest.mark.parametrize("n", range(1, 10))
def test_bare_zero_is_optional_only_for_the_same_count_phrase(n):
    plain = f"Se asignan {n} cupos."
    padded = f"Se asignan 0{n} cupos."
    assert check(plain, padded) is None
    assert check(padded, plain) is None
    assert check(plain, f"Se asignan 00{n} cupos.") is None
    assert check(plain, f"Se asignan 00{n} cupos en otra sede.")
    assert check(plain, f"Se asignan 00{n} cupos con código 00{n}.")
    assert check(plain, f"Se asignan (0{n}) cupos.")
    assert check(plain, f"Se asignan 0{n} horas.")
    assert check(plain, "Código 0" + str(n) + ".")


@pytest.mark.parametrize(
    "source,claim",
    [
        ("Código 08.", "El mínimo es 08 estudiantes."),
        ("Código N.º 08.", "El mínimo es 08 estudiantes."),
        ("El código No. 08.", "El mínimo es 08 estudiantes."),
        ("El número de alumnos es 08.", "El plazo es de 08 días."),
        ("La capacidad es de siete (08).", "La capacidad es de 08."),
        ("El código de la oficina es 08.", "El mínimo es 08 alumnos."),
        ("El radicado número 08 consta en el acta.", "El plazo es de 08 días."),
        ("Se admiten ocho (08) alumnos.", "El código es 08."),
        ("Resolución 00342.", "Se admiten 00342 alumnos."),
        ("Acuerdo 08 de 2025.", "Se exigen 08 créditos."),
        ("El plazo es de 08 días.", "El mínimo es de 08 alumnos."),
        ("Se ofrecen 08 semestres.", "Se ofrecen 08 semanas."),
        ("El plazo es de 8 días hábiles.", "El plazo es de 8 días calendario."),
        ("El máximo es de 08 alumnos.", "El mínimo es de 08 alumnos."),
        ("Hay 8 docentes.", "Hay 8 alumnos."),
        ("El código es 08 y el plazo es de 12 días.", "El código es 12 y el plazo es de 08 días."),
        ("El código es 08 y el plazo es de 12 días.", "El código es 08 y el plazo es de 08 días."),
        ("El código es 08 y se admiten 8 alumnos.", "El código es 8."),
        ("El código es 08.", "El documento indica «08» alumnos."),
        (FEE, STATEMENT),
        (STUDENTS, "La tarifa es de 8 salarios mínimos."),
    ],
)
def test_unrelated_occurrences_are_not_evidence(source, claim):
    assert check(claim, source)
    audit = _numeric_review(claim, source)
    assert audit.validate([verdict()])[1]


@pytest.mark.parametrize(
    "source,claim",
    [
        ("El código es 08.", "El código es 8."),
        ("La fecha es 08/2025.", "La fecha es 8/2025."),
        ("El valor es 0,8.", "El valor es 8."),
        ("La tasa es 08%.", "La tasa es 8%."),
        ("La Resolución 00342 fija la cuota.", "La Resolución 342 fija la cuota."),
        ("Se asignan 08 cupos.", "Se asignan «8 cupos»."),
        ("Se asignan 08 cupos.", "Se asignan 8 cupos en otra sede."),
    ],
)
def test_no_general_zero_stripping_or_quote_rewriting(source, claim):
    assert check(claim, source)


@pytest.mark.parametrize(
    "source,claim",
    [
        ("Se admiten treinta y ocho (38) estudiantes.", "Se admiten 38 estudiantes."),
        ("Se admiten ciento ocho (108) alumnos.", "Se admiten 108 alumnos."),
        ("Se admiten 08 estudiantes.", "Se admiten 08 alumnos."),
        ("Se requieren 8 profesores.", "Se requieren 8 docentes."),
        ("Se ofertan 8 cupos.", "Se ofertan 8 plazas."),
        ("Se admiten 8 participantes.", "Se admiten 8 personas."),
        ("Se reciben ocho (08) solicitudes.", "Se reciben 8 solicitudes."),
        ("Se requieren ocho (08) aspirantes.", "Se requieren 8 aspirantes."),
        ("El código es 08 y el cupo es de 08 alumnos.", "El código es 08."),
        ("El código es 08 y el cupo es de 08 alumnos.", "El cupo es de 08 alumnos."),
        ("La Resolución 08 exige 08 créditos.", "Se exigen 08 créditos."),
    ],
)
def test_compounds_synonyms_and_compatible_occurrences(source, claim):
    assert check(claim, source) is None


def test_report_the_disagreement_without_resolving_it():
    source = "El mínimo es siete (08) alumnos."
    assert check("El mínimo es 08 alumnos.", source) == "source_number_conflict"
    assert check("El mínimo es ocho alumnos.", source) == "source_number_conflict"
    assert check(source, "El mínimo es 08 alumnos.") == "number_word_mismatch"
    assert check("El documento dice «siete (08) alumnos».", source) is None
    assert check("«El mínimo es siete (08) alumnos.»", source) is None
    assert check("El original presenta «siete (08) alumnos» y requiere aclaración.", source) is None
    assert check("Se lee «siete (08) alumnos», dato pendiente de aclaración.", source) is None
    assert check("El documento dice «siete (08) alumnos», por lo que admite 08 alumnos.", source)
    assert check("El documento dice «siete (09) alumnos».", source) == "quote_outside_lines"
    assert check("Se admiten 38 alumnos.", "Se admiten treinta y siete (38) alumnos.")
    assert check("Se admiten siete estudiantes.", "Se admiten seis (07) estudiantes.")
    assert check("Se admiten siete estudiantes.", "Se admiten siete (07) estudiantes.") is None


def _two_passages():
    row = record(True, STATEMENT)
    row["available_supports"][0]["quote"] = FEE + "\r\n" + STUDENTS
    citation = row["sufficiency"]["coverage"][0]["citations"][0]
    citation["quote"] = FEE + "\r\n"
    row["sufficiency"]["coverage"][0]["citations"].append(dict(citation, quote=STUDENTS))
    row["citation_locations"].append(dict(
        row["citation_locations"][0], citation_index=1, passage_line_start=2, passage_line_end=2,
    ))
    return grounding(row, row["paragraphs"])


def test_selected_lines_are_checked_again_and_only_target_the_affected_paragraph():
    audit = _two_passages()
    assert not audit.validate()[1]
    assert not audit.validate([verdict(ids=["L2"])])[1]
    assert not audit.validate([verdict(ids=["L1", "L2"])])[1]
    issues = audit.validate([verdict(ids=["L1"])])[1]
    assert [i["code"] for i in issues] == ["number_role_mismatch"]
    checks = {"status": "needs_changes", "issues": issues}
    assert repair_targets(checks, {"paragraphs": [{}, {}]}) == [0]


@pytest.mark.parametrize("repair", [False, True])
def test_guide_distinguishes_two_eights_in_the_same_paragraph(repair):
    audit = _two_passages()
    text = "El mínimo es 8 estudiantes y la tarifa es 8 salarios mínimos."
    context = {"draft": {"paragraphs": [{"text": text, "cited_chunk_ids": ["S1"]}]}}
    if repair:
        context.update(authorized_passages=audit.prompt["passages"], repair_targets=[0])
    else:
        context["statement_review"] = audit.prompt
        context["statement_review"]["statements"][0]["text"] = text
    guide = with_numeric_guide(context)["numeric_review"]
    assert guide["items"][0]["values"] == [
        {"literal": "8", "locations": [["L2", "S1", 2, 2]], "unit": "estudiante"},
        {"literal": "8", "locations": [["L1", "S1", 1, 1]], "unit": "salario"},
    ]
