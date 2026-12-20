"""Proveedor opcional que utiliza el reconocimiento instalado en Windows."""

import os

from .local_ocr import OCRProcess
from .models import DomainError


class WindowsOCR(OCRProcess):
    def __init__(self, language="es-ES", timeout=45.0):
        self.language = language
        super().__init__("pqrs_claro.windows_ocr_worker", language, timeout=timeout)

    def _start(self):
        if os.name != "nt":
            raise DomainError(
                "Este motor requiere Windows con reconocimiento de texto instalado."
            )
        super()._start()
