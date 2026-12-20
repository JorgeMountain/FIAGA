"""Verifica los modelos locales de OCR e instala Indra Tiny en modo de descarga."""

import argparse
import hashlib
from importlib.util import find_spec
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx

from .config import ROOT
from .models import DomainError

MODEL_DIR = ROOT / ".runtime" / "ocr"
# RapidOCR 3.10.1 incluye tres modelos. El reconocedor incorpora el diccionario.
# Usar rutas explícitas evita que RapidOCR intente descargar modelos ausentes.
_PADDLE_MODELS = {
    "Det": (
        "PP-OCRv6_det_small.onnx",
        "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    ),
    "Cls": (
        "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
        "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    ),
    "Rec": (
        "PP-OCRv6_rec_small.onnx",
        "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
    ),
}

# Datalab Indra Tiny v1 (Apache-2.0). No usar los pesos de la variante predeterminada.
REVISION = "3ad0f39b22b21028792139f257a80986b51ea51b"
BASE_URL = f"https://huggingface.co/datalab-to/indra-tiny/resolve/{REVISION}"
FILES = {
    "det.onnx": "3b7af3238a3fdc7edb042a169b977bcc9fa24675ba89d580e0603c4ba4132c82",
    "meta.json": "269982c8d877324427ab90c2a99b3d07995a168e8f3873e5ef8cedcb6886e3bd",
    "order.onnx": "bed19d0e6d1fdc4b536d920765efdcd68362c9a81033c1e793b39720d88b064c",
    "orient.onnx": "1d3b50d64ac37774475db48511ae2c0e8819e0728df3af43bde4dd5138773592",
    "rec.onnx": "b8606c991c411b4f7c95dbe0b87d4de952bcb1fe418190ddfbc53a5080d17019",
    "table_verify.json": "3aa1e21044109c17d46842f8306b68c4919e506840fa3a76ba071ca2c850edd9",
    "tsr_rel.onnx": "587225948bd8dd39be9cdb41d932084dd35a33f16258cba2cc2609059899a0a1",
    "tsr_split.onnx": "644528ba4c613967dad4ad2b3d7c71e59b7a193b7f785b23858d14bff9425371",
}


def _valid(path: Path, digest: str) -> bool:
    try:
        with path.open("rb") as file:
            return hashlib.file_digest(file, "sha256").hexdigest() == digest
    except OSError:
        return False


def verify_paddle_small(directory: Path | None = None) -> dict[str, str]:
    if directory is None:
        package = find_spec("rapidocr")
        if package is None or not package.origin:
            raise DomainError(r"Falta RapidOCR. Ejecuta .\scripts\setup.ps1 para instalarlo.")
        directory = Path(package.origin).parent / "models"
    params = {}
    for section, (name, digest) in _PADDLE_MODELS.items():
        path = directory / name
        if not _valid(path, digest):
            raise DomainError(
                f"Falta un archivo válido de PP-OCRv6 Small ({name}). "
                r"Ejecuta .\scripts\setup.ps1 para reparar RapidOCR."
            )
        params[f"{section}.model_path"] = str(path)
    return params


def verify_indra_tiny(directory: Path) -> None:
    for name, digest in FILES.items():
        if not _valid(directory / name, digest):
            raise DomainError(
                f"Falta un archivo válido de Indra Tiny ({name}). "
                r"Ejecuta .\scripts\setup.ps1 para reparar el OCR local."
            )


def install_indra_tiny(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        target = directory / name
        if _valid(target, digest):
            continue
        # Only public model files are requested. A failed download never replaces a model.
        with NamedTemporaryFile(dir=directory, delete_on_close=False) as tmp:
            with httpx.stream("GET", f"{BASE_URL}/{name}", follow_redirects=True, timeout=45) as r:
                r.raise_for_status()
                for block in r.iter_bytes():
                    tmp.write(block)
                    if tmp.tell() > 2_000_000:
                        raise DomainError(f"Descarga demasiado grande para Indra Tiny ({name}).")
            tmp.close()
            path = Path(tmp.name)
            if not _valid(path, digest):
                raise DomainError(f"La descarga de Indra Tiny no superó la validación ({name}).")
            path.replace(target)
    verify_indra_tiny(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true", help="Instalar los pesos faltantes.")
    args = parser.parse_args()
    try:
        verify_paddle_small()
    except DomainError as exc:
        # El instalador puede reparar los archivos del paquete sin repetir otras descargas.
        parser.exit(3, f"{exc}\n")
    try:
        action = install_indra_tiny if args.download else verify_indra_tiny
        action(MODEL_DIR / "indra-tiny")
    except DomainError as exc:
        parser.error(str(exc))
    except (httpx.HTTPError, OSError):
        parser.error("No se pudo preparar Indra Tiny. Revisa la conexión y los permisos locales.")
    print("Modelos verificados por SHA-256. PP-OCRv6 Small e Indra Tiny v1.")


if __name__ == "__main__":
    main()
