"""Snapshot storage, legacy migration and case isolation, using synthetic data only."""

import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from pqrs_claro.case_purge import purge_library
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.source_snapshot_migration import migrate_copy
from pqrs_claro.source_snapshots import REF, SnapshotError, compact


def sample(case, title="Calendario académico", **extra):
    return {
        "case_id": case, "id": case + "-run", "status": "ready",
        "source_snapshot": [
            {"id": "a", "title": title, "version": 1},
            {"id": "b", "title": "Anexo", "version": 3},
        ],
        "index_generation": case + "-specific",
        "results": [{"summary": case}], **extra,
    }


def counts(library):
    with library.connect() as db:
        return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in (
            "source_runs", "source_run_progress", "source_snapshot_links", "source_snapshots"
        ))


def test_snapshot_is_shared_by_exact_content_not_case_or_generation(tmp_path):
    lib = SourceLibrary(tmp_path, None)
    runs = [sample(str(i)) for i in range(6)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lib.save_run, runs))
    assert counts(lib) == (6, 6, 6, 1)
    for run in runs:
        assert lib.latest_run(run["case_id"]) == run
        assert lib.latest_run(run["case_id"], compact=True) == compact(run)
    with lib.connect() as db:
        payload = json.dumps(runs[0]["source_snapshot"]).encode()
        assert db.execute("SELECT * FROM source_snapshots").fetchall() == [
            (hashlib.sha256(payload).hexdigest(), payload)
        ]
        assert all("Calendario" not in raw for raw, in db.execute(
            "SELECT body FROM source_runs UNION ALL SELECT body FROM source_run_progress"
        ))
    # New metadata and reordering both change the input, even for the same generation.
    edited = sample("1", "Otra edición", id="new")
    lib.save_run(edited)
    reordered = sample("1", id="reordered")
    reordered["source_snapshot"].reverse()
    lib.save_run(reordered)
    assert counts(lib) == (8, 8, 8, 3)
    assert lib.latest_run("1") == reordered
    purge_library(tmp_path, "1")
    assert counts(lib) == (5, 5, 5, 1)
    assert lib.latest_run("0") == runs[0]
    with lib.connect() as db:
        db.execute("DELETE FROM source_runs")
    assert counts(lib) == (0, 0, 0, 0)


def test_opening_a_legacy_library_does_not_rewrite_history(tmp_path):
    run = sample("A")
    raw = json.dumps(run, ensure_ascii=False)
    with closing(sqlite3.connect(tmp_path / "biblioteca.sqlite")) as db, db:
        db.execute("CREATE TABLE source_runs(id TEXT PRIMARY KEY, case_id TEXT, body TEXT)")
        db.execute("INSERT INTO source_runs VALUES (?,?,?)", (run["id"], "A", raw))
    lib = SourceLibrary(tmp_path, None)
    lib.recover()
    assert lib.latest_run("A") == run and lib.latest_run("A", compact=True) == compact(run)
    assert counts(lib) == (1, 0, 0, 0)
    lib.save_run(sample("B"))
    assert counts(lib) == (2, 1, 1, 1)
    with lib.connect() as db:
        assert db.execute("SELECT body FROM source_runs WHERE case_id='A'").fetchone() == (raw,)
    assert lib.latest_run("A") == run


def test_owner_and_snapshot_cannot_change_even_on_recovery(tmp_path):
    lib = SourceLibrary(tmp_path, None)
    run = sample("A", status="running")
    lib.save_run(run)
    with pytest.raises(SnapshotError):
        lib.save_run(sample("B", id=run["id"]))
    with pytest.raises(SnapshotError):
        lib.save_run(sample("A", "Modificada"))
    lib.save_run_progress(sample("B", id=run["id"]))
    assert lib.latest_run("A") == run
    lib.save_run_progress({**run, "completed_count": 1, "source_snapshot": object()})
    lib.recover()
    result = lib.latest_run("A")
    assert result["status"] == "error" and result["completed_count"] == 1
    assert result["source_snapshot"] == run["source_snapshot"]
    assert lib.latest_run("A", compact=True) == compact(result)
    assert counts(lib) == (1, 1, 1, 1)


def test_transaction_rolls_back_snapshot_when_run_or_progress_write_fails(tmp_path, monkeypatch):
    lib = SourceLibrary(tmp_path, None)

    def simulate_failure(db, run):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(lib, "_save_run_progress", simulate_failure)
    with pytest.raises(sqlite3.OperationalError):
        lib.save_run(sample("A"))
    assert counts(lib) == (0, 0, 0, 0)


@pytest.mark.parametrize("problem", ["payload", "missing", "redirect", "lost_ref"])
def test_snapshot_corruption_blocks_hydration_and_legacy_scope(tmp_path, problem):
    lib = SourceLibrary(tmp_path, None)
    run = sample("A")
    lib.save_run(run)
    lib.save_run(sample("B", "Ajeno"))
    with lib.connect() as db:
        a, b = (db.execute("SELECT sha256 FROM source_snapshot_links WHERE run_id=?",
                           (key,)).fetchone()[0] for key in ("A-run", "B-run"))
        if problem == "payload":
            db.execute("UPDATE source_snapshots SET payload=? WHERE sha256=?", (b"[]", a))
        elif problem == "missing":
            db.execute("DELETE FROM source_snapshots WHERE sha256=?", (a,))
        elif problem == "lost_ref":
            db.execute("UPDATE source_runs SET body=json_remove(body,?) WHERE id='A-run'",
                       ("$." + REF,))
        else:
            db.execute("UPDATE source_runs SET body=json_set(body,?,?) WHERE id='A-run'",
                       ("$." + REF, b))
    with pytest.raises(SnapshotError):
        lib.latest_run("A")
    assert lib.run_scope_revoked("A", run["id"])
    assert lib.latest_run("B") == sample("B", "Ajeno")
    purge_library(tmp_path, "A")
    assert counts(lib) == (1, 1, 1, 1)


def test_compact_reads_never_touch_the_snapshot_table(tmp_path, monkeypatch):
    from contextlib import contextmanager
    lib = SourceLibrary(tmp_path, None)
    run = sample("A")
    lib.save_run(run)
    connect = lib.connect

    @contextmanager
    def no_snapshot():
        with connect() as db:
            def authorize(action, table, column, name, trigger):
                if action == sqlite3.SQLITE_READ and table == "source_snapshots":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
            yield db

    monkeypatch.setattr(lib, "connect", no_snapshot)
    assert lib.latest_run("A", compact=True) == compact(run)
    with lib.connect() as db:
        db.execute("DELETE FROM source_run_progress")
    assert lib.latest_run("A", compact=True) == compact(run)
    with pytest.raises(sqlite3.DatabaseError):
        lib.latest_run("A")


def test_explicit_copy_migration_preserves_snapshots_order_progress_and_notices(tmp_path):
    original = SourceLibrary(tmp_path / "original", None)
    early = sample("A", id="z")
    later = sample("A", id="a", status="running")
    records = [early, later, sample("B"), {"id": "old", "case_id": "C", "status": "ready"}]
    with original.connect() as db:
        db.executemany("INSERT INTO source_runs VALUES (?,?,?)",
                       [(r["id"], r["case_id"], json.dumps(r)) for r in records])
        revisions = db.execute("SELECT * FROM redaction_publications ORDER BY case_id").fetchall()
    original.save_run_progress({**later, "completed_count": 5})
    digest = hashlib.sha256(original.db.read_bytes()).digest()
    report = migrate_copy(original.db, tmp_path / "first")
    assert hashlib.sha256(original.db.read_bytes()).digest() == digest
    assert report["verified_runs"] == 4
    assert report["snapshots"] == 3 and report["unique_snapshots"] == 1
    assert report["snapshot_bytes_before"] == 3 * report["snapshot_bytes_after"]
    migrated = SourceLibrary(tmp_path / "first", None)
    assert counts(migrated) == (4, 1, 3, 1)
    with migrated.connect() as db:
        assert db.execute("SELECT * FROM redaction_publications ORDER BY case_id").fetchall() == (
            revisions
        )
    for case in "ABC":
        for partial in [True, False]:
            assert migrated.latest_run(case, compact=partial) == original.latest_run(
                case, compact=partial
            )
    assert migrated.latest_run("A")["completed_count"] == 5
    with pytest.raises(FileExistsError):
        migrate_copy(original.db, tmp_path / "first")
    second = migrate_copy(migrated.db, tmp_path / "second")
    assert second["verified_runs"] == 4 and second["unique_snapshots"] == 1
    with closing(sqlite3.connect(tmp_path / "second" / "biblioteca.sqlite")) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_corrupt_input_does_not_publish_new_database(tmp_path):
    lib = SourceLibrary(tmp_path / "old", None)
    lib.save_run(sample("A"))
    with lib.connect() as db:
        db.execute("DELETE FROM source_snapshots")
    with pytest.raises(SnapshotError):
        migrate_copy(lib.db, tmp_path / "new")
    assert not (tmp_path / "new" / "biblioteca.sqlite").exists()
