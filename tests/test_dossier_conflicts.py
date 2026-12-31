"""Cotejo de oficios ficticios sin red, modelos ni identidad real."""

from copy import deepcopy

import pytest

from pqrs_claro.dossier_conflicts import detect_conflicts, office_identifiers

FIRST = "80552000-0042-2025"
SECOND = "80552000-0043-2025"
DENIAL = f"No existe en los archivos ni en el consecutivo de la Unidad el radicado {FIRST}."
CORRECTION = f"El documento emitido\ncorresponde al\nOficio {SECOND}."
NOTICE = f"Nos permitimos notificarle el Oficio {FIRST}."
FIRST_SUBJECT = "Asunto: Recurso reservado"
SECOND_SUBJECT = "Asunto: Cita privada"


def item(key, text, **kw):
    page = dict(number=1, text=text, method="native", needs_review=False)
    return dict(source_id=key, document_id=key, version=1, sha256=key * 64, pages=[page], **kw)


def example():
    return [
        item("d", DENIAL + "\n•\n" + CORRECTION),
        item("a", FIRST.replace("-", "\u00ad") + "\n" + FIRST_SUBJECT),
        item("b", f"Oficio No. {SECOND}\n{SECOND_SUBJECT}"),
        item("c", NOTICE),
    ]


def test_office_identifiers_preserve_the_whole_series_year_and_leading_zeroes():
    assert office_identifiers(
        f"Oficio {FIRST.replace('-', '–')}, {SECOND} y {FIRST}.\nOficio 00078‑2025."
    ) == [FIRST, SECOND, "00078-2025"]
    for value in (f"{FIRST}-01", "2019-2023", "0042 de 2025", "Ley 888 de 1999", "Caso 9999"):
        assert not office_identifiers(value)


def test_conflict_preserves_different_subjects_and_is_stable_without_raw_text():
    documents = example()
    original = deepcopy(documents)
    result = detect_conflicts(documents)
    assert result == detect_conflicts(list(reversed(documents)))
    assert documents == original
    alert, = result
    assert alert["code"] == "office_identity_conflict"
    assert alert["references"] == [FIRST, SECOND]
    assert "asunto" in alert["message"]
    assert not any(t in str(result) for t in (FIRST_SUBJECT, SECOND_SUBJECT, DENIAL, NOTICE))
    assert {(x["source_id"], x["page"], x["line_start"], x["line_end"], x["role"])
            for x in alert["locations"]} == {
        ("d", 1, 1, 1, "Negación"),
        ("d", 1, 3, 5, "Corrección"),
        ("a", 1, 1, 1, "Encabezado"),
        ("b", 1, 1, 1, "Encabezado alternativo"),
        ("a", 1, 2, 2, "Asunto"),
        ("b", 1, 2, 2, "Asunto"),
        ("c", 1, 1, 1, "Notificación"),
    }


def test_removals_never_create_new_identity_or_treat_notification_as_an_office():
    denied, first, second, notice = example()
    assert not detect_conflicts([first, second, notice])
    assert not detect_conflicts([denied, second])
    for removed in (first, second, notice):
        alert, = detect_conflicts([d for d in example() if d != removed])
        ids = {x["source_id"] for x in alert["locations"]}
        assert removed["source_id"] not in ids
        if removed == first:
            assert "notificación" in alert["message"]
            assert "Encabezado" not in [loc["role"] for loc in alert["locations"]]
        if removed in (first, second):
            assert "asunto" not in alert["message"]


@pytest.mark.parametrize("content", [
    f"Solicito certificar si no existe el oficio {FIRST}.",
    f"El interesado indica que no existe el oficio {FIRST}.",
    f"¿No existe el oficio {FIRST}?",
    f"El peticionario afirma que\n{DENIAL}",
    f"Si no existe el radicado {FIRST}, certifíquelo.",
    f"Se encontró una referencia al oficio {FIRST}.",
    f"El oficio {FIRST} no existe para esta fecha, según el escrito.",
    "No existe el oficio 0042-2025.",
    "No existe el oficio 80552000-0042-2026.",
    "No existe el oficio 82552000-0042-2025.",
    "No existe el oficio 80552000-42-2025.",
])
def test_requests_attributions_and_similar_numbers_are_not_a_denial(content):
    assert not detect_conflicts([item("d", content), *example()[1:]])


@pytest.mark.parametrize("content", [
    f"Solicito copia del oficio {FIRST}.",
    f"Solicito copia del\nOficio {FIRST}",
    f"Anexo 6. Oficio {FIRST}",
    f"Anexo 6\nOficio {FIRST}",
    f"Asunto: {FIRST}\nOficio {FIRST}",
    f"Oficio {FIRST}.pdf",
    f"Notificación personal del Oficio {FIRST}",
    f"¿Se notifica el oficio {FIRST}?",
    f"{FIRST}\n{SECOND}",
])
def test_mention_or_filename_does_not_prove_an_independent_heading(content):
    assert not detect_conflicts([example()[0], item("a", content, title=f"Oficio {FIRST}")])


@pytest.mark.parametrize("change", [
    {"validity": "superseded"}, {"is_latest": False}, {"needs_review": True},
    {"category": "historical_response"}, {"extraction_status": "pending"},
    {"category": "historical_attachment"}, {"case_id": "other"},
])
def test_ineligible_sources_cannot_raise_alert(change):
    denial, first, *_ = example()
    first.update(change)
    assert not detect_conflicts([denial, first])


@pytest.mark.parametrize("change", [
    {"needs_review": True}, {"method": "ocr"}, {"method": "unknown"}, {"number": False},
])
def test_ocr_or_untrusted_locations_cannot_raise_alert(change):
    for target in (0, 1):
        pair = example()[:2]
        pair[target]["pages"][0].update(change)
        assert not detect_conflicts(pair)


@pytest.mark.parametrize("alternative", [
    f"Se menciona el oficio {SECOND}.",
    f"No corresponde al oficio {SECOND}.",
    f"Si corresponde al oficio {SECOND}, remítalo.",
    "Corresponde al oficio 0055-2025.",
    "Corresponde al oficio 80552000-0043-2026.",
    "Corresponde al oficio 80553000-0043-2025.",
    f"Corresponde al oficio {SECOND} o al oficio {FIRST}.",
])
def test_proximity_does_not_establish_a_correction(alternative):
    denied, *others = example()
    denied["pages"][0]["text"] = DENIAL + "\n" + alternative
    alert, = detect_conflicts([denied, *others])
    assert alert["references"] == [FIRST]
    assert "Corrección" not in [loc["role"] for loc in alert["locations"]]


def test_source_cannot_establish_both_sides_on_its_own():
    assert not detect_conflicts([item("x", f"Oficio {FIRST}\n{DENIAL}\n{NOTICE}")])
