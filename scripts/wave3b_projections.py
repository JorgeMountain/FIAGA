"""Añadir proyecciones literales de informes financieros verificados, fuera del oficio."""

import json
from collections import defaultdict
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from pqrs_claro.corpus_master import CorpusCatalog, doc_id_from_sha256
from pqrs_claro.financial_recovery import _digest, _index, _register
from pqrs_claro.wave2_archive import archive_record
from pqrs_claro.wave2_integrate import _block
from pqrs_claro.wave3_financial import ROOT, _excluded, _physical_file, _readonly, _stage
from scripts.wave3b_archive import BATCH


def add(folder, manifest, archive):
    master = _stage(folder)
    data = json.loads(manifest.read_text(encoding="utf8"))
    if not data or len({r["source_sha"] for r in data}) != len(data):
        raise ValueError("Revisar el manifiesto de informes financieros.")
    with closing(_readonly(master)) as m, closing(_readonly(archive)) as db:
        root = Path(
            m.execute("SELECT base_path FROM storage_roots WHERE root_id=?", (ROOT,)).fetchone()[0]
        )
        known = {r[0] for r in m.execute("select sha256 from documents")}
        grouped = defaultdict(list)
        for row in db.execute(
            "select * from procedencias where sha256 in (select value from json_each(?)) "
            "order by sha256,estado,id",
            (json.dumps([v["source_sha"] for v in data]),),
        ):
            grouped[row["sha256"]].append(row)
    items = []
    records = []
    for entry in data:
        sha = entry["source_sha"]
        rows = grouped[sha]
        if (
            not rows
            or sha in known
            or any(_excluded(r) for r in rows)
            or rows[0]["estado"] != "copiado"
        ):
            raise ValueError("Comprobar el origen del informe.")
        src = _physical_file(root, rows[0], sha)
        for row in rows:
            if Path(row["ruta_destino"]).resolve() != src:
                raise ValueError("Alias inválido.")
            rec = archive_record(row, root)
            records.append(
                replace(rec, source_tags={**rec.source_tags, "pilot": BATCH, "signal": "informe"})
            )
        dest = (manifest.parent / entry["filename"]).resolve()
        if (
            dest.parent != manifest.parent.resolve()
            or dest.suffix.lower() != ".txt"
            or _digest(dest) != entry["sha256"]
        ):
            raise ValueError("El extracto no corresponde al manifiesto.")
        items.append(
            (
                doc_id_from_sha256(sha),
                sha,
                doc_id_from_sha256(entry["sha256"]),
                entry["sha256"],
                dest,
            )
        )
    with CorpusCatalog(master) as catalog:
        run = catalog.start_ingest_run(ROOT)
        stats = catalog.upsert_records(
            root_id=ROOT,
            run_id=run,
            records=records,
            deactivate_missing=False,
            commit_every=len(records) + 1,
        )
        if stats["errors_count"] or stats["docs_new"] != len(items):
            catalog.conn.rollback()
            raise ValueError("Lote incompleto.")
        for did, *_ in items:
            _block(catalog.conn, did)
        catalog.finish_ingest_run(run, ROOT, stats)
        catalog.conn.commit()
    _register(folder, items, root="expedientes_3b_extractos")
    return _index(folder, items)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(add(args.folder.resolve(), args.manifest.resolve(), args.archive)))
