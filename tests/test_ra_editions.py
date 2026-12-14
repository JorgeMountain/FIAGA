"""Período explícito y fecha del evento en un corpus sintético, sin proveedor."""

from copy import deepcopy

import pytest

from pqrs_claro import ra_editions
from pqrs_claro.ra_editions import EditionIndex
from pqrs_claro.source_search import SearchSession, authorized_rows, retrieve


def piece(key, quote="Reglas de matrícula para el semestre.", *, page=1, **changes):
    return {
        "source_id": key, "document_id": key, "chunk_id": f"{key}:{page}:1:3",
        "title": "Calendario", "quote": quote, "category": "institutional_norm",
        "collection_id": "biblioteca", "case_id": None, "validity": "unknown",
        "page": page, "line_start": 1, "line_end": 3, **changes,
    }


def query(text):
    return {
        "id": "P1", "title": "", "description": text,
        "case_id": "expediente", "allowed_collection_ids": ["biblioteca"],
    }


def simulate(rows, q):
    allowed = authorized_rows(rows, "expediente", ["biblioteca"], None)
    session = SearchSession(allowed, [q], None)
    assert session.compiled.editions.lexical is session.compiled.lexical
    return session, session.find(q)


def test_matching_period_outside_top_24_replaces_one_identical_copy_with_current_metadata():
    rows = [piece(str(i), needs_review=True) for i in range(40)]
    q = query("Reglas de matrícula de 2026-2")
    session, ranked = simulate(rows, q)
    editions = session.compiled.editions
    previous = deepcopy(ranked)
    assert len(ranked) == 24 and all(r["source_id"] != "39" for r in ranked)
    labels = {str(i): {"period": "2026/2" if i == 39 else "2024-1"} for i in range(40)}
    result = retrieve(q, session.rows, index=session, sector_labels=labels)
    assert result == [{**rows[-1], "retrieval_channel": "ra_N"}, *previous[1:]]
    assert ranked == previous
    assert len({r["chunk_id"] for r in result}) == 24
    assert editions.supplement(q, result, labels) == result
    assert editions.supplement(q, ranked, None) == previous
    for text in ("Reglas de matrícula", "Compare 2026-2 y 2025-1"):
        assert editions.supplement(query(text), ranked, labels) == previous
    labels["39"]["period"] = "2025-1"
    assert editions.supplement(q, ranked, labels) == previous


@pytest.mark.parametrize("change", [
    {"title": "Calendario anterior"}, {"category": "national_norm"},
    {"quote": "Reglas de matrícula para el semestre. Texto adicional."},
    {"collection_id": "ajena"}, {"case_id": "ajeno"}, {"is_latest": False},
    {"validity": "superseded"}, {"extraction_status": "pending"},
])
def test_only_exact_eligible_copies_can_substitute(change):
    original = piece("A")
    other = piece("B", **change)
    selected = [{**original, "retrieval_channel": "ra_N"}]
    index = EditionIndex([original, other])
    labels = {"B": {"period": "2027-1"}}
    assert index.supplement(query("Matrícula 2027-1"), selected, labels) == selected


@pytest.mark.parametrize("date", ["26 y 27 de octubre de 2026", "26/10/2026", "2026-10-26"])
def test_date_near_the_event_is_reserved_without_displacing_requirements_or_references(date):
    q = query("Fechas previstas en el calendario de presentación del examen")
    expected = piece("guia", f"El examen de admisión se efectuará el {date}.", page=44)
    noise = [
        piece(f"noise-{i}", "Fechas previstas para presentación del examen. "
              "No se permite cambiar fecha y hora. Calendario de presentación del examen.")
        for i in range(35)
    ]
    session, ranked = simulate([*noise, expected], q)
    index = session.compiled.editions
    assert all(row["source_id"] != "guia" for row in ranked)
    assert retrieve(q, session.rows, index=session)[-1]["chunk_id"] == expected["chunk_id"]
    ranked[-3]["retrieval_channel"] += "_answer"
    ranked[-2]["retrieval_channel"] += "_requirement"
    ranked[-1]["retrieval_channel"] += "_reference"
    before = deepcopy(ranked)
    result = index.supplement(q, ranked, {})
    assert ranked == before
    assert result == [*before[:20], {**expected, "retrieval_channel": "ra_N_calendar"},
                      *before[21:]]
    assert index.supplement(q, result, {}) == result


def test_date_requires_event_proximity_calendar_intent_and_an_allowed_source():
    q = query("¿Cuándo se presenta el examen de admisión?")
    dated = "El examen de admisión se efectuará el 15 de junio de 2027."
    irrelevant = [
        piece("fecha-lejana", "10 de mayo de 2026. " + "portada " * 100 + "Examen de admisión."),
        piece("año", "Examen de admisión 2027-1. Ley 30 de 1992."),
        piece("tema", "La ceremonia se realizará el 12/06/2026."),
        piece("privado", dated, collection_id="privada"),
        piece("ajeno", dated, case_id="otro"),
        piece("anterior", dated, validity="superseded"),
    ]
    assert EditionIndex(irrelevant).supplement(q, [], None) == []
    original = piece("actual", dated)
    index = EditionIndex([original])
    assert index.supplement(query("Duración del examen"), [], None) == []
    assert index.supplement(query("¿Qué fechas están previstas?"), [], None) == []
    assert index.supplement(q, [], None) == [{**original, "retrieval_channel": "ra_N_calendar"}]


def test_period_is_distinct_from_event_year_and_does_not_establish_validity():
    q = query("Fechas de inscripción a las pruebas 2027-1")
    old = piece("anterior", "Inscripción a las pruebas el 12/03/2025.")
    current = piece("guia", "Inscripción a las pruebas el 26 de octubre de 2026.")
    labels = {"anterior": {"period": "2026-1"}, "guia": {"period": "2027/1"}}
    result = EditionIndex([old, current]).supplement(q, [], labels)
    assert result == [{**current, "retrieval_channel": "ra_N_calendar"}]


def test_dense_calendar_limits_tokenized_windows_per_passage(monkeypatch):
    q = query("Fechas del examen")
    rows = [piece("tabla", "Examen de admisión el 15 de junio de 2027. " * 100)]
    index = EditionIndex(rows)
    batches = []
    original = ra_editions._tokenize

    def observe(windows):
        batches.append(len(windows))
        return original(windows)

    monkeypatch.setattr(ra_editions, "_tokenize", observe)
    assert index.supplement(q, [])[0]["source_id"] == "tabla"
    assert batches == [8]


def test_calendar_keeps_the_first_rows_at_a_tied_cutoff(monkeypatch):
    q = query("Fecha del taller de diseño")
    text = "El taller de diseño será el 10 de junio de 2027."
    rows = [piece(str(i), text) for i in range(260)]
    index = EditionIndex(rows)
    monkeypatch.setattr(ra_editions, "_BUDGET", 2)
    assert index.supplement(q, [])[0]["source_id"] == "0"
    # La etiqueta no puede introducir una fila del otro lado del corte.
    query_period = query("Fecha del taller de diseño 2027-1")
    labels = {"2": {"period": "2027-1"}, "0": {"period": "2026-1"}}
    assert index.supplement(query_period, [], labels)[0]["source_id"] == "1"


def test_date_windows_are_bounded_and_recheck_permissions_and_periods(monkeypatch):
    rows = [piece("primero", "El taller de diseño será el 15 de junio de 2027."),
            piece("segundo", "El taller de diseño será el 16 de junio de 2027.")]
    index = EditionIndex(rows)
    q = query("Fecha del taller de diseño 2027-1")
    assert index.supplement(q, [])[0]["source_id"] == "primero"
    assert len(index._windows) == 2
    assert index.supplement({**q, "allowed_collection_ids": []}, []) == []
    labels = {"primero": {"period": "2026-1"}, "segundo": {"period": "2027-1"}}
    assert index.supplement(q, [], labels)[0]["source_id"] == "segundo"
    monkeypatch.setattr(ra_editions, "_WINDOW_ROWS", 1)
    monkeypatch.setattr(ra_editions, "_WINDOW_WORDS", 0)
    compact = EditionIndex(rows)
    assert compact.supplement(q, []) == index.supplement(q, [])
    assert compact._words == 0 and not compact._windows
