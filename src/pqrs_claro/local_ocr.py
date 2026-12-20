"""Procesos locales de OCR con arranque diferido y tiempo máximo por página."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from .models import DomainError
from .ocr_models import MODEL_DIR
from .ocr_text import has_ocr_text


class OCRProcess:
    """Worker local reutilizable. Cada transcripción sigue necesitando revisión humana."""

    def __init__(self, module: str, *args: str, timeout=45.0):
        self._command = [sys.executable, "-m", module, *args]
        self.timeout = timeout
        self.capabilities = {}
        self._process = None
        self._responses = queue.Queue()
        self._lock = threading.RLock()

    def _start(self):
        if self._process is not None and self._process.poll() is None:
            return
        if self._process is not None:
            self.close()
        self._responses = queue.Queue()
        try:
            self._process = subprocess.Popen(
                self._command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                encoding="utf-8",
                text=True,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except OSError:
            raise DomainError(
                "No se pudo iniciar el proceso de OCR local. Revisa la instalación y los permisos."
            ) from None
        responses = self._responses
        process = self._process

        def read_responses():
            try:
                for line in process.stdout:
                    responses.put(line)
            finally:
                responses.put(None)

        threading.Thread(target=read_responses, daemon=True).start()
        ready = self._receive()
        if not ready.get("ready"):
            self.close()
            raise DomainError(ready.get("error") or "No se pudo iniciar el OCR local.")
        self.capabilities = ready

    def _receive(self):
        try:
            line = self._responses.get(timeout=self.timeout)
        except queue.Empty:
            self.close()
            raise DomainError("El OCR local excedió el tiempo máximo; la página quedó pendiente.")
        if line is None:
            self.close()
            raise DomainError("El proceso de OCR local terminó sin devolver una transcripción.")
        try:
            result = json.loads(line)
            if not isinstance(result, dict):
                raise ValueError
            return result
        except (ValueError, TypeError):
            self.close()
            raise DomainError("El OCR local devolvió una respuesta inválida.") from None

    def probe(self):
        with self._lock:
            self._start()
            return dict(self.capabilities)

    def _request(self, path: Path):
        try:
            self._process.stdin.write(json.dumps({"path": str(path)}) + "\n")
            self._process.stdin.flush()
        except (OSError, ValueError):
            self.close()
            raise DomainError("No se pudo comunicar con el OCR local.") from None
        return self._receive()

    def __call__(self, png_bytes):
        with self._lock:
            self._start()
            try:
                with tempfile.TemporaryDirectory(prefix="pqrs-ocr-") as folder:
                    path = Path(folder) / "page.png"
                    path.write_bytes(png_bytes)
                    result = self._request(path)
            except OSError:
                raise DomainError(
                    "No se pudo usar el archivo temporal del OCR local. "
                    "Revisa el espacio disponible y los permisos."
                ) from None
            if not result.get("ok"):
                raise DomainError(result.get("error") or "No se pudo leer la página con OCR local.")
            text = result.get("text")
            if not has_ocr_text(text):
                raise DomainError("El OCR local no obtuvo texto legible. Página pendiente.")
            return text

    def close(self):
        with self._lock:
            process, self._process = self._process, None
            self.capabilities = {}
            if process is None:
                return
            if process.stdin:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
            if process.stdout:
                process.stdout.close()

    def __enter__(self):
        self.probe()
        return self

    def __exit__(self, *_):
        self.close()


def create_local_ocr(engine: str, *, language="es-ES") -> OCRProcess:
    """Seleccionar motor no carga modelos ni requiere red para los PDF nativos."""
    if engine == "windows":
        from .windows_ocr import WindowsOCR

        return WindowsOCR(language)
    if engine not in {"paddle", "indra"}:
        raise DomainError("Motor de OCR local desconocido.")
    if language != "es-ES":
        raise DomainError("La opción de cambiar el idioma solo se aplica al motor windows.")
    return OCRProcess("pqrs_claro.local_ocr_worker", engine, str(MODEL_DIR))
