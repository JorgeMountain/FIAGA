"""Verificación final y proyecciones parciales de los dos lotes de P4."""

import argparse
import json
from collections import Counter
from pathlib import Path

from pqrs_claro.corpus_master import doc_id_from_sha256
from pqrs_claro.corpus_text import ExtractedPage
from pqrs_claro.financial_pages import extract_fragments
from pqrs_claro.financial_recovery import _check_book, _digest, _index, _register, mark_locators
from pqrs_claro.financial_sheets import _validate, _write, project
from pqrs_claro.wave2_convert import converted_path
from pqrs_claro.wave2_integrate import _block, _protected, _stores
from pqrs_claro.wave3_financial import _flat, _parts, _private, _stage
from scripts.wave3b_archive import BATCH


def _partial(pages, text, row, origin, work):
    did, sha = row["doc_id"], row["sha256"]
    if row["lane"] == "tabular":
        if row["ext"] == ".xls":
            origin = converted_path(work / "conversion", sha, row["ext"])
            if not origin:
                raise ValueError("Falta confirmar la conversión.")
        book, stats = project(origin, row["title"])
        if not book:
            return None, stats
        dest = pages / f"FIAGA-Matriz-{sha[:16]}.xlsx"
        _write(dest, book)
        _validate(dest, book)
        _check_book(dest)
        return dest, stats
    records = [
        ExtractedPage(n, method, bool(review), literal)
        for n, method, review, literal in text.execute(
            """select page_no,method,needs_review,literal_text from document_pages
                       where doc_id=? order by page_no""",
            (did,),
        )
    ]
    raw, stats = extract_fragments(records, word=row["ext"] != ".pdf")
    if not raw:
        return None, stats
    dest = pages / f"FIAGA-Soporte-{sha[:16]}.txt"
    dest.write_text(
        f"SHA-256 original {sha}\nExtractos independientes para cotejo. "
        "Verificar con el original.\n\n" + raw,
        encoding="utf8",
    )
    return dest, stats


def review(folder):
    _stage(folder)
    work = folder.parent
    pages = work / "partials"
    pages.mkdir(exist_ok=False)
    stats = Counter()
    manifest = []
    items = []
    with _stores(folder) as (m, t, x):
        records = m.execute(
            """select distinct d.doc_id,d.sha256,d.ext,d.title,d.lane,
             d.extract_status,r.base_path,l.storage_path
             from documents d join document_locations l using(doc_id)
             join storage_roots r using(root_id)
             where l.is_active=1 and json_extract(l.source_tags_json,'$.pilot')=?
             order by d.doc_id""",
            (BATCH,),
        ).fetchall()
        if not records:
            raise ValueError("No hay un lote 3B.")
        for row in records:
            did, sha = row["doc_id"], row["sha256"]
            origin = (Path(row["base_path"]) / row["storage_path"]).resolve()
            if (
                not origin.is_relative_to(Path(row["base_path"]).resolve())
                or _digest(origin) != sha
            ):
                raise ValueError("Cambió un original del lote.")
            stats["checked"] += 1
            if row["extract_status"] not in ("ready", "partial"):
                stats[row["extract_status"]] += 1
                continue
            if not any(
                _private(part, _flat(part))
                for part in (
                    v for parts in ([row["title"]], _parts(t, x, did, row["lane"])) for v in parts
                )
            ):
                stats["original_" + row["extract_status"]] += 1
                continue
            path, counts = _partial(pages, t, row, origin, work)
            digest = _digest(path) if path else None
            if digest == sha:
                raise ValueError("El extracto no está separado del original.")
            items.append((did, sha, doc_id_from_sha256(digest) if digest else None, digest, path))
            manifest.append(dict(source_id=did, source_sha=sha, sha256=digest, stats=counts))
            stats["partial_only" if digest else "without_extract"] += 1
            _block(m, did)
        _protected(m, t, x)
    (pages / "manifest.json").write_text(json.dumps(manifest), encoding="utf8")
    if items:
        _register(folder, items, root="expedientes_3b_extractos")
        stats.update({"indexed_" + k: v for k, v in _index(folder, items).items()})
        stats["locators"] = mark_locators(folder, "partials")
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args().folder.resolve()
    result = review(folder)
    print(json.dumps(result))
    (folder.parent / "review-3b.json").write_text(json.dumps(result), encoding="utf8")
