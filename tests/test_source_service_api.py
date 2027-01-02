"""Fase 4 vía HTTP y SQLite con identificador/evaluador dobles explícitos, sin red."""

from __future__ import annotations

import threading
import time
from collections import Counter
from dataclasses import replace
from unittest.mock import Mock

import pymupdf
import pytest
from fastapi.testclient import TestClient

from pqrs_claro import source_service
from pqrs_claro.app import create_app
from pqrs_claro.config import Settings
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.models import DomainError, Identification, Request, SourceRef, source_quote


class TwoRequestsIdentifier:
    """Doble: conserva una referencia real para dos solicitudes conocidas del PDF."""

    def identify(self, pages):
        return Identification(
            subject="Prácticas y acta del comité",
            requests=[
                Request(
                    id=f"P{index}",
                    label=str(index),
                    title=title,
                    description=description,
                    source_refs=[
                        SourceRef(
                            page=1,
                            line_start=1,
                            line_end=1,
                            quote=source_quote(pages, 1, 1, 1),
                        )
                    ],
                )
                for index, (title, description) in enumerate(
                    [
                        ("Requisitos de prácticas", "Informar los requisitos de prácticas."),
                        ("Acta del comité", "Solicito copia del acta del comité de prácticas."),
                    ],
                    1,
                )
            ],
        )


class FakeSourceAssessor:
    """Doble controlable para probar coordinación, interrupciones y carreras."""

    def __init__(self, *, fail_once=None, block_once=False):
        self.calls = Counter()
        self.fail_once = fail_once
        self.block_once = block_once
        self.entered = threading.Event()
        self.release = threading.Event()

    def assess(self, request, candidates):
        self.calls[request["id"]] += 1
        if self.block_once:
            self.block_once = False
            self.entered.set()
            if not self.release.wait(5):
                raise AssertionError("La prueba no liberó el evaluador simulado")
        if request["id"] == self.fail_once and self.calls[request["id"]] == 1:
            raise DomainError("Fallo transitorio simulado de evaluación")
        supports = [
            {
                **candidate,
                "reason": "Pertinencia simulada para probar la persistencia del servicio.",
                "role": "rule" if candidate["category"].endswith("norm") else "fact",
            }
            for candidate in candidates[:1]
        ]
        return dict(
            request_id=request["id"],
            status="references_found" if supports else "no_matches",
            summary="Evaluación ficticia del doble de pruebas, sin conexión a OpenAI.",
            supports=supports,
            missing=[],
            warnings=[],
        )


@pytest.fixture
def pdf_bytes():
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text(
            (50, 80),
            "Solicito requisitos de practicas y copia del acta del comite institucional.",
        )
        return document.tobytes()


@pytest.mark.parametrize("injected", [False, True])
def test_source_ocr_is_local_for_scans_and_respects_an_injected_extractor(
    tmp_path, monkeypatch, pdf_bytes, injected
):
    text = "Constancia ficticia de inscripción 2026-1."
    engine = {"engine": "indra-tiny", "language": "es-ES", "version": "1.3.1"}
    provider = Mock(return_value=text)
    provider.probe.return_value = engine
    factory = Mock(return_value=provider)
    monkeypatch.setattr("pqrs_claro.app.create_local_ocr", factory)
    source_extractor = PDFExtractor(lambda png: text) if injected else None
    app = create_app(
        Settings(data_dir=tmp_path / "data"),
        extractor=PDFExtractor(),
        identifier=TwoRequestsIdentifier(),
        source_extractor=source_extractor,
    )
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as document:
        scan = document[0].get_pixmap().tobytes("png")
        page = document.new_page()
        page.insert_image(page.rect, stream=scan)
        mixed_pdf = document.tobytes()
    with TestClient(app) as client:
        def upload(content):
            response = client.post(
                "/api/sources",
                data={"title": "Constancia", "category": "institutional_norm", "origin": "Prueba"},
                files={"file": ("constancia.pdf", content, "application/pdf")},
            )
            assert response.status_code == 201, response.text
            return response.json()

        native = upload(pdf_bytes)
        assert "extraction_engine" not in native
        provider.assert_not_called()
        provider.probe.assert_not_called()
        mixed = upload(mixed_pdf)
        assert mixed["extraction_status"] == "ready"
        assert mixed["extraction_engine"] == ({} if injected else engine)
        detail = client.get(f"/api/sources/{mixed['id']}").json()
        assert detail["pages"][0]["method"] == "native"
        assert detail["pages"][1] == dict(number=2, text=text, method="ocr", needs_review=True)
        assert app.state.library.original(mixed["id"]).read_bytes() == mixed_pdf
    if injected:
        factory.assert_not_called()
        provider.close.assert_not_called()
    else:
        factory.assert_called_once_with("indra")
        provider.assert_called_once()
        provider.close.assert_called_once()


@pytest.fixture(params=["workspace", "recorrido"])
def source_app(tmp_path, request):
    assessor = FakeSourceAssessor()
    settings = Settings(data_dir=tmp_path / "data", api_key="test-not-real", model="test-model")
    app = create_app(
        settings,
        extractor=PDFExtractor(),
        identifier=TwoRequestsIdentifier(),
        source_assessor=assessor,
        interface=request.param,
    )
    with TestClient(app) as client:
        yield app, client, assessor, settings


def test_preparation_progress_and_retry_are_available_without_ai(source_app):
    app, client, assessor, _ = source_app
    app.state.library_preparation.close()
    assert upload_source(client).status_code == 201
    status = client.get("/api/library/preparation").json()
    assert status["total"] == 1 and status["queued"] == 1
    with app.state.library.connect() as connection:
        connection.execute("UPDATE source_index_jobs SET status='error',error='TestError'")
    response = client.post("/api/library/preparation/retry")
    assert response.status_code == 200
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status = client.get("/api/library/preparation").json()
        if status["ready"] == 1:
            break
        time.sleep(0.01)
    assert status["ready"] == 1 and status["error"] == 0
    assert not assessor.calls


def wait_case(client, case_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        case = client.get(f"/api/cases/{case_id}").json()
        if case["status"] == "needs_review":
            return case
        assert case["status"] != "error", case
        time.sleep(0.01)
    pytest.fail("El identificador doble no llegó a revisión")


def make_case(client, pdf, *, confirm=True):
    uploaded = client.post("/api/cases", files={"file": ("peticion.pdf", pdf, "application/pdf")})
    assert uploaded.status_code == 201, uploaded.text
    case = uploaded.json()
    response = client.post(f"/api/cases/{case['id']}/analyze")
    assert response.status_code == 202, response.text
    case = wait_case(client, case["id"])
    if confirm:
        response = client.post(
            f"/api/cases/{case['id']}/confirm", json={"version": case["version"]}
        )
        assert response.status_code == 200, response.text
        case = response.json()
    return case


def upload_source(client, *, case_id=None, category="institutional_norm", **changes):
    data = {
        "title": "Requisitos y acta del comité de prácticas",
        "category": category,
        "origin": "Institución ficticia. Documento de pruebas locales.",
    }
    if case_id:
        data["case_id"] = case_id
    content = changes.pop(
        "content", "El comité define requisitos de prácticas y registra las decisiones en el acta."
    )
    data.update(changes)
    return client.post(
        "/api/sources",
        data=data,
        files={"file": ("fuente.txt", content.encode("utf-8"), "text/plain")},
    )


def wait_search(app, client, case_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        result = client.get(f"/api/cases/{case_id}/sources").json()
        if result["status"] != "running" and case_id not in app.state.sources.active:
            return result
        time.sleep(0.01)
    pytest.fail("La búsqueda local con doble no terminó")


def start_search(client, case):
    response = client.post(
        f"/api/cases/{case['id']}/sources/search", json={"version": case["version"]}
    )
    assert response.status_code == 202, response.text
    return response.json()


def test_repaired_semantic_channel_retrieves_again_instead_of_reusing_fallback_checkpoint(
    source_app, pdf_bytes, monkeypatch
):
    app, client, assessor, settings = source_app
    model_path = (settings.data_dir / "semantic" / "models" / source_service.MODEL_REVISION
                  / source_service.MODEL_FILE)
    model_path.parent.mkdir(parents=True)
    model_path.write_bytes(b"fixture: no real model")
    instances = []

    class RetrySemantic:
        def __init__(self, _path, **kwargs):
            self.warning = "Fallo local simulado" if not instances else None
            self.diagnostics = {}
            instances.append(self)

        def prepare(self, chunks, progress=None):
            return not self.warning

        def rank(self, query, eligible, limit):
            return []

    monkeypatch.setattr(source_service, "SemanticIndex", RetrySemantic)
    case = make_case(client, pdf_bytes)
    assert upload_source(client).status_code == 201
    start_search(client, case)
    first = wait_search(app, client, case["id"])
    assert first["retrieval_warning"]
    start_search(client, case)
    second = wait_search(app, client, case["id"])
    assert second["id"] != first["id"]
    assert not second["retrieval_warning"]
    assert assessor.calls == {"P1":2,"P2":2}
    assert second["retrieval_attempt"]


def test_policy_change_does_not_reuse_completed_source_checkpoint(
    source_app, pdf_bytes, monkeypatch
):
    app, client, assessor, _ = source_app
    case = make_case(client, pdf_bytes)
    assert upload_source(client).status_code == 201
    start_search(client, case)
    first = wait_search(app, client, case["id"])
    monkeypatch.setattr(source_service, "SOURCE_ANALYSIS_VERSION",
                        source_service.SOURCE_ANALYSIS_VERSION + 1)
    assert client.get(f"/api/cases/{case['id']}/sources").json()["stale"]
    start_search(client, case)
    second = wait_search(app, client, case["id"])
    assert first["analysis_fingerprint"] != second["analysis_fingerprint"]
    assert assessor.calls == {"P1": 2, "P2": 2}


@pytest.mark.parametrize("bounded", [True, False])
def test_temporal_policy_refreshes_only_maps_and_checkpoints_with_dated_sources(
    source_app, pdf_bytes, monkeypatch, bounded,
):
    app, client, assessor, _ = source_app
    assessor.reader_cache_key = "same-reader"
    case = make_case(client, pdf_bytes)
    source = upload_source(client).json()
    if bounded:
        response = client.put(f"/api/sources/{source['id']}/review", json={
            "reviewed_by": "Gestor", "review_note": "Edición comprobada en el corte.",
            "validity": "current", "validity_until": "2026-06-30",
        })
        assert response.status_code == 200
    start_search(client, case)
    first = wait_search(app, client, case["id"])
    assert first["status"] == "ready"
    monkeypatch.setattr(source_service, "VALIDITY_PERIOD_POLICY_VERSION",
                        source_service.VALIDITY_PERIOD_POLICY_VERSION + 1)
    assert client.get(f"/api/cases/{case['id']}/sources").json()["stale"] is bounded
    start_search(client, case)
    second = wait_search(app, client, case["id"])
    assert second["status"] == "ready"
    assert (second["id"] != first["id"]) is bounded
    assert assessor.calls == dict.fromkeys(("P1", "P2"), 2 if bounded else 1)


@pytest.mark.parametrize("reuse", [False, True], ids=["reader-without-cache", "exact-reader"])
def test_changed_catalog_rereads_only_changed_evidence_and_refreshes_audit(
    source_app, pdf_bytes, reuse,
):
    app, client, assessor, _ = source_app
    if reuse:
        assessor.reader_cache_key = "test-reader-v1"
    case = make_case(client, pdf_bytes)
    source = upload_source(client).json()
    start_search(client, case)
    first = wait_search(app, client, case["id"])
    assert first["status"] == "ready" and assessor.calls == {"P1": 1, "P2": 1}

    # A newly cataloged file still awaiting extraction changes the catalog audit.
    # First verify it does not cause two identical model inputs to be sent again.
    pending = upload_source(client, title="Anexo en extracción", content="Otro anexo.").json()
    with app.state.library.connect() as db:
        db.execute("UPDATE sources SET body=json_set(body,'$.extraction_status','pending') "
                   "WHERE id=?", (pending["id"],))
    start_search(client, case)
    second = wait_search(app, client, case["id"])
    assert second["id"] != first["id"] and second["status"] == "ready"
    read_count = 1 if reuse else 2
    assert assessor.calls == {"P1": read_count, "P2": read_count}
    for before, after in zip(first["results"], second["results"], strict=True):
        assert after["supports"] == before["supports"]
        assert pending["id"] in after["search_audit"]["unread_source_ids"]
        assert pending["id"] not in before["search_audit"]["unread_source_ids"]

    # An updated metadata field on a selected passage is part of the reader input.
    review_source(client, source["id"])
    start_search(client, case)
    third = wait_search(app, client, case["id"])
    assert third["status"] == "ready" and assessor.calls == {"P1": read_count + 1,
                                                            "P2": read_count + 1}
    assert all(row["review_status"] == "reviewed"
               for result in third["results"] for row in result["supports"])

    app.state.sources.start(case["id"], case["version"], retry_analysis=True)
    fourth = wait_search(app, client, case["id"])
    assert fourth["status"] == "ready" and assessor.calls == {"P1": read_count + 2,
                                                             "P2": read_count + 2}


def test_reader_identity_invalidates_ready_result_and_previous_checkpoint(source_app, pdf_bytes):
    app, client, assessor, _ = source_app
    case = make_case(client, pdf_bytes)
    upload_source(client)
    assessor.reader_cache_key = "first"
    start_search(client, case)
    first = wait_search(app, client, case["id"])
    assert first["status"] == "ready" and assessor.calls == {"P1": 1, "P2": 1}

    assessor.reader_cache_key = "second"
    assert app.state.sources.get(case["id"])["status"] == "stale"
    start_search(client, case)
    second = wait_search(app, client, case["id"])
    assert second["status"] == "ready" and assessor.calls == {"P1": 2, "P2": 2}
    assert second["analysis_fingerprint"] != first["analysis_fingerprint"]

    pending = upload_source(client, title="Anexo en extracción", content="Otro anexo.").json()
    with app.state.library.connect() as db:
        db.execute("UPDATE sources SET body=json_set(body,'$.extraction_status','pending') "
                   "WHERE id=?", (pending["id"],))
    start_search(client, case)
    current = wait_search(app, client, case["id"])
    assert current["status"] == "ready" and assessor.calls == {"P1": 2, "P2": 2}

    # Return to the original catalog under an identity that never assessed it.
    with app.state.library.connect() as db:
        db.execute("DELETE FROM sources WHERE id=?", (pending["id"],))
    assessor.reader_cache_key = "third"
    start_search(client, case)
    third = wait_search(app, client, case["id"])
    assert third["status"] == "ready" and assessor.calls == {"P1": 3, "P2": 3}


def test_legacy_saved_read_requires_new_context_and_coverage_policy(source_app, pdf_bytes):
    app, client, assessor, _ = source_app
    case = make_case(client, pdf_bytes)
    upload_source(client)
    start_search(client, case)
    first = wait_search(app, client, case["id"])
    first.pop("reader_policy")
    first.pop("analysis_version")
    app.state.library.save_run(first)
    assert app.state.sources.get(case["id"])["status"] == "stale"
    start_search(client, case)
    renewed = wait_search(app, client, case["id"])
    assert renewed["id"] != first["id"]
    assert renewed["reader_policy"] == app.state.sources.reader_policy()
    # This fixture removed only the saved run policy; its separate checkpoint
    # was already produced under the current policy and may safely be reused.
    assessor.reader_cache_key = "explicit-policy"
    assert app.state.sources.get(case["id"])["status"] == "stale"
    start_search(client, case)
    second = wait_search(app, client, case["id"])
    assert second["status"] == "ready" and assessor.calls == {"P1": 2, "P2": 2}


def test_legacy_reader_compatibility_only_applies_to_matching_terminal_views():
    version = source_service.SOURCE_READER_POLICY_VERSION
    policy = dict(reader_version=version, reader="a", independent_ocr_read=True, passage_version=3)
    saved = dict(policy, reader_version=version - 1)
    run = dict(status="ready", reader_policy=saved)
    matches = source_service._matches_reader
    assert matches(run, policy, viewing_saved=True)
    assert matches(dict(run, status="error"), policy, viewing_saved=True)
    assert not matches(run, policy)
    assert not matches(dict(run, status="running"), policy, viewing_saved=True)
    for changed in (dict(reader="b"), dict(independent_ocr_read=False),
                    dict(passage_version=4), dict(reader_version=version + 1)):
        assert not matches(run, {**policy, **changed}, viewing_saved=True)


@pytest.mark.parametrize("previous_version", [10, 12, 14, 15, 16, 17, 18, 19, 20, 35, 36])
def test_saved_reader_results_stay_visible_without_reusing_them_for_new_work(
    source_app, pdf_bytes, monkeypatch, previous_version,
):
    app, client, assessor, _ = source_app
    case = make_case(client, pdf_bytes)
    upload_source(client)
    assessor.reader_cache_key = "same-reader"
    retrieve = Mock(wraps=source_service.retrieve)
    monkeypatch.setattr(source_service, "retrieve", retrieve)
    with monkeypatch.context() as previous:
        previous.setattr(source_service, "SOURCE_READER_POLICY_VERSION", previous_version)
        start_search(client, case)
        first = wait_search(app, client, case["id"])
    if previous_version == 10:
        # This field was introduced after v10.
        original = app.state.library.latest_run(case["id"])
        original["reader_policy"].pop("independent_ocr_read")
        app.state.library.save_run(original)
    saved = client.get(f"/api/cases/{case['id']}/sources").json()
    assert not saved["stale"] and saved["results"] == first["results"]
    assert saved["id"] == first["id"]
    assert saved["reader_policy"]["reader_version"] == previous_version
    assert retrieve.call_count == 2
    assert assessor.calls == {"P1": 1, "P2": 1}
    start_search(client, case)
    renewed = wait_search(app, client, case["id"])
    assert renewed["status"] == "ready" and renewed["id"] != saved["id"]
    assert renewed["reader_policy"]["reader_version"] == source_service.SOURCE_READER_POLICY_VERSION
    assert retrieve.call_count == 4
    assert assessor.calls == {"P1": 2, "P2": 2}
    assert start_search(client, case)["id"] == renewed["id"]
    assert retrieve.call_count == 4
    assert assessor.calls == {"P1": 2, "P2": 2}


@pytest.mark.parametrize("budget_mb", [0, 1])
def test_source_search_honors_matrix_cache_budget(source_app, pdf_bytes, monkeypatch, budget_mb):
    from test_source_semantic import CountingModel

    from pqrs_claro.source_semantic import SemanticIndex

    app, client, assessor, settings = source_app
    app.state.sources.settings = replace(settings, semantic_matrix_cache_mb=budget_mb)
    indexes = []

    def local_index(*args, **kwargs):
        assert kwargs["model_factory"] is app.state.sources.semantic_model
        kwargs["model_factory"] = lambda _: CountingModel()
        index = SemanticIndex(*args, **kwargs)
        indexes.append(index)
        return index

    monkeypatch.setattr(source_service, "SemanticIndex", local_index)
    case = make_case(client, pdf_bytes)
    assert upload_source(client).status_code == 201
    start_search(client, case)
    result = wait_search(app, client, case["id"])
    assert result["status"] == "ready"
    assert not result["retrieval_warning"]
    assert assessor.calls == {"P1": 1, "P2": 1}
    assert len(indexes) == 1
    diagnostics = indexes[0].diagnostics
    assert diagnostics["matrix_cache_budget_bytes"] == budget_mb * 1024**2
    if budget_mb:
        assert diagnostics["matrix_hits"] >= 1
    else:
        assert diagnostics["matrix_cache_bytes"] == 0
        assert diagnostics["matrix_hits"] == 0


def test_partial_semantic_search_keeps_lexical_results_if_background_queue_fails(
    source_app, pdf_bytes, monkeypatch
):
    app, client, assessor, settings = source_app
    model_path = (settings.data_dir / "semantic" / "models" / source_service.MODEL_REVISION
                  / source_service.MODEL_FILE)
    model_path.parent.mkdir(parents=True)
    model_path.write_bytes(b"fixture: no real model")

    class PartialSemantic:
        warning = "Cobertura semántica parcial; búsqueda léxica completa."
        diagnostics = {"budget_exhausted": True, "pending": 1, "total": 1,
                       "prepared": 0, "complete": False}

        def __init__(self, _path, **kwargs):
            assert kwargs["preparation_budget_seconds"] == 15

        def prepare(self, _chunks, progress=None):
            return False

        def rank(self, query, eligible, limit):
            return []

    class BrokenQueue:
        def enqueue(self, snapshot):
            assert snapshot
            raise OSError("Temporary queue failure")

    monkeypatch.setattr(source_service, "SemanticIndex", PartialSemantic)
    app.state.sources.semantic_preparation = BrokenQueue()
    case = make_case(client, pdf_bytes)
    assert upload_source(client).status_code == 201
    start_search(client, case)
    result = wait_search(app, client, case["id"])
    assert result["status"] == "ready"
    assert result["retrieval_warning"] == PartialSemantic.warning
    assert any(row["supports"] for row in result["results"])
    assert assessor.calls == {"P1": 1, "P2": 1}


def review_source(client, source_id, *, case_id=None, note="Contrastado con el original ficticio"):
    response = client.put(
        f"/api/sources/{source_id}/review",
        json={
            "case_id": case_id,
            "reviewed_by": "Persona ficticia de la prueba",
            "review_note": note,
            "validity": "current",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_search_requires_confirmation_current_version_and_available_sources(source_app, pdf_bytes):
    app, client, assessor, _ = source_app
    case = make_case(client, pdf_bytes, confirm=False)
    path = f"/api/cases/{case['id']}/sources/search"
    response = client.post(path, json={"version": case["version"]})
    assert response.status_code == 409
    assert "Confirma" in response.json()["detail"]
    old_version = case["version"]
    case = client.post(f"/api/cases/{case['id']}/confirm", json={"version": old_version}).json()
    assert client.post(path, json={"version": old_version}).status_code == 409
    assert client.post(path, json={"version": case["version"]}).status_code == 422
    assert upload_source(client).status_code == 201
    start_search(client, case)
    first = wait_search(app, client, case["id"])
    assert first["status"] == "ready"
    assert first["completed_count"] == first["total_count"] == 2
    repeated = start_search(client, case)
    assert repeated["id"] == first["id"]
    assert assessor.calls == {"P1": 1, "P2": 1}
    assert client.get(f"/api/cases/{case['id']}").json()["version"] == case["version"]


def test_shared_catalog_edits_and_combines_labels_without_changing_existing_views(source_app):
    _, client, _, _ = source_app
    source = upload_source(client).json()
    detail = f"/api/sources/{source['id']}"
    before = client.get(detail).json()
    assert client.get(detail, params={"with_labels": True}).json()["sector"]["revision"] == 0
    edit = {"topics": ["Calendario", "Examen"], "issuer": "Admisiones", "period": "2027-1",
            "expected_revision": 0}
    assert client.put(detail + "/sector", json=edit).json()["revision"] == 1
    assert client.put(detail + "/sector", json=edit).json()["revision"] == 1
    assert client.put(detail + "/sector", json={**edit, "period": "2027-2"}).status_code == 409
    assert client.get(detail).json() == before
    assert "sector" not in client.get("/api/sources").json()["sources"][0]
    for topic in edit["topics"]:
        params = {"topic": topic, "issuer": "Admisiones", "period": "2027-1"}
        result = client.get("/api/sources", params=params).json()["sources"]
        assert [s["id"] for s in result] == [source["id"]]
    assert not client.get("/api/sources", params={"period": ""}).json()["sources"]


def test_pdf_citation_geometry_uses_rotated_page_coordinates(source_app, pdf_bytes):
    _, client, _, _ = source_app
    case = client.post("/api/cases", files={"file": ("peticion.pdf", pdf_bytes)}).json()
    with pymupdf.open() as doc:
        pdf_page = doc.new_page(width=300, height=400)
        pdf_page.insert_text((40, 80), "Respaldo literal")
        pdf_page.set_rotation(90)
        content = doc.tobytes()
    uploaded = client.post(
        "/api/sources", data={"title": "Rotada", "category": "case_evidence",
                              "case_id": case["id"], "origin": "Prueba local"},
        files={"file": ("rotada.pdf", content, "application/pdf")},
    )
    assert uploaded.status_code == 201, uploaded.text
    base = f"/api/cases/{case['id']}/source-versions/{uploaded.json()['id']}/pages"
    page = client.get(f"{base}/1/view").json()
    assert (page["width"], page["height"], page["version"]) == (400, 300, 1)
    token, left, top, right, bottom = page["words"][0]
    assert token == "Respaldo" and 310 < left < right <= 350 and 39 <= top < bottom < 100
    assert client.get(f"{base}/2/view").status_code == 404


def test_source_uploads_and_all_read_routes_respect_case_scope(source_app, pdf_bytes):
    _, client, _, _ = source_app
    first = make_case(client, pdf_bytes)
    second = make_case(client, pdf_bytes)
    assert upload_source(client, category="case_evidence").status_code == 422
    assert (
        upload_source(client, case_id="missing-case", category="case_evidence").status_code == 404
    )
    global_source = upload_source(client).json()
    local_response = upload_source(client, case_id=first["id"], category="case_evidence")
    assert local_response.status_code == 201, local_response.text
    local_source = local_response.json()
    assert client.put(
        f"/api/sources/{local_source['id']}/sector", params={"case_id": first["id"]},
        json={"topics": ["Privado"], "issuer": None, "period": None, "expected_revision": 0},
    ).status_code == 404
    global_ids = {source["id"] for source in client.get("/api/sources").json()["sources"]}
    second_ids = {
        source["id"]
        for source in client.get("/api/sources", params={"case_id": second["id"]}).json()["sources"]
    }
    assert global_ids == second_ids == {global_source["id"]}
    cite = f"/source-versions/{local_source['id']}/pages/1/view"
    assert client.get(f"/api/cases/{second['id']}{cite}").status_code == 404
    section = client.get(f"/api/cases/{first['id']}{cite}")
    assert section.status_code == 200 and section.json()["words"] == []
    assert "requisitos" in section.json()["text"]
    for suffix in ("", "/original", "/versions", "/pages/1.png"):
        path = f"/api/sources/{local_source['id']}{suffix}"
        assert client.get(path).status_code == 404
        assert client.get(path, params={"case_id": second["id"]}).status_code == 404
    visible = client.get(f"/api/sources/{local_source['id']}", params={"case_id": first["id"]})
    assert visible.status_code == 200
    original = client.get(
        f"/api/sources/{local_source['id']}/original", params={"case_id": first["id"]}
    )
    assert original.status_code == 200 and b"requisitos" in original.content
    invalid_version = upload_source(
        client,
        case_id=second["id"],
        category="case_evidence",
        document_id=local_source["document_id"],
        content="Otro contenido de un expediente distinto.",
    )
    assert invalid_version.status_code == 404
    assert (
        client.put(
            f"/api/sources/{local_source['id']}/review",
            json={
                "case_id": second["id"],
                "reviewed_by": "Prueba",
                "review_note": "Prueba de aislamiento",
                "validity": "not_applicable",
            },
        ).status_code
        == 404
    )


def test_review_makes_previous_analysis_stale_without_erasing_results(source_app, pdf_bytes):
    app, client, assessor, _ = source_app
    case = make_case(client, pdf_bytes)
    source = upload_source(client).json()
    start_search(client, case)
    previous = wait_search(app, client, case["id"])
    assert previous["status"] == "ready"
    review_source(client, source["id"])
    stale = client.get(f"/api/cases/{case['id']}/sources").json()
    assert stale["status"] == "stale" and stale["stale"] is True
    assert stale["results"] == previous["results"]
    start_search(client, case)
    current = wait_search(app, client, case["id"])
    assert current["status"] == "ready" and current["stale"] is False
    assert current["id"] != previous["id"]
    assert assessor.calls == {"P1": 2, "P2": 2}
    assert all(
        support["review_status"] == "reviewed"
        for result in current["results"]
        for support in result["supports"]
    )


def test_new_source_version_preserves_original_and_replaces_search_inputs(source_app, pdf_bytes):
    app, client, _, _ = source_app
    case = make_case(client, pdf_bytes)
    first = upload_source(client).json()
    original = client.get(f"/api/sources/{first['id']}/original").content
    start_search(client, case)
    previous = wait_search(app, client, case["id"])
    response = upload_source(
        client,
        document_id=first["document_id"],
        content="Versión dos: requisitos de prácticas aprobados por el comité y su acta.",
    )
    assert response.status_code == 201, response.text
    second = response.json()
    assert second["id"] != first["id"] and second["version"] == 2
    assert second["document_id"] == first["document_id"]
    versions = client.get(f"/api/sources/{second['id']}/versions").json()["versions"]
    assert len(versions) == 2
    assert {source["id"] for source in versions if source["is_latest"]} == {second["id"]}
    assert client.get(f"/api/sources/{first['id']}/original").content == original
    stale = client.get(f"/api/cases/{case['id']}/sources").json()
    assert stale["status"] == "stale" and stale["results"] == previous["results"]
    start_search(client, case)
    current = wait_search(app, client, case["id"])
    assert current["status"] == "ready"
    assert {
        support["source_id"] for result in current["results"] for support in result["supports"]
    } == {second["id"]}


def test_retry_preserves_successful_requests_and_recovers_only_failed_checkpoint(
    source_app, pdf_bytes
):
    app, client, assessor, _ = source_app
    assessor.fail_once = "P2"
    case = make_case(client, pdf_bytes)
    assert upload_source(client).status_code == 201
    start_search(client, case)
    failed = wait_search(app, client, case["id"])
    assert failed["status"] == "error"
    assert [result["status"] for result in failed["results"]] == ["references_found", "error"]
    assert failed["completed_count"] == 2
    start_search(client, case)
    recovered = wait_search(app, client, case["id"])
    assert recovered["status"] == "ready"
    assert recovered["results"][0] == failed["results"][0]
    assert assessor.calls == {"P1": 1, "P2": 2}


def test_library_change_while_running_marks_final_result_stale(source_app, pdf_bytes):
    app, client, assessor, _ = source_app
    assessor.block_once = True
    case = make_case(client, pdf_bytes)
    source = upload_source(client).json()
    try:
        start_search(client, case)
        assert assessor.entered.wait(5), "El doble no alcanzó la evaluación"
        conflict = client.post(
            f"/api/cases/{case['id']}/sources/search", json={"version": case["version"]}
        )
        assert conflict.status_code == 409
        review_source(client, source["id"], note="Revisión efectuada durante la búsqueda")
        running = client.get(f"/api/cases/{case['id']}/sources").json()
        assert running["status"] == "running" and running["stale"] is True
        compact = client.get(f"/api/cases/{case['id']}/sources?compact=true").json()
        assert compact["status"] == "running" and compact["stale"] is None
        assert compact["freshness_checked"] is False and "source_snapshot" not in compact
    finally:
        assessor.release.set()
    final = wait_search(app, client, case["id"])
    assert final["status"] == "stale" and final["stale"] is True
    compact = client.get(f"/api/cases/{case['id']}/sources?compact=true").json()
    assert compact["status"] == "stale" and compact["stale"] is True
    assert compact["results"] == final["results"] and "source_snapshot" not in compact
    assert len(final["results"]) == 2
    assert all(
        support["review_status"] == "pending"
        for result in final["results"]
        for support in result["supports"]
    )


def test_example_sources_are_idempotent_and_do_not_enter_other_cases(source_app, pdf_bytes):
    _, client, _, _ = source_app
    ordinary = make_case(client, pdf_bytes)
    forbidden = client.post(f"/api/cases/{ordinary['id']}/sources/example")
    assert forbidden.status_code == 422
    demo_response = client.post("/api/cases/demo")
    assert demo_response.status_code == 201, demo_response.text
    demo = wait_case(client, demo_response.json()["id"])
    path = f"/api/cases/{demo['id']}/sources/example"
    first = client.post(path)
    assert first.status_code == 201, first.text
    second = client.post(path)
    assert second.status_code == 201, second.text
    first_ids = {source["id"] for source in first.json()["sources"]}
    assert len(first_ids) == 2
    assert first_ids == {source["id"] for source in second.json()["sources"]}
    assert all(source["case_id"] == demo["id"] for source in first.json()["sources"])
    assert client.get("/api/sources").json()["sources"] == []
    assert client.get("/api/sources", params={"case_id": ordinary["id"]}).json()["sources"] == []
    for source_id in first_ids:
        assert (
            client.get(f"/api/sources/{source_id}", params={"case_id": ordinary["id"]}).status_code
            == 404
        )


@pytest.mark.parametrize("configured,limit", [(None, 5), (3, 3)], ids=["default", "three"])
def test_parallel_requests_publish_in_order_and_retry_only_failure(
    source_app, pdf_bytes, configured, limit
):
    app, client, _, settings = source_app
    if configured is not None:
        app.state.sources.settings = replace(settings, source_concurrency=configured)
    case = make_case(client, pdf_bytes)
    identification = case["identification"]
    original = identification["requests"][0]
    ids = [f"P{i}" for i in range(1, limit + 3)]
    identification["requests"] = [{**original, "id": rid, "label": str(i)}
                                  for i, rid in enumerate(ids, 1)]
    case = app.state.store.update(case["id"], identification=identification, request_count=len(ids))
    text = "El comité confirma los requisitos de prácticas y deja la fecha de entrega pendiente."
    source = upload_source(client, case_id=case["id"], category="case_evidence", content=text)
    assert source.status_code == 201
    failed_id, last_id = ids[-2:]
    missing = "Falta la constancia de la fecha efectiva de entrega."

    class ConcurrentAssessor(FakeSourceAssessor):
        def __init__(self):
            super().__init__(fail_once=failed_id)
            self.guard = threading.Lock()
            self.gates = {rid: threading.Event() for rid in ids[:limit]}
            self.full = threading.Event()
            self.concurrent = self.peak = 0

        def assess(self, request, candidates):
            with self.guard:
                self.concurrent += 1
                self.peak = max(self.peak, self.concurrent)
                if self.concurrent == limit:
                    self.full.set()
            try:
                if request["id"] in self.gates:
                    assert self.gates[request["id"]].wait(15)
                finding = super().assess(request, candidates)
                finding["missing"] = [{"kind": "clarification", "description": missing}]
                return finding
            finally:
                with self.guard:
                    self.concurrent -= 1

    assessor = ConcurrentAssessor()
    app.state.sources.assessor = assessor
    try:
        start_search(client, case)
        assert assessor.full.wait(10), "No se alcanzó la concurrencia configurada"
        run = app.state.library.latest_run(case["id"])
        assert list(run["request_states"].values()).count("searching") == limit
        assert run["request_states"][last_id] == "queued"
        assessor.gates["P2"].set()
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            run = app.state.library.latest_run(case["id"])
            if run["completed_count"] == 3:
                break
            time.sleep(.02)
        assert [r["request_id"] for r in run["results"]] == ["P2", failed_id, last_id]
        assert run["request_states"]["P1"] == "searching"
    finally:
        for gate in assessor.gates.values():
            gate.set()
    result = wait_search(app, client, case["id"])
    assert assessor.peak == result["concurrency"] == limit
    assert [r["request_id"] for r in result["results"]] == ids
    assert result["request_states"][failed_id] == "error"
    assert result["status"] == "error"
    start_search(client, case)
    retried = wait_search(app, client, case["id"])
    assert retried["status"] == "ready"
    assert assessor.calls == Counter([*ids, failed_id])
    for finding in retried["results"]:
        support, = finding["supports"]
        assert support["source_id"] == source.json()["id"]
        assert support["quote"].strip() == text
        assert any(item["description"] == missing for item in finding["missing"])


def test_sector_label_swap_invalidates_saved_search_while_identical_save_reuses_run(tmp_path):
    shared_p2 = (
        "El aspirante deberá presentarse en el campus asignado treinta minutos antes de la hora "
        "fijada con su documento de identidad original vigente, lápiz de mina negra número dos y "
        "borrador de nata; no se permitirá el ingreso de teléfonos celulares, relojes inteligentes "
        "ni calculadoras programables al aula de evaluación."
    )

    def make_pdf(pages):
        with pymupdf.open() as document:
            for page_text in pages:
                page = document.new_page()
                page.insert_textbox((40, 40, 550, 760), page_text, fontsize=11)
            return document.tobytes()

    class Single2027Identifier:
        def identify(self, pages):
            return Identification(
                subject="Reglas de ingreso al aula convocatoria 2027-1",
                requests=[
                    Request(
                        id="P1",
                        label="1",
                        title="Reglas de ingreso al aula convocatoria 2027-1",
                        description=(
                            "Para la convocatoria 2027-1, ¿qué elementos debe llevar el aspirante "
                            "al aula de evaluación y qué objetos están prohibidos?"
                        ),
                        source_refs=[
                            SourceRef(
                                page=1,
                                line_start=1,
                                line_end=1,
                                quote=source_quote(pages, 1, 1, 1),
                            )
                        ],
                    )
                ],
            )

    class TopPage2Assessor:
        def __init__(self):
            self.calls = 0

        def assess(self, request, candidates):
            self.calls += 1
            chosen = next((c for c in candidates if c.get("page") == 2), candidates[0])
            return dict(
                request_id=request["id"],
                status="references_found",
                summary=f"Cita {chosen['source_id']} p.{chosen['page']}.",
                supports=[{**chosen, "reason": "Pasaje principal 2027-1.", "role": "rule"}],
                missing=[],
                warnings=[],
            )

    assessor = TopPage2Assessor()
    settings = Settings(data_dir=tmp_path / "data", api_key="test-not-real", model="test-model")
    app = create_app(
        settings,
        extractor=PDFExtractor(),
        identifier=Single2027Identifier(),
        source_assessor=assessor,
    )
    with TestClient(app) as client:
        lib = app.state.library
        lib.save_collection({"id": "admisiones", "name": "Admisiones"})
        src_a = lib.add(
            "calendario_admision.pdf",
            make_pdf(["Portada edición A del calendario institucional.", shared_p2]),
            title="Calendario de admisión",
            category="institutional_norm",
            origin="Oficial",
            collection_id="admisiones",
        )
        src_b = lib.add(
            "calendario_admision.pdf",
            make_pdf(["Portada edición B del calendario institucional.", shared_p2]),
            title="Calendario de admisión",
            category="institutional_norm",
            origin="Oficial",
            collection_id="admisiones",
        )
        assert client.put(
            f"/api/sources/{src_a['id']}/sector",
            json={
                "topics": ["Admisiones"],
                "issuer": "Admisiones",
                "period": "2027-1",
                "expected_revision": 0,
            },
        ).status_code == 200
        assert client.put(
            f"/api/sources/{src_b['id']}/sector",
            json={
                "topics": ["Admisiones"],
                "issuer": "Admisiones",
                "period": "2026-1",
                "expected_revision": 0,
            },
        ).status_code == 200

        petition = make_pdf(["Para la convocatoria 2027-1, informe las reglas de ingreso."])
        created = client.post(
            "/api/cases",
            files={"file": ("peticion.pdf", petition, "application/pdf")},
        ).json()
        case_id = created["id"]
        assert client.post(f"/api/cases/{case_id}/analyze").status_code == 202
        analyzed = wait_case(client, case_id)
        case = client.post(
            f"/api/cases/{case_id}/confirm", json={"version": analyzed["version"]}
        ).json()

        # 1) First search cites A (labeled 2027-1).
        start_search(client, case)
        first = wait_search(app, client, case_id)
        assert first["status"] == "ready"
        assert first["stale"] is False
        assert first["results"][0]["supports"][0]["source_id"] == src_a["id"]
        assert first["results"][0]["supports"][0]["page"] == 2
        assert assessor.calls == 1

        # 2) Saving an identical label keeps the saved run fresh and reuses it.
        assert client.put(
            f"/api/sources/{src_a['id']}/sector",
            json={
                "topics": ["Admisiones"],
                "issuer": "Admisiones",
                "period": "2027-1",
                "expected_revision": 1,
            },
        ).status_code == 200
        after_noop = client.get(f"/api/cases/{case_id}/sources").json()
        assert after_noop["status"] == "ready"
        assert after_noop["stale"] is False
        start_search(client, case)
        reused = wait_search(app, client, case_id)
        assert reused["id"] == first["id"]
        assert reused["stale"] is False
        assert assessor.calls == 1

        # 3) Swapping periods marks the saved run stale and the next search cites B.
        assert client.put(
            f"/api/sources/{src_a['id']}/sector",
            json={
                "topics": ["Admisiones"],
                "issuer": "Admisiones",
                "period": "2026-1",
                "expected_revision": 1,
            },
        ).status_code == 200
        assert client.put(
            f"/api/sources/{src_b['id']}/sector",
            json={
                "topics": ["Admisiones"],
                "issuer": "Admisiones",
                "period": "2027-1",
                "expected_revision": 1,
            },
        ).status_code == 200
        after_swap = client.get(f"/api/cases/{case_id}/sources").json()
        assert after_swap["status"] == "stale"
        assert after_swap["stale"] is True

        start_search(client, case)
        second = wait_search(app, client, case_id)
        assert second["id"] != first["id"]
        assert second["status"] == "ready"
        assert second["stale"] is False
        assert second["results"][0]["supports"][0]["source_id"] == src_b["id"]
        assert second["results"][0]["supports"][0]["page"] == 2
        assert assessor.calls == 2


def test_catalog_period_filter_matches_legacy_and_canonical_spellings_empty_and_free_text(
    source_app,
):
    app, client, _, _ = source_app
    legacy = upload_source(
        client, title="Guía antigua 2027/2", content="Contenido guía antigua 2027/2."
    )
    assert legacy.status_code == 201
    legacy_id = legacy.json()["id"]
    modern = upload_source(
        client, title="Guía nueva 2027-2", content="Contenido guía nueva 2027-2."
    )
    assert modern.status_code == 201
    modern_id = modern.json()["id"]
    free_text = upload_source(
        client, title="Reglamento permanente", content="Contenido de vigencia permanente."
    )
    assert free_text.status_code == 201
    free_text_id = free_text.json()["id"]
    unregistered = upload_source(
        client, title="Acta sin período", content="Contenido sin período asignado."
    )
    assert unregistered.status_code == 201
    unregistered_id = unregistered.json()["id"]

    # Simulate a pre-existing legacy DB row stored verbatim as '2027/2'.
    with app.state.library.connect() as conn:
        conn.execute(
            "INSERT INTO source_sector_labels(source_id,topics,issuer,period,revision,basis) "
            "VALUES (?,?,?,?,?,?)",
            (legacy_id, '["Admisiones"]', "Admisiones", "2027/2", 1, "Registro previo."),
        )

    assert client.put(
        f"/api/sources/{modern_id}/sector",
        json={
            "topics": ["Admisiones"],
            "issuer": "Admisiones",
            "period": "2027-2",
            "expected_revision": 0,
        },
    ).status_code == 200
    assert client.put(
        f"/api/sources/{free_text_id}/sector",
        json={
            "topics": ["Normativa"],
            "issuer": "Consejo Superior",
            "period": "Vigencia permanente",
            "expected_revision": 0,
        },
    ).status_code == 200

    # Filtering by any equivalent spelling must return BOTH the legacy '2027/2' and '2027-2' rows.
    for query_period in ("2027/2", "2027\u20132", "2027 - 2", "2027-2"):
        res = client.get("/api/sources", params={"period": query_period})
        assert res.status_code == 200
        rows = res.json()["sources"]
        assert {row["id"] for row in rows} == {legacy_id, modern_id}
        assert all(row["sector"]["period"] == "2027-2" for row in rows)

    # Catalog listing with labels exposes one canonical period ('2027-2') for both sources.
    all_rows = client.get("/api/sources", params={"with_labels": True}).json()["sources"]
    by_id = {row["id"]: row for row in all_rows}
    assert by_id[legacy_id]["sector"]["period"] == "2027-2"
    assert by_id[modern_id]["sector"]["period"] == "2027-2"
    assert by_id[free_text_id]["sector"]["period"] == "Vigencia permanente"
    assert by_id[unregistered_id]["sector"]["period"] is None
    assert client.get(
        f"/api/sources/{legacy_id}", params={"with_labels": True}
    ).json()["sector"]["period"] == "2027-2"

    # Empty period ('Sin registrar') returns only the unregistered source.
    empty_rows = client.get("/api/sources", params={"period": ""}).json()["sources"]
    assert [row["id"] for row in empty_rows] == [unregistered_id]

    # Free-text period filter continues to match verbatim.
    free_rows = client.get(
        "/api/sources", params={"period": "Vigencia permanente"}
    ).json()["sources"]
    assert [row["id"] for row in free_rows] == [free_text_id]


def test_topics_edit_preserves_saved_search_while_issuer_or_period_invalidates(tmp_path):
    def make_pdf(text):
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_textbox((40, 40, 550, 760), text, fontsize=11)
            return document.tobytes()

    class SingleIdentifier:
        def identify(self, pages):
            return Identification(
                subject="Consulta sobre calendario 2027-1",
                requests=[
                    Request(
                        id="P1",
                        label="1",
                        title="Calendario 2027-1",
                        description="Informe las fechas del calendario 2027-1.",
                        source_refs=[
                            SourceRef(
                                page=1,
                                line_start=1,
                                line_end=1,
                                quote=source_quote(pages, 1, 1, 1),
                            )
                        ],
                    )
                ],
            )

    class CountingAssessor:
        reader_cache_key = "counting-reader"

        def __init__(self):
            self.calls = 0

        def assess(self, request, candidates):
            self.calls += 1
            chosen = candidates[0]
            return dict(
                request_id=request["id"],
                status="references_found",
                summary=f"Cita {chosen['source_id']}.",
                supports=[{**chosen, "reason": "Regla vigente.", "role": "rule"}],
                missing=[],
                warnings=[],
            )

    assessor = CountingAssessor()
    settings = Settings(data_dir=tmp_path / "data", api_key="test-not-real", model="test-model")
    app = create_app(
        settings,
        extractor=PDFExtractor(),
        identifier=SingleIdentifier(),
        source_assessor=assessor,
    )
    with TestClient(app) as client:
        lib = app.state.library
        lib.save_collection({"id": "admisiones", "name": "Admisiones"})
        src = lib.add(
            "calendario.pdf",
            make_pdf("Calendario oficial de admisiones 2027-1 con fechas de inscripción."),
            title="Calendario 2027-1",
            category="institutional_norm",
            origin="Oficial",
            collection_id="admisiones",
        )
        assert client.put(
            f"/api/sources/{src['id']}/sector",
            json={
                "topics": ["Admisiones"],
                "issuer": "Admisiones",
                "period": "2027-1",
                "expected_revision": 0,
            },
        ).status_code == 200

        created = client.post(
            "/api/cases",
            files={"file": ("peticion.pdf", make_pdf("Fechas 2027-1."), "application/pdf")},
        ).json()
        case_id = created["id"]
        assert client.post(f"/api/cases/{case_id}/analyze").status_code == 202
        analyzed = wait_case(client, case_id)
        case = client.post(
            f"/api/cases/{case_id}/confirm", json={"version": analyzed["version"]}
        ).json()

        # 1) Initial search saves a valid run.
        start_search(client, case)
        first = wait_search(app, client, case_id)
        assert first["status"] == "ready" and first["stale"] is False
        assert assessor.calls == 1
        assert app.state.drafts._current(case_id)[3] is True

        # 2) Editing ONLY topics (adding and clearing) keeps the search valid & reused.
        assert client.put(
            f"/api/sources/{src['id']}/sector",
            json={
                "topics": ["Admisiones", "Calendario académico", "Examen de admisión"],
                "issuer": "Admisiones",
                "period": "2027-1",
                "expected_revision": 1,
            },
        ).status_code == 200
        after_topics = client.get(f"/api/cases/{case_id}/sources").json()
        assert after_topics["status"] == "ready"
        assert after_topics["stale"] is False
        assert (
            client.get(f"/api/cases/{case_id}/sources", params={"compact": True}).json()["stale"]
            is False
        )
        assert app.state.drafts._current(case_id)[3] is True
        start_search(client, case)
        reused = wait_search(app, client, case_id)
        assert reused["id"] == first["id"]
        assert assessor.calls == 1

        assert client.put(
            f"/api/sources/{src['id']}/sector",
            json={
                "topics": [],
                "issuer": "Admisiones",
                "period": "2027-1",
                "expected_revision": 2,
            },
        ).status_code == 200
        assert client.get(f"/api/cases/{case_id}/sources").json()["stale"] is False
        start_search(client, case)
        assert wait_search(app, client, case_id)["id"] == first["id"]
        assert assessor.calls == 1

        # 3) Changing issuer invalidates the saved run and triggers a full recompute.
        assert client.put(
            f"/api/sources/{src['id']}/sector",
            json={
                "topics": [],
                "issuer": "Vicerrectoría de Docencia",
                "period": "2027-1",
                "expected_revision": 3,
            },
        ).status_code == 200
        after_issuer = client.get(f"/api/cases/{case_id}/sources").json()
        assert after_issuer["status"] == "stale"
        assert after_issuer["stale"] is True
        assert app.state.drafts._current(case_id)[3] is False
        start_search(client, case)
        second = wait_search(app, client, case_id)
        assert second["id"] != first["id"]
        assert second["status"] == "ready" and second["stale"] is False
        assert assessor.calls == 2

        # 4) Changing period invalidates the saved run and triggers a full recompute.
        assert client.put(
            f"/api/sources/{src['id']}/sector",
            json={
                "topics": [],
                "issuer": "Vicerrectoría de Docencia",
                "period": "2026-2",
                "expected_revision": 4,
            },
        ).status_code == 200
        after_period = client.get(f"/api/cases/{case_id}/sources").json()
        assert after_period["status"] == "stale"
        assert after_period["stale"] is True
        start_search(client, case)
        third = wait_search(app, client, case_id)
        assert third["id"] != second["id"]
        assert third["status"] == "ready" and third["stale"] is False
        assert assessor.calls == 3


def test_legacy_pr15_and_pre_pr15_saved_runs_remain_backwards_compatible(tmp_path):
    from pqrs_claro.source_library import digest
    from pqrs_claro.source_service import (
        SOURCE_ANALYSIS_VERSION,
        _legacy_sector_labels_signature,
        document_context_signature,
        retrieval_signature,
    )
    from pqrs_claro.storage import now

    def make_pdf(text):
        with pymupdf.open() as document:
            page = document.new_page()
            page.insert_textbox((40, 40, 550, 760), text, fontsize=11)
            return document.tobytes()

    class SingleIdentifier:
        def identify(self, pages):
            return Identification(
                subject="Consulta sobre matrícula",
                requests=[
                    Request(
                        id="P1",
                        label="1",
                        title="Matrícula",
                        description="Informe requisitos de matrícula.",
                        source_refs=[
                            SourceRef(
                                page=1,
                                line_start=1,
                                line_end=1,
                                quote=source_quote(pages, 1, 1, 1),
                            )
                        ],
                    )
                ],
            )

    class CountingAssessor:
        def __init__(self):
            self.calls = 0

        def assess(self, request, candidates):
            self.calls += 1
            chosen = candidates[0]
            return dict(
                request_id=request["id"],
                status="references_found",
                summary=f"Cita {chosen['source_id']}.",
                supports=[{**chosen, "reason": "Regla vigente.", "role": "rule"}],
                missing=[],
                warnings=[],
            )

    assessor = CountingAssessor()
    settings = Settings(data_dir=tmp_path / "data", api_key="test-not-real", model="test-model")
    app = create_app(
        settings,
        extractor=PDFExtractor(),
        identifier=SingleIdentifier(),
        source_assessor=assessor,
    )
    with TestClient(app) as client:
        lib = app.state.library
        lib.save_collection({"id": "normas", "name": "Normas"})
        src = lib.add(
            "reglamento.pdf",
            make_pdf("Reglamento de matrícula institucional."),
            title="Reglamento de matrícula",
            category="institutional_norm",
            origin="Oficial",
            collection_id="normas",
        )
        created = client.post(
            "/api/cases",
            files={
                "file": (
                    "peticion.pdf",
                    make_pdf("Requisitos de matrícula."),
                    "application/pdf",
                )
            },
        ).json()
        case_id = created["id"]
        assert client.post(f"/api/cases/{case_id}/analyze").status_code == 202
        analyzed = wait_case(client, case_id)
        case = client.post(
            f"/api/cases/{case_id}/confirm", json={"version": analyzed["version"]}
        ).json()

        svc = app.state.sources
        catalog = svc.catalog(case_id)
        sources_list, chunks = lib.snapshot(case_id)
        collections = lib.linked_collections(case_id)
        base_inputs = {
            "identification": case["identification"],
            "document_context": document_context_signature(case),
            "catalog": catalog,
            "verifications": svc.verification_fingerprint(case_id, sources_list),
            "sources": sources_list,
            "model": settings.model,
            "analysis_version": SOURCE_ANALYSIS_VERSION,
            "retrieval": retrieval_signature(settings.data_dir),
            "collections": collections,
        }

        def save_synthetic_run(run_id, fp, labels_digest=None):
            run = dict(
                id=run_id,
                case_id=case_id,
                status="ready",
                stale=False,
                fingerprint=fp,
                analysis_version=SOURCE_ANALYSIS_VERSION,
                reader_policy=svc.reader_policy(),
                source_snapshot=sources_list,
                source_count=len(sources_list),
                allowed_collection_ids=collections,
                searched_at=now(),
                error=None,
                completed_count=1,
                total_count=1,
                results=[
                    {
                        "request_id": "P1",
                        "status": "references_found",
                        "summary": "Cita previa.",
                        "supports": [{**chunks[0], "reason": "Regla.", "role": "rule"}],
                        "missing": [],
                        "warnings": [],
                    }
                ],
            )
            if labels_digest is not None:
                run["sector_labels_digest"] = labels_digest
            lib.save_run(run)

        # A) Pre-PR15 run (no labels_digest, no labels): adding ONLY topics keeps it valid!
        save_synthetic_run("pre-pr15-run", digest(base_inputs))
        assert client.get(f"/api/cases/{case_id}/sources").json()["stale"] is False
        assert client.put(
            f"/api/sources/{src['id']}/sector",
            json={"topics": ["Matrícula"], "issuer": None, "period": None, "expected_revision": 0},
        ).status_code == 200
        assert client.get(f"/api/cases/{case_id}/sources").json()["stale"] is False
        start_search(client, case)
        assert wait_search(app, client, case_id)["id"] == "pre-pr15-run"
        assert assessor.calls == 0

        # B) Legacy PR #15 run (topics-only label included in fingerprint & sector_labels_digest):
        legacy_sig_topics = _legacy_sector_labels_signature(lib.sector_labels(case_id))
        save_synthetic_run(
            "pr15-topics-only",
            digest({**base_inputs, "sector_labels": legacy_sig_topics}),
            labels_digest=digest(legacy_sig_topics),
        )
        assert client.get(f"/api/cases/{case_id}/sources").json()["stale"] is False
        start_search(client, case)
        assert wait_search(app, client, case_id)["id"] == "pr15-topics-only"
        assert assessor.calls == 0

        # C) Legacy PR #15 run (topics + issuer + period included in fingerprint):
        assert client.put(
            f"/api/sources/{src['id']}/sector",
            json={
                "topics": ["Matrícula"],
                "issuer": "Consejo Académico",
                "period": "2027-1",
                "expected_revision": 1,
            },
        ).status_code == 200
        legacy_sig_full = _legacy_sector_labels_signature(lib.sector_labels(case_id))
        save_synthetic_run(
            "pr15-full-labels",
            digest({**base_inputs, "sector_labels": legacy_sig_full}),
            labels_digest=digest(legacy_sig_full),
        )
        assert client.get(f"/api/cases/{case_id}/sources").json()["stale"] is False
        assert app.state.drafts._current(case_id)[3] is True
        start_search(client, case)
        assert wait_search(app, client, case_id)["id"] == "pr15-full-labels"
        assert assessor.calls == 0

        # D) Legacy PR #15 compatibility boundary (matches master): editing ONLY topics
        #    on a saved PR #15 run still marks it stale and re-invokes the reader once,
        #    because the PR #15 fingerprint hashed topics together with issuer/period.
        #    Once recomputed into the modern format, subsequent topics-only edits stay fresh.
        assert client.put(
            f"/api/sources/{src['id']}/sector",
            json={
                "topics": ["Matrícula", "Reglamento estudiantil"],
                "issuer": "Consejo Académico",
                "period": "2027-1",
                "expected_revision": 2,
            },
        ).status_code == 200
        assert client.get(f"/api/cases/{case_id}/sources").json()["stale"] is True
        assert app.state.drafts._current(case_id)[3] is False
        start_search(client, case)
        migrated = wait_search(app, client, case_id)
        assert migrated["id"] != "pr15-full-labels"
        assert migrated["status"] == "ready" and migrated["stale"] is False
        assert assessor.calls == 1

        # After migrating to the modern run, editing topics again reuses the saved run.
        assert client.put(
            f"/api/sources/{src['id']}/sector",
            json={
                "topics": ["Matrícula"],
                "issuer": "Consejo Académico",
                "period": "2027-1",
                "expected_revision": 3,
            },
        ).status_code == 200
        assert client.get(f"/api/cases/{case_id}/sources").json()["stale"] is False
        assert app.state.drafts._current(case_id)[3] is True
        start_search(client, case)
        assert wait_search(app, client, case_id)["id"] == migrated["id"]
        assert assessor.calls == 1

        # E) Changing issuer on the modern run invalidates it and recomputes.
        assert client.put(
            f"/api/sources/{src['id']}/sector",
            json={
                "topics": ["Matrícula"],
                "issuer": "Consejo Superior",
                "period": "2027-1",
                "expected_revision": 4,
            },
        ).status_code == 200
        assert client.get(f"/api/cases/{case_id}/sources").json()["stale"] is True
        assert app.state.drafts._current(case_id)[3] is False
        start_search(client, case)
        modern = wait_search(app, client, case_id)
        assert modern["id"] != migrated["id"]
        assert modern["status"] == "ready" and modern["stale"] is False
        assert assessor.calls == 2
