"""Ampliación local por identidad y por localizadores del propio escrito."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from pqrs_claro.administrative_search import administrative_probe
from pqrs_claro.directed_search import local_probe
from pqrs_claro.initial_coverage import initial_candidates
from pqrs_claro.source_graph import build_source_graph


def _request(quote="Entregar el Acta 781 de 2019"):
    return dict(id="q", case_id="case", allowed_collection_ids=["group"],
                source_refs=[dict(quote=quote)])


def _row(key, text="Acta 781 de 2019", **changes):
    item = dict(chunk_id=key, source_id=key, version=1, sha256="sha-" + key,
                category="case_evidence", case_id="case", is_latest=True,
                quote=text, page=1, line_start=1, line_end=len(text.splitlines()),
                method="native", needs_review=False)
    return {**item, **changes}


def _gap():
    return dict(status="no_matches", supports=[], missing=[
        dict(stage="evidence", reason_code="search_incomplete", description="Cotejar original")
    ])


def _map(kind="acta", reference="781"):
    loc = dict(source_id="z", kind=kind, reference=reference, page=1, line_start=2, line_end=2)
    return dict(case_id="case", requests=[dict(request_id="q", locations=[loc])],
                documents=[dict(source_id="z", status="readable")])


def _full():
    rows = [_row(f"s{i}", f"Norma {i}\nDetalle {i}", category="institutional_norm")
            for i in range(23)]
    return [*rows, dict(rows[0], chunk_id="tail", line_start=2, quote="Detalle 0")]


def test_full_slot_requires_text_in_another_passage_of_same_original_and_page():
    source = _row("z", "Acta 782\nActa 781 del Consejo")
    rows = _full()
    saved = deepcopy(rows)
    result, added = initial_candidates(_request(), rows, [source], _map())
    assert result == [*saved[:-1], source] and added == 1
    assert rows == saved
    assert initial_candidates(_request(), rows, [source], _map(), protected={"tail"}) == (rows, 0)
    for change in (dict(source_id="new"), dict(sha256="other"), dict(page=9), dict(version=2),
                   dict(line_end=4), dict(quote="Un dato único"), dict(category="case_evidence"),
                   dict(retrieval_metadata=dict(direct_norm_match=True)), dict(needs_review=True)):
        keep = [*rows[:-1], dict(rows[-1], **change)]
        assert initial_candidates(_request(), keep, [source], _map()) == (keep, 0)


def test_map_cannot_supply_identity_replace_a_date_or_jump_to_a_neighboring_line():
    for text in ("Acta 782\nActa 783", "Acta 781\nActa 782", "Acta 782\nActa 781 de 2021",
                 "Registro\nActa 781 (2014)", "Acta 782\nActa 781 del 14/02/2014",
                 "Registro\nActa 781 14-02-2014", "Registro\nActa 781 de 2014-10-05",
                 "Acta 782\nActa 781 o Acta 783", "Acta 782\nActa 781\nActa 781 de 2020"):
        assert initial_candidates(_request(), [], [_row("z", text)], _map()) == ([], 0)
    for value in (dict(case_id="another"), dict(documents=[]),
                  dict(documents=[dict(source_id="z", status="review")])):
        assert initial_candidates(_request(), [], [_row("z")], dict(_map(), **value)) == ([], 0)


@pytest.mark.parametrize("topic", ["historia académica", "plan de estudios"])
def test_brief_topic_keeps_existing_supplement_only_in_vacant_slots(topic):
    request = _request("Solicito copia de mi " + topic)
    row = _row("z", "Registro\n" + topic + " de la persona solicitante")
    view = _map("tema", topic)
    assert initial_candidates(request, [], [row], view) == ([row], 1)
    full = _full()
    assert initial_candidates(request, full, [row], view) == (full, 0)


def test_topic_requires_verified_request_location_and_two_other_words():
    topic = "historia académica"
    request = _request("Historia académica con calificaciones de matrícula")
    row = _row("z", "Ficha\nHistoria académica con calificaciones de matrícula")
    view = _map("tema", topic)
    assert initial_candidates(request, [], [row], view) == ([row], 1)
    existing = [_row("other", "Otro fragmento")]
    assert initial_candidates(request, existing, [row], None) == (existing, 0)
    assert initial_candidates(_request(topic), existing, [row], view) == (existing, 0)
    assert initial_candidates(request, [], [dict(row, source_id="new")], view) == ([], 0)
    assert initial_candidates(dict(request, id="other"), existing, [row], view) == (existing, 0)
    view["requests"][0]["locations"][0].update(line_start=1, line_end=1)
    assert initial_candidates(request, [], [row], view) == ([], 0)


@pytest.mark.parametrize("phrase,matching,other", [
    ("Convocatoria 03\u00ad4022", "convocatoria 03-4022", "convocatoria 034022"),
    ("Oficio 123456-0021-2022", "123456–0021–2022", "123456-21-2022"),
    ("Resolución rectoral 814 de 2020", "Resolución Rectoral 814 de 2020",
     "Resolución Decanal 814 de 2020"),
    ("Acta 89 de 2019", "Acta N.º 89 del 4 de junio de 2019", "Acta 89 de 2021"),
    ("Anexo 2", "Anexo 2", "Anexo 20"),
])
def test_administrative_anchor_is_whole_and_typed(phrase, matching, other):
    request = _request(phrase)
    probe, reason = local_probe(request, _gap())
    assert reason == "local_literal"
    row = _row("a", matching)
    assert probe.select(request, [_row("b", other), row, row], [], set()) == [row]


def test_only_original_text_can_start_a_local_search():
    request = dict(_request("Aclarar el registro"), description="Acta 781 de 2019",
                   context=dict(ancestors=[_request()]))
    gap = _gap()
    gap["missing"][0]["description"] = "Consultar Acta 781 de 2019"
    assert local_probe(request, gap)[0] is None
    assert local_probe(_request(), gap, {"matrix": True})[0] is None
    assert administrative_probe(dict(_request(), source_refs=[dict(
        quote="Acta 781 de 2019", needs_review=True)])) is None
    gap["missing"][0]["basis"] = "metadata_only"
    assert local_probe(_request(), gap)[0] is None


def test_historical_requires_authorized_group_and_an_exact_date():
    probe = administrative_probe(_request())
    valid = _row("past", category="historical_attachment", case_id=None, collection_id="group")
    rows = [dict(valid, chunk_id="v" + str(i), **change) for i, change in enumerate([
        dict(category="historical_petition"), dict(collection_id=None), dict(collection_id="bad"),
        dict(case_id="another"), dict(quote="Acta 781"), dict(quote="Acta 781 de 2018"),
        dict(extraction_status="partial"), dict(needs_review=True), dict(method="ocr"),
        dict(is_latest=False), dict(validity="superseded"), dict(retrieval_channel="secop_ii"),
        dict(retrieval_metadata={"review_only": True}), dict(line_end=0),
        dict(quote="Acta 781 de 2019 y acta 128 de 2019"),
    ])]
    assert probe.select(_request(), rows, [], set()) == []
    assert probe.select(_request(), [valid], [], set()) == [valid]
    assert probe.select(_request(), [valid], [], {"past"}) == []


def test_local_graph_uses_originals_after_field_controls_and_preserves_previous_citations():
    row = _row("z", "Texto\nActa 781 del Consejo")
    old = _row("kept", "Registro anterior")
    first = {**_gap(), "status": "needs_evidence", "supports": [old]}
    calls = []

    def read(req, rows):
        assert "document_map" not in req
        calls.append(rows)
        return first if len(calls) == 1 else dict(status="references_found", supports=[row])

    seen = []
    graph = build_source_graph(
        lambda *_: [old, *_full()[:-1]], SimpleNamespace(assess=read), None,
        independent_ocr_read=False,
        local_followup=lambda req, query: seen.append(query) or [],
        followup=lambda *_: pytest.fail("No se consulta una fuente externa"),
        field_filter=lambda req, context, rows: rows, case_passages=[row],
        document_map=_map(),
    )
    # El lector alternativo descarta una cita. El control debe conservar la primera lectura.
    output = graph.invoke(dict(request=_request(), chunks=[]))
    assert output["finding"]["supports"] == [old]
    assert output["finding"]["second_search"]["status"] == "retained"
    assert len(calls) == 2 and row not in calls[0] and calls[1][:2] == [old, row]
    assert seen == ["acta 781 2019"]


def test_theme_search_only_reads_inventory_and_respects_field_filter():
    request = _request("Historia académica con calificaciones de matrícula")
    row = _row("z", "Ficha\nHistoria académica con calificaciones de matrícula")
    filtered = []
    calls = []

    def check(_req, _context, rows):
        filtered.extend(rows)
        return []

    graph = build_source_graph(
        lambda *_: [*_full()[:-1], _row("other", "Otro registro")],
        SimpleNamespace(assess=lambda req, rows: calls.append(rows) or _gap()), None,
        independent_ocr_read=False, case_passages=[row], document_map=_map("tema", "historia"),
        local_followup=lambda *_: pytest.fail("No se necesita el índice para el tema"),
        field_filter=check,
    )
    finding = graph.invoke(dict(request=request, chunks=[]))["finding"]
    assert filtered == [row] and len(calls) == 1
    assert finding["second_search"]["rounds"][0]["inventory_only"]
    assert finding["directed_search"]["stop"] == "no_new_candidates"


def test_verified_reply_header_prioritizes_original_over_listing_and_mention():
    request = _request("Historia académica con calificaciones de matrícula")
    view = _map("tema", "historia académica")
    loc = view["requests"][0]["locations"][0]
    view["documents"] = [dict(source_id=sid, status="readable") for sid in ("a", "b", "c")]
    view["requests"][0]["locations"] = [dict(loc, source_id=sid, page=2)
                                        for sid in ("a", "b", "c")]
    text = "Historia académica con calificaciones de matrícula"
    listing = _row("a", "Índice\nAnexo 4. " + text, page=2)
    mention = _row("b", "Mi petición\n" + text, page=2)
    reply = _row("c", "Informe\n" + text, page=2)
    header = _row("header", "123456-0081-2023\nAsunto: Respuesta a su comunicación",
                  source_id="c", sha256=reply["sha256"])
    probe = administrative_probe(request, view)
    rows = [listing, mention, reply]
    assert probe.select(request, [*rows, header], [], set()) == [reply, mention]
    for check in (dict(needs_review=True), dict(sha256="other"), dict(page=3)):
        assert probe.select(request, [*rows, dict(header, **check)], [], set()) == [mention, reply]
