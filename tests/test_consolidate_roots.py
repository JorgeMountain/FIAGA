"""Pruebas de la consolidación aislada con documentos ficticios."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from test_automatic_provenance import CASE, COL, corpus

from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.source_library import SourceLibrary
from scripts import consolidate_roots as cr

RUN = "prueba-1"


def edit(file, sql, args=()):
    with closing(sqlite3.connect(file)) as db, db:
        db.execute(sql, args)


@pytest.fixture
def stage(tmp_path, monkeypatch):
    lib, original, row = corpus(tmp_path, "projection")
    assert lib.provenance_receipt(CASE, row)["origin"] == "institutional_extract"
    source = tmp_path / "corpus"
    master = source / cr.MASTER
    edit(master, "CREATE TABLE financial_extracts(source_id, source_sha, doc_id, extract_sha)")
    for name in cr.DB_NAMES:
        path = source / (name + ".sqlite")
        if not path.exists():
            edit(path, "CREATE TABLE ejemplo(id INTEGER PRIMARY KEY)")
    monkeypatch.setattr(cr, "ORIGIN", "corpus")
    monkeypatch.setattr(cr, "ROOTS", {"test": ("extractos", "actos/institucional", 1)})
    monkeypatch.setattr(cr, "MANIFEST_ROOTS", {"test": {"possession": 1}})
    monkeypatch.setattr(cr, "KEEP", {"originales": ("archivo", "espejo_z_pg", 1)})
    monkeypatch.setattr(cr, "EXPECTED", dict(
        documents=2, derived_documents=1,
        derived_bytes=(tmp_path / "extractos/acta.txt").stat().st_size,
        verified_pairs=0, without_extract=0,
    ))
    return tmp_path, tmp_path / "FIAGA/datos/generaciones" / RUN, row


def files(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, cr._digest(p))
            for p in root.rglob("*") if p.is_file()}


def prepare(base):
    plan = cr.consolidate(base, RUN, "dry-run")
    return cr.consolidate(base, RUN, "prepare", plan["source_stamp"])


def test_dry_run_is_readonly_including_sqlite_sidecars(stage, capsys):
    base, target, _ = stage
    before = files(base)
    cr.main(["--base", str(base), "--generation", RUN, "--dry-run"])
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert not result["physical_check"] and not target.exists()
    assert result["locations"] == {"test": 1, "originales": 1}
    assert result["minimum_bytes"] > result["derived_bytes"]
    assert files(base) == before
    assert "acta.txt" not in raw


def test_preparation_keeps_originals_and_reproduces_receipt(stage):
    base, target, row = stage
    (base / "extractos/extra.txt").write_bytes(b"sin catalogar")
    before = files(base)
    result = prepare(base)
    assert result["untracked_count"] == 1 and not result["published"]
    assert not (target / "raices/actos/institucional/extra.txt").exists()
    assert (target / "raices/actos/institucional.jsonl").read_bytes() == (
        base / "extractos.jsonl").read_bytes()
    assert files(base / "corpus") == {
        k.relative_to("corpus"): v for k, v in before.items() if k.is_relative_to("corpus")
    }
    with cr._read(target / "corpus" / cr.MASTER) as db:
        roots = dict(db.execute("SELECT root_id, base_path FROM storage_roots"))
    assert roots["originales"] == str(base / "archivo")
    assert roots["test"] == str(target / "raices/actos/institucional")
    before = files(base)
    assert cr.consolidate(base, RUN, "verify") == {**result, "mode": "verify"}
    assert files(base) == before
    lib = SourceLibrary(base / "check", None, corpus=UnifiedCorpusBridge(target / "corpus"))
    lib.link_collections(CASE, [COL])
    for _ in range(2):
        assert lib.provenance_receipt(CASE, row)["origin"] == "institutional_extract"
    assert lib.provenance_receipt("otro-caso", row) is None
    with pytest.raises(ValueError, match="ya existente"):
        prepare(base)


@pytest.mark.parametrize("bad", [
    "../a", "alguna/../a", "a//b", "x.", "x ", r"C:\y", r"\ruta", r"\\srv\dir", "x:a", "NUL.txt",
])
def test_storage_names_cannot_escape_root(bad):
    with pytest.raises(ValueError):
        cr._relative(bad)


@pytest.mark.parametrize("change", ["inactive", "connector", "wrong_root", "manifest", "journal"])
def test_rejects_changed_inventory_before_any_write(stage, change):
    base, target, _ = stage
    path = base / "corpus" / cr.MASTER
    if change == "manifest":
        m = base / "extractos.jsonl"
        m.write_bytes(m.read_bytes() * 2)
    elif change == "journal":
        Path(str(path) + "-wal").write_bytes(b"pending")
    else:
        edit(path, {
            "inactive": "UPDATE document_locations SET is_active=0",
            "connector": "UPDATE storage_roots SET is_readonly=0",
            "wrong_root": "UPDATE storage_roots SET base_path='otra'",
        }[change])
    with pytest.raises(ValueError):
        cr.consolidate(base, RUN, "dry-run")
    assert not target.exists()


@pytest.mark.parametrize("family", ["institutional_locator", "norm", "ordinary"])
def test_act_cannot_skip_verification_by_changing_family(stage, family):
    base, target, _ = stage
    path = base / "corpus" / cr.MASTER
    edit(path, "UPDATE documents SET doc_family=? WHERE ext='.txt'", (family,))
    with pytest.raises(ValueError, match="Familia documental"):
        cr.consolidate(base, RUN, "dry-run")
    with cr._read(path) as db, pytest.raises(ValueError, match="Familia documental"):
        cr._institutional(db)
    assert not target.exists()


def test_norm_cannot_skip_verification_by_changing_family(stage, monkeypatch):
    base, target, _ = stage
    monkeypatch.setattr(cr, "MANIFEST_ROOTS", {})
    monkeypatch.setattr(cr, "NORM_ROOT", "test")
    with pytest.raises(ValueError, match="Familia documental"):
        cr.consolidate(base, RUN, "dry-run")
    path = base / "corpus" / cr.MASTER
    with cr._read(path) as db, pytest.raises(ValueError, match="Familia documental"):
        cr._institutional(db)
    assert not target.exists()


def test_explicit_mode_matching_stamp_and_fresh_directory_required(stage):
    base, target, _ = stage
    with pytest.raises(SystemExit):
        cr.main(["--generation", RUN, "--base", str(base)])
    with pytest.raises(SystemExit):
        cr.main(["--prepare", "--base", str(base)])
    with pytest.raises(ValueError, match="origen"):
        cr.consolidate(base, RUN, "prepare", "0" * 64)
    with pytest.raises(ValueError):
        cr.consolidate(base, "../corpus", "prepare")
    assert not target.exists()


def test_financial_check_uses_real_pair_predicate(stage):
    base, _, _ = stage
    with closing(sqlite3.connect(base / "corpus" / cr.MASTER)) as db:
        db.execute("UPDATE documents SET sensitivity='restricted_pii' WHERE ext='.pdf'")
        db.execute("""
            UPDATE documents SET sensitivity='contractual_general', doc_family='financial_extract',
                   needs_review=1 WHERE ext='.txt'
        """)
        db.execute("UPDATE document_locations SET collection_id=?,source_tags_json=?",
                   (cr.COLLECTION, json.dumps({"pilot": "archivo_5"})))
        db.execute("""
            INSERT INTO financial_extracts SELECT a.doc_id,a.sha256,b.doc_id,b.sha256
            FROM documents a, documents b WHERE a.ext='.pdf' AND b.ext='.txt'
        """)
        assert cr._financial(db)["verified_pairs"] == 1
        db.execute("UPDATE document_locations SET is_active=0 WHERE root_id='originales'")
        with pytest.raises(ValueError, match="procedencia"):
            cr._financial(db)


def test_rejects_casefold_location_collision(stage, monkeypatch):
    base, target, _ = stage
    monkeypatch.setattr(cr, "ROOTS", {"test": ("extractos", "actos/institucional", 2)})
    edit(base / "corpus" / cr.MASTER, """
        INSERT INTO document_locations(loc_id,doc_id,root_id,collection_id,logical_path,
                                       storage_path,original_filename,sensitivity_override,source_tags_json)
        SELECT 'otra', doc_id, root_id, collection_id, 'ACTA.TXT', 'ACTA.TXT',
               original_filename,sensitivity_override,source_tags_json
        FROM document_locations WHERE root_id='test'
    """)
    with pytest.raises(ValueError, match="Colisión"):
        cr.consolidate(base, RUN, "dry-run")
    assert not target.exists()


@pytest.mark.parametrize("change", ["bytes", "hardlink", "original", "forbidden_trigger"])
def test_failure_keeps_origin_and_does_not_seal(stage, change):
    base, target, _ = stage
    path = base / "extractos/acta.txt"
    if change == "bytes":
        path.write_bytes(b"x" * path.stat().st_size)
    elif change == "hardlink":
        os.link(path, base / "alias.txt")
    elif change == "original":
        original = next((base / "archivo").rglob("*.pdf"))
        original.write_bytes(b"x" * original.stat().st_size)
    else:
        edit(base / "corpus" / cr.MASTER, """
            CREATE TRIGGER touch AFTER UPDATE ON storage_roots BEGIN
                UPDATE document_locations SET is_active=0;
            END
        """)
    before = files(base / "corpus")
    with pytest.raises(ValueError):
        prepare(base)
    assert before == files(base / "corpus")
    assert not target.with_suffix(".json").exists()
    assert not (target / "control/resumen.json").exists()
    if change == "forbidden_trigger":
        with cr._read(target / "corpus" / cr.MASTER) as db:
            assert db.execute("SELECT sum(is_active) FROM document_locations").fetchone() == (2,)


@pytest.mark.parametrize("file", [
    "control/ubicaciones.jsonl", "raices/actos/institucional.jsonl",
    "raices/actos/institucional/acta.txt", "raices/actos/institucional/extra.txt",
    "corpus/tabular_store.sqlite",
])
def test_verify_rejects_changes_to_an_isolated_copy(stage, file):
    base, target, _ = stage
    prepare(base)
    path = target / file
    if path.suffix == ".sqlite":
        edit(path, "INSERT INTO ejemplo VALUES (1)")
    elif path.exists():
        path.write_bytes(b"x" * path.stat().st_size)
    else:
        path.write_bytes(b"sin asiento")
    before = files(base)
    with pytest.raises(ValueError):
        cr.consolidate(base, RUN, "verify")
    assert before == files(base)


@pytest.mark.parametrize("file", [
    "extra.txt", "control/extra.txt", "corpus/extra.txt", "corpus/document_links.sqlite",
    "raices/extra.txt", "raices/actos/extra.txt",
])
def test_verify_rejects_unexpected_files_anywhere_in_generation(stage, file):
    base, target, _ = stage
    prepare(base)
    path = target / file
    path.write_bytes(b"sin asiento")
    with pytest.raises(ValueError, match="Archivo ajeno"):
        cr.consolidate(base, RUN, "verify")
    assert path.read_bytes() == b"sin asiento"


def test_verify_rejects_unexpected_empty_folder(stage):
    base, target, _ = stage
    prepare(base)
    path = target / "corpus/otra"
    path.mkdir()
    with pytest.raises(ValueError, match="Carpeta ajena"):
        cr.consolidate(base, RUN, "verify")
    assert path.is_dir()
