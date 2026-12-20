"""Lectura de impresos en CPU, sin descargas ni envío de páginas a terceros."""

from __future__ import annotations

from importlib.metadata import version
from pathlib import Path

from .image_ocr import validate_image
from .models import DomainError
from .ocr_models import verify_indra_tiny, verify_paddle_small
from .ocr_text import has_ocr_text

MAX_DIMENSION = 3200


def _load_paddle(threads: int):
    import rapidocr

    models = Path(rapidocr.__file__).parent / "models"
    params = {
        "Global.log_level": "error",
        "Det.model_type": rapidocr.ModelType.SMALL,
        "Rec.model_type": rapidocr.ModelType.SMALL,
        "EngineConfig.onnxruntime.use_cuda": False,
        "EngineConfig.onnxruntime.intra_op_num_threads": threads,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    }
    params.update(verify_paddle_small(models))
    reader = rapidocr.RapidOCR(params=params)

    def read(png: bytes) -> str:
        lines = reader(png).txts
        if lines is not None and not isinstance(lines, (tuple, list)):
            raise DomainError("RapidOCR devolvió una transcripción inválida.")
        return "\n".join(lines or ())

    return read


def _load_indra(directory: Path, threads: int):
    verify_indra_tiny(directory)
    import cv2
    import indra_ocr
    import numpy as np

    converter = indra_ocr.load(
        path=directory,
        variant="tiny",
        providers=["CPUExecutionProvider"],
        threads=threads,
        furniture=True,
    )

    def read(png: bytes) -> str:
        # El mismo canal de grises que Converter.convert, sin persistir el anexo.
        gray = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if gray is None:
            raise DomainError("No se pudo decodificar la página PNG para Indra Tiny.")
        page = converter.ocr(gray)
        return "\n".join(line.text for line in page.lines)

    return read


class LocalOCREngine:
    """Adaptador para un proceso de OCR que atiende una página a la vez."""

    def __init__(self, engine: str, model_dir: Path, threads: int = 4):
        if engine not in ("paddle", "indra"):
            raise DomainError("El motor de OCR local debe ser paddle o indra.")
        if type(threads) is not int or threads < 1:
            raise DomainError("El OCR local requiere un número positivo de hilos.")
        self.engine = engine
        self.model_dir = Path(model_dir)
        self.threads = threads
        self._read = None
        self._version = None

    def probe(self) -> dict:
        paddle = self.engine == "paddle"
        model = "PP-OCRv6 Small" if paddle else "Indra Tiny"
        if self._read is None:
            try:
                self._version = version("rapidocr" if paddle else "indra-ocr")
                self._read = (
                    _load_paddle(self.threads)
                    if paddle
                    else _load_indra(self.model_dir / "indra-tiny", self.threads)
                )
            except DomainError:
                raise
            except Exception:
                raise DomainError(
                    f"No se pudo iniciar {model}. Revisa la instalación con scripts/setup.ps1."
                ) from None
        return {
            "ready": True,
            "engine": self.engine,
            "model": model,
            "version": self._version,
            "language": "es-ES",
            "max_dimension": MAX_DIMENSION,
        }

    def __call__(self, png_bytes: bytes) -> str:
        if not isinstance(png_bytes, bytes) or not png_bytes:
            raise DomainError("Se esperaba una página PNG para el OCR local.")
        if max(validate_image(png_bytes, ".png")) > MAX_DIMENSION:
            raise DomainError("La página supera las dimensiones admitidas por el OCR local.")
        self.probe()
        try:
            text = self._read(png_bytes)
        except DomainError:
            raise
        except Exception:
            raise DomainError("El OCR local no pudo transcribir la página.") from None
        if not has_ocr_text(text):
            raise DomainError("El OCR local no obtuvo texto legible. La página queda pendiente.")
        return text
