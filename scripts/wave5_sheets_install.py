"""Incorpora únicamente originales sin alerta en una copia de FIAGA.

Los libros restringidos conservan su registro de origen, sin filas de búsqueda.
El manifiesto se entrega a wave4_install.load_items para la instalación
conjunta de extractos con el resto de los documentos del mismo piloto.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

from pqrs_claro.corpus_master import doc_id_from_sha256
from pqrs_claro.corpus_tabular import ExtractedSheet, TabularOutcome, _save_tabular_outcome
from pqrs_claro.wave2_convert import converted_path
from pqrs_claro.wave2_integrate import _block, _protected, _stores, _tag
from pqrs_claro.wave3_financial import _stage
from scripts.wave4_batch import prepare
from scripts.wave5_sheets import _hash, _risk
from scripts.wave5_sheets_extract import _derive, aliases

PILOT = "archivo_5_tablas"


def _write(path, data):
    payload = json.dumps(data, ensure_ascii=False).encode()
    if path.exists():
        if path.is_symlink() or path.read_bytes() != payload:
            raise ValueError("Ya existe otra versión del control.")
        return
    with path.open("xb") as stream:
        stream.write(payload)


def _read_status(path):
    item = json.loads(path.read_text(encoding="utf8"))
    if item["source_sha"] != path.stem or item["source_id"] != doc_id_from_sha256(path.stem):
        raise ValueError("Identificador incompatible con la huella.")
    return item


def load_records(work, selection):
    requested = json.loads(selection.read_text(encoding="utf-8-sig"))
    if not (work / "stage.json").is_file():
        raise ValueError("Aún no concluyó el procesamiento local.")
    with ThreadPoolExecutor(max_workers=6) as pool:
        records = list(pool.map(_read_status, sorted((work / "status").glob("*.json"))))
    if sorted(r["source_sha"] for r in records) != sorted(requested):
        raise ValueError("La relación de resultados no coincide con el lote.")
    return records


def _load(work, record, name):
    sha = record["source_sha"]
    data = (work / "ready" / (sha + ".z")).read_bytes()
    if hashlib.sha256(data).hexdigest() != record["cache_sha"]:
        raise ValueError("Cambió la extracción tabular.")
    sheets = []
    packet = json.loads(zlib.decompress(data))
    for idx, sheet_name, h, headers, rows in packet:
        if not rows:
            continue
        if not headers or len(headers) != len(set(headers)):
            raise ValueError("Hoja ambigua.")
        sheets.append(
            ExtractedSheet(
                idx, sheet_name, h, tuple(headers), tuple((n, d, t) for n, d, t in rows), False
            )
        )
    if (
        len(packet) != record["sheets"]
        or sum(len(s.rows) for s in sheets) != record["rows"]
        or not sheets
        or record["reason"] != "ready"
    ):
        raise ValueError("No cuadra el control del libro.")
    return TabularOutcome(
        record["source_id"], sha, name, "." + record["ext"], "ready", tuple(sheets)
    )


def _origins(master):
    with closing(sqlite3.connect(master.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        result = {}
        for did, sha, lane, sensitivity, status, name, collection, case_id in db.execute(
            """SELECT d.doc_id,d.sha256,d.lane,d.sensitivity,d.extract_status,
                  l.original_filename,l.collection_id,d.case_id
              FROM documents d JOIN document_locations l USING(doc_id)
              WHERE json_extract(l.source_tags_json,'$.pilot')=? AND l.is_active=1
              ORDER BY d.doc_id,l.loc_id""",
            (PILOT,),
        ):
            if collection != "archivo-z-general" or case_id:
                raise ValueError("Colección distinta del Archivo general.")
            result.setdefault(did, (sha, lane, sensitivity, status, name))
    return result


def register(folder, archive, selection):
    master = _stage(folder)
    curr = _origins(master)
    requested = json.loads(selection.read_text(encoding="utf-8-sig"))
    if curr:
        if sorted(x[0] for x in curr.values()) != sorted(requested):
            raise ValueError("El piloto ya existe y su selección es diferente.")
        return dict(registered=len(curr))
    result = prepare(folder, archive, selection, extensions=("xlsx", "xls"), pilot=PILOT)
    if result.get("docs_new", 0) != len(requested):
        raise ValueError("La preparación no incorporó exactamente los originales del lote.")
    return result


def _verify_manifest_item(work, record, item):
    if (record["source_id"], record["source_sha"]) != (item["source_id"], item["source_sha"]):
        raise ValueError("El derivado no corresponde al origen.")
    target = item["filename"]
    if not target:
        if item["tipo"] != "sin_datos" or item["sha256"]:
            raise ValueError("Falta el archivo del derivado.")
        return
    path = (work / target).resolve()
    if (
        path.parent != work.resolve()
        or path.name != target
        or item["sha256"] == record["source_sha"]
        or _hash(path) != item["sha256"]
    ):
        raise ValueError("Archivo de revisión alterado.")


def _review_original(work, path, record, name):
    """La vista completa requiere comprobar también contenido entre celdas."""
    if not record["rows"]:
        return "empty"
    if _hash(path) != record["source_sha"]:
        raise ValueError("Cambió el original durante la revisión.")
    if record["ext"] == "xls":
        path = converted_path(work / "conversion", record["source_sha"], "xls")
        if not path or _hash(path) != record.get("derived_sha"):
            raise ValueError("No se puede verificar la conversión XLS.")
    with ZipFile(path) as book:
        for member in book.namelist():
            if member.startswith("xl/worksheets/") and member.endswith(".xml"):
                if re.search(
                    rb"""\bhidden=["'](?:true|1)["']|<(?:\w+:)?hyperlink""", book.read(member)
                ):
                    return "visibility"
    data = _load(work, record, name)
    for sheet in data.sheets:
        for _, row, _ in sheet.rows:
            if _risk(" ".join(row.values())):
                return "cross_cell"
    return ""


def install(folder, work, archive, selection):
    master = _stage(folder)
    records = load_records(work, selection)
    origins = _origins(master)
    if len(records) != len(origins) or set(origins) != {r["source_id"] for r in records}:
        raise ValueError("No coincide la cobertura del catálogo.")
    paths, files = aliases(archive, [r["source_sha"] for r in records])
    stats = Counter()
    manifest = []
    approved = []
    restricted = []
    for r in records:
        did, sha = r["source_id"], r["source_sha"]
        source_sha, lane, sensitivity, status, name = origins[did]
        if sha != source_sha or status not in {"pending", "pending_conversion", "excluded_pii"}:
            raise ValueError("El catálogo cambió después de registrar el lote.")
        stats["input_rows"] += r["rows"]
        stats["processed"] += 1
        stats[r["ext"]] += 1
        if r.get("derived_sha"):
            stats["conversions"] += 1
        concern = ""
        if r["reason"] == "ready":
            concern = _review_original(work, files[sha][1], r, name)
            if concern:
                stats["review_" + concern] += 1
        if (
            r["reason"] == "ready"
            and not concern
            and lane == "tabular"
            and sensitivity != "restricted_pii"
            and status != "excluded_pii"
        ):
            approved.append((r, name))
        else:
            item = r.get("extract")
            if not item:
                ext, path = files[sha]
                item = _derive((work, sha, ext, path, paths[sha]))
            restricted.append(r)
            manifest.append(item)
            stats[item["tipo"]] += 1
            stats["partial_rows"] += item.get("rows", 0)
            stats["partial_sheets"] += item.get("sheets", 0)
        stats["reason_" + r["reason"]] += 1
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda r, i: _verify_manifest_item(work, r, i), restricted, manifest))
    with _stores(folder) as (m, t, x):
        for r in restricted:
            _block(m, r["source_id"])
            if r.get("derived_sha"):
                _tag(m, r["source_id"], "conversion", r["source_sha"], r["derived_sha"])
        for r, name in approved:
            did = r["source_id"]
            outcome = _load(work, r, name)
            sheets, rows = _save_tabular_outcome(m, x, outcome)
            if r["ext"] == "xls":
                if not r.get("derived_sha"):
                    raise ValueError("El XLS no tiene una conversión trazable.")
                _tag(m, did, "conversion", r["source_sha"], r["derived_sha"])
                m.execute(
                    """UPDATE documents SET text_origin='converted',needs_review=1,
                    extractor_version=extractor_version||'+conversion_v1' WHERE doc_id=?""",
                    (did,),
                )
            stats["full_books"] += 1
            stats["full_sheets"] += sheets
            stats["full_rows"] += rows
        _protected(m, t, x)
        if not stats["processed"] == len(approved) + len(manifest):
            raise ValueError("Balance incompleto de originales.")
    _write(work / "manifest.json", manifest)
    _write(work / "install.json", stats)
    return stats


if __name__ == "__main__":
    import time

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("register", "install"))
    p.add_argument("folder", type=Path)
    p.add_argument(
        "--selection", type=Path, default=Path("D:/fiaga_ola4/inventory/lots/05_tablas.json")
    )
    p.add_argument("--archive", type=Path, default=Path("D:/fiaga_ola2/archivo.sqlite"))
    p.add_argument("--wait-extract", type=int, default=0)
    p.add_argument("--wait-batch", type=int, default=0)
    args = p.parse_args()
    folder = args.folder.resolve()
    if args.action == "register":
        if args.wait_extract:
            limit = time.monotonic() + args.wait_extract
            while not (folder.parent / "extract-5.json").is_file():
                if time.monotonic() > limit:
                    raise TimeoutError("No se cerró el lote documental.")
                time.sleep(3)
            time.sleep(2)
            json.loads((folder.parent / "extract-5.json").read_text(encoding="utf-8-sig"))
        result = register(folder, args.archive, args.selection)
    else:
        if args.wait_batch:
            deadline = time.monotonic() + args.wait_batch
            control = folder.parent / "batch-5.json"
            while not control.is_file():
                if time.monotonic() >= deadline:
                    raise TimeoutError("No se cerró la instalación documental.")
                time.sleep(2)
            time.sleep(1)
            json.loads(control.read_text(encoding="utf-8-sig"))
        result = install(folder, folder.parent / "hojas", args.archive, args.selection)
    print(json.dumps(result))
