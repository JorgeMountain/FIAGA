"""Procedencia de lotes nuevos y lectura del catálogo histórico sin modificarlo."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from pqrs_claro.archive_hints import lookup
from pqrs_claro.corpus_master import CorpusCatalog, SourceRecord, doc_id_from_sha256
from pqrs_claro.corpus_tabular import init_tabular_store
from pqrs_claro.corpus_text import init_corpus_text
from pqrs_claro.dossier_links import LINK_TABLE
from pqrs_claro.financial_access import COLLECTION, FAMILY, in_scope
from pqrs_claro.financial_provenance import verified_pair
from pqrs_claro.financial_recovery import _index, _register
from scripts.wave4_hints import build


@pytest.fixture
def stage(tmp_path):
    folder = tmp_path / "corpus"
    folder.mkdir()
    (folder / "origen.json").write_text(json.dumps({"source": str(tmp_path / "previous")}))
    init_corpus_text(folder / "corpus_text.sqlite").close()
    init_tabular_store(folder / "tabular_store.sqlite").close()
    records, items = [], []
    for tag in ("archivo_5", "otra_fuente"):
        raw = tmp_path / (tag + ".txt")
        raw.write_text("Original restringido " + tag)
        sha = hashlib.sha256(raw.read_bytes()).hexdigest()
        records.append(
            SourceRecord(
                sha256=sha,
                bytes=raw.stat().st_size,
                ext=".txt",
                logical_path=raw.name,
                storage_path=raw.name,
                original_filename=raw.name,
                collection_id=COLLECTION,
                sensitivity="restricted_pii",
                source_tags={"pilot": tag, "verified": True, "derived_kind": FAMILY},
            )
        )
        partial = tmp_path / f"extracto-{tag}.txt"
        partial.write_text(f"Referencia {sha}\nContrato 710-2022")
        digest = hashlib.sha256(partial.read_bytes()).hexdigest()
        items.append((doc_id_from_sha256(sha), sha, doc_id_from_sha256(digest), digest, partial))
    with CorpusCatalog(folder / "corpus_master.sqlite") as cat:
        cat.register_root(
            root_id="mirror",
            label="Originales",
            connector_type="local_folder",
            base_path=str(tmp_path),
        )
        run = cat.start_ingest_run("mirror")
        stats = cat.upsert_records(root_id="mirror", run_id=run, records=records)
        cat.finish_ingest_run(run, "mirror", stats)
    return folder, items


def _candidate(item):
    return dict(
        doc_id=item[2], sha256=item[3], doc_family=FAMILY, collection_id=COLLECTION, needs_review=1
    )


def test_new_batch_preserves_historical_pairs_and_requires_indexed_extract(stage):
    folder, (old, new) = stage
    master = folder / "corpus_master.sqlite"
    _register(folder, [old], root="archivo_5_extractos")
    _index(folder, [old])
    # El catálogo histórico solo disponía de financial_extracts.
    with closing(sqlite3.connect(master)) as db:
        db.execute("DROP TABLE financial_origins")
    with closing(sqlite3.connect(master.as_uri() + "?mode=ro", uri=True)) as db:
        assert in_scope(db, _candidate(old))
        assert db.total_changes == 0
    _register(folder, [new], root="soportes_futuros")
    with closing(sqlite3.connect(master)) as db:
        assert in_scope(db, _candidate(old))
        assert not in_scope(db, _candidate(new))
    _index(folder, [new])
    with closing(sqlite3.connect(master.as_uri() + "?mode=ro", uri=True)) as db:
        plan = db.execute(
            f"""EXPLAIN QUERY PLAN SELECT count(*) FROM financial_extracts f
                LEFT JOIN documents o ON f.source_id=o.doc_id
                LEFT JOIN documents d ON f.doc_id=d.doc_id
                WHERE f.doc_id IS NOT NULL AND ({verified_pair(db)})""",
            (COLLECTION,),
        )
        assert not any("idx_locations_collection" in row[-1] for row in plan)
        for item in (old, new):
            row = _candidate(item)
            assert in_scope(db, row)
            assert not in_scope(db, row, item[1].upper())
            assert not in_scope(db, row, item[3])
            assert not in_scope(db, dict(row, collection_id="otra"))
            assert not in_scope(db, dict(row, needs_review=0))


def test_unverified_tags_cannot_grant_access_and_rechecks_fail_closed(stage):
    folder, (_, item) = stage
    _register(folder, [item], root="soportes_futuros")
    _index(folder, [item])
    row = _candidate(item)
    with closing(sqlite3.connect(folder / "corpus_master.sqlite")) as db:
        for revoke in (
            "DROP TABLE financial_origins",
            "UPDATE financial_origins SET source_sha='otra'",
            "UPDATE financial_origins SET extract_sha='otra'",
            "UPDATE financial_extracts SET extract_sha='otra'",
            "UPDATE document_locations SET is_active=0 WHERE root_id='mirror'",
            "UPDATE document_locations SET is_active=0 WHERE root_id!='mirror'",
            "UPDATE documents SET case_id='otro' WHERE doc_family='financial_extract'",
            "UPDATE documents SET case_id='otro' WHERE sensitivity='restricted_pii'",
            "UPDATE documents SET catalog_validity='superseded'",
            "UPDATE documents SET lane='documental' WHERE sensitivity='restricted_pii'",
            "UPDATE documents SET is_latest=0",
            "UPDATE ingest_runs SET status='failed' WHERE root_id='mirror'",
            "UPDATE ingest_runs SET status='failed' WHERE root_id!='mirror'",
        ):
            db.execute("SAVEPOINT revoke")
            db.execute(revoke)
            assert not in_scope(db, row), revoke
            db.execute("ROLLBACK TO revoke")
            db.execute("RELEASE revoke")
            assert in_scope(db, row)


@pytest.mark.parametrize("revoke", [False, True])
def test_hints_and_search_require_the_same_proof_even_with_a_legacy_label(stage, revoke):
    folder, (_, item) = stage
    _register(folder, [item], root="soportes_futuros")
    _index(folder, [item])
    with closing(sqlite3.connect(folder / "corpus_master.sqlite")) as db:
        db.execute(f"CREATE TABLE {LINK_TABLE}(doc_id,sha256,kind,ref)")
        db.execute(f"INSERT INTO {LINK_TABLE} VALUES(?,?,'contract_no','710-2022')", item[2:4])
        if revoke:
            db.execute("DELETE FROM financial_origins")
            db.execute(
                "UPDATE document_locations SET source_tags_json=? WHERE root_id='mirror'",
                (json.dumps({"pilot": "archivo_5", "verified": True}),),
            )
        db.commit()
        assert in_scope(db, _candidate(item)) is not revoke
    inventory = folder.parent / "inventory.sqlite"
    with closing(sqlite3.connect(inventory)) as db:
        db.execute("CREATE TABLE locators(kind,value,sha256)")
    build(folder, inventory)
    keys = [("contract_no", "710-2022")]
    expected = {} if revoke else {"partial": 1, "partial_keys": 1}
    assert lookup(folder, [COLLECTION], None, keys) == expected
    assert not lookup(folder, [COLLECTION], item[1], keys)
    assert not lookup(folder, [COLLECTION], item[3], keys)


def test_unknown_batch_cannot_replace_an_original_or_forge_its_digest(stage):
    folder, (old, item) = stage
    with pytest.raises(ValueError, match="raíz"):
        _register(folder, [item], root="mirror")
    with pytest.raises(ValueError, match="no identifica"):
        _register(folder, [(*old[:2], *item[2:])], root="soportes_futuros")
    (folder.parent / "otra_fuente.txt").write_text("Reemplazado")
    with pytest.raises(ValueError, match="original cambió"):
        _register(folder, [item], root="soportes_futuros")
