"""Recorrido HTTP de anexos de FIAGA con biblioteca y expediente temporales."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from fastapi.testclient import TestClient

from pqrs_claro.config import Settings
from pqrs_claro.source_library import make_chunks
from pqrs_claro.unified_app import create_unified_app

ANSWER = "El requisito de inscripción es presentar la constancia de matrícula."
ORIGINAL = ANSWER.encode("utf-8")


@pytest.fixture
def review(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "pqrs_claro.pool_service.pdf_capabilities", lambda: {"pdf_available": False}
    )
    app = create_unified_app(Settings(data_dir=tmp_path, api_key=""))
    pool, library = app.state.pool, app.state.library
    case = pool.store.create("solicitud.pdf", b"pdf", receipt={"workflow": "fiaga"})
    cid = case["id"]
    pool.enroll(cid)
    source = library.add(
        "requisitos.txt",
        ORIGINAL,
        title="Guía de inscripción",
        origin="Prueba local",
        category="case_evidence",
        case_id=cid,
    )
    detail = library.get(source["id"], cid)
    chunk = make_chunks(detail["source"], detail["pages"])[0]
    row = dict(
        id="P1",
        label="1",
        text="Entregue un cuadro de requisitos en Excel",
        answer=ANSWER,
        gap="",
        gaps=[],
        sources=[chunk],
        paragraphs=[dict(text=ANSWER, cited_chunk_ids=[chunk["chunk_id"]], cited_fact_ids=[])],
    )
    pool.import_admin_review(cid, "admin", 1, {"text": ANSWER, "requests": [row]})
    with TestClient(app) as client:
        yield client, pool, cid, f"/api/cases/{cid}/pool"


def _decision(state, actor="admin", **fields):
    return dict(actor_id=actor, revision=state["revision"], **fields)


def _ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def _package(client, approved):
    assert approved["stage"] == "approved"
    assert approved["document_pdf_url"] is None
    response = client.get(approved["document_zip_url"])
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "no-store" in response.headers["cache-control"]
    with ZipFile(BytesIO(response.content)) as package:
        assert package.testzip() is None
        assert "Oficio.pdf" not in package.namelist()
        word = Document(BytesIO(package.read("Oficio.docx")))
        assert "\n\n".join(p.text for p in word.paragraphs if p.text) == approved["draft"]
        return {name: package.read(name) for name in package.namelist() if name != "Oficio.docx"}


def test_pool_suggests_cited_table_and_packages_only_the_reviewed_selection(review):
    client, _, _, path = review
    url = path + "/annexes"
    initial = _ok(client.get(url))
    assert initial["stage"] == "initial_review"
    assert not initial["needs_confirmation"]
    options = {item["kind"]: item for item in initial["attachment_options"]}
    table, original = options["table"], options["original"]
    assert table["suggested"] and not original["suggested"]
    assert initial["attachment_source_ids"] == [table["source_id"]]
    assert table["labels"] == ["1"]
    assert client.get(original["download_url"]).content == ORIGINAL
    preview = client.get(table["download_url"])
    assert preview.status_code == 200
    assert "no-store" in preview.headers["cache-control"]
    with ZipFile(BytesIO(preview.content)) as workbook:
        assert "xl/workbook.xml" in workbook.namelist()
        assert any(
            ORIGINAL in workbook.read(name)
            for name in workbook.namelist()
            if name.startswith("xl/worksheets/")
        )

    selection = _decision(
        initial, attachment_source_ids=[original["source_id"], table["source_id"]]
    )
    for invalid in ({"actor_id": "gestor-1"}, {"revision": initial["revision"] - 1}):
        assert client.put(url, json={**selection, **invalid}).status_code == 409
    assert _ok(client.get(url)) == initial
    updated = _ok(client.put(url, json=selection))
    assert updated["revision"] > initial["revision"]
    assert "Ver anexos 1, 2." in updated["draft"]
    assert "Anexo 1. Guía de inscripción (requisitos.txt) · Punto 1" in updated["draft"]
    assert f"Anexo 2. {table['title']} ({table['filename']}) · Punto 1" in updated["draft"]
    assert client.put(url, json=selection).status_code == 409

    final = _ok(client.post(path + "/publish", json=_decision(updated, tasks=[])))
    assert final["stage"] == "final_review"
    assert _ok(client.get(url))["attachment_source_ids"] == selection["attachment_source_ids"]
    assert client.get(path + "/document.zip").status_code == 409
    approved = _ok(client.post(path + "/approve", json=_decision(final)))
    assert approved["document_zip_url"] == path + "/document.zip"
    assert _package(client, approved) == {
        "anexos/01_requisitos.txt": ORIGINAL,
        "anexos/02_" + table["filename"]: preview.content,
    }
    cleared = _decision(approved, attachment_source_ids=[])
    assert client.put(url, json=cleared).status_code == 409


def test_pool_contribution_requires_manual_selection_and_excludes_other_files(review, monkeypatch):
    client, pool, cid, path = review
    # Controlar la integración sin iniciar el redactor externo.
    monkeypatch.setattr(pool, "on_integration", None)
    url = path + "/annexes"
    initial = _ok(client.get(url))
    cleared = _ok(client.put(url, json=_decision(initial, attachment_source_ids=[])))
    assert "Ver anexo" not in cleared["draft"]
    assert "Anexos" not in cleared["draft"]
    task = dict(request_id="P1", department="Registro", instruction="Aportar la constancia")
    published = _ok(client.post(path + "/publish", json=_decision(cleared, tasks=[task])))
    assert client.get(url).status_code == 409
    turn = path + "/tasks/" + published["tasks"][0]["id"]
    claimed = _ok(client.post(turn + "/claim", json=_decision(published, "gestor-1")))
    contents = b"Constancia de ejemplo del equipo de Registro."
    completed = _ok(
        client.post(
            turn + "/complete",
            data=_decision(claimed, "gestor-1"),
            files={"files": ("constancia.txt", contents, "text/plain")},
        )
    )
    assert completed["stage"] == "integration"
    revision, previous, _ = pool.integration_input(cid)
    pool.set_integrated(cid, previous, revision=revision)
    final = _ok(client.get(url))
    assert final["stage"] == "final_review"
    assert final["attachment_source_ids"] == []
    options = {item["kind"]: item for item in final["attachment_options"]}
    contribution = options["contribution"]
    assert not contribution["suggested"]
    assert client.get(contribution["download_url"]).content == contents
    selected = _decision(final, attachment_source_ids=[contribution["source_id"]])
    updated = _ok(client.put(url, json=selected))
    assert "Ver anexo 1." in updated["draft"]
    assert "(constancia.txt) · Punto 1" in updated["draft"]
    approved = _ok(client.post(path + "/approve", json=_decision(updated)))
    assert _package(client, approved) == {"anexos/01_constancia.txt": contents}
    assert _ok(client.get(url))["attachment_options"] == [contribution]
    assert client.get(contribution["download_url"]).content == contents
    for kind in ("original", "table"):
        assert client.get(options[kind]["download_url"]).status_code == 404
