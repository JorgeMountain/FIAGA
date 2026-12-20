"""Un motor por proceso. Solo intercambia rutas temporales y resultados por JSON."""

import json
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path

from .models import DomainError


def emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def run(engine: str, model_dir: Path):
    os.environ.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    try:
        # Las bibliotecas de inferencia pueden imprimir avisos durante su carga.
        with redirect_stdout(sys.stderr):
            from .local_ocr_engine import LocalOCREngine

            reader = LocalOCREngine(engine, model_dir)
            info = reader.probe()
        emit(info)
    except DomainError as exc:
        emit({"ready": False, "error": str(exc)})
        return
    except Exception:
        emit({"ready": False, "error": "No se pudo iniciar el OCR. Ejecuta scripts/setup.ps1."})
        return

    for line in sys.stdin:
        try:
            png = Path(json.loads(line)["path"]).read_bytes()
            with redirect_stdout(sys.stderr):
                text = reader(png)
            emit({"ok": True, "text": text})
        except DomainError as exc:
            emit({"ok": False, "error": str(exc)})
        except Exception:
            emit({"ok": False, "error": "Falló la lectura local. La página queda pendiente."})


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    run(sys.argv[1], Path(sys.argv[2]))
