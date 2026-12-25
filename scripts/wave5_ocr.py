"""Revisión local del lote 04 por huella, sin escrituras en archivos ni catálogos."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
import zipfile
import zlib
from collections import Counter
from contextlib import closing
from io import BytesIO
from pathlib import Path

from lxml import etree

from pqrs_claro.wave2_archive import ARCHIVE
from pqrs_claro.wave3_financial import _readonly
from scripts.wave4_inventory import check_aliases, plan_pdf, recovered_pages, save

ROOT = Path("D:/fiaga_ola5")
PREV = Path("D:/fiaga_ola4")
KEY = re.compile("[a-f0-9]{64}")


def load(file):
    return json.loads(file.read_text(encoding="utf8"))


def inventory(base=PREV):
    selection = load(base / "inventory" / "lots" / "04_documental.json")
    if (
        len(selection) != len(set(selection))
        or not selection
        or any(not KEY.fullmatch(s) for s in selection)
    ):
        raise ValueError("Inventario inválido")
    profile = load(base / "inventory" / "profile.json")
    with closing(_readonly(base / "audit_post" / "archivo.sqlite")) as db:
        files = {
            s: (file, ext, size)
            for s, file, ext, size in db.execute(
                """
            select sha256,ruta_destino,extension,bytes from binarios
            where motivo='sin_catalogar' and not sensible and prioridad=4 and presente
              and coincide_tamano and coincide_nombre and extension in ('pdf','docx')
              and sha256 in (select value from json_each(?))""",
                (json.dumps(selection),),
            )
        }
        if set(files) != set(selection):
            raise ValueError("Faltan huellas autorizadas")
        check_aliases(db, selection)
    result = {}
    for s in selection:
        ext, size, risk, aliases, copies, family, score, pilot = profile[s]
        if files[s][1:] != (ext, size) or copies != 1 or aliases < 1 or risk:
            raise ValueError("Origen o clasificación inconsistente")
        result[s] = (*files[s], family, score, pilot)
    return result


def content(row, sha, archive=ARCHIVE):
    file = Path(row[0]).resolve(strict=True)
    if (
        not file.is_relative_to((archive / "sin_prioridad").resolve())
        or file.stem != sha
        or file.suffix.lower() != "." + row[1]
        or file.stat().st_size != row[2]
    ):
        raise ValueError("Identidad de archivo inesperada")
    data = file.read_bytes()
    if len(data) != row[2] or hashlib.sha256(data).hexdigest() != sha:
        raise ValueError("La huella del archivo cambió")
    return data


def repair(data):
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        return "conversion", None
    try:
        with zipfile.ZipFile(BytesIO(data)) as z:
            info = z.getinfo("word/document.xml")
            if info.file_size > 16 * 1024 * 1024 or info.flag_bits & 1:
                return "protegido_o_grande", None
            z.read(info)
    except KeyError:
        return "sin_cuerpo", None
    except (zipfile.BadZipFile, RuntimeError, zlib.error, ValueError, EOFError):
        try:
            return "recuperado", recovered_pages(data)
        except (ValueError, etree.XMLSyntaxError, zlib.error):
            return "no_verificado", None
    return "contenedor_valido", None


def word(files, root=ROOT):
    start = time.monotonic()
    out = root / "docx"
    out.mkdir(parents=True, exist_ok=True)
    counts = Counter()
    for sha, row in files.items():
        if row[1] != "docx":
            continue
        counts["total"] += 1
        if row[2] > 50_000_000:
            counts["fuera_de_limite"] += 1
            continue
        result, pages = repair(content(row, sha))
        counts[result] += 1
        if pages:
            record = dict(sha256=sha, method="recovered", needs_review=True, pages=pages)
            file = out / (sha + ".json")
            if not file.exists():
                save(file, record)
            if load(file) != record:
                raise ValueError("Extracción anterior no reproducible")
            counts["paginas"] += len(pages)
    counts["seconds"] = round(time.monotonic() - start, 2)
    save(root / "docx-stats.json", counts)
    print(dict(counts), flush=True)
    return counts


HIGH = {"acta", "modificacion", "ejecucion", "convenio", "normativa"}


def order(files):
    """Primero instrumentos y actos de ejecución, luego una mezcla de las otras series."""
    from collections import defaultdict, deque

    groups = defaultdict(deque)
    for s, row in files.items():
        if row[1] != "pdf":
            continue
        kind = row[3]
        group = "instrumento" if kind in HIGH or row[5] else kind
        groups[group].append(s)
    for group, rows in groups.items():
        groups[group] = deque(
            sorted(
                rows,
                key=lambda s: (
                    files[s][2] > 2_000_000,
                    files[s][2] > 500_000,
                    -files[s][4],
                    files[s][2],
                    s,
                ),
            )
        )
    while any(groups.values()):
        initial = ["instrumento", "contrato", "dependencia", "resolucion"]
        for key in initial + sorted(set(groups) - set(initial)):
            ratio = {"instrumento": 12, "contrato": 4, "dependencia": 2, "resolucion": 2}.get(
                key, 1
            )
            for _ in range(min(len(groups[key]), ratio)):
                yield groups[key].popleft()


def inspect_pdf(data, limit):
    import pymupdf

    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.is_encrypted:
                return "encrypted", None
            if not doc.is_pdf or not doc.page_count:
                return "invalid", None
            if doc.page_count > limit:
                return "long", None
        q = plan_pdf(data)
    except (ValueError, RuntimeError, OSError):
        return "invalid", None
    if not q["required_pages"]:
        return "native", None
    return "mixed" if q["good_pages"] else "scan", q


def detect(files, root=ROOT, seconds=1200, chunk=128):
    from itertools import islice

    import pymupdf

    start = time.monotonic()
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    plans = root / "ocr-plans"
    plans.mkdir(exist_ok=True, parents=True)
    checkpoints = sorted(plans.glob("part-*.json"))
    counts = Counter(load(checkpoints[-1])["counts"] if checkpoints else {})
    counts.pop("stopped", None)
    prior_seconds = counts["seconds"]
    queue = {}
    sequence = len(checkpoints)
    if (plans / "done.json").is_file():
        (plans / "done.json").rename(plans / f"resume-{time.time_ns()}.json")
    last = counts["inspected"]

    def checkpoint():
        nonlocal sequence, queue
        sequence += 1
        counts["seconds"] = round(prior_seconds + time.monotonic() - start, 2)
        save(plans / f"part-{sequence:05d}.json", dict(counts=counts, queue=queue))
        print(json.dumps(counts), flush=True)
        queue = {}

    for sha in islice(order(files), last, None):
        if time.monotonic() - start > seconds or (root / "STOP-ocr").is_file():
            counts["stopped"] += 1
            break
        row = files[sha]
        counts["inspected"] += 1
        if row[2] > 20_000_000:
            counts["oversize"] += 1
        else:
            limit = 12 if row[3] in HIGH or row[5] else 3
            status, q = inspect_pdf(content(row, sha), limit)
            counts[status] += 1
            if q:
                counts["planned_pages"] += len(q["required_pages"])
                queue[sha] = q
        if counts["inspected"] % chunk == 0:
            checkpoint()
    if counts["inspected"] % chunk and counts["inspected"] != last:
        checkpoint()
    save(plans / "done.json", counts)
    return counts


def jobs(root, files, deadline):
    from heapq import heappop, heappush

    plans = root / "ocr-plans"
    sequence = 1
    ready = []
    finished = {p.stem for p in (root / "ocr").glob("*.json")}
    while time.monotonic() < deadline and not (root / "STOP-ocr").exists():
        while (path := plans / f"part-{sequence:05d}.json").is_file():
            for sha, q in load(path)["queue"].items():
                if sha not in files or files[sha][1] != "pdf":
                    raise ValueError("Documento fuera del plan de OCR.")
                if sha in finished:
                    continue
                cost = len(q["required_pages"])
                rank = (
                    bool(q["good_pages"]),
                    cost > 3,
                    files[sha][3] not in HIGH,
                    cost,
                    -files[sha][4],
                    sha,
                )
                heappush(ready, (rank, sha, q))
            sequence += 1
        if not ready:
            if (plans / "done.json").is_file():
                break
            time.sleep(1)
            continue
        _, sha, q = heappop(ready)
        if not (root / "ocr" / (sha + ".json")).exists():
            yield sha, q


def grayscale(doc, number):
    """Indra usa escala de grises. Renderizar directamente a ese espacio de color."""
    import cv2
    import numpy as np
    import pymupdf

    page = doc[number - 1]
    scale = min(160 / 72, 3199 / max(page.rect.width, page.rect.height))
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False
    )
    if pix.is_unicolor and pix.pixel(0, 0) == (255,):
        return None
    array = np.frombuffer(pix.samples_mv, dtype=np.uint8).reshape(pix.height, pix.width)
    ok, png = cv2.imencode(".png", array, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    return png.tobytes() if ok else pix.tobytes("png")


def transcribe(files, root=ROOT, workers=3, budget=3000, seconds=780, label="first"):
    import threading
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    import pymupdf

    from pqrs_claro.wave2_ocr import _reader, _recognize

    if workers not in (1, 2, 3) or not re.fullmatch("[a-z0-9_]+", label) or budget < 1:
        raise ValueError("Configuración de OCR inválida")
    out = root / "ocr"
    out.mkdir(exist_ok=True, parents=True)
    start = time.monotonic()
    deadline = start + seconds
    counts = Counter()
    processed = {}
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    with ExitStack() as stack:
        readers = deque(stack.enter_context(_reader("indra", 2)) for _ in range(workers))
        local = threading.local()

        def assign():
            local.read = readers.popleft()
            local.read.timeout = 14

        def invoke(png):
            if png is None:
                return "blank", ""
            try:
                return _recognize(local.read, png)[:2]
            except Exception:
                return "failed", ""

        pool = stack.enter_context(ThreadPoolExecutor(max_workers=workers, initializer=assign))
        pending = deque()

        def consume():
            sha, q, tasks = pending.popleft()
            result = dict(sha256=sha, **q, pages=[], failed_pages=[], blank_pages=[])
            for n, f in tasks.items():
                status, literal = f.result() if f else ("failed", "")
                counts[status] += 1
                if status == "ocr":
                    result["pages"].append(
                        dict(page_no=n, method="ocr", needs_review=True, literal_text=literal)
                    )
                else:
                    result[status + "_pages"].append(n)
            if sorted(tasks) != q["required_pages"]:
                raise ValueError("Páginas incompletas")
            save(out / (sha + ".json"), result)
            processed[sha] = q
            counts["complete"] += 1
            counts["seconds"] = round(time.monotonic() - start, 2)
            if counts["complete"] % 20 == 0:
                print(json.dumps(counts), flush=True)

        for sha, q in jobs(root, files, deadline):
            if time.monotonic() >= deadline - 18 or (root / "STOP-ocr").is_file():
                break
            if counts["scheduled"] >= budget:
                break
            if counts["scheduled"] + len(q["required_pages"]) > budget:
                continue
            data = content(files[sha], sha)
            if plan_pdf(data) != q:
                raise ValueError("No se pudo revalidar el plan de páginas")
            tasks = {}
            with pymupdf.open(stream=data, filetype="pdf") as doc:
                for n in q["required_pages"]:
                    try:
                        png = grayscale(doc, n)
                        tasks[n] = pool.submit(invoke, png)
                    except (OSError, ValueError, RuntimeError):
                        tasks[n] = None
            counts["scheduled"] += len(tasks)
            pending.append((sha, q, tasks))
            while sum(len(item[2]) for item in pending) >= workers * 2:
                consume()
        while pending:
            consume()
    counts["seconds"] = round(time.monotonic() - start, 2)
    save(root / f"ocr-queue-{label}.json", processed)
    save(root / f"ocr-stats-{label}.json", counts)
    print(json.dumps(counts), flush=True)
    return counts


def final_round(hour, minute):
    from datetime import datetime

    stop = datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
    files = inventory()
    while not (ROOT / "ocr-stats-second.json").exists():
        if datetime.now() >= stop:
            raise TimeoutError("No terminó el tramo previo")
        time.sleep(2)
    seconds = int((stop - datetime.now()).total_seconds())
    if seconds > 25:
        transcribe(files, seconds=seconds, label="third")


def validate_result(record, sha):
    if record["sha256"] != sha or record["error"] or not record["total_pages"]:
        raise ValueError("Identidad de resultado OCR inválida")
    required = record["required_pages"]
    revisable = record["pages"]
    done = [x["page_no"] for x in revisable] + record["blank_pages"] + record["failed_pages"]
    if (
        not required
        or required != sorted(set(done))
        or len(done) != len(required)
        or min(done) < 1
        or max(done) > record["total_pages"]
    ):
        raise ValueError("Cobertura de páginas inconsistente")
    if any(
        x["method"] != "ocr" or x["needs_review"] is not True or not x["literal_text"].strip()
        for x in revisable
    ):
        raise ValueError("Método o estado de revisión imprevisto")


def report(files, root=ROOT):
    groups = Counter()
    outcomes = Counter()
    seen = set()
    for f in sorted((root / "ocr").glob("*.json")):
        if not KEY.fullmatch(f.stem):
            continue
        record = load(f)
        sha = f.stem
        if sha not in files or files[sha][1] != "pdf":
            raise ValueError("Resultado fuera del inventario")
        validate_result(record, sha)
        seen.add(sha)
        groups[files[sha][3]] += 1
        outcomes["files"] += 1
        outcomes["native_skipped"] += record["good_pages"]
        outcomes["requested"] += len(record["required_pages"])
        outcomes["blank"] += len(record["blank_pages"])
        outcomes["failed"] += len(record["failed_pages"])
        outcomes["transcribed"] += len(record["pages"])
        outcomes["short_text"] += sum(
            sum(c.isalnum() for c in p["literal_text"]) < 20 for p in record["pages"]
        )
    for f in sorted((root / "docx").glob("*.json")):
        if not KEY.fullmatch(f.stem):
            continue
        record = load(f)
        if (
            f.stem not in files
            or files[f.stem][1] != "docx"
            or f.stem != record["sha256"]
            or not record["pages"]
            or any(
                page["method"] != "recovered" or page["needs_review"] is not True
                for page in record["pages"]
            )
        ):
            raise ValueError("El DOCX recuperado no se pudo verificar")
        outcomes["docx"] += 1
    plans = root / "ocr-plans"
    progress = sorted(plans.glob("part-*.json"))
    accounted = set()
    for file in progress:
        accounted.update(load(file)["queue"])
    if not seen <= accounted:
        raise ValueError("Documento OCR fuera del plan")
    planned = load(progress[-1])["counts"] if progress else {}
    return dict(
        selected=sum(r[1] == "pdf" for r in files.values()),
        inspected=planned,
        planned_documents=len(accounted),
        processed=outcomes,
        by_family=groups,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("word", "detect", "transcribe", "report"))
    p.add_argument("--pages", type=int, default=3000)
    p.add_argument("--seconds", type=int)
    p.add_argument("--label", default="first")
    args = p.parse_args()
    files = inventory()
    if args.action == "word":
        word(files)
    elif args.action == "detect":
        detect(files, seconds=args.seconds or 1200)
    elif args.action == "transcribe":
        transcribe(files, budget=args.pages, seconds=args.seconds or 780, label=args.label)
    else:
        print(json.dumps(report(files)))


if __name__ == "__main__":
    main()
