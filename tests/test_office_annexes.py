"""Gestión de anexos en el oficio, con fuentes locales y revisiones de prueba."""

# ruff: noqa: F811 -- office_app se inyecta como fixture de pytest.
import hashlib
import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from test_draft_service_api import prepared_case, ready_map
from test_office_service_api import (
    approved_case,
    generate,
    inputs,
    office_app,  # noqa: F401
    preview,
    url,
    wait_office,
)
from test_office_workspace import body, endpoint
from test_review_service_api import approve, assess, current, prepare

from pqrs_claro.annexes import AnnexPlan
from pqrs_claro.office_renderer import annex_blocks
from pqrs_claro.storage import Conflict


def _ask_for_table(monkeypatch):
    def prepare_table(app, *, count):
        case, source = prepared_case(app, with_map=False, count=count)
        identification = case["identification"]
        identification["requests"][0]["description"] = (
            "Solicito un cuadro de los requisitos del comité en Excel."
        )
        case = app.state.store.update(case["id"], identification=identification)
        ready_map(app, case)
        return case, source

    monkeypatch.setattr("test_review_service_api.prepared_case", prepare_table)


def _table(value):
    tables = [option for option in value["attachment_options"] if option["kind"] == "table"]
    assert len(tables) == 1, value["annex_notices"]
    return tables[0]


def test_equal_labels_in_separate_sections_use_request_identity_and_last_paragraph():
    rows = [{"request_id": rid, "label": "1"} for rid in ("A1", "B1")]
    blocks = [
        {"kind": "response", "text": text, "request_ids": [rid]}
        for rid, text in (("A1", "Uno."), ("B1", "Dos."), ("B1", "Tres."))
    ]
    item = {
        "labels": ["1"],
        "request_ids": ["B1"],
        "title": "Soporte",
        "filename": "archivo.txt",
    }
    rendered = annex_blocks(blocks, [item], rows)
    assert rendered[:3] == blocks
    assert rendered[3] == {
        "kind": "attachment",
        "text": "Ver anexo 1.",
        "request_ids": ["B1"],
    }
    assert annex_blocks(rendered, [], rows) == blocks
    item.pop("request_ids")
    assert annex_blocks(blocks, [item], rows)[1]["request_ids"] == ["A1"]


def test_workspace_suggests_download_without_approval_and_persists_empty_selection(
    office_app, monkeypatch
):
    app, client, _, _ = office_app
    _ask_for_table(monkeypatch)
    case, source, row = prepare(app, client)
    work = client.get(endpoint(case)).json()
    table = _table(work)
    assert work["attachment_source_ids"] == [table["source_id"]]
    office = client.get(url(case)).json()
    assert not office["eligible"] and _table(office) == table
    assert office["attachment_source_ids"] == work["attachment_source_ids"]
    assert any(block["text"] == "Ver anexo 1." for block in work["blocks"])
    for item in work["attachment_options"]:
        response = client.get(item["download_url"])
        assert response.status_code == 200
        assert hashlib.sha256(response.content).hexdigest() == item["sha256"]
        assert response.headers["content-disposition"].startswith("attachment;")
        assert "no-store" in response.headers["cache-control"]
    assert client.get(endpoint(case)).json() == work
    assert not app.state.offices.store.list(case["id"])
    assert current(client, case)["revision"] == row["revision"]
    invalid = {**body(work), "attachment_source_ids": [source["id"], source["id"]]}
    assert client.put(endpoint(case), json=invalid).status_code == 422
    assert client.get(endpoint(case)).json()["revision"] == 0
    saved = client.put(endpoint(case), json={**body(work), "attachment_source_ids": []})
    assert saved.status_code == 200 and not saved.json()["attachment_source_ids"]
    assert not any(b["kind"] == "attachment" for b in saved.json()["blocks"])
    checked = assess(app, client, case, current(client, case))
    assert approve(client, case, checked).status_code == 200
    for target in (endpoint(case), url(case)):
        value = client.get(target).json()
        assert _table(value) == table and value["attachment_source_ids"] == []
    pending = inputs(client, case)
    pending.pop("attachment_source_ids")
    assert preview(client, case, pending)["document"]["attachments"] == []


def test_generated_and_original_annexes_match_preview_and_zip(office_app, monkeypatch):
    app, client, renderer, _ = office_app
    _ask_for_table(monkeypatch)
    case, source = approved_case(app, client, count=2)
    value = client.get(url(case)).json()
    table = _table(value)
    default = inputs(client, case)
    default.pop("attachment_source_ids")
    auto = preview(client, case, default)["document"]["attachments"]
    assert [item["source_id"] for item in auto] == [table["source_id"]]
    selection = [table["source_id"], source["id"]]
    payload = inputs(client, case, attachment_source_ids=selection)
    shown = preview(client, case, payload)
    doc = shown["document"]
    assert [item["kind"] for item in doc["attachments"]] == ["table", "original"]
    assert doc["attachments"][1]["labels"] == ["1", "2"]
    assert doc["attachments"][1]["request_ids"] == ["P1", "P2"]
    blocks = doc["blocks"]
    assert annex_blocks(blocks, doc["attachments"], doc["requests"]) == blocks
    texts = [b["text"] for b in blocks if b["kind"] == "attachment"]
    assert texts[:2] == ["Ver anexos 1, 2.", "Ver anexo 2."]
    assert texts[2].startswith("Anexo 1.") and texts[2].endswith("Punto 1")
    assert texts[3].endswith("Puntos 1, 2")
    clean = annex_blocks(blocks, [], doc["requests"])
    assert not any(b["kind"] == "attachment" or b["text"] == "Anexos" for b in clean)
    switched = {
        **payload,
        "preview_hash": shown["preview_hash"],
        "attachment_source_ids": selection[::-1],
    }
    assert client.post(url(case, "/generate"), json=switched).status_code == 409
    assert not renderer.calls
    individual = client.get(table["download_url"]).content
    with ZipFile(BytesIO(individual)) as book:
        assert "xl/workbook.xml" in book.namelist()
    ready = wait_office(app, client, case, generate(client, case, payload))
    assert ready["status"] == "ready", ready
    target = url(case, f"/runs/{ready['id']}/files/zip")
    with ZipFile(BytesIO(client.get(target).content)) as archive:
        assert archive.read("anexos/01_" + table["filename"]) == individual
        original = app.state.library.original(source["id"], case["id"])
        assert archive.read("anexos/02_norma.txt") == original.read_bytes()
    original.write_bytes(b"Otro texto.")
    assert client.get(table["download_url"]).status_code in {404, 409}
    assert client.get(target).status_code == 409


def test_edit_updates_only_the_selected_derived_file_and_warns_when_citation_is_removed(
    office_app, monkeypatch
):
    app, client, _, _ = office_app
    _ask_for_table(monkeypatch)
    case, _ = approved_case(app, client)
    work = client.get(endpoint(case)).json()
    first = _table(work)
    payload = body(work)
    payload["requests"][0]["paragraphs"][0]["text"] += " Dato de prueba editado."
    invalid = {**payload, "attachment_source_ids": ["table-archivo-ajeno"]}
    assert client.put(endpoint(case), json=invalid).status_code == 422
    saved = client.put(endpoint(case), json=payload)
    assert saved.status_code == 200, saved.text
    revised = saved.json()
    second = _table(revised)
    assert second["source_id"] != first["source_id"]
    assert revised["attachment_source_ids"] == [second["source_id"]]
    assert any("actualizó" in n["message"] for n in revised["annex_notices"])
    assert client.get(url(case)).json()["annex_notices"] == revised["annex_notices"]
    assert client.get(first["download_url"]).status_code == 404
    assert client.get(second["download_url"]).status_code == 200
    assert not client.get(url(case)).json()["eligible"]
    payload = body(revised)
    payload["requests"][0]["paragraphs"][0]["cited_chunk_ids"] = []
    saved = client.put(endpoint(case), json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()["attachment_source_ids"] == []
    assert any("retiró" in n["message"] for n in saved.json()["annex_notices"])
    assert client.get(second["download_url"]).status_code == 404


def test_other_case_cannot_download_and_read_drift_never_publishes(office_app, monkeypatch):
    app, client, _, _ = office_app
    _ask_for_table(monkeypatch)
    case, _ = approved_case(app, client)
    table = _table(client.get(url(case)).json())
    payload = inputs(client, case, attachment_source_ids=[table["source_id"]])
    monkeypatch.setattr(AnnexPlan, "read", lambda *_: b"Bytes ajenos a la vista previa.")
    assert client.get(table["download_url"]).status_code == 409
    run = wait_office(app, client, case, generate(client, case, payload))
    assert run["status"] == "stale" and not run["files"]
    assert client.get(url(case, f"/runs/{run['id']}/files/zip")).status_code == 409
    other, _ = prepared_case(app, with_map=False)
    assert client.get(url(other, "/annexes/" + table["source_id"])).status_code == 404


def test_legacy_annexes_still_require_the_current_original_and_intact_manifest(office_app):
    app, client, _, _ = office_app
    case, source = approved_case(app, client)
    service = app.state.offices
    plan = service.annex_plan(case["id"])
    [item] = plan.select([source["id"]])
    legacy = {key: item[key] for key in ("source_id", "title", "size", "filename", "sha256")}
    data = json.dumps({"document": {"attachments": [legacy]}}).encode()
    run = {
        "case_id": case["id"],
        "id": "solo-prueba",
        "_manifest_sha256": hashlib.sha256(data).hexdigest(),
        "attachment_count": 1,
    }
    folder = service._folder(run)
    folder.mkdir(parents=True)
    manifest = folder / "manifest.json"
    manifest.write_bytes(data)
    service._check_attachments(run, plan)
    with pytest.raises(Conflict):
        service._check_attachments(run, AnnexPlan(case["id"], "office"))
    manifest.write_bytes(data + b" ")
    with pytest.raises(Conflict):
        service._check_attachments(run, plan)
