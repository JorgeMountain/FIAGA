"""OCR local por páginas sobre una copia aislada, sin modificar el catálogo ni sus FTS."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, redirect_stdout
from dataclasses import asdict
from pathlib import Path

import pymupdf

from ..corpus_connectors import sha256_file
from ..corpus_entities import fold_ascii
from ..corpus_text import (
    MAX_INGEST_PDF_BYTES,
    MAX_INGEST_PDF_PAGES,
    ExtractedPage,
    ExtractionOutcome,
    _ocr_outcome,
    _stored_pages,
    _win_long,
)
from ..local_ocr import OCRProcess
from ..ocr_text import has_ocr_text
from ..source_reextract import add_ocr_text

COLLECTIONS = ("dependencias-ascon", "dependencias-ceset-asesoria")
ARCHIVE = ("oficios-pqrs-z-p2", "actas-z-p3")
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS pages (
 doc_id TEXT, sha256 TEXT, page_no INTEGER, status TEXT, literal_text TEXT,
 elapsed REAL, dpi INTEGER, PRIMARY KEY(doc_id, sha256, page_no)
);
CREATE TABLE IF NOT EXISTS outcomes (
 doc_id TEXT PRIMARY KEY, sha256 TEXT, collection_id TEXT, pilot INTEGER,
 status TEXT, error_code TEXT, payload TEXT, completed_at TEXT
);
CREATE TABLE IF NOT EXISTS retry_log (
 doc_id TEXT, sha256 TEXT, page_no INTEGER, density REAL, engine TEXT, dpi INTEGER,
 status TEXT, elapsed REAL, PRIMARY KEY(doc_id, sha256, page_no)
);
"""


def _reader(engine, threads):
    return OCRProcess("pqrs_claro.ingestion.ocr", engine, str(threads))


def _worker(engine, threads):
    """Protocolo local de OCRProcess con un presupuesto explícito de hilos por lector."""
    from ..local_ocr_worker import emit
    from ..ocr_models import MODEL_DIR

    os.environ.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    with redirect_stdout(sys.stderr):
        from ..local_ocr_engine import LocalOCREngine

        reader = LocalOCREngine(engine, MODEL_DIR, threads=threads)
        info = reader.probe()
    emit(info)
    for line in sys.stdin:
        try:
            with redirect_stdout(sys.stderr):
                text = reader(Path(json.loads(line)["path"]).read_bytes())
            emit(dict(ok=True, text=text))
        except Exception:
            emit(dict(ok=False, error="Página sin lectura OCR verificable."))


def _read(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def iter_outcomes(folder, *, pilot_only=False):
    """Entrega resultados cerrados por documento, en orden de prioridad, para importación."""
    with closing(_read(Path(folder) / "results.sqlite")) as db:
        for row in db.execute(
            "SELECT * FROM outcomes WHERE (?=0 OR pilot=1) AND payload IS NOT NULL "
            "ORDER BY pilot DESC,completed_at,doc_id",
            (pilot_only,),
        ):
            obj = json.loads(row["payload"])
            if obj["doc_id"] != row["doc_id"] or obj["sha256"] != row["sha256"]:
                raise ValueError("Huella de resultado OCR incoherente.")
            obj["pages"] = tuple(ExtractedPage(**p) for p in obj["pages"])
            yield ExtractionOutcome(**obj)


def status(folder):
    """Recuento anónimo consistente, incluso durante una lectura en segundo plano."""
    with closing(_read(Path(folder) / "results.sqlite")) as db:
        db.execute("BEGIN")
        batches = [
            dict(row)
            for row in db.execute(
                """SELECT collection_id, pilot, status, count(*) AS documents
                   FROM outcomes GROUP BY 1,2,3 ORDER BY 1,2,3"""
            )
        ]
        return {
            "documents": sum(entry["documents"] for entry in batches),
            "batches": batches,
            # Incluye las páginas ya confirmadas de documentos en curso.
            "pages": dict(db.execute("SELECT status,count(*) FROM pages GROUP BY status")),
            "retries": dict(db.execute("SELECT status,count(*) FROM retry_log GROUP BY status")),
        }


def _order(row, priority):
    group = row["collection_id"]
    rank = 0
    if group == ARCHIVE[1]:
        name = fold_ascii(f"{row['original_filename']} {row['title']}").lower()
        terms = ("liquida", "inicio", "pago", "prorroga", "contrat")
        rank = next((i for i, term in enumerate(terms, 1) if term in name), len(terms) + 1)
    return priority.get(row["doc_id"], len(priority)), rank


def _queue(master, collections, priority):
    rows = master.execute(
        """SELECT d.doc_id,d.sha256,r.base_path,l.storage_path,l.collection_id,
                  l.original_filename,d.title
           FROM documents d JOIN document_locations l USING(doc_id)
           JOIN collections c USING(collection_id) JOIN storage_roots r USING(root_id)
           WHERE l.is_active=1 AND d.lane IN ('documental','normative') AND d.ext='.pdf'
             AND l.collection_id IN (SELECT value FROM json_each(?))
             AND l.collection_id!='restringido-pii' AND d.is_latest=1
             AND d.catalog_validity!='superseded'
             AND d.sensitivity NOT IN ('restricted_pii','case_private')
             AND l.sensitivity_override NOT IN ('restricted_pii','case_private')
             AND c.default_sensitivity NOT IN ('restricted_pii','case_private')
             AND (d.extract_status='needs_ocr' OR
                 (d.extract_status='partial' AND d.needs_review=1
                  AND COALESCE(d.error_code,'')!='ocr_page_limit'))
           ORDER BY d.bytes,d.doc_id,l.loc_id""",
        (json.dumps(collections),),
    )
    unique = {}
    for row in sorted(rows, key=lambda r: _order(r, priority)):
        unique.setdefault(row["doc_id"], dict(row))
    return list(unique.values())


def _recognize(reader, png):
    start = time.monotonic()
    try:
        text = reader(png)
        if has_ocr_text(text):
            return "ocr", text.replace("\r\n", "\n").replace("\r", "\n"), time.monotonic() - start
    except (ValueError, OSError, RuntimeError):
        pass
    return "failed", "", time.monotonic() - start


def _render(doc, number, dpi, previous):
    import cv2
    import numpy as np

    page = doc[number - 1]
    size = max(page.rect.width, page.rect.height)
    if size <= 0:
        raise ValueError("Página de tamaño inválido.")
    zoom = min(dpi / 72, 3199 / size)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    if not previous.strip() and pix.is_unicolor and pix.pixel(0, 0) == (255, 255, 255):
        return None
    if pix.n == 3:
        # Mismos píxeles RGB. La compresión PNG rápida reduce el tiempo que
        # el coordinador dedica a preparar las páginas para los lectores.
        rgb = np.frombuffer(pix.samples_mv, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        success, png = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
        if success:
            return png.tobytes()
    return pix.tobytes("png")


def _source(row):
    root = Path(row["base_path"]).resolve()
    path = (root / (row["storage_path"] or "")).resolve()
    name = _win_long(path)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("No se encuentra el PDF catalogado.")
    if path.stat().st_size > MAX_INGEST_PDF_BYTES or sha256_file(name) != row["sha256"]:
        raise ValueError("Huella de origen incorrecta.")
    return name


def _finish(output, row, ordered, total, failed):
    short = total > MAX_INGEST_PDF_PAGES
    result = _ocr_outcome(
        row,
        tuple(ordered[i] for i in range(1, min(total, MAX_INGEST_PDF_PAGES) + 1)),
        partial=bool(failed or short),
        error_code="ocr_no_text" if failed else ("ocr_page_limit" if short else None),
    )
    _save(
        output,
        row,
        result.status,
        result.error_code,
        json.dumps(asdict(result), ensure_ascii=False),
    )


def _save(output, row, status, error, payload):
    output.execute(
        "INSERT OR REPLACE INTO outcomes VALUES(?,?,?,?,?,?,?,datetime('now'))",
        (row["doc_id"], row["sha256"], row["collection_id"], row["pilot"], status, error, payload),
    )
    output.commit()


def _priority_order(priority, priority_only, limit):
    if priority_only and priority is None:
        raise ValueError("El lote cerrado requiere una lista de prioridad.")
    if limit is not None and limit < 0:
        raise ValueError("El límite debe ser positivo o cero.")
    # Aplicar el corte antes de deduplicar, autorizar y descontar resultados
    # previos. Un ID ausente o ya leído no deja un cupo para otro documento.
    ids = list(priority or ())
    if priority_only:
        ids = ids[:limit]
    return {doc_id: i for i, doc_id in enumerate(dict.fromkeys(ids))}


def run(
    folder,
    priority=None,
    *,
    priority_only=False,
    collections=COLLECTIONS,
    workers=3,
    threads=2,
    dpi=160,
    limit=None,
    corpus_dir=None,
    reader_factory=_reader,
):
    """Reanuda desde la última página confirmada. Solo el proceso coordinador usa PyMuPDF."""
    priority = _priority_order(priority, priority_only, limit)
    folder = Path(folder).resolve()
    corpus = Path(corpus_dir or folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    if not 1 <= workers <= 6 or not 1 <= threads <= 4 or not 72 <= dpi <= 300:
        raise ValueError("Número de procesos o resolución inválidos.")
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    with ExitStack() as stack:
        master = stack.enter_context(closing(_read(corpus / "corpus_master.sqlite")))
        text = stack.enter_context(closing(_read(corpus / "corpus_text.sqlite")))
        # No reservar el bloqueo de la base de resultados: se puede importar
        # un piloto ya cerrado mientras se continúa la cola en el mismo disco.
        lock = stack.enter_context(closing(sqlite3.connect(folder / "queue.lock", timeout=0)))
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("Ya hay un coordinador para esta carpeta de OCR.") from exc
        output = stack.enter_context(closing(sqlite3.connect(folder / "results.sqlite")))
        output.executescript(SCHEMA)
        completed = set(output.execute("SELECT doc_id,sha256 FROM outcomes"))
        jobs = [
            r
            for r in _queue(master, collections, priority)
            if (not priority_only or r["doc_id"] in priority)
            and (r["doc_id"], r["sha256"]) not in completed
        ][:limit]
        print(
            json.dumps(dict(pending=len(jobs), workers=workers, threads=threads, dpi=dpi)),
            flush=True,
        )
        if not jobs:
            return
        readers = deque(
            stack.enter_context(reader_factory("indra", threads)) for _ in range(workers)
        )
        worker = threading.local()

        def assign():
            worker.read = readers.popleft()

        def recognize(png):
            return _recognize(worker.read, png)

        pool = stack.enter_context(ThreadPoolExecutor(max_workers=workers, initializer=assign))
        tasks = deque()
        started = time.monotonic()
        done = pages = errors = 0

        def consume():
            nonlocal done, pages, errors
            row, records, number, value = tasks.popleft()
            if number is None:
                total, failed = value
                if total is None:
                    _save(output, row, "error", "ocr_source_error", None)
                else:
                    _finish(output, row, records, total, failed[0])
                done += 1
            else:
                future, failed = value
                status, literal, elapsed = future.result() if hasattr(future, "result") else future
                if status == "failed":
                    failed[0] += 1
                    errors += 1
                    records.setdefault(number, ExtractedPage(number, "native", True, ""))
                else:
                    if (
                        status == "ocr"
                        and number in records
                        and records[number].literal_text.strip()
                    ):
                        literal, _ = add_ocr_text(records[number].literal_text, literal)
                    records[number] = ExtractedPage(
                        number, "ocr" if status == "ocr" else "native", status == "ocr", literal
                    )
                output.execute(
                    "INSERT OR REPLACE INTO pages VALUES(?,?,?,?,?,?,?)",
                    (row["doc_id"], row["sha256"], number, status, literal, elapsed, dpi),
                )
                pages += 1
                output.commit()
            if (number is None and (done % 10 == 0 or done == len(jobs))) or (
                number is not None and pages % 100 == 0
            ):
                print(
                    json.dumps(
                        dict(
                            documents=done,
                            pages=pages,
                            failed=errors,
                            seconds=round(time.monotonic() - started, 2),
                        )
                    ),
                    flush=True,
                )

        for row in jobs:
            if (folder / "STOP").exists():
                break
            row["pilot"] = int(row["doc_id"] in priority)
            did = row["doc_id"]
            records = _stored_pages(text, did)
            try:
                doc = pymupdf.open(_source(row))
            except (OSError, RuntimeError, ValueError, pymupdf.FileDataError):
                tasks.append((row, records, None, (None, None)))
                continue
            with doc:
                if not doc.is_pdf or doc.needs_pass or not doc.page_count:
                    tasks.append((row, records, None, (None, None)))
                    continue
                count = doc.page_count
                failed = [0]
                for n, status, value in output.execute(
                    "SELECT page_no,status,literal_text FROM pages WHERE doc_id=? AND sha256=?",
                    (did, row["sha256"]),
                ):
                    if status != "failed":
                        records[n] = ExtractedPage(
                            n, "ocr" if status == "ocr" else "native", status == "ocr", value
                        )
                for number in range(1, min(count, MAX_INGEST_PDF_PAGES) + 1):
                    previous = records.get(number)
                    if previous and not (previous.method == "native" and previous.needs_review):
                        continue
                    try:
                        png = _render(doc, number, dpi, previous.literal_text if previous else "")
                        job = pool.submit(recognize, png) if png else ("blank", "", 0.0)
                    except (RuntimeError, ValueError, OSError):
                        job = ("failed", "", 0.0)
                    tasks.append((row, records, number, (job, failed)))
                    while len(tasks) >= workers * 3:
                        consume()
                tasks.append((row, records, None, (count, failed)))
        while tasks:
            consume()


def _ink(page):
    """Solo prioriza reintentos. Una página tenue no se certifica como página en blanco."""
    import numpy as np

    scale = min(1.0, 1024 / max(1.0, page.rect.width, page.rect.height))
    pix = page.get_pixmap(
        matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False
    )
    samples = np.frombuffer(pix.samples, dtype=np.uint8)
    return float((samples < 145).mean()) if samples.size else 0.0


def retry_ink(
    folder,
    *,
    corpus_dir=None,
    collections=COLLECTIONS,
    threads=2,
    engine="indra",
    dpi=210,
    reader_factory=_reader,
    limit=None,
    pilot_only=False,
    priority=None,
    priority_only=False,
):
    """Reintenta una sola vez páginas sin texto que tienen tinta suficiente.

    Conserva la primera transcripción de cada página útil y no reclasifica un
    posible reverso escaneado como una página en blanco confirmada.
    """
    from collections import Counter

    priority = _priority_order(priority, priority_only, limit)
    if engine not in {"indra", "paddle"} or not 72 <= dpi <= 300 or not 1 <= threads <= 4:
        raise ValueError("Configuración de reintento no válida.")
    folder = Path(folder)
    corpus = Path(corpus_dir or folder)
    summary = Counter()
    with ExitStack() as stack:
        master = stack.enter_context(closing(_read(corpus / "corpus_master.sqlite")))
        text = stack.enter_context(closing(_read(corpus / "corpus_text.sqlite")))
        output = stack.enter_context(
            closing(sqlite3.connect(folder / "results.sqlite", timeout=30))
        )
        output.executescript(SCHEMA)
        docs = dict(
            output.execute(
                """SELECT o.doc_id,o.pilot FROM outcomes o JOIN pages p USING(doc_id,sha256)
               WHERE p.status='failed' AND o.payload IS NOT NULL
               AND NOT EXISTS(SELECT 1 FROM retry_log a WHERE a.doc_id=p.doc_id
                   AND a.sha256=p.sha256 AND a.page_no=p.page_no)
               GROUP BY o.doc_id ORDER BY o.pilot DESC,o.completed_at"""
            )
        )
        if not docs:
            return {}
        eligible = {r["doc_id"]: r for r in _queue(master, collections, {})}
        reader = None
        selected = [
            (did, pilot)
            for did, pilot in docs.items()
            if (pilot or not pilot_only) and (not priority_only or did in priority)
        ]
        for did, pilot in selected[:limit]:
            if (folder / "STOP").exists():
                break
            if did not in eligible:
                continue
            row = eligible[did]
            sha = row["sha256"]
            row["pilot"] = pilot
            try:
                doc = pymupdf.open(_source(row))
            except (OSError, RuntimeError, ValueError, pymupdf.FileDataError):
                summary["source_error"] += 1
                continue
            with doc:
                records = _stored_pages(text, did)
                retry_rows = []
                recovered = []
                failed = 0
                for n, state, value, prior in output.execute(
                    """SELECT p.page_no,p.status,p.literal_text,r.status FROM pages p
                        LEFT JOIN retry_log r USING(doc_id,sha256,page_no)
                        WHERE p.doc_id=? AND p.sha256=? ORDER BY p.page_no""",
                    (did, sha),
                ).fetchall():
                    if state != "failed":
                        records[n] = ExtractedPage(
                            n, "ocr" if state == "ocr" else "native", state == "ocr", value
                        )
                        continue
                    failed += 1
                    previous = records.setdefault(n, ExtractedPage(n, "native", True, ""))
                    if prior:
                        continue
                    density = None
                    status, literal, elapsed = "failed", "", 0.0
                    try:
                        density = _ink(doc[n - 1])
                        if density < 0.0001:
                            status = "low_ink"
                        else:
                            if reader is None:
                                reader = stack.enter_context(reader_factory(engine, threads))
                            png = _render(doc, n, dpi, previous.literal_text)
                            if png:
                                status, literal, elapsed = _recognize(reader, png)
                    except (ValueError, OSError, RuntimeError):
                        pass
                    if status == "ocr" and sum(ch.isalnum() for ch in literal) < 5:
                        status = "too_short"
                    summary[status] += 1
                    retry_rows.append((did, sha, n, density, engine, dpi, status, elapsed))
                    if status == "ocr":
                        if previous.literal_text.strip():
                            literal, _ = add_ocr_text(previous.literal_text, literal)
                        records[n] = ExtractedPage(n, "ocr", True, literal)
                        recovered.append((literal, dpi, did, sha, n))
                        failed -= 1
                # El lector nunca retiene el bloqueo de escritura durante la inferencia.
                output.executemany("INSERT INTO retry_log VALUES(?,?,?,?,?,?,?,?)", retry_rows)
                if recovered:
                    output.executemany(
                        """UPDATE pages SET status='ocr',literal_text=?,dpi=?
                           WHERE doc_id=? AND sha256=? AND page_no=? AND status='failed'""",
                        recovered,
                    )
                    _finish(output, row, records, doc.page_count, failed)
                else:
                    output.commit()
    return dict(summary)


if __name__ == "__main__":
    _worker(sys.argv[1], int(sys.argv[2]))
