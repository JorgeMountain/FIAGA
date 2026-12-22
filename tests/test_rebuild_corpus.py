"""Reconstrucción en carpetas temporales con bases sintéticas y lectores simulados."""

import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from scripts import rebuild_corpus as rebuild
from scripts.wave2 import snapshot


@pytest.mark.parametrize("blocked", [1, 6])
def test_atomic_save_retries_locked_journal(tmp_path, monkeypatch, blocked):
    journal = tmp_path / "rebuild.json"
    journal.write_text("{}", encoding="utf-8")
    replace = Path.replace
    tries = []

    def locked(tmp, target):
        assert json.loads(target.read_text(encoding="utf-8")) == {}
        tries.append(tmp)
        if len(tries) <= blocked:
            raise PermissionError("registro ocupado")
        return replace(tmp, target)

    monkeypatch.setattr(Path, "replace", locked)
    monkeypatch.setattr(rebuild.time, "sleep", lambda _: None)
    if blocked == 1:
        rebuild.save(journal, {"step": 1})
        assert len(tries) == 2
        assert json.loads(journal.read_text(encoding="utf-8")) == {"step": 1}
    else:
        with pytest.raises(PermissionError):
            rebuild.save(journal, {"step": 1})
        assert len(tries) == 6
        assert json.loads(journal.read_text(encoding="utf-8")) == {}
    assert not journal.with_suffix(".tmp").exists()


@pytest.fixture
def job(tmp_path, monkeypatch):
    source = tmp_path / "corte anterior" / "corpus"
    work = tmp_path / "corte nuevo"
    inventory = tmp_path / "inventario"
    source.mkdir(parents=True)
    inventory.mkdir()
    (source.parent / "audit_post").mkdir()
    for name in rebuild.DB_NAMES:
        with closing(sqlite3.connect(source / f"{name}.sqlite")) as db:
            db.execute("CREATE TABLE ejemplo (id INTEGER)")
    for path in (
        source.parent / "coverage.json",
        source.parent / "audit_post/summary.json",
        source.parent / "audit_post/archivo.sqlite",
        inventory / "origen.sqlite",
        inventory / "fisico.sqlite",
        inventory / "archivo.sqlite",
        tmp_path / "nombres.sqlite",
        tmp_path / "filas.sqlite",
    ):
        path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        rebuild.Settings, "load", lambda: rebuild.Settings(data_dir=tmp_path / "app")
    )
    argv = [
        "--source",
        str(source),
        "--work",
        str(work),
        "--inventory",
        str(inventory),
        "--names",
        str(tmp_path / "nombres.sqlite"),
        "--large-books",
        str(tmp_path / "filas.sqlite"),
    ]
    return work, argv


def test_plan_and_check_do_not_launch_or_write(job, capsys, monkeypatch):
    work, argv = job
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("No debe ejecutar"))
    rebuild.main(argv + ["--review-workers", "4"])
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in lines] == (
        "snapshot inventory ocr review rescue-0 rescue-1 prepare apply install norm "
        "dossiers sap hints books verify vectors derived audit"
    ).split()
    assert lines[3].endswith("--workers 4")
    assert lines[4].endswith("--part 0 --total 2")
    assert lines[5].endswith("--part 1 --total 2")
    assert str(work / "derived-6.json") in lines[-2]
    rebuild.main(argv + ["--check"])
    assert not work.exists()


@pytest.mark.parametrize("route", ["app", "app/corpus/sub", "corte anterior/corpus", "inventario"])
def test_protect_inputs_and_active(job, route, capsys):
    work, argv = job
    argv[3] = str(work.parent / route)
    with pytest.raises(SystemExit):
        rebuild.main(argv + ["--execute"])
    assert "se solapa" in capsys.readouterr().err


def test_missing_input_or_unrelated_backup_blocks_start(job):
    work, argv = job
    with pytest.raises(SystemExit):
        rebuild.main([*argv[:-1], str(work.parent / "falta"), "--execute"])
    assert not work.exists()
    work.mkdir()
    original = work / "documento"
    original.write_text("conservar", encoding="utf-8")
    with pytest.raises(SystemExit):
        rebuild.main(argv + ["--execute"])
    assert list(work.iterdir()) == [original]


@pytest.fixture
def simulate(job, monkeypatch):
    work, argv = job
    calls = []
    outputs = {
        "scripts.wave6_inventory": "pending-stats.json pending.jsonl",
        "scripts.wave6_ocr": "ocr-stats.json",
        "scripts.wave6_review": "review-stats.json",
        "prepare": "seal.json",
        "apply": "projection.json complete/manifest.json",
        "install": "install-6.json",
        "norm": "norm-stats.json",
        "scripts.wave3_dossiers": "",
        "pqrs_claro.sap_index": "corpus/sap_links.sqlite",
        "scripts.wave4_hints": "corpus/archive_hints.sqlite",
        "scripts.wave5_large": "large-5.json corpus/large_book_refs.sqlite",
        "verify": "verify-stats.json",
        "vectors": "vectors-stats.json",
        "scripts.wave4_verify": "derived-6.json",
        "scripts.wave6_verify": "audit_post/summary.json coverage.json",
    }

    def dispatch(command, *, cwd, check):
        assert cwd == rebuild.ROOT and check
        module, *params = command[2:]
        name = params[0] if module in ("scripts.wave2", "scripts.wave6_install") else module
        calls.append(name)
        if name == "snapshot":
            assert params[2] == "--source" and params[3] == argv[1]
            snapshot(Path(params[3]), Path(params[1]))
            return
        if name == "scripts.wave6_rescue":
            outputs[name] = f"rescue-{params[2]}-{params[4]}.json"
        if outputs[name] is None:
            raise subprocess.CalledProcessError(1, command)
        for file in outputs[name].split():
            path = work / file
            path.parent.mkdir(exist_ok=True)
            path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(subprocess, "run", dispatch)
    return calls, outputs


def test_run_in_stages_and_preserve_completed_work(job, simulate):
    work, argv = job
    calls, _ = simulate
    rebuild.main(argv + ["--execute", "--until", "inventory"])
    assert calls == ["snapshot", "scripts.wave6_inventory"]
    rebuild.main(argv + ["--execute"])
    assert len(calls) == 18 and calls[-1] == "scripts.wave6_verify"
    assert (work / "coverage.json").is_file()
    rebuild.main(argv + ["--execute"])
    assert len(calls) == 18
    Path(argv[-1]).write_text("cambió", encoding="utf-8")
    with pytest.raises(SystemExit):
        rebuild.main(argv + ["--execute"])


def test_stop_without_receipt_halts_and_can_resume(job, simulate):
    work, argv = job
    calls, outputs = simulate
    outputs["scripts.wave6_ocr"] = ""
    with pytest.raises(SystemExit):
        rebuild.main(argv + ["--execute"])
    state = json.loads((work / "rebuild.json").read_text(encoding="utf-8"))
    assert state["completed"] == ["snapshot", "inventory"] and state["running"] == "ocr"
    assert calls[-1] == "scripts.wave6_ocr"
    outputs["scripts.wave6_ocr"] = "ocr-stats.json"
    rebuild.main(argv + ["--execute", "--until", "ocr"])
    assert calls.count("scripts.wave6_ocr") == 2
    assert calls.count("snapshot") == 1


def test_failed_installation_stops_and_cannot_be_applied_twice(job, simulate):
    work, argv = job
    calls, outputs = simulate
    outputs["apply"] = None
    with pytest.raises(SystemExit):
        rebuild.main(argv + ["--execute"])
    assert calls[-1] == "apply"
    assert not (work / ".rebuild.lock").exists()
    with pytest.raises(SystemExit):
        rebuild.main(argv + ["--execute"])
    assert calls.count("apply") == 1


def test_active_target_is_checked_again_on_resume(job, simulate, monkeypatch):
    work, argv = job
    calls, _ = simulate
    rebuild.main(argv + ["--execute", "--until", "snapshot"])
    monkeypatch.setattr(rebuild.Settings, "load", lambda: rebuild.Settings(data_dir=work))
    with pytest.raises(SystemExit):
        rebuild.main(argv + ["--execute"])
    assert calls == ["snapshot"]


def test_existing_lock_prevents_concurrent_writes(job, simulate):
    work, argv = job
    calls, _ = simulate
    rebuild.main(argv + ["--execute", "--until", "snapshot"])
    lock = work / ".rebuild.lock"
    lock.touch()
    with pytest.raises(SystemExit):
        rebuild.main(argv + ["--execute"])
    assert calls == ["snapshot"]
    assert lock.exists()


def test_source_replaced_by_hard_link_cannot_be_modified(job, simulate):
    work, argv = job
    calls, _ = simulate
    rebuild.main(argv + ["--execute", "--until", "snapshot"])
    path = work / "corpus" / "corpus_master.sqlite"
    path.unlink()
    path.hardlink_to(Path(argv[1]) / path.name)
    with pytest.raises(SystemExit):
        rebuild.main(argv + ["--execute"])
    assert calls == ["snapshot"]
