# ruff: noqa: F811
"""Integración local del lote con la preparación de FIAGA, sin servicios externos."""

import hashlib
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pymupdf
import pytest
from test_draft_service_api import FakeDraftEngine
from test_preparation import wait
from test_source_service_api import make_case, pdf_bytes, source_app  # noqa: F401

from pqrs_claro.external_feeds import Feed
from pqrs_claro.storage import Conflict
from scripts import link_external_feed


def export(root, version=1):
    body = f"Acta del comité de prácticas. Requisitos de prácticas del semestre {version}."
    data = dict(ticket_id="417", article_id="5", version=version, body=body,
                sha256=hashlib.sha256(body.encode()).hexdigest())
    (root / "articulos.jsonl").write_text(json.dumps(data), encoding="utf-8")
    return Feed(system="otrs", instance="local", reference="417", export=root, request_id="P1")


@pytest.mark.parametrize("same_folder", [True, False])
def test_concurrent_bind_keeps_the_first_complete_binding(
    source_app, pdf_bytes, tmp_path, monkeypatch, same_folder
):
    app, client, _, _ = source_app
    cid = make_case(client, pdf_bytes)["id"]
    feeds = app.state.preparation.external_inputs
    first = export(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    second = first if same_folder else export(other)
    barrier = threading.Barrier(2)
    link = os.link

    def publish(src, dst):
        barrier.wait(timeout=15)
        link(src, dst)

    def bind(feed):
        try:
            feeds.register(cid, feed, bind=True)
        except Conflict as exc:
            assert "vínculo distinto" in str(exc)
            return None
        return feed

    monkeypatch.setattr(os, "link", publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        bound = [feed for feed in pool.map(bind, (first, second)) if feed]
    assert len(bound) == (2 if same_folder else 1)
    path, = feeds._folder(cid).iterdir()
    assert feeds._load(path).feed == bound[0]
    assert not app.state.library.list(cid)


def test_bind_before_preparation_updates_only_its_case(source_app, pdf_bytes, tmp_path):
    app, client, assessor, settings = source_app
    app.state.drafts.engine = FakeDraftEngine()
    case = make_case(client, pdf_bytes)
    cid = case["id"]
    prep = app.state.preparation
    feeds = prep.external_inputs
    library = app.state.library
    feed = export(tmp_path)
    assert feeds.register(cid, feed)["new"] == 1
    assert not feeds.configured(cid)
    feeds.register(cid, feed, bind=True)
    assert not library.list(cid)

    def prepare():
        res = client.post(f"/api/cases/{cid}/preparation", json={"version": case["version"]})
        assert res.status_code == 202
        result = wait(app, client, cid)
        assert result["status"] == "ready", result.get("error")
        assert "417" not in json.dumps(result["external_inputs"])
        return result["external_inputs"]

    assert prepare()["published"] == 1
    assert assessor.calls["P1"]
    row, = library.list(cid)
    assert row["category"] == "case_evidence" and row["case_id"] == cid
    assert not library.list() and not library.list("different")
    assert prepare() == dict(feeds=1, published=0, unchanged=1, stale=0)
    export(tmp_path, 2)
    prep.start(cid, case["version"], target_request_ids=["P2"])
    job = wait(app, client, cid)
    assert job["external_inputs"]["feeds"] == 0 and len(library.list(cid)) == 1
    assert prepare()["published"] == 1
    versions = library.list(cid)
    assert sorted((s["version"], s["is_latest"]) for s in versions) == [(1, False), (2, True)]
    assert not any(r.get("approval") for r in client.get(f"/api/cases/{cid}/review").json()[
        "requests"])
    assert feeds.unbind(cid, feed) == {"bound": False}
    assert not feeds.configured(cid) and library.list(cid) == versions


def test_changed_busy_or_invalid_binding_cannot_publish(source_app, pdf_bytes, tmp_path):
    app, client, assessor, _ = source_app
    case = make_case(client, pdf_bytes)
    cid = case["id"]
    feeds = app.state.preparation.external_inputs
    feed = export(tmp_path)
    with pytest.raises(Conflict):
        feeds.register(cid, feed.model_copy(update=dict(request_id="P3")), bind=True)
    feeds.register(cid, feed, bind=True)
    with pytest.raises(Conflict):
        feeds.sync(cid, case["version"] + 1, None, lambda: None)
    assert feeds.sync(cid, case["version"], [], lambda: None)["feeds"] == 0
    service = app.state.drafts
    calls = []

    def changed():
        calls.append(True)
        if len(calls) == 2:
            service.active.add(cid)

    try:
        with pytest.raises(Conflict):
            feeds.sync(cid, case["version"], None, changed)
    finally:
        service.active.discard(cid)
    assert len(calls) == 2
    (tmp_path / "articulos.jsonl").write_text("invalid", encoding="utf-8")
    app.state.preparation.start(cid, case["version"])
    result = wait(app, client, cid)
    assert result["status"] == "error" and "exportación local" in result["error"]
    assert not app.state.library.list(cid) and not assessor.calls


def test_local_admin_cli_only_binds_with_explicit_option(
    source_app, pdf_bytes, tmp_path, monkeypatch, capsys
):
    app, client, _, settings = source_app
    case = make_case(client, pdf_bytes)
    feed = export(tmp_path)
    monkeypatch.setattr(link_external_feed.Settings, "load", lambda: settings)
    for bind in (False, True, True):
        monkeypatch.setattr(sys, "argv", [
            "link_external_feed", "--case", case["id"], "--request", feed.request_id,
            "--system", feed.system, "--instance", feed.instance, "--export", str(tmp_path),
            "--reference", feed.reference, *(["--bind"] if bind else []),
        ])
        link_external_feed.main()
        assert json.loads(capsys.readouterr().out)["bound"] == bind
        assert app.state.preparation.external_inputs.configured(case["id"]) == bind
        assert not app.state.library.list(case["id"])


def test_mixed_feeds_validate_all_inputs_before_publishing(source_app, pdf_bytes, tmp_path):
    app, client, _, _ = source_app
    case = make_case(client, pdf_bytes)
    cid = case["id"]
    feeds = app.state.preparation.external_inputs
    message = export(tmp_path)
    order = Feed(system="onbase", instance="archivo", reference="1234567890",
                 export=tmp_path, request_id="P2")
    with pymupdf.open() as document:
        document.new_page().insert_text((50, 80), "Acta del comite de practicas.")
        support = document.tobytes()
    (tmp_path / "respaldo.pdf").write_bytes(support)
    row = dict(pedido=order.reference, codigo="AC", documento="Acta", formato="PDF",
               path="respaldo.pdf", sha256=hashlib.sha256(support).hexdigest())
    (tmp_path / "documentos.jsonl").write_text(json.dumps(row), encoding="utf-8")
    for item in (message, order):
        feeds.register(cid, item, bind=True)
    (tmp_path / "respaldo.pdf").write_bytes(support + b"cambio")
    with pytest.raises(Conflict, match="validar la exportación"):
        feeds.sync(cid, case["version"], None, lambda: None)
    assert not app.state.library.list(cid)
    (tmp_path / "respaldo.pdf").write_bytes(support)
    assert feeds.sync(cid, case["version"], None, lambda: None)["published"] == 2
    assert feeds.sync(cid, case["version"], None, lambda: None)["unchanged"] == 2
    assert {s["external_delta"]["system"] for s in app.state.library.list(cid)} == {
        "otrs", "onbase"
    }
