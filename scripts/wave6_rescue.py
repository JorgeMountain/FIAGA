"""Tercera lectura local con Indra para los escaneos sin texto suficiente."""

import argparse
import json
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

import pymupdf

from pqrs_claro.wave2_ocr import _reader, _recognize
from pqrs_claro.wave3_financial import _readonly, _stage
from scripts.wave5_ocr import grayscale
from scripts.wave6_ocr import census, digest, load, save, validate
from scripts.wave6_review import project


def recover(reader, record, item, title, work):
    path = Path(item["path"])
    if digest(path) != item["sha"]:
        raise ValueError("El original cambió.")
    record["indra"] = []
    with pymupdf.open(path) as pdf:
        for row in record["pages"]:
            if row[1] == "blank" or (record["kind"] != "no_text" and row[1] == "ocr"):
                continue
            try:
                png = grayscale(pdf, row[0])
                state, value, _ = _recognize(reader, png) if png else ("blank", "", 0)
            except (OSError, ValueError, RuntimeError, IndexError, ArithmeticError):
                state, value = "error", ""
            usable = (
                state == "ocr"
                and sum(c.isalnum() for c in value) >= 12
                and len(value.strip()) > len(row[2].strip())
            )
            record["indra"].append([row[0], row[1], state, usable])
            if usable:
                row[1:] = state, value
    validate(record, item)
    record["kind"], record["entry"] = project(record, title, work / "complete")
    return record


def run(work, part=0, total=1):
    dest = work / "indra"
    dest.mkdir(exist_ok=True)
    (work / "complete").mkdir(exist_ok=True)
    rows = {r["sha"]: r for r in census(work) if int(r["sha"][:8], 16) % total == part}
    with closing(_readonly(_stage(work / "corpus"))) as db:
        titles = dict(
            db.execute("SELECT sha256,title FROM documents WHERE extract_status='needs_ocr'")
        )
    done = set()
    stats = Counter()
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    start = time.monotonic()
    with _reader("indra", 1) as reader:
        while len(done) < len(rows):
            if (work / "STOP-rescue").exists():
                return
            ready = [
                f
                for f in (work / "review").glob("*.json.gz")
                if f.name.split(".")[0] in rows and f.name not in done
            ]
            if not ready:
                if (work / "review-stats.json").exists() and not all(
                    (work / "review" / (sha + ".json.gz")).is_file() for sha in rows
                ):
                    raise ValueError("Revisión incompleta")
                time.sleep(6)
                continue
            for f in ready:
                sha = f.name.split(".")[0]
                r = load(f)
                validate(r, rows[sha])
                previous = r["kind"]
                if previous == "no_text" or any(
                    p[1] in {"unreadable", "error"} for p in r["pages"]
                ):
                    path = dest / f.name
                    if path.exists():
                        r = load(path)
                        validate(r, rows[sha])
                    else:
                        r = recover(reader, r, rows[sha], titles[sha], work)
                        save(r, path)
                    stats.update(
                        {
                            "tried": len(r["indra"]),
                            "improved": sum(i[-1] for i in r["indra"]),
                            "rescued_docs": int(previous == "no_text" and r["kind"] != "no_text"),
                        }
                    )
                stats.update([r["kind"]])
                done.add(f.name)
                if len(done) % 100 == 0:
                    print(round(time.monotonic() - start), len(done), dict(stats), flush=True)
    print(dict(stats))
    (work / f"rescue-{part}-{total}.json").write_text(json.dumps(stats), encoding="utf8")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("work", type=Path)
    cli.add_argument("--part", type=int, default=0)
    cli.add_argument("--total", type=int, default=1)
    args = cli.parse_args()
    run(args.work, args.part, args.total)
