"""Contrato, instalación y lectura de las muestras ficticias con los motores reales."""

import hashlib
import os
from contextlib import contextmanager
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from test_app import FakeIdentifier
from test_preanalysis import FakePreanalysis

from pqrs_claro import ocr_models
from pqrs_claro.app import create_app
from pqrs_claro.config import ROOT, Settings
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.local_ocr import OCRProcess, create_local_ocr
from pqrs_claro.models import DomainError
from pqrs_claro.ocr_text import has_ocr_text

SCAN = ROOT / "examples" / "escaneado.pdf"
NATIVE = ROOT / "examples" / "sin_fecha.pdf"


@pytest.mark.parametrize(
    "value",
    [None, 22, "", " \n", "???", "[Sin texto]", "[ILEGIBLE]\n[página en blanco]", "\u200b"],
)
def test_no_ocr_content_cannot_be_accepted(value):
    assert not has_ocr_text(value)
    with pytest.raises(DomainError, match="no pudo leerse"):
        PDFExtractor(lambda _: value).extract(str(SCAN))


def test_short_text_and_partial_markers_are_preserved():
    for value in ("7", "Sí", "Firma [ILEGIBLE]"):
        [page] = PDFExtractor(lambda _: value).extract(str(SCAN))
        assert page.text == value and page.needs_review


def test_indra_download_verifies_before_replacing_and_reuses_valid_files(tmp_path, monkeypatch):
    expected = b"modelo de prueba"
    target = tmp_path / "det.onnx"
    target.write_bytes(b"anterior")
    monkeypatch.setattr(ocr_models, "FILES", {target.name: hashlib.sha256(expected).hexdigest()})
    downloads = iter([b"datos incorrectos", expected])

    @contextmanager
    def stream(method, url, **kwargs):
        assert url == f"{ocr_models.BASE_URL}/det.onnx"
        yield httpx.Response(200, content=next(downloads), request=httpx.Request(method, url))

    monkeypatch.setattr(ocr_models.httpx, "stream", stream)
    with pytest.raises(DomainError, match="validación"):
        ocr_models.install_indra_tiny(tmp_path)
    assert target.read_bytes() == b"anterior"
    assert list(tmp_path.iterdir()) == [target]
    ocr_models.install_indra_tiny(tmp_path)
    assert target.read_bytes() == expected
    ocr_models.install_indra_tiny(tmp_path)  # No solicita una tercera descarga.


def test_local_engine_selection_and_failed_worker_cleanup(tmp_path):
    with pytest.raises(DomainError, match="desconocido"):
        create_local_ocr("remoto")
    with pytest.raises(DomainError, match="idioma"):
        create_local_ocr("paddle", language="en-US")
    assert create_local_ocr("windows", language="es-MX").language == "es-MX"
    worker = OCRProcess("pqrs_claro.local_ocr_worker", "indra", str(tmp_path))
    with pytest.raises(DomainError, match="Indra Tiny"):
        worker.probe()
    assert worker._process is None


def test_process_start_failure_reports_pending_page(monkeypatch):
    denied = Mock(side_effect=PermissionError("ruta privada"))
    monkeypatch.setattr("pqrs_claro.local_ocr.subprocess.Popen", denied)
    worker = create_local_ocr("paddle")
    with pytest.raises(DomainError, match="Página 1: No se pudo iniciar") as error:
        PDFExtractor(worker).extract(str(SCAN))
    assert "ruta privada" not in str(error.value)
    assert worker._process is None


@pytest.mark.parametrize("operation", ["tempfile.TemporaryDirectory", "Path.write_bytes"])
def test_temp_failure_never_sends_an_incomplete_page(operation, tmp_path, monkeypatch):
    worker = create_local_ocr("indra")
    process = worker._process = Mock()
    process.poll.return_value = None
    monkeypatch.setattr("pqrs_claro.local_ocr.tempfile.tempdir", str(tmp_path))
    with monkeypatch.context() as patch:
        failure = Mock(side_effect=OSError("ruta privada"))
        patch.setattr(f"pqrs_claro.local_ocr.{operation}", failure)
        with pytest.raises(DomainError, match="archivo temporal") as error:
            worker(b"png")
    assert "ruta privada" not in str(error.value)
    process.stdin.write.assert_not_called()
    assert not list(tmp_path.iterdir())
    worker._responses.put('{"ok": true, "text": "Reintento"}')
    assert worker(b"png") == "Reintento"
    worker.close()


def test_timeout_stops_worker_and_next_call_restarts(tmp_path, monkeypatch):
    stub = tmp_path / "test_ocr_worker_stub.py"
    stub.write_text(
        "import json, sys, time\n"
        "print(json.dumps({'ready': True}), flush=True)\n"
        "for message in sys.stdin:\n"
        "    if 'delay' in sys.argv: time.sleep(10)\n"
        "    print(json.dumps({'ok': True, 'text': 'Prueba'}), flush=True)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path) + os.pathsep + os.getenv("PYTHONPATH", ""))
    with OCRProcess(stub.stem, "delay") as worker:
        process = worker._process
        worker.timeout = 0.1
        with pytest.raises(DomainError, match="tiempo máximo"):
            worker(b"png")
        assert process.poll() is not None and worker._process is None
        worker._command.pop()
        worker.timeout = 10
        assert worker(b"png") == "Prueba"
        restarted = worker._process
    assert restarted.poll() is not None


def test_default_paddle_preanalysis_and_identification_without_api_key(tmp_path):
    identifier = FakeIdentifier()
    app = create_app(
        Settings(data_dir=tmp_path),
        identifier=identifier,
        preanalysis_engine=FakePreanalysis(),
    )
    with TestClient(app):
        service = app.state.service
        worker = service.extractor.ocr_provider
        [native] = service.extractor.extract(str(NATIVE))
        assert native.method == "native" and worker._process is None
        case = app.state.store.create("escaneado.pdf", SCAN.read_bytes())
        cid = case["id"]
        app.state.preanalysis.run(cid)
        record = app.state.preanalysis.saved(cid)
        assert record["status"] == "ready", record["error"]
        assert not record["error"]
        [page] = record["pages"]
        assert page["method"] == "ocr" and page["needs_review"]
        assert "horario de atención" in page["text"]
        assert worker.probe()["model"] == "PP-OCRv6 Small"
        process = worker._process
        with pytest.raises(DomainError):
            worker(b"no es una imagen")
        service.run(cid)
        saved = app.state.store.get(cid)
        assert identifier.calls == 1 and saved["status"] == "needs_review"
        assert saved["pages"] == [page]
        assert app.state.store.original(cid).read_bytes() == SCAN.read_bytes()
        assert worker._process is process
    assert process.poll() is not None


@pytest.mark.skipif(
    not (ocr_models.MODEL_DIR / "indra-tiny").is_dir(),
    reason="Instala los pesos de Indra Tiny con scripts/setup.ps1.",
)
def test_default_indra_stores_scan_and_marks_original_for_review(tmp_path):
    app = create_app(Settings(data_dir=tmp_path), identifier=FakeIdentifier())
    with TestClient(app) as client:
        worker = app.state.library.pdf_extractor.ocr_provider
        assert worker._process is None
        response = client.post(
            "/api/sources",
            data={"category": "institutional_norm", "title": "Ensayo", "origin": "Prueba"},
            files={"file": ("ejemplo.pdf", SCAN.read_bytes(), "application/pdf")},
        )
        assert response.status_code == 201, response.text
        source = response.json()
        assert source["extraction_engine"]["model"] == "Indra Tiny"
        assert source["review_status"] == "pending"
        [page] = app.state.library.get(source["id"])["pages"]
        assert page["method"] == "ocr" and page["needs_review"]
        assert "horario de atención" in page["text"]
        process = worker._process
    assert process.poll() is not None


def test_injected_case_extractor_remains_owned_by_caller(tmp_path, monkeypatch):
    factory = Mock()
    monkeypatch.setattr("pqrs_claro.service.create_local_ocr", factory)
    extractor = Mock()
    app = create_app(Settings(data_dir=tmp_path), extractor=extractor)
    with TestClient(app):
        assert app.state.service.extractor is extractor
    factory.assert_not_called()
    extractor.close.assert_not_called()
