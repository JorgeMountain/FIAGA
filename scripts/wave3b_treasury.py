"""Diagnóstico local de originales fuera del catálogo. No incorpora evidencia.

El JSON de objetivos solo contiene los códigos internos que se van a rastrear,
en las listas receipts, payment_doc y projects. El resultado no contiene rutas
de archivo, citas, nombres ni valores monetarios y no habilita pagos en FIAGA.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

import pymupdf

from pqrs_claro.corpus_tabular import extract_xlsx_file
from pqrs_claro.corpus_text import extract_docx_file
from pqrs_claro.sap_treasury import _extract

_TREASURY = re.compile(
    r"comprobantes?[ _.-]*(?:(?:de|del)[ _.-]*)?(?:pago|egreso|tesorer|giro|transferencia)"
    r"|tesorer[ií]a|soportes?[ ._-]*de[ ._-]*(?:giro|transferencia)",
    re.I,
)
_DIGITS = re.compile(r"(?<!\d)0*([1-9][0-9]{4,11})(?!\d)")


def _find(text, ids):
    return set(_DIGITS.findall(text)).intersection(ids)


def _select(inventory, ids, projects):
    # Separar el prefijo reduce las alternativas de búsqueda sobre cada
    # ruta del inventario. ASCON24-001 y ASCON_24-001 son equivalentes.
    codes = {p.replace("-", "") for p in projects}
    prefixes = {m[0] for p in codes if (m := re.match(r"[A-Z]+", p))}
    project = (
        re.compile(rf"(?:{'|'.join(sorted(prefixes))})[ ._-]*\d{{2,4}}[ ._-]*\d{{2,6}}(?!\d)", re.I)
        if prefixes
        else None
    )
    files = {}
    order = ("code", "project", "treasury")
    with closing(sqlite3.connect(inventory.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        blocked = {
            r[0]
            for r in db.execute(
                "SELECT DISTINCT sha256 FROM procedencias WHERE sensible=1 AND sha256 IS NOT NULL"
            )
        }
        for rid, name, path, sha, ext, related in db.execute(
            """SELECT id,ruta_original,ruta_destino,sha256,extension,tesoreria
            FROM procedencias WHERE estado IN ('copiado','duplicado') AND sensible=0
            AND ruta_destino IS NOT NULL AND sha256 IS NOT NULL ORDER BY id"""
        ):
            if sha in blocked:
                continue
            if _find(name, ids):
                kind = "code"
            elif project and any(
                re.sub(r"[ ._-]", "", p.upper()) in codes for p in project.findall(name)
            ):
                kind = "project"
            elif related or _TREASURY.search(name):
                kind = "treasury"
            else:
                continue
            if sha not in files or order.index(kind) < order.index(files[sha][0]):
                files[sha] = (kind, rid, path, ext)
    return files


def _scan(path, ext, sha, ids, record):
    def check(text, location):
        hits = _find(text, ids)
        if hits:
            record.setdefault("hits", []).append([location, sorted(hits)])
            if ext == "pdf" and _extract(text):
                record.setdefault("possible_vouchers", []).append(location)

    if ext == "pdf":
        with pymupdf.open(path, filetype="pdf") as pdf:
            if pdf.needs_pass:
                return "encrypted"
            record["pages"] = len(pdf)
            for page in pdf:
                text = page.get_text()
                if len(text.strip()) < 45:
                    record.setdefault("weak", []).append(page.number + 1)
                check(text, page.number + 1)
    elif ext == "docx":
        result = extract_docx_file(path, "inventory", sha)
        if result.status != "ready":
            return result.status
        for page in result.pages:
            check(page.literal_text, page.page_no)
    elif ext == "xlsx":
        result = extract_xlsx_file(path, "inventory", sha, "inventory.xlsx", "xlsx")
        if result.status != "ready":
            return result.status
        for sheet in result.sheets:
            for n, _, text in sheet.rows:
                check(text, f"{sheet.sheet_index}:{n}")
        if any(s.truncated for s in result.sheets):
            return "partial"
    elif ext == "txt":
        check(path.read_text(encoding="utf-8", errors="replace"), 1)
    else:
        return "unsupported"
    return "read"


def scan(inventory, root, targets):
    ids = {
        v
        for n in ("receipts", "payment_doc", "payments")
        for v in targets.get(n, [])
        if re.fullmatch(r"[1-9]\d{4,11}", v)
    }
    projects = {s for s in targets.get("projects", []) if re.fullmatch(r"[A-Z0-9-]{4,30}", s)}
    if not ids:
        raise ValueError("Indique los números de Tesorería.")
    root = root.resolve(strict=True)
    files = _select(inventory, ids, projects)
    stats = Counter(references=len(ids), files=len(files))
    records = []
    seen = set()
    for sha, (kind, rid, raw, ext) in files.items():
        record = dict(id=rid, sha=sha, category=kind, extension=ext)
        try:
            path = Path(raw).resolve(strict=True)
            if not path.is_relative_to(root):
                status = "outside"
            elif ext not in {"pdf", "docx", "xlsx", "txt"}:
                status = "unsupported"
            else:
                with path.open("rb") as source:
                    digest = hashlib.file_digest(source, "sha256").hexdigest()
                status = _scan(path, ext, sha, ids, record) if digest == sha else "changed"
        except (RuntimeError, OSError, ValueError):
            status = "error"
        record["status"] = status
        stats[f"{ext}_{status}"] += 1
        stats["pdf_pages"] += record.get("pages", 0)
        stats["weak_pages"] += len(record.get("weak", ()))
        stats["matched_files"] += bool(record.get("hits"))
        stats["possible_vouchers"] += len(record.get("possible_vouchers", ()))
        for _, hits in record.get("hits", ()):
            seen.update(hits)
        records.append(record)
    stats["distinct_mentions"] = len(seen)
    return dict(stats=stats, records=records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("inventory", "root", "targets", "output"):
        parser.add_argument("--" + arg, required=True, type=Path)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.root.resolve()):
        parser.error("Use un directorio de diagnóstico independiente del archivo.")
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    result = scan(
        args.inventory, args.root, json.loads(args.targets.read_text(encoding="utf-8-sig"))
    )
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream)
    print(json.dumps(result["stats"]))


if __name__ == "__main__":
    main()
