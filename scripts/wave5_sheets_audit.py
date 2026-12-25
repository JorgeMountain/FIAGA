"""Contrasta huellas, filas y procedencia de los libros instalados en modo de solo lectura."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from contextlib import closing
from pathlib import Path

from pqrs_claro.corpus_master import doc_id_from_sha256
from pqrs_claro.wave3_financial import _readonly
from scripts.wave5_sheets_install import _origins, load_records


def audit(folder, selection, *, derivatives=False):
    master = folder / "corpus_master.sqlite"
    work = folder.parent / "hojas"
    books = {r["source_id"]: r for r in load_records(work, selection)}
    origins = _origins(master)
    serial = json.loads((work / "manifest.json").read_text(encoding="utf8"))
    partial = {r["source_id"]: r for r in serial}
    if (
        set(books) != set(origins)
        or len(partial) != len(serial)
        or not partial.keys() <= books.keys()
    ):
        raise ValueError("No coincide la cobertura de los libros.")

    with closing(_readonly(master)) as m:
        ids = json.dumps(list(books))
        conversions = {
            d: (s, v)
            for d, s, v in m.execute(
                """SELECT doc_id,source_sha,derived_sha FROM wave2_derivatives
            WHERE kind='conversion' AND doc_id IN (SELECT value FROM json_each(?))""",
                (ids,),
            )
        }
        links = {}
        if derivatives:
            links = {
                r[0]: tuple(r[1:])
                for r in m.execute(
                    """SELECT f.source_id,f.source_sha,f.doc_id,f.extract_sha,
                d.sha256,d.extract_status,d.needs_review,d.sensitivity,d.lane
                FROM financial_extracts f LEFT JOIN documents d ON d.doc_id=f.doc_id
                WHERE f.source_id IN (SELECT value FROM json_each(?))""",
                    (ids,),
                )
            }
            if set(links) != set(partial):
                raise ValueError("Referencias incompletas de los derivados.")
    expected = {}
    counts = Counter(books=len(books), conversions=len(conversions))
    for did, record in books.items():
        sha, lane, level, status, _ = origins[did]
        if sha != record["source_sha"] or (
            record["ext"] == "xls"
            and (
                not record.get("derived_sha")
                or conversions.get(did) != (sha, record["derived_sha"])
            )
        ):
            raise ValueError("Huellas de original o conversión incoherentes.")
        if did not in partial:
            if (lane, level, status) != ("tabular", "contractual_general", "ready"):
                raise ValueError("Permisos del original incorrectos.")
            expected[did] = (sha, record["rows"])
            counts["full_books"] += 1
            counts["full_rows"] += record["rows"]
            continue
        item = partial[did]
        if item["source_sha"] != sha or (lane, level, status) != (
            "excluded",
            "restricted_pii",
            "excluded_pii",
        ):
            raise ValueError("Original parcial con identidad o permisos incorrectos.")
        counts[item["tipo"]] += 1
        counts["partial_rows"] += item.get("rows", 0)
        if derivatives:
            digest = item["sha256"]
            if not digest:
                if links[did] != (sha, None, None, None, None, None, None, None):
                    raise ValueError("Se publicó un original sin material.")
                continue
            derived = doc_id_from_sha256(digest)
            kind = "tabular" if item["filename"].endswith(".xlsx") else "documental"
            if links[did] != (
                sha,
                derived,
                digest,
                digest,
                "ready",
                1,
                "contractual_general",
                kind,
            ):
                raise ValueError("Referencia o visibilidad del extracto incorrectas.")
            if kind == "tabular":
                expected[derived] = (digest, item["rows"])
    with closing(_readonly(folder / "tabular_store.sqlite")) as tab:
        actual = {
            did: (sha, n)
            for did, sha, n in tab.execute(
                """SELECT doc_id,sha256,total_rows FROM workbooks
            WHERE doc_id IN (SELECT value FROM json_each(?))""",
                (json.dumps(sorted(books.keys() | expected.keys())),),
            )
        }
    if actual != expected:
        raise ValueError("La base tabular no corresponde a las proyecciones previstas.")
    counts["indexed_rows"] = sum(n for sha, n in actual.values())
    return dict(counts)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument(
        "--selection", type=Path, default=Path("D:/fiaga_ola4/inventory/lots/05_tablas.json")
    )
    p.add_argument("--derivatives", action="store_true")
    args = p.parse_args()
    print(json.dumps(audit(args.folder, args.selection, derivatives=args.derivatives)))
