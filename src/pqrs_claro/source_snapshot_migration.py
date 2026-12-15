"""Deduplicate source metadata into a NEW, verified SQLite copy. No in-place option."""

import argparse
import hashlib
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from . import source_snapshots


def _runs(db):
    return db.execute("SELECT rowid,id,case_id FROM source_runs ORDER BY rowid").fetchall()


def _load(db, identity):
    rowid, run_id, case_id = identity
    (raw,) = db.execute("SELECT body FROM source_runs WHERE rowid=?", (rowid,)).fetchone()
    return source_snapshots.hydrate(db, json.loads(raw), run_id, case_id)


def _seal(run):
    return hashlib.sha256(json.dumps(run, sort_keys=True).encode("utf-8")).digest()


def _rewrite(db):
    db.execute("BEGIN IMMEDIATE")
    source_snapshots.install(db)
    runs = _runs(db)
    # Storage-only rewrites must not signal a new answer in another client.
    notice = db.execute(
        "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='redaction_source_runs_update'"
    ).fetchone()
    if notice:
        db.execute("DROP TRIGGER redaction_source_runs_update")
    seals = []
    for identity in runs:
        run = _load(db, identity)
        seals.append(_seal(run))
        if run.get("source_snapshot") is None:
            continue
        encoded, payload = source_snapshots.encode(run)
        source_snapshots.store(db, encoded, payload)
        db.execute(
            "UPDATE source_runs SET body=? WHERE rowid=?",
            (json.dumps(encoded), identity[0]),
        )
        del run, payload
    if notice:
        db.execute(notice[0])
    return runs, seals


def _check(db, runs, seals):
    if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
        raise ValueError("Falló la comprobación de integridad de la copia.")
    if _runs(db) != runs:
        raise ValueError("Cambió el orden o la identidad del historial.")
    if db.execute("""
        SELECT 1 FROM source_snapshots s WHERE NOT EXISTS
          (SELECT 1 FROM source_snapshot_links l WHERE l.sha256=s.sha256)
        UNION ALL
        SELECT 1 FROM source_snapshot_links l WHERE NOT EXISTS
          (SELECT 1 FROM source_runs r WHERE r.id=l.run_id)
        LIMIT 1
    """).fetchone():
        raise ValueError("La copia tiene referencias huérfanas.")
    for identity, seal in zip(runs, seals, strict=True):
        if _seal(_load(db, identity)) != seal:
            raise ValueError("Cambió el contenido de una ejecución del historial.")
    count, total = db.execute(
        "SELECT count(*),coalesce(sum(length(s.payload)),0) FROM source_snapshot_links l "
        "JOIN source_snapshots s ON l.sha256=s.sha256"
    ).fetchone()
    unique, size = db.execute(
        "SELECT count(*),coalesce(sum(length(payload)),0) FROM source_snapshots"
    ).fetchone()
    return dict(
        verified_runs=len(runs),
        snapshots=count,
        unique_snapshots=unique,
        snapshot_bytes_before=total,
        snapshot_bytes_after=size,
    )


def migrate_copy(source, destination):
    """The output directory must be new. Only the finished, verified file is offered."""
    source = Path(source).resolve(strict=True)
    destination = Path(destination)
    destination.mkdir(exist_ok=False)
    target = destination / "biblioteca.sqlite"
    with tempfile.TemporaryDirectory(dir=destination) as folder:
        db_path = Path(folder) / "copy.sqlite"
        with closing(sqlite3.connect(db_path)) as db:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as reader:
                reader.execute("PRAGMA query_only=ON")
                reader.backup(db)
            # Avoid triple allocation when compacting a multi-GB WAL database.
            db.execute("PRAGMA journal_mode=DELETE")
            before = db_path.stat().st_size
            with db:
                runs, seals = _rewrite(db)
            db.execute("VACUUM")
            result = _check(db, runs, seals)
        db_path.rename(target)
    return {
        **result,
        "database_bytes_before": before,
        "database_bytes_after": target.stat().st_size,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Ruta a biblioteca.sqlite")
    parser.add_argument("--destination", type=Path, required=True, help="Directorio nuevo")
    args = parser.parse_args()
    print(json.dumps(migrate_copy(args.source, args.destination), indent=2))


if __name__ == "__main__":
    main()
