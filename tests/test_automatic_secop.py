"""Integración sin red de la búsqueda automática con los expedientes de FIAGA."""

import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_draft_service_api import FakeDraftEngine
from test_external_connectors import _SAMPLE_SECOP_ROW, _petition_pdf, _SecopTestIdentifier

from pqrs_claro.app import create_app
from pqrs_claro.config import Settings
from pqrs_claro.directed_search import followup_query, supplement
from pqrs_claro.external_connectors import NIT_FILTER, SecopIIConnector
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.ra_parallel import ParallelSearch
from pqrs_claro.secop_preparation import AutomaticSecop, criteria
from pqrs_claro.source_graph import build_source_graph
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.source_search import SearchSession, UnifiedSearchSession, retrieve

CID = "CO1.PCCNTR.5104655"


def req(text, rid="P1"):
    return dict(id=rid, title="", description=text, case_id="case", allowed_collection_ids=[])


@pytest.mark.parametrize(
    "text",
    [
        "Reglas generales de contratación pública y reglamento.",
        "¿Qué es SECOP II?",
        "Revisar el pedido SAP 4500134128 del proyecto ASCON25-734.",
        "Fecha del convenio exclusivamente privado 178-2026.",
        "Valor del contrato de SECOP I.",
        "Norma de admisiones y requisitos de matrícula.",
    ],
)
def test_no_need(text):
    assert criteria(req(text)) == []


def test_only_minimal_contractual_terms():
    sensitive = "Mi correo es nombre@correo.co y cédula 123456789, celular 3001234567."
    text = "Consultar en SECOP II el contrato de interventoría UPME de 2024. " + sensitive
    ((query, _, _),) = criteria(req(text))
    assert set(query.split()) == {"interventoria", "upme", "2024"}
    assert criteria(req("Consultar en SECOP II. " + sensitive))[0][0] == ""
    assert criteria(req("Verificar en SECOP II el convenio 123-2024."))[0][0] == "123-2024"


def test_shared_id_distinct_requests_and_ambiguous_links(tmp_path):
    library = SourceLibrary(tmp_path, PDFExtractor())
    sends = []

    def fake_get(url, *, params, headers, timeout):
        sends.append(params["id_contrato"])
        row = {**_SAMPLE_SECOP_ROW, "id_contrato": sends[-1]}
        return SimpleNamespace(status_code=200, json=lambda: [row])

    a, b = req(CID), req(CID, "P2")
    c = req("Fecha del pedido 4500134128.", "P3")
    secop = AutomaticSecop(library, SecopIIConnector(http_get=fake_get), "case", [a, b, c])
    try:
        first, second = [secop.enrich(r, []) for r in (a, b)]
        assert first == second and first[0]["case_id"] == "case"
        assert sends == [CID]
        assert library.list("case") == []
        assert len(secop.staged) == 1
        ambiguous = [{"quote": f"4500134128 {CID} CO1.PCCNTR.6528601"}]
        assert secop.enrich(c, ambiguous) == ambiguous
        outcome = secop.annotate(c, {})
        assert {r["status"] for r in outcome["secop_lookups"]} == {"ambiguous"}
        assert outcome["missing"]
        assert len(secop.staged) == 1
        library.store_batch(secop.staged)
        assert len(library.list("case")) == 1
    finally:
        secop.close()


class Assessor:
    def assess(self, request, candidates):
        chosen = [dict(c, reason="Coincidencia.", role="fact") for c in candidates[:1]]
        return dict(
            request_id=request["id"],
            summary="Evaluación de prueba",
            status="references_found" if chosen else "no_matches",
            supports=chosen,
            warnings=[],
            missing=[],
        )


def test_only_id_then_reopen_recalculate_and_outage(tmp_path):
    calls = []
    state = dict(row=dict(_SAMPLE_SECOP_ROW))

    def fake_get(url, *, params, headers, timeout):
        calls.append(params)
        return SimpleNamespace(status_code=200, json=lambda: [state["row"]] if state["row"] else [])

    app = create_app(
        Settings(data_dir=tmp_path, api_key="", draft_with_advisory_checks=True),
        identifier=_SecopTestIdentifier(),
        extractor=PDFExtractor(),
        source_assessor=Assessor(),
        draft_engine=FakeDraftEngine(),
        external_connectors={"secop_ii": SecopIIConnector(http_get=fake_get)},
    )
    with TestClient(app) as client:
        cid = client.post(
            "/api/cases", files={"file": ("peticion.pdf", _petition_pdf(), "application/pdf")}
        ).json()["id"]
        app.state.service.run(cid)
        path = f"/api/cases/{cid}"
        cur = client.get(path).json()
        cur = client.post(path + "/confirm", json={"version": cur["version"]}).json()

        def prepare():
            r = client.post(path + "/preparation", json={"version": cur["version"]})
            assert r.status_code == 202, r.text
            deadline = time.monotonic() + 30
            while cid in app.state.preparation.active and time.monotonic() < deadline:
                time.sleep(0.1)
            return client.get(path + "/preparation").json()

        assert not app.state.library.list(cid)
        assert app.state.sources.get(cid)["secop_eligible"]
        job = prepare()
        assert job["status"] == "ready", job
        assert job["draft_ms"] >= job["first_local_ms"] >= 0
        first = app.state.sources.get(cid)
        assert not first["stale"]
        support = first["results"][0]["supports"][0]
        assert CID in support["title"]
        review = client.get(path + "/review").json()
        assert support["chunk_id"] in review["requests"][0]["paragraphs"][0]["cited_chunk_ids"]
        assert len(calls) == 1
        assert prepare()["status"] == "ready"
        second = app.state.sources.get(cid)
        assert len(calls) == 2 and len(app.state.library.list(cid)) == 1
        assert second["results"][0]["secop_lookups"][0]["duplicate"]
        assert (
            client.get(path + "/review").json()["requests"][0]["revision"]
            == (review["requests"][0]["revision"])
        )
        state["row"] = {**_SAMPLE_SECOP_ROW, "estado_contrato": "Liquidado"}
        assert prepare()["status"] == "ready"
        assert len(calls) == 3
        assert len(app.state.library.list(cid)) == 2
        assert app.state.sources.get(cid)["results"][0]["supports"][0]["version"] == 2
        revised = app.state.sources.get(cid)["results"][0]["supports"][0]["chunk_id"]
        row = client.get(path + "/review").json()["requests"][0]
        assert revised in row["paragraphs"][0]["cited_chunk_ids"]
        row["paragraphs"][0]["text"] = "Análisis de la persona revisora."
        saved = client.put(
            path + "/review/requests/P1",
            json={
                "edited_by": "Revisora",
                "revision": row["revision"],
                "paragraphs": row["paragraphs"],
                "pending_resolutions": [],
            },
        )
        assert saved.status_code == 200, saved.text
        state["row"] = {**_SAMPLE_SECOP_ROW, "estado_contrato": "Terminado"}
        assert prepare()["status"] == "waiting_review"
        protected = client.get(path + "/review").json()["requests"][0]
        assert protected["paragraphs"] == row["paragraphs"]
        state["row"] = None
        assert prepare()["status"] == "waiting_review"
        last = app.state.sources.get(cid)["results"][0]
        assert len(calls) == 5
        assert last["secop_lookups"][0]["status"] == "not_found"
        assert not last["supports"] and last["missing"]


def test_followup_uses_separate_query_and_keeps_valid_citations():
    request = req("Valor final del proyecto ASCON25-734")
    original = dict(chunk_id="a", quote="ASCON25-734 contrato 123-2025")
    extra = dict(chunk_id="b", quote="Adición del contrato 123-2025")
    first = dict(
        status="needs_evidence",
        supports=[original],
        missing=[dict(description="Falta la adición del valor.")],
    )
    query = followup_query(request, first)
    assert "adicion" in query and "123-2025" in query
    calls = []

    def locate(actual, specific=None):
        assert actual == request
        calls.append(specific)
        return [extra] if specific else [original]

    def read(actual, candidates):
        assert actual == request
        return dict(status="references_found", supports=candidates)

    with (
        ThreadPoolExecutor(2) as executor,
        ParallelSearch(executor, [request], locate, generation="v1") as batch,
    ):
        candidates = batch.get(request)
        result = supplement(request, first, candidates, query, batch.followup, read, None)
        assert result["supports"] == [original, extra]
        assert result["second_search"]["added_supports"] == 1
        second = supplement(
            request,
            first,
            candidates,
            query,
            batch.followup,
            lambda *_: {"supports": [extra]},
            None,
        )
        assert second["supports"] == [original]
        assert calls == [None, query]
        with pytest.raises(ValueError):
            batch.followup({**request, "case_id": "wrong"}, query)
    assert not followup_query(request, dict(first, supports=[]))
    assert not followup_query(request, dict(first, missing=[]))


def test_directed_query_validates_original_request_in_both_engines():
    request = req("¿Cuándo vence el contrato 123-2025?")
    for index in (SearchSession([], [request], None), UnifiedSearchSession([], [request], None)):
        with pytest.raises(ValueError):
            retrieve(
                {**request, "description": "otra"},
                index.rows,
                index=index,
                semantic=index.semantic,
                followup="prórroga",
            )


def test_references_parent_and_two_contracts():
    child = req("¿Cuál es su plazo?", "P2")
    child["context"] = {"ancestors": [req(f"Convenio {CID}")]}
    assert criteria(child)[0][0] == CID
    child["context"]["ancestors"].append(req("Otro convenio CO1.PCCNTR.4555555"))
    assert criteria(child) == []
    mixed = req(f"Verificar en SECOP II el contrato {CID} y el contrato 123-2024.")
    assert [row[0] for row in criteria(mixed)] == [CID, "123-2024"]
    assert criteria(req("Consultar SECOP II. Mi celular es 4500134128."))[0][0] == ""


def test_second_round_discovers_secop_without_crossing_contracts(tmp_path):
    request = req("¿Cuánto vale el pedido 4500134128 del proyecto ASCON25-734?")
    first = dict(
        status="needs_evidence",
        request_id="P1",
        supports=[
            {
                "chunk_id": "a",
                "source_id": "source",
                "quote": "Pedido 4500134128, contrato 123-2024",
            }
        ],
        missing=[{"description": "Falta el otrosí de adición"}],
    )
    sends = []

    def fake(url, *, params, **kwargs):
        sends.append(params.get("id_contrato"))
        return SimpleNamespace(status_code=200, json=lambda: [_SAMPLE_SECOP_ROW])

    secop = AutomaticSecop(
        SourceLibrary(tmp_path, PDFExtractor()), SecopIIConnector(http_get=fake), "case", [request]
    )
    try:
        unrelated = {"quote": "ASCON25-734 4500134199 CO1.PCCNTR.6543210"}
        secop.discover(request, [unrelated])
        assert not secop.pending()
        query = followup_query(request, first)
        assert "123-2024" in query
        extra = {
            "chunk_id": "b",
            "source_id": "other",
            "quote": f"Contrato 123-2024. Otrosí del {CID}",
        }
        secop.discover(request, [extra], query)
        enriched = secop.enrich(request, [extra])
        assert [s["quote"] for s in enriched if CID in s["quote"]]
        outcome = secop.annotate(request, {"supports": enriched})
        assert sends == [CID] and outcome["secop_lookups"][0]["status"] == "verified"
        assert not outcome.get("secop_pending")
    finally:
        secop.close()


def test_no_match_in_private_contract_or_adjacent_excel_rows(tmp_path):
    requests = [req("Contrato privado 123-2024"), req("Pedido SAP 4500134128", "P2")]
    secop = AutomaticSecop(SourceLibrary(tmp_path, PDFExtractor()), None, "case", requests)
    try:
        secop.discover(requests[0], [{"quote": f"Contrato 123-2024 {CID}"}])
        secop.discover(
            requests[1],
            [{"quote": f"4500134128\n{CID}", "retrieval_metadata": {"lane": "tabular"}}],
        )
        assert not secop.pending()
    finally:
        secop.close()


def test_service_failure_and_missing_terms_are_not_verifications(tmp_path):
    a = req("Solicito consultar SECOP II.")
    b = req("Objeto del convenio " + CID, "P2")
    secop = AutomaticSecop(SourceLibrary(tmp_path, PDFExtractor()), None, "case", [a, b])
    try:
        for request, expected in [(a, "missing_criteria"), (b, "unavailable")]:
            assert not secop.enrich(request, [])
            result = secop.annotate(request, {"supports": []})
            assert result["secop_pending"] and result["missing"]
            assert not result["secop_lookups"][0]["attempted"]
            assert result["secop_lookups"][0]["status"] == expected
        assert not secop.staged
    finally:
        secop.close()


def test_second_read_withdraws_only_ambiguous_provisional_support(tmp_path):
    request = req("Indicar el estado del pedido 4500134128.")

    def fake_get(url, *, params, **kwargs):
        row = {**_SAMPLE_SECOP_ROW, "id_contrato": params["id_contrato"]}
        return SimpleNamespace(status_code=200, json=lambda: [row])

    secop = AutomaticSecop(
        SourceLibrary(tmp_path, PDFExtractor()),
        SecopIIConnector(http_get=fake_get),
        "case",
        [request],
    )
    try:
        local = {"quote": f"Pedido 4500134128 {CID}", "source_id": "local"}
        rows = secop.enrich(request, [local])
        sid = rows[0]["source_id"]
        assert len(secop.staged) == 1 and sid != "local"
        second = {"quote": "Pedido 4500134128 CO1.PCCNTR.6528601"}
        assert secop.enrich(request, [second]) == [second]
        finding = secop.annotate(
            request,
            {
                "supports": rows,
                "candidate_documents": rows,
                "sufficiency": {"coverage_complete": True},
                "verifications": [{"source_id": sid}],
                "checks": [{"linked_source_ids": [sid]}],
            },
        )
        assert not secop.staged
        assert finding["secop_pending"] and finding["supports"] == [local]
        assert finding["candidate_documents"] == [local]
        assert not finding["sufficiency"] and not finding["verifications"]
        assert sid not in str(finding["checks"])
    finally:
        secop.close()


@pytest.mark.parametrize(
    ("entity", "year", "eligible"),
    [
        ("ANI", "2024", False),
        ("UPME", "2023", False),
        ("UPME", "2024", True),
    ],
)
def test_indirect_short_number_requires_same_entity_and_year(tmp_path, entity, year, eligible):
    request = req("Estado del contrato 127 UPME de 2024.")
    row = {
        **_SAMPLE_SECOP_ROW,
        "referencia_del_contrato": "127",
        "nombre_entidad": entity,
        "fecha_de_firma": f"{year}-06-01",
    }
    connector = SecopIIConnector(
        http_get=lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: [row])
    )
    secop = AutomaticSecop(SourceLibrary(tmp_path, PDFExtractor()), connector, "case", [request])
    try:
        selected = [{"quote": f"Contrato 127 {CID}", "source_id": "local"}]
        rows = secop.enrich(request, selected)
        outcome = secop.annotate(request, {"supports": rows})
        assert bool(secop.staged) == eligible
        assert (not outcome.get("secop_pending")) == eligible
        assert (rows != selected) == eligible
    finally:
        secop.close()


def test_reader_discovery_uses_one_extra_assessment_without_another_local_search():
    first, added = {"chunk_id": "local"}, {"chunk_id": "verified"}
    calls = []

    def assess(request, rows):
        calls.append(rows)
        return {"status": "references_found", "supports": rows}

    graph = build_source_graph(
        lambda request, rows: [first],
        SimpleNamespace(assess=assess),
        None,
        review_external=lambda request, finding: [added, added],
        independent_ocr_read=False,
    )
    result = graph.invoke({"request": req("Estado del contrato"), "chunks": []})
    assert calls == [[first], [first, added]]
    assert result["finding"]["second_search"]["added_supports"] == 1


def test_matrix_can_supply_public_terms_without_an_official_id(tmp_path):
    sent = []

    def fake_get(url, *, params, **kwargs):
        sent.append(params)
        rows = [_SAMPLE_SECOP_ROW] if "$q" in params else []
        return SimpleNamespace(status_code=200, json=lambda: rows)

    request = req("Estado del pedido 4500134128")
    connector = SecopIIConnector(http_get=fake_get)
    secop = AutomaticSecop(SourceLibrary(tmp_path, PDFExtractor()), connector, "case", [request])
    try:
        assert not secop.pending()
        table = [
            {
                "quote": "4500134128 | UPME | Contrato 127 | obra | 2024 | C.C.: 4500134999\n"
                "4500134144 | ANI | Contrato 456 | 2025",
                "source_id": "matrix",
            }
        ]
        assert secop.enrich(request, table) == table
        result = secop.annotate(request, {"supports": table})
        assert sent == [
            {"referencia_del_contrato": "127", "$limit": 10, "$where": NIT_FILTER},
            {"$q": "127 upme 2024 obra", "$limit": 10, "$order": "fecha_de_firma DESC",
             "$where": NIT_FILTER},
        ]
        assert result["secop_pending"] and not secop.staged
    finally:
        secop.close()


def test_batch_write_failure_leaves_no_half_published_sources(tmp_path, monkeypatch):
    from pqrs_claro import source_library

    library = SourceLibrary(tmp_path, PDFExtractor())
    items = [
        library.add(
            f"{i}.txt",
            b"Texto de prueba",
            title=f"Fuente {i}",
            origin="Prueba",
            category="case_evidence",
            case_id="case",
            _stage_only=True,
        )
        for i in range(2)
    ]
    write = source_library.write_original

    def fail_on_second(path, data):
        if path.parent.name == items[1].source["id"]:
            raise OSError("Segundo original no disponible")
        write(path, data)

    monkeypatch.setattr(source_library, "write_original", fail_on_second)
    with pytest.raises(OSError, match="Segundo original"):
        library.store_batch(items)
    assert not library.list("case")
    assert all(not (library.root / item.source["id"]).exists() for item in items)
