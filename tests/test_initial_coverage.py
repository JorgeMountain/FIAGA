"""Los anexos recuperados son candidatos de lectura y nunca hechos preaprobados."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_pool_drafts import engine_and_case  # noqa: F401
from test_source_service_api import (
    make_case,
    pdf_bytes,  # noqa: F401
    source_app,  # noqa: F401
    start_search,
    upload_source,
    wait_search,
)

from pqrs_claro import pool_drafts, source_service
from pqrs_claro.initial_coverage import initial_attachments, initial_coverage
from pqrs_claro.source_graph import build_source_graph
from pqrs_claro.source_search_audit import CatalogInventory

REQUEST = dict(id="p1", case_id="a", source_refs=[{"quote": "Pido el informe de movilidad rural"}])
NORM = dict(chunk_id="n", category="national_norm")


def _row(key="x", **changes):
    return {
        "id": key, "source_id": key, "document_id": key, "chunk_id": key + "-1",
        "case_id": "a", "category": "case_evidence", "title": "Informe de movilidad rural",
        "quote": "Censo de movilidad rural actualizado", "method": "native", "version": 1,
        "is_latest": True, "sha256": key, "page": 1, "line_start": 3, "line_end": 3, **changes,
    }


def test_one_read_without_displacing_originals_or_presuming_support():
    attachment = _row()
    inputs = [NORM]
    seen = []
    original = dict(status="no_matches", supports=[], missing=[{"kind": "document"}])

    def assess(request, rows):
        seen.append(rows)
        return deepcopy(original)

    graph = build_source_graph(
        lambda *_: inputs, SimpleNamespace(assess=assess), None,
        case_passages=[attachment], independent_ocr_read=False,
    )
    result = graph.invoke({"request": REQUEST, "chunks": []})["finding"]
    assert seen == [[NORM, attachment]] and inputs == [NORM]
    detail = result.pop("initial_coverage")
    assert detail == dict(candidates=2, norms=1, added_case_passages=1)
    assert result == original


@pytest.mark.parametrize("changes", [
    {"case_id": "b"}, {"case_id": None}, {"collection_id": "other"},
    {"category": "historical_response"}, {"category": "historical_attachment"},
    {"category": "historical_petition"}, {"extraction_status": "partial"},
    {"method": "ocr"}, {"needs_review": True}, {"is_latest": False}, {"sha256": ""},
    {"validity": "superseded"}, {"retrieval_metadata": {"catalog_validity": "superseded"}},
    {"retrieval_metadata": {"review_only": True}}, {"retrieval_metadata": {"row_example": True}},
    {"sheet_name": "nómina"}, {"tabular_query": True}, {"filename": "SECOP_II_1.pdf"},
    {"retrieval_channel": "secop_ii"}, {"quote": "Solo coincide el título"},
])
def test_exclusions(changes):
    assert not initial_attachments(REQUEST, [NORM], [_row(**changes)])


def test_no_reconstruction_from_inconsistent_inventory():
    ok = _row()
    old = _row("y", is_latest=False)
    stale = _row("z")
    chunks = [ok, old, dict(stale, sha256="changed"), _row("unknown")]
    assert CatalogInventory(REQUEST, [ok, old, stale], chunks).case_passages == (ok,)


def test_request_context_only_for_explicit_attachments_excluding_siblings():
    doc = dict(origin="original_petition", status="available", excerpts=[
        dict(quote="Anexo el informe de movilidad rural.\n¿Llegó a tiempo?", page=1, line_start=1)
    ])
    req = dict(REQUEST, source_refs=[dict(quote="¿Llegó a tiempo?")],
               context={"document_context": doc}, description="Informe de movilidad rural")
    assert initial_attachments(req, [], [_row()]) == [_row()]
    doc["question_ranges"] = [dict(page=1, line_start=1, line_end=1)]
    assert not initial_attachments(req, [], [_row()])
    doc["question_ranges"] = []
    doc["excerpts"][0]["quote"] = "Pregunté por el informe de movilidad rural."
    assert not initial_attachments(req, [], [_row()])


def test_capacity_repetitions_and_existing_non_norms():
    norms = [dict(NORM, chunk_id=str(i)) for i in range(24)]
    one, two = _row("a"), _row("b")
    rows = [one, dict(one, chunk_id="alt"), _row("copy", sha256="a"), two, _row("c")]
    assert initial_attachments(REQUEST, [], rows) == [one, two]
    assert initial_attachments(REQUEST, norms[:-1], rows) == [one]
    assert not initial_attachments(REQUEST, norms, rows)
    assert not initial_attachments(REQUEST, [dict(NORM, sha256="a")], [one])
    assert not initial_attachments(REQUEST, [two], rows)
    assert not initial_attachments(REQUEST, [dict(NORM, chunk_id="a-1")], [one])


@pytest.mark.parametrize("gaps, actions, route", [
    ([{"kind": "document"}], [], "document"),
    ([{"kind": "fact"}], [{"kind": "handoff"}], "fact"),
    ([], [{"kind": "notify"}], "action"),
    ([], [], None), ([{"kind": "norm"}], [], None),
])
def test_coverage_only_explains_unresolved_points(gaps, actions, route):
    f = dict(status="no_matches", supports=[], missing=gaps, actions=actions)
    before = deepcopy(f)
    result = initial_coverage([NORM], 0, f)
    assert f == before and result.get("route") == route
    visible = pool_drafts._source_result(dict(f, initial_coverage=result))
    assert ("solo recibió normas" in visible["source_summary"]) == bool(route)
    assert not visible["sources"] and visible["source_status"] == "no_matches"
    for status in ("error", "references_found", "needs_evidence"):
        assert "route" not in initial_coverage([NORM], 0, dict(f, status=status))
    assert "route" not in initial_coverage([], 0, f)


def test_scope_revocation_before_read():
    def verify():
        raise RuntimeError("revocado")

    graph = build_source_graph(lambda *_: [NORM], None, None, check_scope=verify,
                               case_passages=[_row()])
    with pytest.raises(RuntimeError, match="revocado"):
        graph.invoke({"request": REQUEST, "chunks": []})


def _hide_attachment(module, monkeypatch):
    real = module.retrieve
    build = module.build_source_graph
    maps = []

    def first(*args, **kwargs):
        return [r for r in real(*args, **kwargs) if r["category"] != "case_evidence"]

    def observe(*args, **kwargs):
        maps.append(kwargs.get("document_map"))
        return build(*args, **kwargs)

    monkeypatch.setattr(module, "retrieve", first)
    monkeypatch.setattr(module, "build_source_graph", observe)
    return maps


def test_pool_recovers_file_from_current_catalog(engine_and_case, monkeypatch):  # noqa: F811
    client, case, engine = engine_and_case
    response = upload_source(client, category="case_evidence", case_id=case["id"])
    assert response.status_code == 201
    maps = _hide_attachment(pool_drafts, monkeypatch)
    initial = engine.initial(case["id"])
    assert maps == [initial["document_map"]]
    assert maps[0]["documents"][0]["source_id"] == response.json()["id"]
    for req in initial["requests"]:
        assert req["initial_coverage"]["added_case_passages"] == 1
        assert req["sources"][0]["source_id"] == response.json()["id"]


def test_service_recovers_local_file(source_app, pdf_bytes, monkeypatch):  # noqa: F811
    app, client, _, _ = source_app
    case = make_case(client, pdf_bytes)
    response = upload_source(client, category="case_evidence", case_id=case["id"])
    assert response.status_code == 201
    maps = _hide_attachment(source_service, monkeypatch)
    start_search(client, case)
    run = wait_search(app, client, case["id"])
    assert len(run["results"]) == 2
    assert len(maps) == 2 and maps[0] is maps[1]
    assert maps[0]["case_id"] == case["id"]
    assert maps[0]["documents"][0]["source_id"] == response.json()["id"]
    for f in run["results"]:
        assert f["initial_coverage"]["added_case_passages"] == 1
        assert f["supports"][0]["source_id"] == response.json()["id"]


@pytest.mark.parametrize("prefix", ["Oficio 123", "Contrato CO1.PCCNTR.7654321"])
def test_numbered_requests_use_the_existing_identity_path(prefix):
    req = dict(REQUEST, source_refs=[dict(quote=f"{prefix} sobre movilidad rural")])
    assert not initial_attachments(req, [], [_row()])


@pytest.mark.parametrize("cue", ["No adjunto", "Falta el anexo", "Solicito acceso al anexo"])
def test_mentioned_attachment_is_not_necessarily_provided(cue):
    doc = dict(origin="original_petition", status="available", excerpts=[
        dict(quote=f"{cue} de movilidad rural.", page=1, line_start=1)
    ])
    req = dict(REQUEST, source_refs=[], context={"document_context": doc})
    assert not initial_attachments(req, [], [_row()])
