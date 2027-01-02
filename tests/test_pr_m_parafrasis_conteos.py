"""La unidad numérica no acredita por sí sola el grupo, período o límite."""

import pytest
from test_claim_grounding import _numeric_review, verdict

from pqrs_claro.claim_counts import number_at
from pqrs_claro.claim_grounding import _problem
from pqrs_claro.claim_values import _VALUE


def check(source, claim):
    return _problem(claim, [{"text": source}])


@pytest.mark.parametrize("authority", [
    "la Resolución Rectoral", "el Acuerdo Superior", "el Estatuto General",
    "el Artículo", "la Universidad", "el Consejo de Facultad", "el Comité",
    "la Universidad de Antioquia", "la Rectoría", "el Estatuto Financiero",
    "el Comité de Currículo",
])
def test_issuer_does_not_replace_the_subject(authority):
    claim = "Física exige 8 alumnos."
    source = f"Para Física, {authority} exige 8 alumnos."
    assert check(source, claim) is None
    assert check(claim, source) is None
    assert check(source, "Química exige 8 alumnos.") == "count_subject_mismatch"
    assert check(claim, source.replace("Física", "Química")) == "count_subject_mismatch"
    assert check(f"{authority} exige 8 alumnos.", claim) is None


@pytest.mark.parametrize("name", ["Sede Bogotá", "Facultad de Bogotá", "Sede de Bogotá"])
def test_scope_may_be_abbreviated_but_not_changed(name):
    full = f"En la {name} se exigen 8 alumnos."
    short = "En Bogotá se exigen 8 alumnos."
    assert check(full, short) is None
    assert check(short, full) is None
    assert check(full, "En Medellín se exigen 8 alumnos.") == "count_subject_mismatch"
    assert check("Sede Bogotá exige 8 alumnos.",
                 "Facultad de Bogotá exige 8 alumnos.") == "count_subject_mismatch"


@pytest.mark.parametrize("phrase,lower", [
    ("desde 8 alumnos", True),
    ("a partir de 8 alumnos", True),
    ("8 alumnos o más", True),
    ("8 alumnos o menos", False),
    ("8 alumnos y ese es el número mínimo para abrir la cohorte", True),
    ("8 alumnos y ese es el máximo permitido", False),
])
def test_threshold_has_one_direction(phrase, lower):
    source = f"Se admiten {phrase}."
    for limit in ("mínimo", "máximo"):
        expected = None if lower == (limit == "mínimo") else "count_bound_mismatch"
        assert check(source, f"El {limit} es de 8 alumnos.") == expected


@pytest.mark.parametrize("text", [
    "Desde 2025 se admiten 8 alumnos.",
    "Se admiten a partir de enero 8 alumnos.",
    "Se admiten 8 alumnos o más docentes.",
    "Se admiten 8 alumnos y el mínimo de otra sede es de 12 alumnos.",
    "Se admiten 8 alumnos.",
])
def test_date_or_another_group_does_not_establish_a_threshold(text):
    assert check(text, "El mínimo es de 8 alumnos.") == "count_bound_mismatch"


@pytest.mark.parametrize("singular,plural,unit", [
    ("profesor", "profesores", "docente"), ("profesora", "profesoras", "docente"),
    ("unidad", "unidades", "unidad"), ("ejemplar", "ejemplares", "ejemplar"),
    ("sesión", "sesiones", "sesion"), ("opción", "opciones", "opcion"),
    ("nivel", "niveles", "nivel"), ("vez", "veces", "vez"),
])
def test_singular_plural_have_the_same_unit(singular, plural, unit):
    for text in (f"Se requiere 1 {singular}.", f"Se requieren 8 {plural}."):
        assert number_at(text, _VALUE.search(text)).unit == unit
    a, b = f"Se requiere 1 {singular}.", "Se requiere 1 estudiante."
    assert check(a, b) == check(b, a) == "number_role_mismatch"


@pytest.mark.parametrize("original,alternative", [
    ("participantes", "personas"), ("personas", "participantes"),
    ("estudiantes", "alumnas"), ("alumnas", "estudiantes"),
])
def test_paraphrases_keep_all_scope_checks(original, alternative):
    source = f"El mínimo de Física es 8 {original} y el de Química es 12 {original}."
    wrong = f"El mínimo de Química es 8 {alternative}."
    assert check(source, wrong) == "count_subject_mismatch"
    past = f"El semestre pasado se exigieron 8 {original}."
    assert check(past, f"Este semestre se exigen 8 {alternative}.") == "count_period_mismatch"
    admitted = f"Se admiten 8 {original}."
    assert check(admitted, f"El máximo es de 8 {alternative}.") == "count_bound_mismatch"
    audit = _numeric_review(f"Se admiten 8 {alternative}.", admitted)
    assert not audit.validate([verdict()])[1]
    assert audit.validate([verdict(status="unsupported")])[1]


@pytest.mark.parametrize("interval", ["entre 8 y 12", "de 8 a 12"])
@pytest.mark.parametrize("limit,correct,opposite", [("mínimo", 8, 12), ("máximo", 12, 8)])
def test_interval_preserves_both_bounds_and_their_scope(interval, limit, correct, opposite):
    source = f"En Física se admiten {interval} alumnos."
    assert check(source, f"El {limit} de Física es {correct} alumnos.") is None
    assert check(source, f"El {limit} es {opposite} alumnos.") == "count_bound_mismatch"
    assert check(source, f"El {limit} de Química es {correct} alumnos.") == "count_subject_mismatch"
    past = f"El semestre pasado se admitían {interval} alumnos."
    assert check(past, f"Este semestre se admiten {correct} alumnos.") == "count_period_mismatch"


def test_change_of_capacity_does_not_establish_bounds():
    source = "El cupo pasó de 8 a 12 alumnos."
    assert check(source, "El mínimo es de 8 alumnos.") == "count_bound_mismatch"
    assert check(source, "El máximo es de 12 alumnos.") == "count_bound_mismatch"
    assert check(source, source) is None


def test_people_paraphrase_preserves_exact_digit_requirement():
    assert check("Hay ocho (08) participantes.", "Hay 8 personas.")
