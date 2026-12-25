"""Integración de copias para búsqueda, sin publicar los originales ni cifras completas."""

import hashlib
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from pqrs_claro.annexes import _validated_source
from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_master import CorpusCatalog, SourceRecord, doc_id_from_sha256
from pqrs_claro.financial_access import COLLECTION
from pqrs_claro.financial_recovery import _check_book, recover
from pqrs_claro.secop_export import _workbook
from pqrs_claro.storage import Conflict
from pqrs_claro.unified_retriever import UnifiedRetriever
from pqrs_claro.wave3_financial import BATCH


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def example(tmp_path):
    folder = tmp_path / "stage"
    folder.mkdir()
    from pqrs_claro.corpus_tabular import init_tabular_store
    from pqrs_claro.corpus_text import init_corpus_text

    init_corpus_text(folder / "corpus_text.sqlite").close()
    init_tabular_store(folder / "tabular_store.sqlite").close()
    (folder / "origen.json").write_text(json.dumps({"source": str(tmp_path / "prior")}))
    raw = tmp_path / "originals"
    raw.mkdir()
    with CorpusCatalog(folder / "corpus_master.sqlite") as cat:
        cat.register_root(
            root_id="mirror", label="Archivos", connector_type="local_folder", base_path=str(raw)
        )
        records = []
        results = []
        for kind, ext, content in [
            ("pages", ".txt", b"Comprobante de egreso del contrato CO1.PCCNTR.1234567. Valor $45."),
            (
                "sheets",
                ".xlsx",
                _workbook(
                    {
                        "Hoja 1": (
                            "Libro",
                            "Extracto",
                            [("Pedido", 23), ("Importe", 18)],
                            [["4500111798", "20"], ["4500111930", "10"]],
                        )
                    }
                ),
            ),
        ]:
            folder2 = tmp_path / kind
            folder2.mkdir()
            original = content + b" Cuenta de ahorros 112233445566"
            source_sha = sha(original)
            name = "giro" + ext
            (raw / name).write_bytes(original)
            records.append(
                SourceRecord(
                    sha256=source_sha,
                    bytes=len(original),
                    ext=ext,
                    logical_path=name,
                    original_filename=name,
                    collection_id=COLLECTION,
                    storage_path=name,
                    source_tags={"pilot": BATCH},
                    sensitivity="restricted_pii",
                )
            )
            prefix = "Soporte" if kind == "pages" else "Matriz"
            output = f"FIAGA-{prefix}-{source_sha[:16]}{ext}"
            (folder2 / output).write_bytes(content)
            data = dict(
                source_id=doc_id_from_sha256(source_sha),
                source_sha=source_sha,
                sha256=sha(content),
                filename=output,
                stats={},
            )
            (folder2 / "manifest.json").write_text(json.dumps([data]))
            results.append(data)
        run = cat.start_ingest_run("mirror")
        stats = cat.upsert_records(root_id="mirror", run_id=run, records=records)
        cat.finish_ingest_run(run, "mirror", stats)
    return folder, results


def test_reindex_and_trace_without_original_access(example):
    folder, results = example
    report = recover(folder)
    assert report["origins"] == report["documents"] == 2
    assert report["rows"] == 2
    assert recover(folder) == report
    bridge = UnifiedCorpusBridge(folder)
    for item in results:
        did = doc_id_from_sha256(item["sha256"])
        assert not bridge.has_source(item["source_id"])
        with pytest.raises(KeyError):
            bridge.original(item["source_id"], "case", [COLLECTION])
        with pytest.raises(KeyError):
            bridge.get(did, "case", ["something-else"])
        source = bridge.get(did, "case", [COLLECTION])
        assert source["source"]["needs_review"]
        assert "112233445566" not in str(source)
        with pytest.raises(Conflict, match="extracto financiero"):
            _validated_source(SimpleNamespace(get=lambda sid, cid: source), "case", did, [])
    sid = doc_id_from_sha256(results[0]["sha256"])
    with UnifiedRetriever(folder) as engine:
        args = dict(
            allowed_collection_ids=[COLLECTION],
            case_id="case",
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        candidates = engine.retrieve("Comprobante de egreso", **args).candidates
        assert any(c["source_id"] == sid and c["needs_review"] for c in candidates)
        again = engine.retrieve("Comprobante de egreso", input_sha=results[0]["source_sha"], **args)
        assert all(c["source_id"] != sid for c in again.candidates)
        with closing(sqlite3.connect(folder / "tabular_store.sqlite")) as table:
            sheet = table.execute("SELECT sheet_id FROM workbook_sheets").fetchone()[0]
        data = engine.query_tabular_sheet(sheet, allowed_collection_ids=[COLLECTION])
        assert data["needs_review"] and data["partial_extract"] and not data["complete"]
        with pytest.raises(PermissionError):
            engine.query_tabular_sheet(
                sheet, allowed_collection_ids=[COLLECTION], input_sha=results[1]["source_sha"]
            )
    with closing(sqlite3.connect(folder / "corpus_master.sqlite")) as db:
        db.execute("UPDATE document_locations SET is_active=0 WHERE root_id='mirror'")
        db.commit()
    with pytest.raises(KeyError):
        bridge.get(sid, "case", [COLLECTION])


@pytest.mark.parametrize("changed", ["original", "digest", "missing", "traversal"])
def test_rejects_unverified_manifest(example, changed):
    folder, items = example
    manifest = folder.parent / "pages" / "manifest.json"
    if changed == "original":
        (folder.parent / "originals" / "giro.txt").write_text("Cambio")
    elif changed == "missing":
        manifest.write_text("[]")
    else:
        key = "sha256" if changed == "digest" else "filename"
        manifest.write_text(json.dumps([{**items[0], key: "../wrong"}]))
    with pytest.raises(ValueError):
        recover(folder)


def test_rejects_active_content(tmp_path):
    book = tmp_path / "sample.xlsx"
    with ZipFile(book, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", "<c><f>A9+B2</f></c>")
    with pytest.raises(ValueError, match="fórmula"):
        _check_book(book)


def test_reference_hints_are_private_unambiguous_and_require_the_authorized_archive(example):
    from pqrs_claro.financial_access import reference_review

    folder, items = example
    item = items[0]
    file = folder.parent / "pages" / item["filename"]
    file.write_text("Página original 2\nLínea 6 | Contrato 710-2022\n", encoding="utf8")
    item["sha256"] = sha(file.read_bytes())
    (file.parent / "manifest.json").write_text(json.dumps([item]))
    recover(folder)
    with closing(sqlite3.connect(folder / "corpus_master.sqlite")) as db:
        db.execute("CREATE TABLE wave3_links (doc_id,sha256,kind,ref)")
        db.execute(
            "INSERT INTO wave3_links VALUES (?,?,'contract_no','710-2022')",
            (doc_id_from_sha256(item["sha256"]), item["sha256"]),
        )
        db.commit()
    bridge = UnifiedCorpusBridge(folder)
    scope = dict(allowed_collection_ids=[COLLECTION], case_id="test", input_sha=None)
    row = dict(referencia_del_contrato="710-2022", classification={"decision": "pending"})
    payload = json.dumps(dict(rows=[], other_rows=[row])).encode()
    assert reference_review(bridge, scope, payload, sha(payload)) == dict(
        references=1, extracts=1, pending=1
    )
    assert not reference_review(
        bridge, {**scope, "allowed_collection_ids": []}, payload, sha(payload)
    )
    assert not reference_review(bridge, scope, payload, "other")
    assert not reference_review(
        bridge, {**scope, "input_sha": item["source_sha"]}, payload, sha(payload)
    )
    duplicate = json.dumps(dict(rows=[row], other_rows=[row])).encode()
    assert not reference_review(bridge, scope, duplicate, sha(duplicate))


def test_locators_do_not_crowd_out_better_passages():
    from pqrs_claro.financial_access import prioritize_details

    def entry(title):
        return dict(title=title, retrieval_metadata={"doc_family": "financial_extract"})

    locator = entry("Localizador financiero · A")
    data = entry("Matriz financiera · B")
    ordered = prioritize_details([locator, entry("Localizador financiero · C"), data])
    assert ordered == [data, locator]
    assert all(r["needs_review"] and r["retrieval_metadata"]["partial_extract"] for r in ordered)
    assert ordered[1]["retrieval_metadata"]["locator_only"]
