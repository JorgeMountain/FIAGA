"""Referencias expresas con la ruta de búsqueda de FIAGA y archivos sintéticos."""

from copy import deepcopy

import pytest

from pqrs_claro.ra_references import ReferenceIndex
from pqrs_claro.source_ra import RAIndex
from pqrs_claro.source_search import SearchSession, authorized_rows, retrieve


def row(source, title, quote, *, page=1, **changes):
    return {
        "source_id": source, "document_id": source, "chunk_id": f"{source}:{page}:1:3",
        "page": page, "line_start": 1, "line_end": 3,
        "title": title, "filename": title + ".pdf", "quote": quote,
        "category": "historical_attachment", "collection_id": "archivo", "case_id": None,
        "validity": "unknown", "review_status": "pending", **changes,
    }


def request(text):
    return {
        "id": "P1", "case_id": "nuevo", "allowed_collection_ids": ["archivo"],
        "title": "", "description": text,
    }


@pytest.mark.parametrize("mail", [False, True])
def test_copy_storm_keeps_first_eight_and_recovers_requested_original(mail):
    identifier = "12340001-0098-2024"
    office = row("oficio", "Oficio 0098 Respuesta", identifier + "\nSeñor solicitante:",
                 category="historical_response")
    email = row("correo", "NOTIFICACIÓN Oficio " + identifier,
                "NOTIFICACIÓN PERSONAL\n1 mensaje\nPara: prueba@example.test\n"
                f"Adjuntamos Oficio {identifier}.")
    q = request(f"Entregar el correo electrónico de remisión del Oficio {identifier}, "
                "incluyendo fecha y hora, remitente y destinatarios." if mail else
                f"Entregar íntegra y completamente el oficio {identifier}, junto con sus "
                "soportes de expedición, radicación y archivo.")
    target = email if mail else office
    noise = [row(f"copia-{i}", f"Gmail expediente {i}", q["description"]) for i in range(44)]
    rows = authorized_rows(noise + [email, office], "nuevo", ["archivo"], None)
    before = deepcopy(rows)
    session = SearchSession(rows, [q], None)
    first = session.find(q)
    assert target["chunk_id"] not in {r["chunk_id"] for r in first}
    selected = retrieve(q, rows, index=session)
    assert selected[:8] == first[:8]
    assert len({r["chunk_id"] for r in selected}) == len(selected) == 24
    assert selected[-1] == {**target, "retrieval_channel": "ra_H_reference"}
    assert session.compiled.references.supplement(q, selected) == selected
    assert rows == before


def test_act_number_year_and_kind_must_belong_to_its_own_header():
    q = request("¿Qué ordenó el Acuerdo Superior 143 de 2022?")
    title = "Acuerdo Superior 143 de 2022"
    wrong = [
        row("otro", title, "ACUERDO SUPERIOR 143 DE 2018\nCita el Acuerdo 14 de 2022."),
        row("sin-fecha", title, "ACUERDO SUPERIOR 143\nConsidere el Acuerdo 28 de 2022."),
        row("otro-organo", title, "ACUERDO ACADÉMICO 143 DE 2022"),
        row("mencion", title, "Se menciona el Acuerdo Superior 143 de 2022."),
        row("conflicto", "Acuerdo Superior 143 de 2018", "ACUERDO SUPERIOR 143 DE 2022"),
        row("consejo", "Acuerdo Académico 143 de 2022", "ACUERDO SUPERIOR 143 DE 2022"),
    ]
    original = row("acto", title, "ACUERDO SUPERIOR 143\n16 de marzo de 2022\nSe dispone",
                   category="institutional_norm", needs_review=True)
    assert ReferenceIndex(wrong).supplement(q, []) == []
    added = ReferenceIndex([*wrong, original]).supplement(q, [])
    assert added == [{**original, "retrieval_channel": "ra_N_reference"}]


def test_same_number_in_two_explicit_years_and_underspecified_title():
    old = row("anterior", "Acuerdo 143 de 2018", "ACUERDO 143 DE 2018")
    new = row("actual", "Acuerdo 143 de 2022", "ACUERDO 143 DE 2022")
    index = ReferenceIndex([old, new])
    both = request("Compare el Acuerdo 143 de 2022 con el Acuerdo 143 de 2018")
    assert [r["source_id"] for r in index.supplement(both, [])] == ["actual", "anterior"]
    one = {**request("Consultar el Acuerdo 143 de 2022"), "title": "Acuerdo 143"}
    assert [r["source_id"] for r in index.supplement(one, [])] == ["actual"]


def test_office_short_title_needs_matching_year_and_preserves_selected_requirement():
    number = "21360001-0174-2025"
    q = request(f"¿Qué indicó el Oficio {number}?")
    old = row("anterior", "Oficio 0174-2024", number)
    current = row("actual", "Oficio 0174-2025", number)
    selected = [row(f"base-{i}", "Trámite", "Traslado") for i in range(24)]
    selected[-1]["retrieval_channel"] = "ra_N_requirement"
    result = ReferenceIndex([old, current]).supplement(q, selected)
    assert len(result) == 24
    assert result[-2] is selected[-1]
    assert result[-1]["source_id"] == "actual"


def test_page_and_literal_from_one_named_file_preserve_header_and_selected_rows():
    title = "Oficio 0174-2025"
    header = row("actual", title, "Oficio 0174-2025\nCiudad de prueba")
    question = row("actual", title, "Contexto.\na) ¿Corresponde?\nRespuesta: No.", page=9)
    old = row("otro", "Oficio 0174-2024", "Oficio 0174-2024")
    other = row("segundo", "Oficio 0185-2025", "Oficio 0185-2025")
    index = ReferenceIndex([old, header, question, other])
    q = request("Qué dice el Oficio 0174-2025 en el literal a de la página 9")
    selected = [row(f"base-{i}", "Trámite", "Traslado") for i in range(23)]
    selected.append({**header, "retrieval_channel": "ra_H"})
    result = index.supplement(q, selected)
    assert len(result) == 24
    assert result[0] is selected[0] and result[-2] is selected[-1]
    assert result[-1] == {**question, "retrieval_channel": "ra_H_reference"}
    assert len(selected) == 24 and selected[-2]["source_id"] == "base-22"
    both = request("Compare Oficio 0174-2025 página 9 con Oficio 0185-2025 página 4")
    assert [r["source_id"] for r in index.supplement(both, [])] == ["actual", "segundo"]


@pytest.mark.parametrize("change", [
    {"case_id": "otro"}, {"collection_id": "privado"}, {"validity": "superseded"},
    {"is_latest": False}, {"category": "historical_petition"}, {"extraction_status": "pending"},
])
def test_reference_never_bypasses_authorization_or_status(change):
    q = request("Solicito copia del acta 14")
    candidate = row("acta", "Acta 14", "ACTA 14\nSesión ordinaria.", **change)
    assert ReferenceIndex([candidate]).supplement(q, []) == []


def test_incremental_scope_cannot_recover_previous_document_or_input():
    q = request("Solicito copia del acta 14")
    actual = row("a", "Acta 14", "ACTA 14", sha256="excluido")
    private = row("b", "Acta 14", "ACTA 14", collection_id="privado")
    first = RAIndex(authorized_rows([actual, private], "nuevo", ["archivo", "privado"], None))
    assert first.references.supplement(q, []) == [{**actual, "retrieval_channel": "ra_D_reference"}]
    remaining = authorized_rows([actual, private], "nuevo", ["archivo"], "excluido")
    next_index = RAIndex(remaining, previous=first)
    assert next_index.references.supplement(q, []) == []
    assert first.references.supplement({**q, "allowed_collection_ids": []}, []) == []


def test_request_only_visits_matching_postings_and_ignores_context_from_other_questions():
    class Unrelated(dict):
        def get(self, key, default=None):
            if key == "quote":
                raise AssertionError("No debe escanear el texto de otras fuentes")
            return super().get(key, default)

        def __getitem__(self, key):
            if key == "quote":
                raise AssertionError("No debe escanear el texto de otras fuentes")
            return super().__getitem__(key)

    unrelated = Unrelated(row("otro", "Acta 777", "ACTA 777"))
    actual = row("a", "Acta 14", "ACTA 14")
    q = request("Solicito copia del acta 14")
    index = ReferenceIndex([unrelated, actual])
    assert index.supplement(q, [])[0]["source_id"] == "a"
    assert index.supplement({**request("Informe los hechos"), "context": "Acta 14"}, []) == []
