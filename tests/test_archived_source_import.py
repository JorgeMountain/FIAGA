import hashlib
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_drive_snapshot_import import manifest as drive_manifest
from test_drive_snapshot_import import module as drive_import
from test_history_import import add, collection

from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.models import DomainError
from pqrs_claro.source_import import HistoryImporter
from pqrs_claro.source_library import SourceLibrary


def move(library, sid, parent, child):
    library.save_collection(
        {"id": child, "parent_collection_id": parent, "default_at_intake": False}
    )
    with library.connect() as db:
        db.execute(
            "UPDATE sources SET body=json_set(body,'$.collection_id',?) WHERE id=?", (child, sid)
        )
        db.execute("INSERT INTO source_archive_origins VALUES(?,?,?)", (sid, parent, child))


def test_drive_reimport_reuses_moved_id_and_requires_registered_origin(tmp_path):
    path, _ = drive_manifest(tmp_path)
    folder = tmp_path / "data"
    sid = drive_import.run(path, folder)["sources"][0]["source_id"]
    library = SourceLibrary(folder, PDFExtractor())
    move(library, sid, "drive-ficticio", "archivo")
    before = library.get(sid)
    result = drive_import.run(path, folder)
    assert result["created"] == 0 and result["sources"][0]["source_id"] == sid
    assert result["total_sources"] == 0 and library.get(sid) == before
    with library.connect() as db:
        db.execute("DELETE FROM source_archive_origins WHERE source_id=?", (sid,))
    with pytest.raises(DomainError, match="otra colección"):
        drive_import.run(path, folder)
    assert len(library.list()) == 1


def test_concurrent_independent_importers_do_not_duplicate_or_widen(tmp_path):
    library = SourceLibrary(tmp_path, PDFExtractor())
    library.save_collection(collection("madre"))
    library.save_collection(
        {"id": "hija", "parent_collection_id": "madre", "default_at_intake": False}
    )
    child, _ = add(HistoryImporter(library, "hija"))
    importers = [
        HistoryImporter(SourceLibrary(tmp_path, PDFExtractor()), "madre") for _ in range(2)
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outputs = list(pool.map(add, importers))
    ids = {s["id"] for s, _ in outputs}
    assert len(ids) == 1 and child["id"] not in ids  # un archivo nativo de la hija es independiente
    assert sorted(created for _, created in outputs) == [False, True]
    assert len(library.list()) == 2
    with pytest.raises(DomainError, match="mezclar colecciones"):
        importers[0].relate(next(iter(ids)), [child["id"]], basis="prueba")


def test_historical_sha_with_two_plausible_locations_requires_reconciliation(tmp_path):
    library = SourceLibrary(tmp_path, PDFExtractor())
    for cid in ("madre", "otra"):
        library.save_collection(collection(cid))
    existing, _ = add(HistoryImporter(library, "madre"))
    elsewhere, _ = add(HistoryImporter(library, "otra"))
    # Simula la procedencia de un catálogo anterior que ya tenía otra fila del mismo SHA.
    move(library, elsewhere["id"], "madre", "hija")
    with pytest.raises(DomainError, match="más de una fuente"):
        add(HistoryImporter(library, "madre"))
    assert {s["id"] for s in library.list()} == {existing["id"], elsewhere["id"]}


def test_history_manifest_keeps_migrated_ids_and_old_relations_without_adding_cross_links(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "import_history", Path(__file__).parents[1] / "scripts/import_history.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source_dir = tmp_path / "docs"
    source_dir.mkdir()
    files = []
    for name in ("movido", "activo", "nuevo"):
        path = source_dir / f"{name}.txt"
        raw = name.encode()
        path.write_bytes(raw)
        extraction = source_dir / f"{name}.json"
        extraction.write_text(json.dumps({"pages": [], "extraction_status": "unsupported"}))
        files.append(
            {
                "filename": path.name,
                "title": name,
                "path": str(path),
                "bytes": len(raw),
                "document_status": "unknown",
                "category": "historical_attachment",
                "aliases": [{"group": "A"}],
                "extraction_path": str(extraction),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
    moved, active, new = [f["sha256"] for f in files]

    def run(docs, pairs):
        data = {
            "scope": [str(source_dir)],
            "unique_documents": docs,
            "occurrences": [],
            "counts": {"duplicate_occurrences": 0},
            "document_relations": [
                {"source_sha256": a, "target_sha256": b, "type": "prueba"} for a, b in pairs
            ],
        }
        manifest = tmp_path / "manifest.json"
        manifest.write_text(json.dumps(data))
        module.run(manifest, "madre", "Antecedentes", tmp_path / "data")
        return json.loads((tmp_path / "data/imports/madre/import-result.json").read_text())

    previous = run(files[:2], [(active, moved)])
    library = SourceLibrary(tmp_path / "data", PDFExtractor())
    ids = previous["sources_by_sha256"]
    move(library, ids[moved], "madre", "hija")
    result = run(files, [(active, moved), (new, moved), (active, new)])
    after = result["sources_by_sha256"]
    assert len(library.list()) == 3 and all(after[k] == v for k, v in ids.items())
    assert result["collection"]["source_count"] == 2
    with library.connect() as db:
        pairs = set(db.execute("SELECT source_id,target_id FROM source_relationships"))
    assert (after[active], after[moved]) in pairs and (after[active], after[new]) in pairs
    assert (after[new], after[moved]) not in pairs and (after[moved], after[new]) not in pairs
    assert set(library.get(after[active])["source"]["related_source_ids"]) == {
        after[moved],
        after[new],
    }
