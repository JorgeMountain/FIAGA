"""Carga gradual del lote institucional. Un único escritor y lectura por contenido verificado."""

import argparse
import json
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from contextlib import closing
from pathlib import Path

from pqrs_claro.corpus_text import (
    MAX_INGEST_PDF_BYTES,
    _save_extraction_outcome,
    extract_document_file,
    extract_pdf_file,
)
from pqrs_claro.wave2_integrate import _block, _stores
from pqrs_claro.wave3_financial import _flat, _private, _readonly, _stage
from scripts.wave4_batch import prepare
from scripts.wave4_recover import _extra_fields, _hash, _hints, _lines, _publish

PILOT = "archivo_5"


def partial(dest, doc, title, ext):
    """Los campos no se concatenan entre páginas ni se interpretan como un pago."""
    selected = []
    seen = set()
    for page in doc.pages:
        if page.needs_review or page.method != "native":
            continue
        text = page.literal_text
        lines = text.splitlines()
        digest = _hash(text.encode())
        for iterator in (_lines(text, word=ext == ".docx"), _extra_fields(text, upgrade=True)):
            for start, last, kind, value in iterator:
                if value not in "\n".join(lines[start - 1 : last]):
                    raise ValueError("Ubicación del campo inconsistente.")
                if (kind, value) in seen:
                    continue
                seen.add((kind, value))
                selected.append(
                    dict(
                        page=page.page_no,
                        line=start,
                        last_line=last,
                        method="native",
                        page_sha256=digest,
                        kind=kind,
                        literal=value,
                    )
                )
                if len(selected) >= 80:
                    break
            if len(selected) >= 80:
                break
        if len(selected) >= 80:
            break
    source = dict(source_id=doc.doc_id, source_sha=doc.sha256, method="native", ext=ext)
    return _publish(dest, source, selected, _hints([title]), prefix="FIAGA-Ola5")


def _read(job):
    did, sha, ext, title, base, rel, dest = job
    path = (Path(base) / rel).resolve()
    if not path.is_relative_to(Path(base).resolve()) or path.stem != sha:
        raise ValueError("El original no pertenece a la selección.")
    if ext == ".pdf" and path.stat().st_size <= MAX_INGEST_PDF_BYTES:
        doc = extract_pdf_file(path, did, sha, snapshot=path.read_bytes())
    else:
        doc = extract_document_file(doc_id=did, sha256=sha, ext=ext, file_path=path)
    if doc.error_code in ("sha256_mismatch", "missing"):
        raise ValueError("Original ausente o cambiado.")
    if _private(title, _flat(title)) or any(
        _private(p.literal_text, _flat(p.literal_text)) for p in doc.pages
    ):
        return None, partial(dest, doc, title, ext)
    return doc, None


def _reads(jobs, workers):
    # Limitar simultáneamente memoria, tareas en vuelo y espera por archivos grandes.
    remaining = iter(jobs)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        pending = set()
        while True:
            while len(pending) < workers * 4:
                job = next(remaining, None)
                if job is None:
                    break
                pending.add(pool.submit(_read, job))
            if not pending:
                break
            ready, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in ready:
                yield future.result()


def _pending(master, selection):
    with closing(_readonly(master)) as db:
        rows = db.execute(
            """
            SELECT DISTINCT d.doc_id,d.sha256,d.ext,d.title,r.base_path,l.storage_path,
              d.extract_status,d.lane,d.sensitivity
            FROM documents d JOIN document_locations l USING(doc_id)
            JOIN storage_roots r USING(root_id)
            WHERE l.is_active=1 AND l.collection_id='archivo-z-general'
              AND json_extract(l.source_tags_json,'$.pilot')=?
            ORDER BY d.doc_id
            """,
            (PILOT,),
        ).fetchall()
    if len(rows) != len(selection) or {r[1] for r in rows} != set(selection):
        raise ValueError("No coincide el lote de originales.")
    jobs = []
    for row in rows:
        if row["extract_status"] == "pending":
            if (
                row["lane"] not in {"documental", "normative"}
                or row["sensitivity"] == "restricted_pii"
            ):
                raise ValueError("Revisar el alcance del documento.")
            jobs.append(tuple(row[:6]))
    return jobs


def extract(folder, selection, workers):
    dest = folder.parent / "batch"
    dest.mkdir(exist_ok=True)
    master = _stage(folder)
    jobs = _pending(master, selection)
    print("Pendientes", len(jobs), flush=True)
    counts = Counter()
    ledger = {}
    with _stores(folder) as (m, t, _):
        m.execute("PRAGMA cache_size=-98304")
        t.execute("PRAGMA cache_size=-131072")
        m.execute("""CREATE TABLE IF NOT EXISTS wave5_review(
                    doc_id TEXT PRIMARY KEY REFERENCES documents(doc_id), record TEXT NOT NULL)""")
        for i, (doc, record) in enumerate(_reads([(*r, dest) for r in jobs], workers), 1):
            if record:
                counts[record["tipo"]] += 1
                _block(m, record["source_id"])
                m.execute(
                    "INSERT INTO wave5_review VALUES (?,?)",
                    (record["source_id"], json.dumps(record, ensure_ascii=False)),
                )
            else:
                counts[doc.status] += 1
                counts["blocks"] += _save_extraction_outcome(m, t, doc)
            if i % 300 == 0 or i == len(jobs):
                t.commit()
                m.commit()
                print("Procesados", i, dict(counts), flush=True)
        ledger = [
            json.loads(r[0]) for r in m.execute("SELECT record FROM wave5_review ORDER BY doc_id")
        ]
    if _pending(master, selection):
        raise ValueError("Faltan originales por procesar.")
    (dest / "manifest.json").write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "extract"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    folder = args.folder.resolve()
    _stage(folder)
    previous = Path(json.loads((folder / "origen.json").read_text())["source"])
    selection = previous.parent / "inventory/lots/04_documental.json"
    keys = json.loads(selection.read_text())
    if len(set(keys)) != 38958 or len(keys) != 38958:
        raise ValueError("Verifica el inventario documental de la Ola 4.")
    if args.action == "prepare":
        result = prepare(folder, args.inventory, selection, pilot=PILOT)
    else:
        result = extract(folder, keys, args.workers)
    print(result)
    (folder.parent / f"{args.action}-5.json").write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    main()
