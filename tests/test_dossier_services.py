# ruff: noqa: F811
"""Proyección del mapa en las dos vistas con SQLite, PDF y permisos reales de prueba."""

import json

import pymupdf
import pytest
from test_pool_drafts import engine_and_case  # noqa: F401
from test_pool_service import snapshot
from test_source_service_api import (  # noqa: F401
    make_case,
    pdf_bytes,
    source_app,
    start_search,
    wait_search,
)

from pqrs_claro.dossier_map import prepare_document_map, visible_pool_map

_TITLE = "Anexo 4. Acta del comité de prácticas"
_CONTENT = "Constancia privada de prueba. El comité registra los requisitos de prácticas."


def _attach(app, case_id):
    library = app.state.library
    library.save_collection({"id": "extra", "name": "Colección de prueba"})
    library.link_collections(case_id, ["extra"])
    with pymupdf.open() as document:
        document.new_page().insert_text((50, 80), _CONTENT)
        source = library.add(
            "acta.pdf", document.tobytes(), title=_TITLE, category="case_evidence",
            origin="Pruebas locales", case_id=case_id,
        )
    return source["id"]


def _check_map(view, source_id):
    mapping = view["document_map"]
    entry, = mapping["documents"]
    assert entry["source_id"] == source_id
    assert entry["title"] == _TITLE and entry["annex"] == 4
    assert entry["status"] == "readable"
    assert "Constancia privada" not in json.dumps(mapping, ensure_ascii=False)


def test_pool_initial_snapshot_keeps_map_out_of_writer_and_requests(engine_and_case):
    client, case, engine = engine_and_case
    cid = case["id"]
    sid = _attach(client.app, cid)
    initial = engine.initial(cid)
    _check_map(initial, sid)
    assert visible_pool_map(cid, initial, engine.library, engine.cases) == initial["document_map"]
    assert "document_map" not in str(engine.drafts.engine.calls)
    assert "document_map" not in str(initial["requests"])
    assert "Mapa documental" not in initial["text"]


def _invalidate(app, cid, change):
    if change == "revoked":
        app.state.library.link_collections(cid, [])
    else:
        app.state.library.add(
            "nuevo.txt", b"Acta adicional de requisitos.", title="Acta posterior",
            origin="Pruebas locales", category="case_evidence", case_id=cid,
        )


@pytest.mark.parametrize("change", ["stale", "revoked"])
def test_source_map_follows_run_access_and_freshness(source_app, pdf_bytes, change):
    app, client, _, _ = source_app
    case = make_case(client, pdf_bytes)
    cid = case["id"]
    sid = _attach(app, cid)
    start_search(client, case)
    view = wait_search(app, client, cid)
    assert view["status"] == "ready"
    _check_map(view, sid)
    _check_map(client.get(f"/api/cases/{cid}/sources?compact=true").json(), sid)
    assert "document_map" not in app.state.sources.get(cid, compact=True)
    assert all("document_map" not in row for row in view["results"])
    _invalidate(app, cid, change)
    hidden = client.get(f"/api/cases/{cid}/sources").json()
    assert hidden["stale"]
    assert bool(hidden.get("scope_revoked")) == (change == "revoked")
    assert not hidden.get("document_map")


@pytest.mark.parametrize("change", ["stale", "revoked"])
def test_pool_map_is_separate_from_draft_and_rechecks_access(source_app, pdf_bytes, change):
    app, client, _, _ = source_app
    response = client.post(
        "/api/cases", data={"workflow": "fiaga"},
        files={"file": ("peticion.pdf", pdf_bytes, "application/pdf")},
    )
    assert response.status_code == 201
    cid = response.json()["id"]
    sid = _attach(app, cid)
    library = app.state.library
    review = dict(snapshot(""), allowed_collection_ids=["extra"])
    case = dict(app.state.store.get(cid), identification={"requests": review["requests"]})
    review["document_map"] = prepare_document_map(case, library, library.scoped(cid))
    app.state.pool.import_admin_review(cid, "admin", 1, review)
    url = f"/api/cases/{cid}/pool"
    view = client.get(url).json()
    assert view["draft"] == view["initial_draft"] == review["text"]
    assert view["requests"][0]["answer"] == "Respuesta parcial"
    assert "document_map" not in view["requests"][0]
    _check_map(view, sid)
    _invalidate(app, cid, change)
    hidden = client.get(url).json()
    assert hidden["stage"] == "initial_review"
    assert not hidden.get("document_map")
