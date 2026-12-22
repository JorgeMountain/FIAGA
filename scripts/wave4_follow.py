"""Lectura complementaria de libros y pedidos señalados por referencias de proyecto."""

import argparse
import json
from collections import Counter
from pathlib import Path

from pqrs_claro.corpus_tabular import _save_tabular_outcome, extract_tabular_file
from pqrs_claro.corpus_text import ExtractedPage, ExtractionOutcome, _save_extraction_outcome
from pqrs_claro.financial_recovery import _digest
from pqrs_claro.wave2_integrate import (
    _block,
    _protected,
    _stores,
    _tag,
    _transcript_hash,
    apply_conversions,
)
from pqrs_claro.wave3_financial import _flat, _parts, _private, _stage
from scripts.wave3b_extract import convert
from scripts.wave3b_review import _partial
from scripts.wave4_batch import prepare


def follow(folder, selection, archive, program):
    stats = Counter()
    work = folder.parent
    shas = json.loads(selection.read_text())
    print(prepare(folder, archive, selection, ("xlsx", "xls", "doc")), flush=True)
    # Marcar el formato binario antes de buscar conversiones del lote.
    with _stores(folder) as (m, _, _):
        m.execute(
            """UPDATE documents SET extract_status='pending_conversion'
               WHERE ext='.xls' AND extract_status='pending' AND sha256 IN
               (SELECT value FROM json_each(?)) AND doc_id IN
               (SELECT doc_id FROM document_locations
                 WHERE json_extract(source_tags_json,'$.pilot')='archivo_4')""",
            (json.dumps(shas),),
        )
    print(convert(folder, 2, program, pilot="archivo_4"), flush=True)
    print(apply_conversions(folder, work / "conversion"), flush=True)
    dest = work / "batch"
    entries = []
    with _stores(folder) as (m, t, x):
        rows = m.execute(
            """
        SELECT DISTINCT d.doc_id,d.sha256,d.lane,d.ext,d.title,d.extract_status,r.base_path,
        l.storage_path FROM documents d JOIN document_locations l USING(doc_id)
        JOIN storage_roots r USING(root_id) WHERE d.sha256 IN (SELECT value FROM json_each(?))
        AND json_extract(l.source_tags_json,'$.pilot')='archivo_4' AND l.is_active=1
        """,
            (json.dumps(shas),),
        ).fetchall()
        if len(rows) != len(shas):
            raise ValueError("El conjunto de referencias cambió.")
        for row in rows:
            did, sha = row["doc_id"], row["sha256"]
            src = (Path(row["base_path"]) / row["storage_path"]).resolve()
            if not src.is_relative_to(Path(row["base_path"]).resolve()) or _digest(src) != sha:
                raise ValueError("El original cambió.")
            status = row["extract_status"]
            if status == "pending" and row["ext"] == ".xlsx":
                result = extract_tabular_file(
                    doc_id=did, sha256=sha, filename=row["title"], ext=".xlsx", file_path=src
                )
                _save_tabular_outcome(m, x, result)
                status = result.status
            if status not in ("ready", "partial"):
                stats[status] += 1
                continue
            if _private(row["title"], _flat(row["title"])) or any(
                _private(v, _flat(v)) for v in _parts(t, x, did, row["lane"])
            ):
                path, counts = _partial(dest, t, row, src, work)
                kind = "evidencia" if path else "sin_datos"
                if path and counts.get("locator_only"):
                    kind = "localizador"
                entries.append(
                    dict(
                        source_id=did,
                        source_sha=sha,
                        tipo=kind,
                        filename=path.name if path else None,
                        sha256=_digest(path) if path else None,
                    )
                )
                _block(m, did)
                stats[kind] += 1
            else:
                stats["original"] += 1
        _protected(m, t, x)
    manifest = dest / "manifest.json"
    combined = {i["source_id"]: i for i in json.loads(manifest.read_text()) + entries}
    manifest.write_text(json.dumps(list(combined.values())), encoding="utf8")
    return dict(stats)


def apply_scan(folder, *, pilot="archivo_4"):
    """Recuperar páginas verificadas. Los derivados con alertas siguen bajo revisión."""
    import pymupdf

    from scripts.wave4_recover import _hints, _lines, _publish

    _stage(folder)
    stats = Counter()
    work = folder.parent
    dest = work / "batch"
    ledger = dest / "manifest.json"
    entries = json.loads(ledger.read_text(encoding="utf8"))
    with _stores(folder) as (m, t, _):
        for source, ext, previous in (("docx", ".docx", "error"), ("ocr", ".pdf", "needs_ocr")):
            for path in sorted((work / source).glob("*.json")):
                if len(path.stem) != 64:
                    continue
                item = json.loads(path.read_text(encoding="utf-8-sig"))
                sha = item["sha256"]
                row = m.execute(
                    """SELECT d.doc_id,d.extract_status,r.base_path,l.storage_path,
                    l.original_filename FROM documents d JOIN document_locations l USING(doc_id)
                    JOIN storage_roots r USING(root_id) WHERE d.sha256=? AND d.ext=?
                    AND l.is_active=1 AND json_extract(l.source_tags_json,'$.pilot')=?
                    AND d.sensitivity!='restricted_pii' ORDER BY l.loc_id LIMIT 1""",
                    (sha, ext, pilot),
                ).fetchone()
                if not row or row[1] != previous or path.stem != sha:
                    stats[source + "_unchanged"] += 1
                    continue
                src = (Path(row[2]) / row[3]).resolve()
                if not src.is_relative_to(Path(row[2]).resolve()) or _digest(src) != sha:
                    raise ValueError("No se comprobó el origen del derivado.")
                if source == "ocr":
                    with pymupdf.open(src) as pdf:
                        count = len(pdf)
                else:
                    count = len(item["pages"])
                pages = tuple(
                    ExtractedPage(
                        p["page_no"],
                        "ocr" if source == "ocr" else "recovered",
                        True,
                        p["literal_text"],
                    )
                    for p in item["pages"]
                )
                if (
                    not count
                    or [p.page_no for p in pages] != list(range(1, count + 1))
                    or not any(len(p.literal_text.strip()) >= 45 for p in pages)
                ):
                    stats[source + "_pending"] += 1
                    continue
                if source == "docx" and item.get("method") != "recovered":
                    raise ValueError("Método de recuperación incorrecto.")
                if _private(row[4], _flat(row[4])) or any(
                    _private(p.literal_text, _flat(p.literal_text)) for p in pages
                ):
                    entries_here = []
                    for p in pages:
                        for i, j, key, literal in _lines(p.literal_text, word=source == "docx"):
                            if literal not in p.literal_text:
                                continue
                            entries_here.append(
                                dict(
                                    page=p.page_no,
                                    line=i,
                                    last_line=j,
                                    kind=key,
                                    literal=literal,
                                    method="ocr" if source == "ocr" else "word",
                                )
                            )
                    rec = dict(
                        source_id=row[0],
                        source_sha=sha,
                        method=source,
                        ext=ext,
                        derived_sha=_digest(path),
                    )
                    entry = _publish(dest, rec, entries_here, sorted(_hints([row[4]])))
                    entries.append(entry)
                    _block(m, row[0])
                    stats[source + "_" + entry["tipo"]] += 1
                    continue
                doc = ExtractionOutcome(
                    doc_id=row[0],
                    sha256=sha,
                    status="partial",
                    text_origin="ocr" if source == "ocr" else "converted",
                    pages=pages,
                    any_page_needs_review=True,
                    ocr_quality_tier="review",
                )
                _save_extraction_outcome(m, t, doc)
                _tag(m, row[0], source, sha, _transcript_hash(doc))
                stats[source + "_partial"] += 1
    ledger.write_text(json.dumps(entries), encoding="utf8")
    return dict(stats)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("--selection", type=Path)
    cli.add_argument("--inventory", type=Path)
    cli.add_argument("--program", type=Path)
    cli.add_argument("--ocr", action="store_true")
    args = cli.parse_args()
    folder = args.folder.resolve()
    if args.ocr:
        result = apply_scan(folder)
    else:
        result = follow(folder, args.selection, args.inventory, args.program)
    print(json.dumps(result))
    (folder.parent / ("scan-4.json" if args.ocr else "follow-4.json")).write_text(
        json.dumps(result)
    )
