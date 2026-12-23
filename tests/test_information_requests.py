# ruff: noqa: F811
"""Actualización de una petición con fuentes privadas, sin llamadas externas."""

import socket
from copy import deepcopy

import pytest
from test_draft_service_api import FakeDraftEngine, draft_app, prepared_case  # noqa: F401
from test_evidence_partial import ARTICLE
from test_evidence_partial import make_case as partial_case
from test_evidence_upload import upload
from test_predraft_preparation import add_gap
from test_preparation import wait
from test_source_analysis import request, selection
from test_source_service_api import make_case, pdf_bytes, source_app, upload_source  # noqa: F401

from pqrs_claro.evidence_partial import evidence_partial
from pqrs_claro.information_requests import conditional_copy, information_request
from pqrs_claro.source_assessment import OpenAISourceAssessor

QUERY = (
    "¿Existen autorizaciones para efectuar matrículas? Si la respuesta es positiva "
    "(Sí); suministre copia de los actos y documentos que avalan el procedimiento."
)


def gaps():
    return [
        dict(kind="fact", description="Confirmar si se autorizó este procedimiento.",
             reason_code="fact_confirmation", basis="content_gap"),
        dict(kind="document", description="Si existe autorización, aportar el acto.",
             reason_code="document_search", basis="content_gap"),
    ]


def test_condition_keeps_both_open_obligations_without_asking_for_an_unknown_file():
    chosen = selection(status="needs_evidence", supports=[], missing=gaps())
    result = OpenAISourceAssessor._materialize(chosen, request(description=QUERY), [])
    assert result["status"] in ("needs_evidence", "no_matches")
    assert not any(item.get("reason_code") == "source_identity" for item in result["missing"])
    assert {"fact", "document"} <= {item["kind"] for item in result["missing"]}
    unconditioned = QUERY.replace("Si la respuesta es positiva (Sí); ", "")
    result = OpenAISourceAssessor._materialize(chosen, request(description=unconditioned), [])
    assert any(item.get("reason_code") == "source_identity" for item in result["missing"])


def test_partial_mentions_the_condition_without_asserting_fulfillment():
    row, finding = partial_case(
        "¿Qué autorización requiere el estudiante según el artículo 15 "
        "del Reglamento de Pregrado? " + QUERY,
        ARTICLE, category="institutional_norm", role="rule", doc_family="norm",
        title="Reglamento de Pregrado", validity="current",
    )
    draft = evidence_partial(row["request_snapshot"], finding, gaps())["draft"]
    assert draft["evidence_partial"] and draft["pending"] == gaps()
    text = draft["paragraphs"][0]["text"]
    assert "condicionada a una respuesta afirmativa" in text
    assert "Aún falta confirmar" in text and "se adjunta" not in text
    without = evidence_partial(row["request_snapshot"], finding, gaps()[:1])["draft"]
    assert "condicionada" not in without["paragraphs"][0]["text"]


@pytest.mark.parametrize("description,expected", [
    (QUERY, True),
    ("De ser así, remitir copia del acto.", True),
    ("Solicito copia del acto. " + QUERY, False),
    (QUERY + " Además solicito copia del contrato.", False),
    ("Informar si existe el acuerdo. También solicito copia del acta.", False),
])
def test_only_explicit_conditional_delivery(description, expected):
    assert conditional_copy({"description": description}) is expected


def test_inquiry_excludes_resolved_metadata_fulfillment_and_withdrawn_evidence():
    pending = [
        dict(id=str(n), **item) for n, item in enumerate(gaps())
    ] + [
        dict(id="a", reason_code="provenance", description="Verificar origen."),
        dict(id="b", reason_code="specific_gap", basis="metadata_only"),
        dict(id="c", reason_code="document_search", stage="fulfillment"),
        dict(id="d", reason_code="specific_gap", resolution={"action": "resolved"}),
    ]
    row = dict(request_id="P2", title="Matrículas", revision=4, pending=pending,
               edited_by="Revisor", request_snapshot=dict(description=QUERY),
               available_supports=[dict(source_id="x", chunk_id="x:1", quote="Texto propio.")])
    prior = deepcopy(row)
    item = information_request(row)
    assert item["conditional_copy"] and item["preserve_text"]
    assert [q["pending_id"] for q in item["questions"]] == ["0", "1"]
    assert "Solo si la respuesta es afirmativa" in item["text"]
    assert "Verificar origen" not in item["text"] and "Texto propio" not in str(item)
    assert item["evidence"][0]["chunk_id"] == "x:1"
    assert row == prior
    assert not information_request({**row, "stale": True})
    assert not information_request({**row, "scope_reduced": True})
    assert not information_request({**row, "pending": pending[2:]})


def test_question_is_projected_only_for_the_current_gap_and_revision(draft_app):
    app, client, _, _ = draft_app
    case, _ = prepared_case(app)
    app.state.sources.assessor = object()
    add_gap(app, case)
    path = f"/api/cases/{case['id']}"
    client.post(path + "/preparation", json={"version": case["version"]})
    assert wait(app, client, case["id"])["status"] == "waiting_review"
    row = client.get(path + "/review").json()["requests"][0]
    proposal = row["information_request"]
    query = proposal["questions"][0]
    assert "disposición" in query["question"] and query["pending_id"] == row["pending"][0]["id"]
    assert "information_request" not in app.state.reviews.store.get(case["id"], "P1")
    preview = client.get(path + "/review/requests/P1/preview").json()
    assert preview["review"]["requests"][0]["information_request"] == proposal
    fields = dict(request_id="P1", pending_id=query["pending_id"], review_revision=row["revision"])
    initial = len(app.state.library.list(case["id"]))
    for changes, status in [
        (dict(review_revision=row["revision"] + 1), 409),
        (dict(request_id="P2"), 409),
        (dict(shared=True), 422),
    ]:
        assert upload(client, case, **{**fields, **changes}).status_code == status
    assert len(app.state.library.list(case["id"])) == initial
    assert not client.get(path + "/evidence").json()["receipts"]


@pytest.mark.parametrize("edited_by_hand", [False, True])
def test_private_upload_recomputes_only_target_and_keeps_edited_answer(
    source_app, pdf_bytes, edited_by_hand, monkeypatch
):
    app, client, assessor, _ = source_app
    app.state.drafts.engine = FakeDraftEngine()
    case = make_case(client, pdf_bytes, confirm=False)
    upload_source(client)
    path = f"/api/cases/{case['id']}"
    response = client.post(path + "/confirm-and-prepare", json={"version": case["version"]})
    case = response.json()["case"]
    assert wait(app, client, case["id"])["status"] == "ready"
    original = client.get(path + "/review").json()["requests"]
    row = original[1]
    if edited_by_hand:
        row["paragraphs"][0]["text"] = "Esta edición humana se conserva."
        edited = client.put(path + "/review/requests/P2", json={
            "edited_by": "Persona revisora", "revision": row["revision"],
            "paragraphs": row["paragraphs"], "pending_resolutions": [],
        })
        assert edited.status_code == 200, edited.text
    # Con modelos simulados y una solicitud no contractual la carga y la
    # actualización dirigida no necesitan ningún transporte externo.
    outbound = []

    def forbidden_connection(sock, addr):
        outbound.append(addr)
        raise AssertionError("Conexión inesperada al preparar el punto.")

    monkeypatch.setattr(socket.socket, "connect", forbidden_connection)
    receipt = upload(client, case).json()
    assert receipt["preparation_started"] and receipt["target_request_ids"] == ["P2"]
    job = wait(app, client, case["id"])
    assert job["status"] == ("waiting_review" if edited_by_hand else "ready"), job
    assert job["waiting_request_ids"] == (["P2"] if edited_by_hand else [])
    assert assessor.calls == {"P1": 1, "P2": 2}
    refreshed = client.get(path + "/review").json()["requests"]
    assert original[0]["paragraphs"] == refreshed[0]["paragraphs"]
    if edited_by_hand:
        assert row["paragraphs"] == refreshed[1]["paragraphs"]
    assert app.state.drafts.engine.calls["P1", "write"] == 1
    assert app.state.drafts.engine.calls["P2", "write"] == (1 if edited_by_hand else 2)
    assert not refreshed[1]["approval"]
    assert not outbound
