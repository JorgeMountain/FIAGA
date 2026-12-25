"""Extracción y proyección en una sola lectura. Admite reanudar por SHA ya verificado."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from pqrs_claro.corpus_master import doc_id_from_sha256
from pqrs_claro.corpus_tabular import extract_xlsx_file
from pqrs_claro.wave2_convert import converted_path
from pqrs_claro.wave3_financial import _flat, _private
from scripts.wave5_sheets import _classify, _hash, _packet, inventory
from scripts.wave5_sheets_extract import _derive, aliases


def _sparse(src, dest, *, min_bytes=150_000_000):
    # Una plantilla puede contener un millón de filas sin valores. Eliminar
    # solo filas XML sin contenido, nunca renumerar las restantes. Se usa en
    # la copia temporal de lectura y exclusivamente para extractos parciales.
    with ZipFile(src) as book, ZipFile(dest, "x", compression=ZIP_DEFLATED, compresslevel=1) as out:
        for info in book.infolist():
            with book.open(info) as inp, out.open(info.filename, "w") as target:
                if info.file_size < min_bytes or not info.filename.startswith("xl/worksheets/"):
                    copyfileobj(inp, target)
                    continue
                tail = b""
                while chunk := inp.read(1048576):
                    rows = (tail + chunk).split(b"</row>")
                    tail = rows.pop()
                    for row in rows:
                        if (
                            not row.lstrip().startswith(b"<row ")
                            or b"<v" in row
                            or b"<is" in row
                            or b"<f" in row
                            or b"hidden=" in row
                        ):
                            target.write(row + b"</row>")
                target.write(tail)


def run_one(job):
    work, sha, ext, origin, paths = job
    did = doc_id_from_sha256(sha)
    row = dict(source_id=did, source_sha=sha, ext=ext, method="native", rows=0, sheets=0)
    if _hash(origin) != sha:
        raise ValueError(f"Cambió el origen de {did}.")
    src = origin
    if ext == "xls":
        src = converted_path(work / "conversion", sha, ext)
        if not src:
            return dict(row, reason="pending_conversion", extract=_derive(job))
        row.update(method="converted", derived_sha=_hash(src))
    if ext == "xlsx" and src.stat().st_size > 50_000_000:
        with TemporaryDirectory(dir=work / "cache") as tmp:
            slim = Path(tmp) / "sparse.xlsx"
            _sparse(src, slim)
            data = extract_xlsx_file(slim, did, sha, "book.xlsx", ".xlsx")
            return dict(
                row,
                reason="sparse",
                rows=sum(len(s.rows) for s in data.sheets),
                sheets=len(data.sheets),
                extract=_derive(job, data, view=slim),
            )
    data = extract_xlsx_file(src, did, sha, "book.xlsx", ".xlsx")
    row.update(
        rows=sum(len(s.rows) for s in data.sheets), sheets=len(data.sheets), error=data.error_code
    )
    try:
        reason = _classify(data, src, " ".join(Path(p).name for p in paths))
    except (ValueError, RuntimeError, KeyError, BadZipFile, OSError):
        reason = "unreadable"
    if reason == "ready" and any(_private(p, _flat(p)) for p in paths):
        reason = "alias"
    row["reason"] = reason
    if reason == "ready":
        row["cache_sha"] = _packet(sha, data, work / "ready")
    else:
        row["extract"] = _derive(job, data)
    return row


def stage(work, lst, archive, root, workers):
    (work / "cache").mkdir(exist_ok=True)
    (work / "ready").mkdir(exist_ok=True)
    (work / "status").mkdir(exist_ok=True)
    checked = {s: (e, p) for s, e, p, reserved in inventory(lst, archive, root) if not reserved}
    paths, files = aliases(archive, json.loads(lst.read_text(encoding="utf-8-sig")))
    if files != checked:
        raise ValueError("Las huellas o las rutas difieren del inventario autorizado.")
    completed = {}
    output = work / "status"
    for p in output.glob("*.json"):
        rec = json.loads(p.read_text(encoding="utf8"))
        if rec["source_sha"] != p.stem or p.stem not in files:
            raise ValueError("Punto de reanudación inválido.")
        completed[p.stem] = rec
    counts = Counter()

    def save(rec):
        sha = rec["source_sha"]
        p = output / (sha + ".json")
        if not p.exists():
            tmp = p.with_suffix(".new")
            tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf8")
            tmp.replace(p)
        counts["done"] += 1
        counts["input_rows"] += rec["rows"]
        counts["native_rows"] += rec["rows"] if rec["reason"] == "ready" else 0
        counts["projected_rows"] += rec.get("extract", {}).get("rows", 0)
        counts[rec.get("extract", {}).get("tipo", "full")] += 1

    for rec in completed.values():
        save(rec)
    start = time.monotonic()
    jobs = [(work, k, e, path, paths[k]) for k, (e, path) in files.items() if k not in completed]
    # El inventario mezcla archivos diminutos y exportaciones de varios millones
    # de celdas. Repartir estas últimas al principio para acotar la cola final.
    jobs.sort(key=lambda job: -job[3].stat().st_size)
    print("Pendientes", len(jobs), flush=True)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        tasks = {pool.submit(run_one, j): j[1] for j in jobs}
        for future in as_completed(tasks):
            try:
                record = future.result()
            except Exception as exc:
                print("Error", tasks[future], type(exc).__name__, flush=True)
                continue
            save(record)
            if counts["done"] % 100 == 0:
                print(round(time.monotonic() - start), dict(counts), flush=True)
    print("Control", dict(counts), flush=True)
    if counts["done"] != len(checked):
        raise ValueError("La lectura está incompleta. Revisar y reanudar.")
    (work / "stage.json").write_text(json.dumps(counts), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument(
        "--selection", type=Path, default=Path("D:/fiaga_ola4/inventory/lots/05_tablas.json")
    )
    parser.add_argument("--archive", type=Path, default=Path("D:/fiaga_ola2/archivo.sqlite"))
    parser.add_argument("--root", type=Path, default=Path("D:/fiaga_archivo"))
    parser.add_argument("--workers", type=int, choices=range(1, 7), default=4)
    args = parser.parse_args()
    stage(args.work, args.selection, args.archive, args.root, args.workers)
