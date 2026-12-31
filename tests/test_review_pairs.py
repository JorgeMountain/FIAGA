"""Citas emparejadas para revisión. Todas las fuentes y lecturas son ficticias."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_source_analysis import chunk, request

from pqrs_claro import source_graph
from pqrs_claro.review_pairs import iter_review_pairs, preserve_review_pairs, reader_pairs
from pqrs_claro.source_assessment import OpenAISourceAssessor

QUERY = request(description="Envíen los anexos del Acta 87 de 2020.")
META = dict(is_latest=True, sha256="b" * 64, location_kind="page")
OFFER = chunk("first", **META, page=3, line_start=17, line_end=20,
              quote="Encabezado.\r\nPonemos a su disposición copia del Acta No. 87 de 2020\r\n"
                    "con sus documentos soporte.\r\nOtro asunto.")
COST = chunk("second", **META, page=7, line_start=8, line_end=8,
             quote="Los anexos del Acta 87 de 2020 están en el archivo físico y requieren pago.")


def finding(*chunks):
    doc = {k: OFFER[k] for k in ("source_id", "document_id", "version", "category", "sha256")}
    return dict(request_id=QUERY["id"], status="needs_evidence", supports=[OFFER],
                candidate_documents=[dict(doc, chunks=list(chunks))], warnings=[])


def test_reader_only_gets_authorized_aliases_and_relative_lines():
    observed = {}

    class StopHere(Exception):
        pass

    def capture(**kwargs):
        observed.update(json.loads(kwargs["input"]))
        raise StopHere

    assessor = OpenAISourceAssessor("test-not-real", "test-model")
    assessor.client = SimpleNamespace(responses=SimpleNamespace(parse=capture))
    with pytest.raises(StopHere):
        assessor.assess(QUERY, [COST, OFFER])
    (offer, cost), = observed["review_pairs"]
    rows = {v["chunk_id"]: v["numbered_lines"] for v in observed["candidates"]}
    assert set(rows) == {"C1", "C2"}
    assert (offer["line_start"], offer["line_end"]) == (2, 3)
    assert rows[offer["chunk_id"]][1][1].startswith("Ponemos")
    assert (cost["line_start"], cost["line_end"]) == (1, 1)
    assert rows[cost["chunk_id"]] == [[1, COST["quote"]]]


def test_retained_reading_keeps_both_locations_without_promoting_the_second(monkeypatch):
    original = finding(OFFER)
    calls = []

    def read(req, rows):
        calls.append(rows)
        if len(calls) == 1:
            return original
        return dict(status="no_matches", supports=[], request_id=req["id"])

    monkeypatch.setattr(source_graph, "followup_query", lambda *a, **kw: "otra búsqueda")
    graph = source_graph.build_source_graph(
        lambda *_: [OFFER], SimpleNamespace(assess=read), None,
        independent_ocr_read=False, followup=lambda *_: [COST],
    )
    result = graph.invoke({"request": QUERY, "chunks": []})["finding"]
    assert calls == [[OFFER], [OFFER, COST]]
    assert original == finding(OFFER)
    assert result["second_search"]["status"] == "retained"
    assert result["supports"] == [OFFER]
    assert "sufficiency" not in result and "citation_locations" not in result
    assert "quote" not in result["review_pairs"][0][0]
    assert len(result["candidate_documents"][0]["chunks"]) == 2
    (offer, cost), = iter_review_pairs(QUERY, json.loads(json.dumps(result)))
    assert (offer["page"], offer["line_start"], offer["line_end"]) == (3, 18, 19)
    assert offer["quote"] == "".join(OFFER["quote"].splitlines(True)[1:3])
    assert cost["quote"] == COST["quote"]
    assert preserve_review_pairs(QUERY, result, calls * 2) == result


@pytest.mark.parametrize("change", [
    {"case_id": "elsewhere"}, {"collection_id": "unknown"}, {"is_latest": False},
    {"method": "ocr"}, {"needs_review": True}, {"validity": "superseded"},
    {"category": "historical_attachment"}, {"sha256": "d" * 64}, {"version": 2},
    {"origin_selection": "candidate"}, {"retrieval_channel": "secop_ii"}, {"lane": "tabular"},
    {"source_id": "another"}, {"document_id": "other"}, {"extraction_revision": 2},
    {"line_end": 12}, {"page": None}, {"retrieval_metadata": {"partial_extract": True}},
    {"retrieval_metadata": {"review_only": True}}, {"extraction_status": "partial"},
    {"quote": COST["quote"].replace("87", "887")}, {"quote": COST["quote"].replace("2020", "2021")},
    {"quote": COST["quote"].replace("requieren", "no requieren")},
    {"quote": COST["quote"].replace("Acta", "Resolución")},
    {"quote": COST["quote"].replace("pago", "otra revisión")},
    {"quote": "Acta 87 de 2020. Para los anexos de otro archivo físico se debe efectuar el pago."},
])
def test_no_pair_from_mismatched_or_unauthorized_material(change):
    other = dict(COST, **change)
    source = finding(OFFER)
    assert not reader_pairs(QUERY, {"A": OFFER, "B": other})
    assert preserve_review_pairs(QUERY, source, [[OFFER, other]]) is source


def test_revalidate_scope_version_and_text_without_trusting_saved_pairs():
    req = dict(QUERY, allowed_collection_ids=["own"])
    a, b = (dict(x, collection_id="own") for x in [OFFER, COST])
    source = dict(finding(a, b), supports=[a])
    result = preserve_review_pairs(req, source, [[a, b]])
    assert len(list(iter_review_pairs(req, result))) == 1
    assert not list(iter_review_pairs(QUERY, result))
    assert not list(iter_review_pairs(dict(req, id="another"), result))
    assert not list(iter_review_pairs(dict(req, description="Copias del Acta 99"), result))
    assert not list(iter_review_pairs(req, dict(result, supports=[])))
    for changes in (dict(page=2), dict(quote=b["quote"].replace("están", "reposan"))):
        stale = deepcopy(result)
        stale["candidate_documents"][0]["chunks"][1].update(changes)
        assert not list(iter_review_pairs(req, stale))
    stale = deepcopy(result)
    stale["supports"][0]["version"] = 9
    assert not list(iter_review_pairs(req, stale))
    stale = deepcopy(result)
    stale["supports"][0].pop("collection_id")
    assert not list(iter_review_pairs(req, stale))


def test_no_extra_candidates_beyond_review_capacity_or_with_conflicting_text():
    duplicate = dict(COST, quote="Una respuesta distinta.")
    for source in (finding(OFFER, duplicate),
                   finding(OFFER, *(chunk(str(i)) for i in range(31)))):
        assert preserve_review_pairs(QUERY, source, [[OFFER, COST]]) is source
