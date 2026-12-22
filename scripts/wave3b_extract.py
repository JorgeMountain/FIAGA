"""Conversión y OCR del lote contractual, conservando los originales."""

import argparse
import json
import re
from collections import Counter
from contextlib import closing
from pathlib import Path

from pqrs_claro.wave3_financial import _readonly, _stage
from scripts.wave3b_archive import BATCH, signal


def convert(folder, workers, program, pilot=BATCH):
    from pqrs_claro.wave2_convert import Job, run

    with closing(_readonly(_stage(folder))) as m:
        jobs = [
            Job(sha, ext.lstrip("."), "P4", Path(root) / rel, Path(root))
            for sha, ext, root, rel in m.execute(
                """SELECT DISTINCT d.sha256,d.ext,r.base_path,
              l.storage_path FROM documents d JOIN document_locations l USING(doc_id)
              JOIN storage_roots r USING(root_id) WHERE d.extract_status='pending_conversion'
              AND json_extract(l.source_tags_json,'$.pilot')=? AND d.ext in ('.doc','.xls')
              AND l.is_active=1 AND d.sensitivity!='restricted_pii'""",
                (pilot,),
            )
        ]
    if jobs:
        run(folder.parent / "conversion", program, jobs, workers=workers, retry=True)
    return dict(selected=len(jobs))


def queue(folder):
    import pymupdf

    from pqrs_claro.wave2_ocr import _queue

    with closing(_readonly(_stage(folder))) as m:
        fresh = {
            d: k
            for d, k in m.execute(
                """select doc_id,json_extract(source_tags_json,'$.signal')
            from document_locations where json_extract(source_tags_json,'$.pilot')=?""",
                (BATCH,),
            )
        }
        collections = [r[0] for r in m.execute("select collection_id from collections")]
        items = _queue(m, collections, {})
        out = []
        for item in items:
            did = item["doc_id"]
            reason = fresh.get(did) or signal(item["original_filename"]) or signal(item["title"])
            if not reason:
                continue
            path = Path(item["base_path"]) / item["storage_path"]
            if not path.resolve().is_relative_to(Path(item["base_path"]).resolve()):
                continue
            try:
                with pymupdf.open(path) as doc:
                    pages = len(doc)
            except (RuntimeError, ValueError, OSError):
                pages = 100000
            recent = bool(re.search(r"202[4-6]", item["original_filename"]))
            score = {"id": 0, "liquidacion": 1, "instrumento": 2, "complemento": 3, "tesoreria": 1}[
                reason
            ]
            out.append(
                dict(
                    doc_id=did,
                    reason=reason,
                    pages=pages,
                    scope=item["collection_id"],
                    score=score + (0 if recent else 1),
                )
            )
        return sorted(out, key=lambda r: (r["score"], r["pages"], r["doc_id"]))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["convert", "plan", "ocr", "merge"])
    p.add_argument("folder", type=Path)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--program", type=Path)
    p.add_argument("--pages", type=int)
    args = p.parse_args()
    folder = args.folder.resolve()
    _stage(folder)
    output = folder.parent
    if args.action == "convert":
        stats = convert(folder, args.workers, args.program)
    if args.action == "plan":
        items = queue(folder)
        stats = {
            "files": len(items),
            "pages": sum(r["pages"] for r in items),
            "types": Counter(r["reason"] for r in items),
        }
        (output / "queue.json").write_text(json.dumps(items), encoding="utf8")
    if args.action == "ocr":
        from pqrs_claro.wave2_ocr import run, status

        items = json.loads((output / "queue.json").read_text(encoding="utf8"))
        selected = []
        total = 0
        for r in items:
            if (args.pages is None or total + r["pages"] <= args.pages) and r["pages"] < 100000:
                selected.append(r["doc_id"])
                total += r["pages"]
        if selected:
            run(
                output / "ocr",
                selected,
                priority_only=True,
                collections=sorted({r["scope"] for r in items}),
                workers=args.workers,
                threads=1,
                corpus_dir=folder,
            )
        stats = {
            "selected": len(selected),
            "pages": total,
            "results": status(output / "ocr") if selected else {},
        }
    if args.action == "merge":
        from pqrs_claro.wave2_integrate import apply_conversions, apply_ocr

        stats = {}
        if (output / "conversion/manifest.sqlite").is_file():
            stats["converted"] = apply_conversions(folder, output / "conversion")
        if (output / "ocr/results.sqlite").is_file():
            stats["ocr"] = apply_ocr(folder, output / "ocr")
    print(json.dumps(stats))
    (output / (args.action + "-3b.json")).write_text(json.dumps(stats), encoding="utf8")


if __name__ == "__main__":
    main()
