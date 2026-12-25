"""Transcripción local reanudable por documento. Nunca publica en el catálogo."""

import argparse
import gzip
import hashlib
import json
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import pymupdf

from pqrs_claro.ocr_text import has_ocr_text

DPI = 135
LIMIT = 2400
ENGINE = "windows.media.ocr/es-ES/v1"
_reader = None


def initialize():
    global _reader
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine

    _reader = OcrEngine.try_create_from_language(Language("es-ES"))
    if not _reader:
        raise RuntimeError("OCR local en español no disponible.")
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)


def ocr(pix):
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.storage.streams import Buffer

    buf = Buffer(pix.width * pix.height)
    buf.length = buf.capacity
    memoryview(buf)[:] = pix.samples_mv
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        buf, BitmapPixelFormat.GRAY8, pix.width, pix.height
    )
    try:
        found = _reader.recognize_async(bitmap).get()
        return "\n".join(line.text for line in found.lines)
    finally:
        bitmap.close()


def read_page(page, dpi=DPI):
    scale = min(dpi / 72, LIMIT / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False
    )
    if pix.is_unicolor and pix.pixel(0, 0) == (255,):
        return "blank", ""
    text = ocr(pix)
    if not has_ocr_text(text):
        return "unreadable", ""
    return "ocr", text


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def save(result, path):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(gzip.compress(json.dumps(result, ensure_ascii=False).encode(), compresslevel=1))
    tmp.replace(path)


def load(path):
    return json.loads(gzip.decompress(path.read_bytes()))


def validate(result, item):
    if (
        result["sha"] != item["sha"]
        or result["doc"] != item["doc"]
        or result["engine"] != ENGINE
        or result["dpi"] != DPI
    ):
        raise ValueError("Transcripción de otra edición.")
    if [p[0] for p in result["pages"]] != list(range(1, item["pages"] + 1)):
        raise ValueError("Faltan ubicaciones de páginas.")
    for _, state, content in result["pages"]:
        if state not in {"blank", "ocr", "unreadable", "error"} or (state == "ocr") != has_ocr_text(
            content
        ):
            raise ValueError("Estado incoherente de lectura.")


def process(job):
    item, folder = job
    sha = item["sha"]
    path = folder / (sha + ".json.gz")
    src = Path(item["path"])
    if path.is_file():
        record = load(path)
    else:
        if src.stem != sha or digest(src) != sha:
            raise ValueError("El original cambió.")
        pages = []
        with pymupdf.open(src) as pdf:
            if len(pdf) != item["pages"] or pdf.needs_pass:
                raise ValueError("El documento no corresponde al inventario.")
            for i in range(len(pdf)):
                try:
                    state, content = read_page(pdf[i])
                except (RuntimeError, ValueError, OSError, ArithmeticError, IndexError):
                    state, content = "error", ""
                pages.append((i + 1, state, content))
                if i % 30 == 29:
                    pymupdf.TOOLS.store_shrink(80)
        record = dict(sha=sha, doc=item["doc"], engine=ENGINE, dpi=DPI, pages=pages)
        validate(record, item)
        save(record, path)
    validate(record, item)
    return Counter(p[1] for p in record["pages"])


def census(work):
    rows = [
        json.loads(line)
        for line in (work / "pending.jsonl").read_text(encoding="utf8").splitlines()
    ]
    stats = json.loads((work / "pending-stats.json").read_text())
    if (
        len(set(r["sha"] for r in rows)) != len(rows)
        or sum(r["pages"] for r in rows) != stats["pages"]
        or len(rows) != 11748
    ):
        raise ValueError("Inventario incompleto.")
    return rows


def run(work, workers):
    folder = work / "ocr"
    folder.mkdir(exist_ok=True)
    rows = census(work)
    todo = [r for r in rows if r["status"] == "ready"]
    # Distribuir documentos largos entre procesos. Las tareas pequeñas liberan memoria.
    todo.sort(key=lambda r: (int(r["sha"][:2], 16) // 4, -r["pages"], r["sha"]))
    counts = Counter()
    start = last = time.monotonic()
    with ProcessPoolExecutor(max_workers=workers, initializer=initialize) as pool:
        tasks = {pool.submit(process, (r, folder)): r for r in todo}
        for i, task in enumerate(as_completed(tasks), 1):
            if (work / "STOP-ocr").exists():
                for other in tasks:
                    other.cancel()
                return
            counts.update(task.result())
            now = time.monotonic()
            if now - last > 10 or i == len(tasks):
                last = now
                print(
                    i,
                    round(now - start),
                    sum(counts.values()),
                    round(sum(counts.values()) / (now - start), 2),
                    dict(counts),
                    flush=True,
                )
    if sum(counts.values()) != sum(r["pages"] for r in todo):
        raise ValueError("Faltan páginas de la selección.")
    (work / "ocr-stats.json").write_text(
        json.dumps(dict(docs=len(todo), pages=counts, seconds=time.monotonic() - start)),
        encoding="utf8",
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("work", type=Path)
    cli.add_argument("--workers", default=10, type=int)
    args = cli.parse_args()
    run(args.work, args.workers)
