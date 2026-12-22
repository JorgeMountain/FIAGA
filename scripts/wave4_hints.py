"""Índice local de referencias exactas con distinción entre nombre y contenido."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pqrs_claro.archive_hints import KINDS, NAME
from pqrs_claro.corpus_vectors import _stamp
from pqrs_claro.wave3_financial import _stage


def build(folder, inventory):
    master = _stage(folder)
    stamp = _stamp(folder)
    source = inventory.resolve(strict=True)
    output = folder / NAME
    if output.exists():
        raise FileExistsError(output)
    temp = output.with_suffix(".tmp")
    if temp.exists():
        raise FileExistsError(temp)
    with closing(sqlite3.connect(temp.resolve().as_uri() + "?mode=rwc", uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS m", (master.resolve().as_uri() + "?mode=ro",))
        db.execute("ATTACH DATABASE ? AS source", (source.as_uri() + "?mode=ro",))
        if db.execute("PRAGMA source.integrity_check").fetchone() != ("ok",):
            raise ValueError("Revisar inventario de localizadores.")
        db.executescript("""
          CREATE TABLE meta(stamp TEXT NOT NULL);
          CREATE TABLE locators(kind TEXT, value TEXT, sha256 TEXT, derivative TEXT, origin TEXT,
             PRIMARY KEY(kind,value,sha256)) WITHOUT ROWID;
        """)
        # Una solicitud interna solo se rotula si coincide el original y su derivado.
        db.execute("CREATE TEMP TABLE requests(sha TEXT, partial TEXT, PRIMARY KEY(sha, partial))")
        sources = {
            folder.parent / "pilot_extra/manifest.json",
            folder.parent / "hojas/manifest.json",
        }
        origin = folder / "origen.json"
        if origin.is_file():
            config = json.loads(origin.read_text(encoding="utf8"))
            prior = Path(config["source"])
            sources.add(prior.parent / "pilot_extra/manifest.json")
            sources.add(prior.parent / "hojas/manifest.json")
            # Las solicitudes de generaciones anteriores mantienen su carácter.
            # La consulta de abajo exige las dos huellas vigentes antes de usarlas.
            if (prior / NAME).is_file() and config.get("stamp"):
                db.execute("ATTACH DATABASE ? AS previous", (
                    (prior / NAME).resolve().as_uri() + "?mode=ro",
                ))
                if db.execute("SELECT stamp FROM previous.meta").fetchall() != [(config["stamp"],)]:
                    raise ValueError("El índice auxiliar previo pertenece a otra generación.")
                db.execute("""INSERT OR IGNORE INTO requests
                    SELECT sha256,derivative FROM previous.locators
                    WHERE origin='request' AND length(sha256)=64 AND length(derivative)=64""")
        for transfer in sources:
            if not transfer.is_file():
                continue
            db.executemany(
                "INSERT OR IGNORE INTO requests VALUES(?,?)",
                [
                    (r["source_sha"], r["sha256"])
                    for r in json.loads(transfer.read_text(encoding="utf-8-sig"))
                    if r.get("transfer_request") is True and r.get("tipo") == "evidencia"
                ],
            )
        args = (json.dumps(sorted(KINDS)),)
        db.execute(
            """INSERT INTO locators
           SELECT a.kind,a.value,a.sha256,'','name' FROM source.locators a
           WHERE NOT EXISTS(SELECT 1 FROM m.documents d WHERE d.sha256=a.sha256)
           AND length(a.sha256)=64 AND a.sha256 NOT GLOB '*[^0-9a-f]*'
           AND a.kind IN (SELECT value FROM json_each(?))""",
            args,
        )
        db.execute(
            """INSERT OR IGNORE INTO locators
            SELECT CASE WHEN x.kind!='project_code' THEN x.kind
                   WHEN x.ref LIKE 'ASCON-%' THEN 'ascon'
                   WHEN x.ref LIKE 'BUPPE-%' THEN 'buppe' ELSE 'project' END,
                   x.ref,f.source_sha,f.extract_sha,
                   CASE WHEN d.title LIKE 'Localizador financiero%' OR d.title LIKE 'Localizador OCR%' THEN 'locator'
                   WHEN EXISTS(SELECT 1 FROM requests rq WHERE rq.sha=f.source_sha
                        AND rq.partial=f.extract_sha) THEN 'request' ELSE 'partial' END
            FROM m.financial_extracts f JOIN m.wave3_links x ON x.doc_id=f.doc_id
            JOIN m.documents d ON d.doc_id=f.doc_id JOIN m.documents o ON o.doc_id=f.source_id
            WHERE (x.kind IN (SELECT value FROM json_each(?)) OR x.kind='project_code')
            AND x.sha256=f.extract_sha
            AND f.source_sha=o.sha256 AND f.extract_sha=d.sha256 AND d.needs_review=1
            AND o.sensitivity='restricted_pii' AND o.case_id IS NULL AND o.is_latest=1
            AND d.is_latest=1 AND d.case_id IS NULL AND d.sensitivity='contractual_general'
            AND o.catalog_validity!='superseded' AND d.catalog_validity!='superseded'
            AND d.doc_family='financial_extract'
            AND EXISTS (SELECT 1 FROM m.document_locations l WHERE l.doc_id=d.doc_id
              AND l.is_active=1 AND +l.collection_id='archivo-z-general')
            AND EXISTS (SELECT 1 FROM m.document_locations l WHERE l.doc_id=o.doc_id
              AND l.is_active=1 AND +l.collection_id='archivo-z-general'
              AND json_extract(l.source_tags_json,'$.pilot') IN
                  ('wave3_financial','expedientes_3b','archivo_4','archivo_5','archivo_5_tablas'))
            """,
            args,
        )
        if _stamp(folder) != stamp:
            raise ValueError("Cambió el corpus durante la creación de referencias.")
        db.execute("INSERT INTO meta VALUES(?)", (stamp,))
        db.commit()
        counts = list(
            db.execute(
                "SELECT origin,count(distinct sha256),count(*) FROM locators GROUP BY origin"
            )
        )
    temp.rename(output)
    return counts


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("inventory", type=Path)
    opt = cli.parse_args()
    print(json.dumps(build(opt.folder.resolve(), opt.inventory)))
