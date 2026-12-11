"""Apply, verify or roll back FIAGA's approved December 2026 archive partition.

Run in a maintenance window. Supply a separate, immutable, pre-migration SQLite
backup and the approved local CSV. All changes are one SQLite transaction.
The case database participates only as a lock and a source of historical case IDs.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

MANIFEST_SHA = "8b68c8ec01c76730ccbe86b09f0e465f7b84c61e0803f71c0915f2ff5309605b"
SOURCES_BEFORE_SHA = "8dc51b3bfeaa5bd86959c0e7f63a0ece7d9867ea96c823ade999cbfc56a34d79"
SCOPE_BEFORE = "232ce5c7aba8ae088426a335696e125fa03ef6557041b6a501861ec4a58ef422"
SCOPE_AFTER = "186d1e0d8ea5968ee43002a412008cb6ff8fecd6acffffa713c1d997922b8937"
LEDGER = "fiaga_catalog_archive_migrations"
POLICY_TABLES = {
    "source_intake_policy": (
        "id INTEGER PRIMARY KEY CHECK(id=1), "
        "explicit_defaults INTEGER NOT NULL CHECK(explicit_defaults IN(0,1))"
    ),
    "case_source_intake": (
        "case_id TEXT PRIMARY KEY, legacy_groups INTEGER NOT NULL DEFAULT 0 "
        "CHECK(legacy_groups IN(0,1))"
    ),
    "source_scope_legacy_groups": "child_id TEXT PRIMARY KEY, parent_id TEXT NOT NULL",
    "source_archive_origins": (
        "source_id TEXT PRIMARY KEY, original_collection_id TEXT NOT NULL, "
        "archive_collection_id TEXT NOT NULL"
    ),
}
REVISION_TABLES = (
    "source_catalog_revision",
    "redaction_scope_revisions",
    "retrieval_scope_revision",
    "retrieval_material_revision",
)
HISTORY_TABLES = ("source_runs", "source_run_progress", "source_reviews", "evidence_receipts")
EXPECTED_HEADER = [
    "source_id",
    "sha256",
    "accion",
    "coleccion",
    "coleccion_despues",
    "categoria",
    "categoria_despues",
]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def q(name):
    return '"' + name.replace('"', '""') + '"'


def manifest(path):
    data = path.read_bytes()
    require(
        hashlib.sha256(data).hexdigest() == MANIFEST_SHA, "CSV distinto del manifiesto aprobado."
    )
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    require(reader.fieldnames == EXPECTED_HEADER, "Columnas inesperadas.")
    rows = list(reader)
    require(
        len(rows) == len({row["source_id"] for row in rows}) == 3401,
        "Número de cambios inesperado.",
    )
    return rows


def digest_rows(rows):
    h = hashlib.sha256()
    count = 0
    tags = {type(None): b"n", int: b"i", float: b"f", str: b"s", bytes: b"b"}
    for row in rows:
        for value in row:
            tag = tags[type(value)]
            raw = (
                value
                if isinstance(value, bytes)
                else (str(value).encode() if value is not None else b"")
            )
            h.update(tag)
            h.update(len(raw).to_bytes(8, "big"))
            h.update(raw)
        count += 1
    return [count, h.hexdigest()]


def table_names(db, schema="main"):
    return {
        row[0]
        for row in db.execute(
            f"SELECT name FROM {schema}.sqlite_schema WHERE type='table' AND name!=?", (LEDGER,)
        )
    }


def columns(db, table, schema="main"):
    return list(db.execute(f"PRAGMA {schema}.table_info({q(table)})"))


def has_rowid(db, table, schema):
    return not dict((r[1], r[4]) for r in db.execute(f"PRAGMA {schema}.table_list"))[table]


def database_state(db, schema="main"):
    """Hash every logical row and its SQLite types, including old runs and index jobs."""
    summary = {}
    for table in sorted(table_names(db, schema)):
        name = f"{schema}.{q(table)}"
        if has_rowid(db, table, schema):
            sql = f"SELECT rowid,* FROM {name} ORDER BY rowid"
        else:
            pk = sorted((r[5], q(r[1])) for r in columns(db, table, schema) if r[5])
            sql = f"SELECT * FROM {name} ORDER BY " + ",".join(col for _, col in pk)
        summary[table] = digest_rows(db.execute(sql))
    summary["#schema"] = digest_rows(
        db.execute(
            f"SELECT type,name,tbl_name,sql FROM {schema}.sqlite_schema "
            "WHERE tbl_name!=? ORDER BY type,name",
            (LEDGER,),
        )
    )
    summary["#user_version"] = db.execute(f"PRAGMA {schema}.user_version").fetchone()[0]
    return summary


def same_state(actual, expected, message):
    different = sorted(
        k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k)
    )
    require(not different, message + " " + ", ".join(different))


def case_ids(db, cases):
    ids = {r[0] for r in cases.execute("SELECT id FROM cases")}
    for conn in (cases, db):
        for name in table_names(conn):
            if any(row[1] == "case_id" for row in columns(conn, name)):
                ids.update(
                    row[0]
                    for row in conn.execute(
                        f"SELECT DISTINCT case_id FROM {q(name)} "
                        "WHERE case_id IS NOT NULL AND case_id!=''"
                    )
                )
    ids.update(
        r[0]
        for r in db.execute(
            "SELECT DISTINCT json_extract(body,'$.case_id') FROM sources "
            "WHERE json_extract(body,'$.case_id') IS NOT NULL"
        )
    )
    return sorted(ids)


def acl(db, ids):
    """Reproduce original() authorization for all versions and historical cases."""
    links = {}
    for cid, col in db.execute("SELECT case_id,collection_id FROM case_source_collections"):
        links.setdefault(cid, set()).add(col)
    docs = list(
        db.execute(
            "SELECT id,json_extract(body,'$.case_id'),json_extract(body,'$.collection_id') "
            "FROM sources ORDER BY id"
        )
    )
    digest = hashlib.sha256()
    for cid in [None, *ids]:
        scope = links.get(cid, set())
        visible = (
            s
            for s, owner, col in docs
            if (owner is None or owner == cid) and (cid is None or not col or col in scope)
        )
        digest.update(json.dumps([cid, list(visible)], separators=(",", ":")).encode())
    return {"casos": len(ids), "versiones": len(docs), "sha256": digest.hexdigest()}


def scope(db, parents):
    ids = [
        r[0]
        for r in db.execute(
            """
        SELECT s.id FROM sources s
        WHERE json_extract(s.body,'$.case_id') IS NULL
          AND json_extract(s.body,'$.collection_id') IN (SELECT value FROM json_each(?))
          AND s.version=(SELECT MAX(z.version) FROM sources z WHERE z.document_id=s.document_id)
          AND coalesce(json_extract(s.body,'$.validity'),'')!='superseded'
          AND coalesce(json_extract(s.body,'$.category'),'')
              NOT IN ('previous_response','archive_only')
          AND (json_type(s.body,'$.extraction_status') IS NULL
               OR json_extract(s.body,'$.extraction_status') IN ('ready','partial'))
        ORDER BY s.id
    """,
            (json.dumps(parents),),
        )
    ]
    return {"fuentes": len(ids), "sha256": hashlib.sha256("\n".join(ids).encode()).hexdigest()}


def prepare_plan(db, rows):
    db.execute("""CREATE TEMP TABLE plan(
        source_id TEXT PRIMARY KEY, sha256 TEXT, accion TEXT, origen TEXT,
        destino TEXT, categoria TEXT, futura TEXT)""")
    db.executemany(
        "INSERT INTO plan VALUES(?,?,?,?,?,?,?)",
        ([row[k] for k in EXPECTED_HEADER] for row in rows),
    )


def validate_plan(db):
    mismatch = db.execute("""SELECT count(*) FROM plan p LEFT JOIN sources s ON s.id=p.source_id
        WHERE s.id IS NULL OR json_extract(s.body,'$.sha256') IS NOT p.sha256
        OR json_extract(s.body,'$.case_id') IS NOT NULL
        OR json_extract(s.body,'$.collection_id') IS NOT p.origen
        OR json_extract(s.body,'$.category') IS NOT p.categoria""").fetchone()[0]
    require(not mismatch, "El catálogo de partida difiere del manifiesto.")


def index_guard(db):
    return {
        "otros_trabajos": digest_rows(
            db.execute("""SELECT rowid,* FROM source_index_jobs
            WHERE source_id NOT IN (SELECT source_id FROM plan) ORDER BY rowid""")
        ),
        "revision_origen": digest_rows(
            db.execute("""SELECT rowid,source_id,revision,priority,queued_at
            FROM source_index_jobs WHERE source_id IN (SELECT source_id FROM plan)
            ORDER BY rowid""")
        ),
        "material": list(
            db.execute(
                "SELECT id,namespace,terms FROM retrieval_material_revision ORDER BY id"
            ).fetchone()
        ),
    }


def verify_applied(db, current, receipt):
    expected = receipt["despues"]
    dynamic = {"source_index_jobs", "retrieval_material_revision"}
    same_state(
        {k: v for k, v in current.items() if k not in dynamic},
        {k: v for k, v in expected.items() if k not in dynamic},
        "El catálogo diverge del estado registrado. Se requiere conciliación.",
    )
    if all(current[key] == expected[key] for key in dynamic):
        return
    guard = index_guard(db)
    saved = receipt["indice"]
    require(
        guard["otros_trabajos"] == saved["otros_trabajos"]
        and guard["revision_origen"] == saved["revision_origen"],
        "Cambió un trabajo ajeno a la partición o su revisión de origen.",
    )
    require(
        guard["material"][:2] == saved["material"][:2]
        and guard["material"][2] >= saved["material"][2],
        "Cambió la identidad del material de recuperación.",
    )
    # Categories and collections did not change chunk content. Completed jobs must
    # reproduce the original algorithm, passages and checksum of the approved cache.
    bad = db.execute("""SELECT count(*) FROM source_index_jobs j
        JOIN plan p ON p.source_id=j.source_id
        JOIN backup.source_index_jobs old ON old.source_id=j.source_id
        WHERE j.token IS NOT NULL OR j.status NOT IN ('queued','ready') OR j.error IS NOT NULL OR
          (j.status='queued' AND (j.payload IS NOT NULL OR j.payload_hash IS NOT NULL
              OR j.chunk_count!=0)) OR
          (j.status='ready' AND (j.algorithm IS NOT old.algorithm
              OR j.payload_hash IS NOT old.payload_hash OR j.payload IS NOT old.payload
              OR j.chunk_count IS NOT old.chunk_count))""").fetchone()[
        0
    ]
    require(not bad, "Hay trabajos activos, erróneos o con términos diferentes de los originales.")


def apply_policy(db, rows, ids, parents):
    for name, fields in POLICY_TABLES.items():
        db.execute(f"CREATE TABLE IF NOT EXISTS {name}({fields})")
    db.execute(
        "CREATE INDEX IF NOT EXISTS sources_import_sha256 ON sources(json_extract(body,'$.sha256'))"
    )
    require(
        not db.execute("SELECT 1 FROM source_scope_legacy_groups LIMIT 1").fetchone(),
        "Ya hay una política de grupos histórica.",
    )
    require(
        not db.execute("SELECT 1 FROM source_intake_policy WHERE explicit_defaults=1").fetchone(),
        "Ya hay una política de admisión explícita.",
    )
    db.execute(
        "INSERT INTO source_intake_policy VALUES(1,1) "
        "ON CONFLICT(id) DO UPDATE SET explicit_defaults=1"
    )
    db.executemany(
        """INSERT INTO case_source_intake(case_id,legacy_groups) VALUES(?,1)
        ON CONFLICT(case_id) DO UPDATE SET legacy_groups=1""",
        [(cid,) for cid in ids],
    )
    for parent in parents:
        db.execute(
            "UPDATE source_collections SET body=json_set(body,'$.default_at_intake',json('true')) "
            "WHERE id=?",
            (parent,),
        )
    children = {
        r["coleccion_despues"]: r["coleccion"]
        for r in rows
        if r["coleccion_despues"] != r["coleccion"]
    }
    require(len(children) == 5, "Número de colecciones de archivo inesperado.")
    inherited = 0
    for child, parent in sorted(children.items()):
        title = db.execute(
            "SELECT json_extract(body,'$.title') FROM source_collections WHERE id=?", (parent,)
        ).fetchone()[0]
        description = "Archivo bajo demanda de " + title
        collection = {
            "id": child,
            "title": title + " · Archivo de " + child.rsplit("-", 1)[1],
            "description": description,
            "parent_collection_id": parent,
            "status": "ready",
            "default_at_intake": False,
        }
        db.execute(
            "INSERT INTO source_collections VALUES(?,?)",
            (child, json.dumps(collection, ensure_ascii=False)),
        )
        db.execute(
            "INSERT INTO source_scope_legacy_groups(child_id,parent_id) VALUES(?,?)",
            (child, parent),
        )
        inherited += db.execute(
            """INSERT INTO case_source_collections(case_id,collection_id)
            SELECT case_id,? FROM case_source_collections WHERE collection_id=?""",
            (child, parent),
        ).rowcount
    changed = db.execute("""UPDATE sources AS s
        SET body=json_set(s.body,'$.collection_id',p.destino,'$.category',p.futura)
        FROM plan p WHERE s.id=p.source_id""").rowcount
    db.execute("""INSERT INTO source_archive_origins(
        source_id,original_collection_id,archive_collection_id)
        SELECT source_id,origen,destino FROM plan WHERE origen!=destino""")
    require(changed == len(rows), "Número de fuentes actualizadas inesperado.")
    return {"fuentes_actualizadas": changed, "hijas": children, "enlaces_heredados": inherited}


def restore_table(db, name):
    """Restore a small policy/revision table with its original SQLite row identities."""
    if name not in table_names(db, "backup"):
        db.execute(f"DROP TABLE {q(name)}")
        return
    db.execute(f"DELETE FROM main.{q(name)}")
    fields = [q(r[1]) for r in columns(db, name)]
    if has_rowid(db, name, "backup"):
        fields.insert(0, "rowid")
    join = ",".join(fields)
    db.execute(f"INSERT INTO main.{q(name)}({join}) SELECT {join} FROM backup.{q(name)}")


def rollback_policy(db, rows, receipt):
    db.execute("CREATE TEMP TABLE restored_ids(id TEXT PRIMARY KEY)")
    db.executemany("INSERT INTO restored_ids VALUES(?)", [(r["source_id"],) for r in rows])
    # Original metadata bytes are needed for complete recovery. Updating these bodies
    # first fires the native revision and indexing triggers, which are restored below.
    changed = db.execute("""UPDATE main.sources AS s SET body=b.body FROM backup.sources AS b
        WHERE b.id=s.id AND s.id IN (SELECT id FROM restored_ids)""").rowcount
    require(changed == len(rows), "No se restauraron todas las fuentes del manifiesto.")
    for child in receipt["cambios"]["hijas"]:
        db.execute("DELETE FROM case_source_collections WHERE collection_id=?", (child,))
        db.execute("DELETE FROM source_collections WHERE id=?", (child,))
    db.execute(
        "UPDATE main.source_collections AS c SET body=b.body "
        "FROM backup.source_collections AS b WHERE b.id=c.id"
    )
    fields = [q(r[1]) for r in columns(db, "source_index_jobs") if r[1] != "source_id"]
    updated = db.execute(f"""UPDATE main.source_index_jobs AS j SET ({",".join(fields)})=
        (SELECT {",".join(fields)} FROM backup.source_index_jobs b WHERE b.source_id=j.source_id)
        WHERE j.source_id IN (SELECT id FROM restored_ids)""").rowcount
    require(updated == len(rows), "No se restauraron todos los trabajos de índice.")
    for name in [*POLICY_TABLES, *REVISION_TABLES]:
        restore_table(db, name)
    if not db.execute(
        "SELECT 1 FROM backup.sqlite_schema WHERE type='index' AND name='sources_import_sha256'"
    ).fetchone():
        db.execute("DROP INDEX IF EXISTS sources_import_sha256")


def load_receipt(db):
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name=? AND type='table'", (LEDGER,)
    ).fetchone():
        return None
    row = db.execute(f"SELECT body FROM {LEDGER} WHERE manifest_sha=?", (MANIFEST_SHA,)).fetchone()
    require(row is not None, "Registro de migración inesperado.")
    return json.loads(row[0])


def record(db, receipt):
    db.execute(
        f"CREATE TABLE IF NOT EXISTS {LEDGER}(manifest_sha TEXT PRIMARY KEY, body TEXT NOT NULL)"
    )
    db.execute(
        f"""INSERT INTO {LEDGER} VALUES(?,?) ON CONFLICT(manifest_sha)
        DO UPDATE SET body=excluded.body""",
        (MANIFEST_SHA, json.dumps(receipt, ensure_ascii=False, sort_keys=True)),
    )


def run(args):
    rows = manifest(args.manifest)
    paths = [
        path.resolve(strict=True) for path in (args.database, args.cases_database, args.backup)
    ]
    db_path, case_path, backup_path = paths
    require(
        all(not a.samefile(b) for i, a in enumerate(paths) for b in paths[i + 1 :]),
        "Se requieren tres bases distintas.",
    )
    require(
        db_path.parent == case_path.parent,
        "Las dos bases operativas deben pertenecer al mismo directorio FIAGA.",
    )
    wal = Path(str(backup_path) + "-wal")
    require(
        not wal.exists() or wal.stat().st_size == 0,
        "El respaldo debe ser una instantánea autónoma sin WAL pendiente.",
    )
    writable = args.operation != "verify"
    mode = "rw" if writable else "ro"
    with (
        closing(
            sqlite3.connect(
                case_path.as_uri() + "?mode=" + mode, uri=True, isolation_level=None, timeout=10
            )
        ) as cases,
        closing(
            sqlite3.connect(
                db_path.as_uri() + "?mode=" + mode, uri=True, isolation_level=None, timeout=10
            )
        ) as db,
    ):
        cases.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
        db.execute("ATTACH DATABASE ? AS backup", (backup_path.as_uri() + "?mode=ro&immutable=1",))
        db.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
        prepare_plan(db, rows)
        # Both file locks are held until the operation completes, including final verification.
        before = database_state(db, "backup")
        require(
            before.get("sources") == [19158, SOURCES_BEFORE_SHA],
            "El respaldo de fuentes no coincide con el catálogo auditado.",
        )
        current = database_state(db)
        case_state = database_state(cases)
        receipt = load_receipt(db)
        initial = receipt is None or receipt["estado"] == "restaurado"
        if receipt:
            same_state(before, receipt["antes"], "El respaldo no corresponde a esta migración.")
            same_state(
                case_state, receipt["expedientes"], "Hay actividad posterior en expedientes."
            )
        if initial:
            same_state(current, before, "El catálogo difiere del respaldo previo.")
        else:
            verify_applied(db, current, receipt)
        parents = [r[0] for r in db.execute("SELECT id FROM backup.source_collections ORDER BY id")]
        require(len(parents) == 6, "El respaldo debe tener las seis colecciones auditadas.")
        scope_now = scope(db, parents)
        require(
            scope_now["sha256"] == (SCOPE_BEFORE if initial else SCOPE_AFTER),
            "Alcance diferente del aprobado.",
        )
        ids = case_ids(db, cases)
        access = acl(db, ids)
        if receipt:
            require(
                access == receipt["visibilidad_previa"],
                "Cambió la visibilidad de los expedientes históricos.",
            )
        if args.operation == "apply" and initial:
            validate_plan(db)
            changes = apply_policy(db, rows, ids, parents)
            require(acl(db, ids) == access, "La migración variaría permisos históricos.")
            scope_now = scope(db, parents)
            require(
                scope_now == {"fuentes": 15696, "sha256": SCOPE_AFTER},
                "La selección posterior difiere del ensayo.",
            )
            after = database_state(db)
            for name in HISTORY_TABLES:
                require(after[name] == before[name], f"La migración cambiaría {name}.")
            receipt = {
                "estado": "aplicado",
                "antes": before,
                "despues": after,
                "expedientes": case_state,
                "visibilidad_previa": access,
                "cambios": changes,
                "indice": index_guard(db),
            }
            record(db, receipt)
            result = "aplicado"
        elif args.operation == "rollback" and not initial:
            rollback_policy(db, rows, receipt)
            same_state(database_state(db), before, "Falló la restauración íntegra.")
            require(acl(db, ids) == access, "Falló la restauración de permisos.")
            receipt["estado"] = "restaurado"
            record(db, receipt)
            scope_now = scope(db, parents)
            require(
                scope_now["sha256"] == SCOPE_BEFORE, "El alcance restaurado difiere de la captura."
            )
            result = "restaurado"
        else:
            result = "verificado_inicial" if initial else "verificado_aplicado"
        db.commit()
        return {
            "resultado": result,
            "manifiesto_sha256": MANIFEST_SHA,
            "alcance": scope_now,
            "permisos_historicos": access,
            "cambios": receipt["cambios"] if receipt else {},
            "tablas_historicas": {name: before[name] for name in HISTORY_TABLES},
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["apply", "verify", "rollback"])
    for name in ("database", "cases-database", "backup", "manifest"):
        parser.add_argument("--" + name, type=Path, required=True)
    try:
        print(json.dumps(run(parser.parse_args()), ensure_ascii=False, indent=2))
    except (ValueError, OSError, sqlite3.Error) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
