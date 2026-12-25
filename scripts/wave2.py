"""Prepara y verifica una generación independiente del corpus de FIAGA."""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from pqrs_claro.corpus_vectors import DB_NAMES, _stamp


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def snapshot(source, target):
    """Las cuatro bases deben permanecer estables durante la copia."""
    if not (source / "corpus_master.sqlite").is_file():
        raise FileNotFoundError("No hay catálogo de origen")
    stamp = _stamp(source)
    target.mkdir(parents=True, exist_ok=False)
    for name in DB_NAMES:
        filename = name + ".sqlite"
        with (
            closing(readonly(source / filename)) as old,
            closing(sqlite3.connect(target / filename)) as new,
        ):
            old.backup(new, pages=2048)
            if new.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError(f"Copia inconsistente de {name}")
        print("Copia verificada", name, flush=True)
    if stamp != _stamp(source):
        raise ValueError("El corpus cambió mientras se copiaba.")
    (target / "origen.json").write_text(
        json.dumps(dict(stamp=stamp, source=str(source.resolve()))), encoding="utf-8"
    )


def ensure_stage(folder):
    from pqrs_claro.config import Settings

    if folder.resolve() == Settings.load().resolved_corpus_dir.resolve():
        raise ValueError("Trabaja sobre una copia distinta del corpus activo.")
    config = json.loads((folder / "origen.json").read_text(encoding="utf-8"))
    if folder.resolve() == Path(config["source"]).resolve():
        raise ValueError("No modificar el corpus que originó la copia.")
    return config


def load_archive(target):
    from pqrs_claro.corpus_master import CorpusCatalog
    from pqrs_claro.wave2_archive import iter_archive_records

    manifest = target.parent / "archivo.sqlite"
    root = "espejo_z_d"
    with CorpusCatalog(target / "corpus_master.sqlite") as catalog:
        link = catalog.conn.execute(
            "SELECT config_json FROM storage_roots WHERE root_id=?", (root,)
        ).fetchone()
        if not link:
            raise ValueError("Falta el espejo Z en la copia de partida.")
        previous = json.loads(link[0] or "{}")
        run = catalog.start_ingest_run(root)
        try:
            stats = catalog.upsert_records(
                root_id=root,
                run_id=run,
                records=iter_archive_records(manifest, priorities=(2, 3)),
                deactivate_missing=False,
            )
            if stats["errors_count"] or not stats["files_seen"]:
                raise ValueError("La importación no es íntegra.")
            previous["priorities_loaded"] = sorted(
                set(previous.get("priorities_loaded", [])) | {2, 3}
            )
            catalog.conn.execute(
                "UPDATE storage_roots SET config_json=? WHERE root_id=?",
                (json.dumps(previous), root),
            )
            catalog.finish_ingest_run(run, root, stats)
        except Exception:
            catalog.finish_ingest_run(run, root, {"errors_count": 1}, status="failed")
            raise
    return stats


def native(target, workers):
    from pqrs_claro.corpus_tabular import extract_corpus_tabular
    from pqrs_claro.corpus_text import extract_corpus_text

    master = target / "corpus_master.sqlite"
    summary = {}
    for label, fn, name, size in (
        ("text", extract_corpus_text, "corpus_text.sqlite", 800),
        ("sheets", extract_corpus_tabular, "tabular_store.sqlite", 75),
    ):
        cumulative = Counter()
        while True:
            # Evitar retener miles de respuestas grandes de los procesos a la vez.
            batch = fn(master, target / name, workers=workers, limit=size, progress_every=0)
            cumulative.update(batch)
            print(label, dict(cumulative), flush=True)
            if batch["queued"] < size:
                break
        summary[label] = dict(cumulative)
    return summary


def plan_p3(target):
    """Cola reproducible, priorizada por tipo de acta y vínculo a proyecto o contrato."""
    import pymupdf

    from pqrs_claro.wave2_classification import classify_evidence
    from pqrs_claro.wave2_ocr import ARCHIVE, _queue

    order = (
        "liquidacion",
        "suspension",
        "modificacion",
        "inicio",
        "terminacion",
        "comprobante",
        "contrato",
    )
    groups = {label: [] for label in (*order, "otros")}
    with closing(readonly(target / "corpus_master.sqlite")) as m:
        m.row_factory = sqlite3.Row
        linked = {
            r[0]
            for r in m.execute(
                """SELECT DISTINCT doc_id FROM document_dossiers JOIN dossiers USING(dossier_id)
               WHERE dossier_type IN
                  ('contract','contract_order','project_ascon','project_buppe')"""
            )
        }
        rows = _queue(m, (ARCHIVE[1],), {})
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    unreadable = 0
    for row in rows:
        role = classify_evidence(row["original_filename"]).label
        if role not in order:
            role = "otros"
        src = (Path(row["base_path"]) / row["storage_path"]).resolve()
        if not src.is_relative_to(Path(row["base_path"]).resolve()):
            raise ValueError("Ruta fuera del espejo.")
        try:
            with pymupdf.open(src) as pdf:
                pages = len(pdf)
        except (OSError, RuntimeError, ValueError):
            unreadable += 1
            continue
        groups[role].append(
            dict(doc_id=row["doc_id"], paginas=pages, tipo=role, vinculado=row["doc_id"] in linked)
        )
    # Intercalar tipos para que cada corte incluya actas de todo el ciclo.
    from itertools import zip_longest

    for group in groups.values():
        group.sort(key=lambda r: (not r["vinculado"], r["doc_id"]))
    docs = [r for batch in zip_longest(*(groups[label] for label in order)) for r in batch if r]
    docs.extend(groups["otros"])
    (target.parent / "prioridad-p3.json").write_text(
        json.dumps({"candidatos": docs}), encoding="utf-8"
    )
    return {
        "types": {
            k: dict(
                documents=len(v),
                pages=sum(r["paginas"] for r in v),
                linked=sum(r["vinculado"] for r in v),
            )
            for k, v in groups.items()
        },
        "pages": sum(r["paginas"] for r in docs),
        "unreadable": unreadable,
    }


def plan_p4(target):
    """Ordena evidencias por señal directa sin incorporar el archivo completo al buscador."""
    src = target.parent / "archivo.sqlite"
    if not src.is_file():
        raise FileNotFoundError(src)
    with closing(sqlite3.connect((target.parent / "seleccion_p4.sqlite").as_uri(), uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS a", (src.resolve().as_uri() + "?mode=ro",))
        db.execute(
            "ATTACH DATABASE ? AS m", ((target / "corpus_master.sqlite").as_uri() + "?mode=ro",)
        )
        db.executescript("""
            BEGIN;
            DROP TABLE IF EXISTS evaluacion;
            CREATE TABLE evaluacion(sha256 TEXT PRIMARY KEY, prioridad INTEGER NOT NULL,
                                    clase TEXT NOT NULL);
            INSERT INTO evaluacion
            WITH clasificacion AS (
              SELECT p.sha256,
              CASE WHEN p.sensible=1 OR d.sensitivity IN ('case_private','restricted_pii') THEN 99
                   WHEN d.doc_id IS NOT NULL THEN 98
                   WHEN p.motivos LIKE '%nombre:pqrs%' THEN 1
                   WHEN p.motivos LIKE '%nombre:financiero%'
                     AND p.motivos LIKE '%:contractual%' THEN 2
                   WHEN p.motivos LIKE '%nombre:contractual%'
                     AND p.motivos LIKE '%nombre:actas%' THEN 3
                   WHEN p.motivos LIKE '%nombre:oficios%' THEN 4
                   WHEN p.motivos LIKE '%nombre:contractual%' THEN 5
                   WHEN p.motivos LIKE '%nombre:normativa%' THEN 6
                   WHEN p.motivos LIKE '%nombre:actas%' THEN 7
                   WHEN p.motivos LIKE '%nombre:financiero%' THEN 8
                   WHEN p.candidato=1 THEN 9
                   ELSE 10 END AS rango
              FROM a.procedencias p LEFT JOIN m.documents d USING(sha256)
              WHERE p.prioridad=4 AND p.estado='copiado'
            )
            SELECT sha256,rango, CASE rango
                WHEN 99 THEN 'restringido' WHEN 98 THEN 'catalogado'
                WHEN 1 THEN 'pqrs_revision' WHEN 2 THEN 'financiero_contractual'
                WHEN 3 THEN 'acta_contractual' WHEN 4 THEN 'oficio'
                WHEN 5 THEN 'contractual' WHEN 6 THEN 'normativo'
                WHEN 7 THEN 'acta' WHEN 8 THEN 'financiero'
                WHEN 9 THEN 'contexto' ELSE 'otros' END FROM clasificacion;
            CREATE INDEX priorizar ON evaluacion(prioridad,sha256);
            COMMIT;
        """)
        return dict(db.execute("SELECT clase,count(*) FROM evaluacion GROUP BY clase"))


def check_dependencies(folder):
    """Ninguna clasificación reservada ni conversión con fuente distinta puede publicarse."""
    with closing(readonly(folder / "corpus_master.sqlite")) as db:
        invalid = db.execute("""
            SELECT count(*) FROM wave2_classification c JOIN documents d USING(doc_id)
            WHERE (c.restricted=1 AND d.sensitivity!='restricted_pii')
               OR (c.label='peticion' AND d.lane!='excluded')
               OR (d.doc_family='historical_reply' AND c.label!='respuesta')""").fetchone()[0]
        mismatch = db.execute("""SELECT count(*) FROM wave2_derivatives a
                  JOIN documents d USING(doc_id) WHERE d.sha256!=a.source_sha
                  OR length(a.derived_sha)!=64""").fetchone()[0]
        blocked = {
            r[0]
            for r in db.execute("SELECT doc_id FROM documents WHERE sensitivity='restricted_pii'")
        }
        expected = {
            did: sha
            for did, sha in db.execute("""
            SELECT doc_id,sha256 FROM documents
            WHERE lane IN ('normative','documental','tabular')
              AND extract_status IN ('ready','partial')
        """)
        }
    if invalid or mismatch:
        raise ValueError("Falló la comprobación de clasificación o procedencia.")
    for file, collection, fts in (
        ("corpus_text", "document_text_meta", ("docs_fts", "blocks_fts")),
        ("tabular_store", "workbooks", ("sheets_fts", "rows_fts")),
    ):
        with closing(readonly(folder / (file + ".sqlite"))) as db:
            for did, sha in db.execute(f"SELECT doc_id,sha256 FROM {collection}"):
                if expected.pop(did, None) != sha:
                    raise ValueError("Extracción sin correspondencia vigente en el catálogo.")
            for table in fts:
                if any(did in blocked for (did,) in db.execute(f"SELECT doc_id FROM {table}")):
                    raise ValueError("Quedó un documento restringido en la búsqueda de texto.")
    if expected:
        raise ValueError(f"Faltan {len(expected)} extracciones.")
    return dict(restricted=len(blocked), mismatch=mismatch, invalid=invalid)


def verify(folder):
    from pqrs_claro.corpus_master import verify_corpus_master
    from pqrs_claro.corpus_tabular import verify_tabular_store
    from pqrs_claro.corpus_text import verify_corpus_text

    stamp = _stamp(folder)
    master = folder / "corpus_master.sqlite"
    stats = verify_corpus_master(master)
    stats.pop("storage_roots", None)
    print("Catálogo", stats["total_documents"], flush=True)
    text = verify_corpus_text(master, folder / "corpus_text.sqlite", sample_literal_checks=0)
    print("Fragmentos", text["literal_blocks_verified"], flush=True)
    sheets = verify_tabular_store(master, folder / "tabular_store.sqlite")
    cross = check_dependencies(folder)
    if stamp != _stamp(folder):
        raise ValueError("El corpus cambió durante la comprobación.")
    return dict(stamp=stamp, master=stats, text=text, sheets=sheets, cross=cross)


def vectors(target, source):
    from pqrs_claro.corpus_vectors import build_index, preload_index

    audited = json.loads((target.parent / "verify-stats.json").read_text(encoding="utf-8"))
    if audited["stamp"] != _stamp(target):
        raise ValueError("Es necesario comprobar de nuevo el corpus.")
    meta = build_index(
        target, reuse_from=source, progress=lambda x: print(json.dumps(x), flush=True)
    )
    if preload_index(target, None) != "ready" or meta["source"] != audited["stamp"]:
        raise ValueError("La verificación del índice nuevo no pasó.")
    return meta


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action")
    cli.add_argument("target", type=Path)
    cli.add_argument("--source", type=Path)
    cli.add_argument("--workers", type=int, default=3)
    args = cli.parse_args()
    target = args.target.resolve()
    if args.action == "snapshot" and args.source:
        snapshot(args.source, target)
        return
    ensure_stage(target)
    if args.action == "ingest":
        result = load_archive(target)
    elif args.action == "native":
        result = native(target, args.workers)
    elif args.action == "classify":
        from pqrs_claro.wave2_integrate import classify_corpus

        result = classify_corpus(target)
    elif args.action == "ocr":
        from pqrs_claro.wave2_integrate import apply_ocr

        result = apply_ocr(target, args.source or target.parent / "ocr")
    elif args.action == "conversion":
        from pqrs_claro.wave2_integrate import apply_conversions

        result = apply_conversions(target, args.source or target.parent / "conversion")
    elif args.action == "p3":
        result = plan_p3(target)
    elif args.action == "p4":
        result = plan_p4(target)
    elif args.action == "norm":
        from pqrs_claro.corpus_norm_bridge import build_normative_index_from_corpus

        result = build_normative_index_from_corpus(
            target / "corpus_master.sqlite",
            target / "corpus_text.sqlite",
            target / "normativa_estructurada.sqlite",
        )
    elif args.action == "verify":
        result = verify(target)
    elif args.action == "vectors":
        result = vectors(target, args.source or Path(ensure_stage(target)["source"]))
    else:
        cli.error("Acción o argumentos no válidos")
    print(json.dumps(result, ensure_ascii=False), flush=True)
    (target.parent / (args.action + "-stats.json")).write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
