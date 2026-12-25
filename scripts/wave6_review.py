"""Segunda lectura y proyección por página. Los extractos OCR son pistas de revisión."""

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path

import pymupdf

from pqrs_claro.ocr_text import has_ocr_text
from pqrs_claro.wave3_financial import _flat, _private, _readonly, _stage
from scripts.wave4_recover import _extra_fields, _hash, _hints, _lines, _publish
from scripts.wave6_ocr import census, digest, initialize, load, ocr, save, validate


def retry(page):
    # Un grafismo, una firma o un número suelto no constituyen texto suficiente.
    for angle, dpi in [(0, 195), (90, 135), (270, 135)]:
        scale = min(dpi / 72, 2900 / max(page.rect.width, page.rect.height))
        pix = page.get_pixmap(
            matrix=pymupdf.Matrix(scale, scale).prerotate(angle),
            colorspace=pymupdf.csGRAY,
            alpha=False,
        )
        if pix.is_unicolor and pix.pixel(0, 0) == (255,):
            return "blank", "", angle
        if angle == 0:
            pix.gamma_with(1.45)
        value = ocr(pix)
        if has_ocr_text(value) and sum(c.isalnum() for c in value) >= 12:
            return "ocr", value, angle
    return "unreadable", "", None


def project(record, title, destination):
    pages = record["pages"]
    if not any(len(text.strip()) >= 45 for _, _, text in pages):
        return "no_text", None
    if (
        all(state in ("ocr", "blank") for _, state, _ in pages)
        and not _private(title, _flat(title))
        and not any(_private(value, _flat(value)) for _, _, value in pages)
    ):
        return "direct", None
    cites = []
    seen = set()
    for number, status, value in pages:
        if status != "ocr":
            continue
        lines = value.splitlines()
        for iterator in (_lines(value), _extra_fields(value, upgrade=True)):
            for i, j, key, literal in iterator:
                if literal not in "\n".join(lines[i - 1 : j]):
                    raise ValueError("El campo no se encuentra en la página original.")
                if (key, literal) in seen or _private(literal, _flat(literal)):
                    continue
                seen.add((key, literal))
                cites.append(
                    dict(
                        page=number,
                        line=i,
                        last_line=j,
                        kind=key,
                        literal=literal,
                        method="ocr",
                        page_sha256=_hash(value.encode()),
                    )
                )
    source = dict(source_id=record["doc"], source_sha=record["sha"], ext=".pdf", method="ocr")
    # Conservar clases y códigos antes que fechas repetidas cuando el documento es largo.
    cites.sort(key=lambda v: v["kind"] in {"valor", "fecha"})
    entry = _publish(destination, source, cites[:160], _hints([title]), prefix="FIAGA-Ola6")
    return entry["tipo"], entry


def review(args):
    work, item, title = args
    name = item["sha"] + ".json.gz"
    path = work / "review" / name
    if path.exists():
        record = load(path)
        validate(record, item)
    else:
        record = load(work / "ocr" / name)
        validate(record, item)
        record["retry"] = []
        if any(status in {"unreadable", "error"} for _, status, _ in record["pages"]):
            if digest(Path(item["path"])) != item["sha"]:
                raise ValueError("El original cambió.")
            with pymupdf.open(item["path"]) as pdf:
                for row in record["pages"]:
                    if row[1] in {"unreadable", "error"}:
                        try:
                            state, value, angle = retry(pdf[row[0] - 1])
                        except (RuntimeError, ValueError, OSError, ArithmeticError, IndexError):
                            state, value, angle = "error", "", None
                        record["retry"].append((row[0], row[1], state, angle))
                        row[1:] = state, value
        validate(record, item)
        record["kind"], record["entry"] = project(record, title, work / "batch")
        save(record, path)
    return dict(
        Counter(row[1] for row in record["pages"]),
        docs=1,
        retries=len(record["retry"]),
        recovered=sum(r[2] == "ocr" for r in record["retry"]),
        **{record["kind"]: 1},
    )


def run(work, workers):
    (work / "batch").mkdir(exist_ok=True)
    dest = work / "review"
    dest.mkdir(exist_ok=True)
    rows = {r["sha"]: r for r in census(work)}
    with closing(_readonly(_stage(work / "corpus"))) as db:
        titles = dict(
            db.execute("SELECT sha256,title FROM documents WHERE extract_status='needs_ocr'")
        )
    done = set()
    stats = Counter()
    start = time.monotonic()
    with ProcessPoolExecutor(max_workers=workers, initializer=initialize) as pool:
        while len(done) < len(rows):
            if (work / "STOP-review").exists():
                return
            ready = [
                f.name.split(".")[0]
                for f in (work / "ocr").glob("*.json.gz")
                if f.name.split(".")[0] not in done
            ]
            if not ready:
                if (work / "ocr-stats.json").exists():
                    if not all((work / "ocr" / (sha + ".json.gz")).is_file() for sha in rows):
                        raise ValueError("Faltan originales del censo")
                time.sleep(4)
                continue
            jobs = [(work, rows[sha], titles[sha]) for sha in ready]
            for key, result in zip(ready, pool.map(review, jobs), strict=True):
                stats.update(result)
                done.add(key)
                if len(done) % 100 == 0:
                    print(round(time.monotonic() - start), dict(stats), flush=True)
    if stats["ocr"] + stats["blank"] + stats["unreadable"] + stats["error"] != sum(
        r["pages"] for r in rows.values()
    ):
        raise ValueError("La revisión no cubrió todas las páginas")
    print(dict(stats))
    (work / "review-stats.json").write_text(json.dumps(stats), encoding="utf8")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("work", type=Path)
    cli.add_argument("--workers", type=int, default=2)
    args = cli.parse_args()
    run(args.work, args.workers)
