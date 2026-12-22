"""Cotejo independiente y publicación del OCR únicamente en una copia de la Ola 5."""

import argparse
import json
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path

from pqrs_claro.corpus_text import ExtractedPage, ExtractionOutcome, _save_extraction_outcome
from pqrs_claro.corpus_vectors import _stamp
from pqrs_claro.financial_recovery import _index, _register
from pqrs_claro.wave2_integrate import _block, _stores, _tag, _transcript_hash
from pqrs_claro.wave3_financial import _flat, _private, _readonly, _stage
from scripts.wave4_install import load_items, origins
from scripts.wave6_inventory import candidates
from scripts.wave6_ocr import census, digest, load, save, validate
from scripts.wave6_review import project


def reading(work, item):
    name = item["sha"] + ".json.gz"
    path = work / "review" / name
    if not path.is_file():
        return None
    rec = load(path)
    validate(rec, item)
    if rec["kind"] == "no_text" or any(p[1] in {"error", "unreadable"} for p in rec["pages"]):
        path = work / "indra" / name
        if not path.is_file():
            return None
        rec = load(path)
        validate(rec, item)
        if "indra" not in rec:
            raise ValueError("Falta el registro de recuperación")
    return rec, path


def certify(args):
    work, item, title = args
    result = reading(work, item)
    if not result:
        return None
    rec, path = result
    # Volver a calcular los fragmentos literales y su número de línea a partir de
    # cada página. Nunca copiar al corpus el texto íntegro de un original marcado.
    kind, entry = project(rec, title, work / "complete")
    if kind != rec["kind"] or entry != rec["entry"]:
        raise ValueError("Proyección no reproducible")
    receipt = dict(
        sha=item["sha"],
        doc=item["doc"],
        kind=kind,
        location=path.parent.name,
        transcript=digest(path),
        pages=dict(Counter(p[1] for p in rec["pages"])),
        recovered=sum(int(i[-1]) for i in rec.get("indra", ())),
        attempts=len(rec.get("indra", ())),
    )
    save(receipt, work / "receipts" / path.name)
    return kind


def check_inventory(work):
    folder = work / "corpus"
    _stage(folder)
    config = json.loads((folder / "origen.json").read_text(encoding="utf8"))
    if _stamp(Path(config["source"])) != config["stamp"]:
        raise ValueError("El origen cambió tras la copia.")
    rows = census(work)
    found = {
        doc: (sha, (Path(root) / name).resolve())
        for sha, doc, _, root, name, _ in candidates(folder)
    }
    if found != {i["doc"]: (i["sha"], Path(i["path"])) for i in rows}:
        raise ValueError("El lote no coincide con los pendientes de la copia")
    with closing(_readonly(folder / "corpus_text.sqlite")) as db:
        if db.execute(
            "SELECT 1 FROM document_text_meta WHERE doc_id IN "
            "(SELECT value FROM json_each(?)) LIMIT 1",
            (json.dumps(list(found)),),
        ).fetchone():
            raise ValueError("Uno de los originales ya cuenta con contenido.")
    return rows


def prepare(work, workers):
    items = check_inventory(work)
    (work / "receipts").mkdir(exist_ok=True)
    (work / "complete").mkdir(exist_ok=True)
    with closing(_readonly(_stage(work / "corpus"))) as db:
        titles = dict(
            db.execute("SELECT sha256,title FROM documents WHERE extract_status='needs_ocr'")
        )
    todo = {
        i["sha"]: i for i in items if not (work / "receipts" / (i["sha"] + ".json.gz")).exists()
    }
    deferred = set()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        while todo:
            if (work / "STOP-seal").exists():
                return
            available = {p.name.split(".")[0] for p in (work / "review").glob("*.json.gz")}
            rescued = {p.name.split(".")[0] for p in (work / "indra").glob("*.json.gz")}
            keys = sorted((set(todo) & available) - (deferred - rescued))
            if not keys:
                time.sleep(6)
                continue
            tasks = [(work, todo[k], titles[k]) for k in keys]
            for sha, result in zip(keys, pool.map(certify, tasks, chunksize=8), strict=True):
                if result is None:
                    deferred.add(sha)
                    continue
                del todo[sha]
                if len(todo) % 100 == 0:
                    print("Cotejados", len(items) - len(todo), flush=True)
    (work / "seal.json").write_text(json.dumps({"verified": len(items)}), encoding="utf8")


def receipt(work, item):
    name = item["sha"] + ".json.gz"
    cert = load(work / "receipts" / name)
    if (
        cert["location"] not in {"review", "indra"}
        or cert["doc"] != item["doc"]
        or cert["sha"] != item["sha"]
    ):
        raise ValueError("Registro de cotejo inválido")
    path = work / cert["location"] / name
    if cert["transcript"] != digest(path):
        raise ValueError("La transcripción cambió después del cotejo")
    rec = load(path)
    validate(rec, item)
    if rec["kind"] != cert["kind"] or sum(cert["pages"].values()) != item["pages"]:
        raise ValueError("Cotejo de páginas inválido")
    return cert, rec


def apply(work):
    folder = work / "corpus"
    rows = check_inventory(work)
    stats = Counter()
    dest = work / "complete"
    entries = []
    with _stores(folder) as (m, t, _):
        m.execute("BEGIN IMMEDIATE")
        t.execute("BEGIN IMMEDIATE")
        for n, item in enumerate(rows, 1):
            cert, rec = receipt(work, item)
            kind = cert["kind"]
            stats[kind] += 1
            stats.update(cert["pages"])
            stats["indra_improved"] += cert["recovered"]
            stats["indra_attempts"] += cert["attempts"]
            did, sha = item["doc"], item["sha"]
            if kind in {"localizador", "sin_datos"}:
                entry = rec["entry"]
                if entry["tipo"] != kind or entry["source_id"] != did or entry["source_sha"] != sha:
                    raise ValueError("El extracto no corresponde al original.")
                stats["locator_fields"] += len(entry["locations"])
                stats["locator_with_fields"] += int(bool(entry["locations"]))
                entries.append(entry)
                _block(m, did)
            else:
                if digest(Path(item["path"])) != sha:
                    raise ValueError("Original modificado")
                if kind == "no_text":
                    outcome = ExtractionOutcome(
                        did, sha, "needs_ocr", error_code="ocr_no_text", any_page_needs_review=True
                    )
                elif kind == "direct":
                    for (name,) in m.execute(
                        "SELECT original_filename FROM document_locations "
                        "WHERE doc_id=? AND is_active=1",
                        (did,),
                    ):
                        if _private(name, _flat(name)):
                            raise ValueError("Título no apto para lectura directa.")
                    pages = tuple(
                        ExtractedPage(number, "ocr", True, value)
                        for number, _, value in rec["pages"]
                    )
                    outcome = ExtractionOutcome(
                        did,
                        sha,
                        "partial",
                        text_origin="ocr",
                        pages=pages,
                        any_page_needs_review=True,
                        ocr_quality_tier="review",
                    )
                    stats["direct_pages"] += len(pages)
                    _tag(m, did, "ocr", sha, _transcript_hash(outcome))
                else:
                    raise ValueError("Clasificación no contemplada")
                blocks = _save_extraction_outcome(m, t, outcome)
                if kind == "direct":
                    if not blocks:
                        raise ValueError("Faltan los bloques OCR de un original directo.")
                    stats["direct_blocks"] += blocks
            if n % 500 == 0:
                print("Aplicados", n, flush=True)
        if sum(stats[k] for k in ("blank", "ocr", "unreadable", "error")) != sum(
            i["pages"] for i in rows
        ):
            raise ValueError("Faltan páginas")
        (dest / "manifest.json").write_text(
            json.dumps(entries, ensure_ascii=False), encoding="utf8"
        )
        (work / "projection.json").write_text(json.dumps(stats), encoding="utf8")
    return stats


def install(work, workers):
    folder = work / "corpus"
    _stage(folder)
    ids = {
        r["source_id"]
        for r in json.loads((work / "complete/manifest.json").read_text(encoding="utf8"))
    }
    with closing(_readonly(_stage(folder))) as db:
        expected = {k: v for k, v in origins(db, "archivo_5").items() if k in ids}
    if set(expected) != ids:
        raise ValueError("El lote incluye fuentes ajenas al inventario")
    items, markers, stats = load_items(folder, "complete", expected)
    if stats.get("evidencia") or len(markers) != stats.get("localizador", 0):
        raise ValueError("Los extractos OCR nunca son prueba autónoma.")
    _register(folder, items, root="archivo_6_extractos", locators=markers)
    stats["indexed"] = _index(folder, items, workers=workers)
    (work / "install-6.json").write_text(json.dumps(stats), encoding="utf8")
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "apply", "install"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    work = args.work.resolve()
    if args.action == "prepare":
        prepare(work, args.workers)
    elif args.action == "apply":
        print(json.dumps(apply(work)))
    else:
        print(json.dumps(install(work, args.workers)))
