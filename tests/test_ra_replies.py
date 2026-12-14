"""La contestación histórica conserva su cita y su categoría, incluso bajo repetición."""

from copy import deepcopy

import pytest

from pqrs_claro.ra_references import ReferenceIndex
from pqrs_claro.source_search import SearchSession, authorized_rows, retrieve

_TEXT = ("Entregar íntegra y completamente los anexos del acta 14 "
         "del Consejo de Facultad relacionados con el estudiante.")
_REPLY = "Los anexos del acta 14 se conservan en el archivo físico del Consejo de Facultad."
_REQUEST = {
    "case_id": "nuevo", "allowed_collection_ids": ["historia"], "id": "P1",
    "title": "Anexos del acta 14", "description": _TEXT,
}


def passage(page, quote, *, start=1, source="respuesta", **changes):
    end = start + len(quote.splitlines()) - 1
    return {
        "source_id": source, "document_id": source, "version": 1,
        "title": "Respuesta del archivo académico", "filename": "archivo.pdf",
        "chunk_id": f"{source}:{page}:{start}:{end}", "page": page,
        "line_start": start, "line_end": end, "category": "historical_response",
        "collection_id": "historia", "case_id": None, "quote": quote,
        "validity": "unknown", "needs_review": True, **changes,
    }


def copies(text=_TEXT, n=24):
    return [
        passage(1, text, source=f"cadena-{i}", title=f"Correo trámite {i}",
                category="historical_attachment", retrieval_channel="ra_H")
        for i in range(n)
    ]


def sequence(reply=_REPLY):
    return [
        passage(1, "PETICIONES\n" + _TEXT),
        passage(2, "Damos respuesta a su solicitud:\nPrimero."),
        passage(3, reply),
    ]


def test_real_route_recovers_answer_behind_47_copies_without_changing_the_first_eight():
    group = sequence()
    rows = authorized_rows([*copies(n=47), *group], "nuevo", ["historia"], None)
    before = deepcopy(rows)
    session = SearchSession(rows, [_REQUEST], None)
    ranked = session.find(_REQUEST)
    assert not any(row["chunk_id"] == group[-1]["chunk_id"] for row in ranked)
    selected = retrieve(_REQUEST, rows, index=session)
    assert selected[:8] == ranked[:8]
    assert selected[-1] == {**group[-1], "retrieval_channel": "ra_H_answer"}
    assert len({row["chunk_id"] for row in selected}) == len(selected) == 24
    assert retrieve(_REQUEST, rows, 8, index=session) == ranked[:8]
    assert session.compiled.references.supplement(_REQUEST, selected) == selected
    assert rows == before


@pytest.mark.parametrize(("heading", "boundary"), [
    ("SOLICITUD:", "Respondemos a su solicitud."),
    ("PREGUNTA", "RESPUESTA:"),
    ("Petición", "Contestación a la petición:"),
])
def test_single_canonical_passage_preserves_both_parts_and_newlines(heading, boundary):
    text = "Solicito copia del Oficio 0138-2025."
    q = {**_REQUEST, "title": "Copia del oficio", "description": text}
    quote = f"{heading}\r\n{text}\r\n{boundary}\r\nEl Oficio 0138-2025 se encuentra en archivo."
    target = passage(4, quote)
    rows = authorized_rows([*copies(text, n=47), target], "nuevo", ["historia"], None)
    session = SearchSession(rows, [q], None)
    assert all(r["chunk_id"] != target["chunk_id"] for r in session.find(q))
    result = retrieve(q, rows, index=session)
    assert result[-1] == {**target, "retrieval_channel": "ra_H_answer"}


@pytest.mark.parametrize("overlap", [0, 1, 2])
def test_overlapping_page_requires_literal_overlap_and_keeps_only_original_answer(overlap):
    lines = ["PETICIONES", _TEXT, "En respuesta a su petición:"]
    left = passage(2, "\n".join(lines))
    right = passage(2, "\n".join([*lines[3-overlap:], _REPLY]), start=4-overlap)
    result = ReferenceIndex([left, right]).supplement(_REQUEST, copies())
    assert result[-1] == {**right, "retrieval_channel": "ra_H_answer"}
    if overlap:
        wrong = {**right, "quote": right["quote"].replace("su petición", "la convocatoria")}
        assert ReferenceIndex([left, wrong]).supplement(_REQUEST, copies()) == copies()


@pytest.mark.parametrize("reply", [
    _TEXT, "Los anexos del acta 140 se conservan en archivo.",
    "Los anexos del acta 14 de 2018 se conservan en archivo.",
    "¿El acta 14 se conserva en el archivo?", "Acta 14.",
    "Solicito se indique si el acta 14 está en el archivo.",
    "La copia del acta 14 se solicita nuevamente.", "Entregue el acta 14 que está en el archivo.",
    "Se requiere el acta 14 que se conserva en el archivo.",
    "El contrato 14 se conserva en archivo.",
])
def test_no_new_petition_wrong_document_or_bare_mention(reply):
    assert ReferenceIndex(sequence(reply)).supplement(_REQUEST, copies()) == copies()


@pytest.mark.parametrize(("position", "changes"), [
    (0, {"quote": "PETICIONES\nSolicito otros anexos del acta 14."}),
    (0, {"source_id": "otro"}), (0, {"document_id": "otro"}),
    (1, {"quote": "El oficio anterior ofreció una respuesta a su solicitud."}),
    (1, {"collection_id": "privada"}), (1, {"version": 2}),
    (1, {"sha256": "otro"}), (1, {"page": 7}), (1, {"validity": "superseded"}),
    (2, {"case_id": "otro"}), (2, {"category": "historical_petition"}),
    (2, {"is_latest": False}), (2, {"extraction_status": "pending"}),
])
def test_every_part_must_be_authorized_and_from_one_contiguous_version(position, changes):
    group = sequence()
    group[position].update(changes)
    assert ReferenceIndex(group).supplement(_REQUEST, copies()) == copies()


def test_no_removal_of_protected_or_non_redundant_rows():
    index = ReferenceIndex(sequence())
    ranked = copies()
    for row in ranked[8:]:
        row["quote"] = "Otro documento que menciona el acta 14."
    for i, route in enumerate(["ra_H_reference", "ra_H_calendar", "ra_H_requirement"], 21):
        ranked[i] = {**copies()[i], "retrieval_channel": route}
    assert index.supplement(_REQUEST, ranked) == ranked
    ranked[19] = copies()[19]
    result = index.supplement(_REQUEST, ranked)
    assert result[:19] == ranked[:19] and result[20:] == ranked[20:]
    assert result[19]["retrieval_channel"] == "ra_H_answer"
    single = copies(n=1)
    assert index.supplement(_REQUEST, single) == single
    same_doc = [{**r, "document_id": "repetido"} for r in copies()]
    assert index.supplement(_REQUEST, same_doc) == same_doc


def test_alternating_collections_rechecks_every_passage_and_permissions():
    restricted = [{**r, "collection_id": "otra"} for r in sequence()]
    index = ReferenceIndex(restricted)
    q = {**_REQUEST, "allowed_collection_ids": ["historia", "otra"]}
    assert index.supplement(q, copies())[-1]["retrieval_channel"] == "ra_H_answer"
    assert index.supplement(_REQUEST, copies()) == copies()
    restricted[1]["version"] = 2
    assert index.supplement(q, copies()) == copies()
