"""Censo de PDF pendientes de la selección documental de la Ola 5."""

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path

import pymupdf


def candidates(corpus):
    query = """
    SELECT d.sha256, d.doc_id, d.bytes, r.base_path, l.storage_path, d.doc_family
    FROM documents d JOIN document_locations l USING(doc_id) JOIN storage_roots r USING(root_id)
    JOIN collections c USING(collection_id)
    WHERE d.extract_status='needs_ocr' AND d.ext='.pdf' AND l.is_active=1
      AND l.collection_id='archivo-z-general'
      AND json_extract(l.source_tags_json,'$.pilot')='archivo_5'
      AND d.case_id IS NULL AND d.is_latest=1 AND d.catalog_validity!='superseded'
      AND d.sensitivity NOT IN ('restricted_pii','case_private')
      AND l.sensitivity_override NOT IN ('restricted_pii','case_private')
      AND c.default_sensitivity NOT IN ('restricted_pii','case_private')
    ORDER BY d.sha256,l.loc_id"""
    with closing(
        sqlite3.connect((corpus / "corpus_master.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    ) as c:
        rows = {}
        for sha, doc, size, root, name, family in c.execute(query):
            rows.setdefault(sha, (sha, doc, size, root, name, family))
    return list(rows.values())


def inspect(row):
    sha, doc, size, root, name, family = row
    path = (Path(root) / name).resolve()
    if (
        not path.is_relative_to(Path(root).resolve())
        or path.stem != sha
        or path.stat().st_size != size
    ):
        raise ValueError("Ruta o tamaño inesperado")
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != sha:
            raise ValueError("Original modificado")
    result = dict(sha=sha, doc=doc, path=str(path), family=family, size=size)
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    try:
        with pymupdf.open(path) as pdf:
            result["pages"] = len(pdf)
            result["status"] = "locked" if pdf.needs_pass else ("ready" if len(pdf) else "empty")
    except (ValueError, RuntimeError, pymupdf.FileDataError):
        result.update(pages=0, status="invalid")
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("work", type=Path)
    args = cli.parse_args()
    rows = candidates(args.source)
    expected = json.loads((args.source.parent / "coverage.json").read_text(encoding="utf8"))
    print("Documentos", len(rows), flush=True)
    if len(rows) != 11748 or len(set(r[1] for r in rows)) != len(rows) or not expected:
        raise RuntimeError("La cohorte no coincide con la auditoría de la Ola 5")
    counts = Counter()
    with (
        ProcessPoolExecutor(max_workers=6) as pool,
        (args.work / "pending.jsonl").open("x", encoding="utf8") as out,
    ):
        for i, item in enumerate(pool.map(inspect, rows, chunksize=12), 1):
            counts[item["status"]] += 1
            counts["pages"] += item["pages"]
            print(json.dumps(item, ensure_ascii=False), file=out)
            if i % 500 == 0:
                out.flush()
                print(i, dict(counts), flush=True)
    print(dict(counts), flush=True)
    (args.work / "pending-stats.json").write_text(json.dumps(counts), encoding="utf8")


if __name__ == "__main__":
    main()
