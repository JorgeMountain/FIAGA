"""Contratos de los dos adaptadores locales, sin descargar pesos durante las pruebas."""

import hashlib
import sys
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from pqrs_claro import local_ocr_engine as ocr
from pqrs_claro import ocr_models
from pqrs_claro.models import DomainError


def _png(width=90):
    output = BytesIO()
    with Image.new("RGB", (width, 40), color="white") as image:
        image.save(output, "PNG")
    return output.getvalue()


@pytest.fixture
def rapid(monkeypatch, tmp_path):
    package = tmp_path / "rapidocr"
    models = package / "models"
    models.mkdir(parents=True)
    for section, (name, _) in ocr_models._PADDLE_MODELS.items():
        content = name.encode()
        (models / name).write_bytes(content)
        monkeypatch.setitem(
            ocr_models._PADDLE_MODELS, section, (name, hashlib.sha256(content).hexdigest())
        )
    rapid = SimpleNamespace(
        __file__=str(package / "__init__.py"),
        ModelType=SimpleNamespace(SMALL="small"),
        RapidOCR=Mock(),
    )
    monkeypatch.setitem(sys.modules, "rapidocr", rapid)
    monkeypatch.setattr(ocr, "version", {"rapidocr": "3.10.1"}.__getitem__)
    return rapid.RapidOCR


def test_paddle_uses_installed_small_models_once_and_preserves_lines(rapid, tmp_path):
    png = _png()
    rapid.return_value.return_value = SimpleNamespace(txts=("Acta N.º 3", "Muñoz", "$ 1.000"))
    engine = ocr.LocalOCREngine("paddle", tmp_path, threads=2)
    rapid.assert_not_called()
    assert engine.probe() == dict(
        ready=True,
        engine="paddle",
        model="PP-OCRv6 Small",
        language="es-ES",
        version="3.10.1",
        max_dimension=3200,
    )
    for _ in range(2):
        assert engine(png) == "Acta N.º 3\nMuñoz\n$ 1.000"
    rapid.assert_called_once()
    rapid.return_value.assert_called_with(png)
    params = rapid.call_args.kwargs["params"]
    assert params["Rec.model_type"] == params["Det.model_type"] == "small"
    assert params["EngineConfig.onnxruntime.intra_op_num_threads"] == 2
    assert params["EngineConfig.onnxruntime.use_cuda"] is False
    for section, (name, _) in ocr_models._PADDLE_MODELS.items():
        assert params[f"{section}.model_path"] == str(tmp_path / "rapidocr" / "models" / name)


@pytest.mark.parametrize("missing", [True, False])
def test_paddle_does_not_start_or_download_with_bad_model(rapid, tmp_path, missing):
    model = tmp_path / "rapidocr" / "models" / "PP-OCRv6_rec_small.onnx"
    if missing:
        model.unlink()
    else:
        model.write_bytes(b"corrupto")
    with pytest.raises(DomainError, match="PP-OCRv6_rec_small"):
        ocr.LocalOCREngine("paddle", tmp_path).probe()
    rapid.assert_not_called()


def test_setup_requests_reinstallation_if_rapidocr_weights_are_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["ocr_models", "--download"])
    package = SimpleNamespace(origin=str(tmp_path / "__init__.py"))
    monkeypatch.setattr(ocr_models, "find_spec", lambda name: package)
    with pytest.raises(SystemExit) as exc:
        ocr_models.main()
    assert exc.value.code == 3


def test_indra_uses_local_tiny_in_memory_and_preserves_headers(monkeypatch, tmp_path):
    png = _png()
    decode = Mock(return_value=object())
    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace(imdecode=decode, IMREAD_GRAYSCALE=0))
    load = Mock()
    monkeypatch.setitem(sys.modules, "indra_ocr", SimpleNamespace(load=load))
    monkeypatch.setattr(ocr, "version", {"indra-ocr": "1.3.1"}.__getitem__)
    verify = Mock()
    monkeypatch.setattr(ocr, "verify_indra_tiny", verify)
    lines = ["PQRS-001", "Revisión de matrícula", "Página 1"]
    load.return_value.ocr.return_value = SimpleNamespace(
        lines=[SimpleNamespace(text=s) for s in lines]
    )
    engine = ocr.LocalOCREngine("indra", tmp_path)
    load.assert_not_called()
    assert engine(png) == "\n".join(lines)
    assert engine.probe()["model"] == "Indra Tiny"
    verify.assert_called_once_with(tmp_path / "indra-tiny")
    load.assert_called_once_with(
        path=tmp_path / "indra-tiny",
        variant="tiny",
        providers=["CPUExecutionProvider"],
        furniture=True,
        threads=4,
    )
    assert bytes(decode.call_args.args[0]) == png
    load.return_value.ocr.assert_called_once_with(decode.return_value)
    assert not list(tmp_path.iterdir())
    load.return_value.ocr.return_value = SimpleNamespace(lines=[])
    with pytest.raises(DomainError, match="texto legible"):
        engine(png)


def test_indra_fails_before_loading_incomplete_models(monkeypatch, tmp_path):
    monkeypatch.setattr(ocr, "version", {"indra-ocr": "1.3.1"}.__getitem__)
    load = Mock()
    monkeypatch.setitem(sys.modules, "indra_ocr", SimpleNamespace(load=load))
    with pytest.raises(DomainError):
        ocr.LocalOCREngine("indra", tmp_path).probe()
    load.assert_not_called()


@pytest.mark.parametrize(
    "lines", [None, (), ("  ",), ("[ILEGIBLE]", "[PÁGINA EN BLANCO]"), ("...",)]
)
def test_unreadable_output_is_not_a_success(rapid, tmp_path, lines):
    rapid.return_value.return_value = SimpleNamespace(txts=lines)
    with pytest.raises(DomainError, match="texto legible"):
        ocr.LocalOCREngine("paddle", tmp_path)(_png())


def test_invalid_raw_string_is_not_split_into_characters(rapid, tmp_path):
    rapid.return_value.return_value = SimpleNamespace(txts="[ILEGIBLE]")
    with pytest.raises(DomainError, match="transcripción inválida"):
        ocr.LocalOCREngine("paddle", tmp_path)(_png())


@pytest.mark.parametrize("data", [b"", b"no es PNG", "http://ejemplo.invalid", _png(3201)])
def test_rejects_invalid_payload_before_loading_or_invoking_engine(rapid, tmp_path, data):
    with pytest.raises(DomainError):
        ocr.LocalOCREngine("paddle", tmp_path)(data)
    rapid.assert_not_called()


def test_engine_failure_does_not_expose_input(rapid, tmp_path):
    rapid.return_value.side_effect = RuntimeError("dato confidencial")
    with pytest.raises(DomainError, match="transcribir") as caught:
        ocr.LocalOCREngine("paddle", tmp_path)(_png())
    assert "confidencial" not in str(caught.value)
