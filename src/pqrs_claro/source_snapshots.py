"""Immutable source metadata shared by content, never by permission or case."""

import hashlib
import json

from .models import DomainError

REF = "_source_snapshot_sha256"


class SnapshotError(DomainError):
    def __init__(self):
        super().__init__("La instantánea de la búsqueda falta o cambió. Restaura su copia.")


def install(conn):
    # Keep source_runs' three-column schema for legacy readers and imports. A
    # separate reverse index lets purges avoid parsing every historical JSON.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS source_snapshots(
            sha256 TEXT PRIMARY KEY NOT NULL, payload BLOB NOT NULL)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS source_snapshot_links(
            run_id TEXT PRIMARY KEY NOT NULL, sha256 TEXT NOT NULL)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS source_snapshot_owners ON source_snapshot_links(sha256)
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS source_snapshot_release
        AFTER DELETE ON source_runs BEGIN
            DELETE FROM source_snapshot_links WHERE run_id=OLD.id;
        END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS source_snapshot_last_owner
        AFTER DELETE ON source_snapshot_links BEGIN
            DELETE FROM source_snapshots
            WHERE sha256=OLD.sha256
            AND NOT EXISTS (SELECT 1 FROM source_snapshot_links
                            WHERE sha256=source_snapshots.sha256);
        END
    """)


def compact(run):
    return {key: value for key, value in run.items() if key not in ("source_snapshot", REF)}


def encode(run):
    """Serialize before the write lock. Preserve list order and every metadata field."""
    if REF in run:
        raise SnapshotError()
    if run.get("source_snapshot") is None:
        return run, None
    snapshot = run["source_snapshot"]
    if not isinstance(snapshot, list):
        raise SnapshotError()
    payload = json.dumps(snapshot).encode("utf-8")
    return {**compact(run), REF: hashlib.sha256(payload).hexdigest()}, payload


def store(conn, encoded, payload):
    """Use the caller's transaction. A run must never switch case or snapshot."""
    if not conn.in_transaction:
        raise RuntimeError("La escritura de la instantánea requiere una transacción.")
    key = encoded.get(REF)
    run_id = encoded["id"]
    old = conn.execute(
        "SELECT r.case_id, l.sha256 FROM source_runs r "
        "LEFT JOIN source_snapshot_links l ON l.run_id=r.id WHERE r.id=?", (run_id,),
    ).fetchone()
    if old and (old[0] != encoded["case_id"] or (old[1] is not None and old[1] != key)):
        raise SnapshotError()
    if key is None:
        return
    if not conn.execute(
        "SELECT 1 FROM source_snapshots WHERE sha256=?", (key,),
    ).fetchone():
        conn.execute("INSERT INTO source_snapshots VALUES(?,?)", (key, payload))
    if not old or old[1] is None:
        conn.execute("INSERT INTO source_snapshot_links VALUES(?,?)", (run_id, key))


def hydrate(conn, run, run_id, case_id):
    """Recreate the original public value from its immutable bytes, never current sources."""
    if run.get("id") != run_id or run.get("case_id") != case_id:
        raise SnapshotError()
    if REF not in run:
        # Also support read-only utilities opening databases predating install().
        linked = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_snapshot_links'"
        ).fetchone() and conn.execute(
            "SELECT 1 FROM source_snapshot_links WHERE run_id=?", (run_id,)
        ).fetchone()
        if linked:
            raise SnapshotError()
        return run
    key = run[REF]
    row = conn.execute(
        "SELECT s.payload FROM source_snapshot_links l "
        "JOIN source_snapshots s ON s.sha256=l.sha256 "
        "JOIN source_runs r ON r.id=l.run_id "
        "WHERE l.run_id=? AND r.case_id=? AND l.sha256=?",
        (run_id, case_id, key),
    ).fetchone()
    if not row or not isinstance(row[0], bytes) or hashlib.sha256(row[0]).hexdigest() != key:
        raise SnapshotError()
    return {**compact(run), "source_snapshot": json.loads(row[0])}
