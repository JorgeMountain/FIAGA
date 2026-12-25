"""Incorporar extractos institucionales trazables en una copia de preparación."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date
from pathlib import Path

from pqrs_claro.corpus_master import CorpusCatalog, SourceRecord
from pqrs_claro.corpus_text import (
    _save_extraction_outcome,
    extract_plain_file,
    init_corpus_text,
)
from pqrs_claro.corpus_vectors import _stamp
from scripts.wave2 import ensure_stage, readonly

ROOT = "archivo_7d_actos"
COLLECTION = "actos-institucionales"
FAMILY = {"appointment": "institutional_act", "possession": "institutional_act",
          "locator": "institutional_locator"}
LABEL = "Actos administrativos y circulares · extractos del archivo institucional"


def _verified(path, expected):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError("La huella del original o el extracto no coincide.")


def records(directory, manifest):
    directory = directory.resolve(strict=True)
    rows = [json.loads(line) for line in manifest.read_text("utf-8-sig").splitlines() if line]
    seen = set()
    descriptions = {}
    if not rows:
        raise ValueError("Falta el lote de actos.")
    for row in rows:
        name = row["filename"]
        path = (directory / name).resolve(strict=True)
        sha = row["sha256"]
        if (
            path.parent != directory
            or path.name != name
            or path.suffix.casefold() != ".txt"
            or name in seen
            or not row.get("pages")
            or not row.get("ranges")
            or row["scope"] not in FAMILY
        ):
            raise ValueError("Alcance, procedencia o ruta del extracto inválidos.")
        seen.add(name)
        metadata = (row["scope"], row["title"], row["doc_date"], row["year"])
        if descriptions.setdefault(sha, metadata) != metadata:
            raise ValueError("Hay metadatos incompatibles para el mismo texto.")
        _verified(path, sha)
        _verified(Path(row["original_path"]), row["original_sha256"])
        issued = row["doc_date"]
        if issued and date.fromisoformat(issued).year != row["year"]:
            raise ValueError("La fecha y el año del acto no coinciden.")
        tags = {k: row[k] for k in ("scope", "original_sha256", "pages", "ranges", "kind", "topic")}
        yield SourceRecord(
            sha256=sha,
            bytes=path.stat().st_size,
            ext=".txt",
            logical_path=name,
            storage_path=name,
            original_filename=name,
            title="Extracto · " + row["title"],
            collection_id=COLLECTION,
            sensitivity="institutional_general",
            lane_hint="documental",
            doc_family_hint=FAMILY[row["scope"]],
            unit_or_issuer="Archivo institucional · UdeA",
            year=row["year"],
            doc_date=issued,
            source_tags=tags,
        )


def install(folder, directory, manifest, *, root_id=ROOT):
    config = ensure_stage(folder)
    source = Path(config["source"])
    if _stamp(source) != config["stamp"]:
        raise ValueError("El corpus de partida ha cambiado.")
    master = folder / "corpus_master.sqlite"
    text = folder / "corpus_text.sqlite"
    for path in (master, text):
        if path.resolve().parent != folder.resolve() or path.stat().st_nlink != 1:
            raise ValueError("La copia contiene una base enlazada.")
    items = list(records(directory, manifest))
    with closing(readonly(master)) as db:
        if db.execute("SELECT 1 FROM storage_roots WHERE root_id=?", (root_id,)).fetchone():
            raise ValueError("El lote ya fue instalado.")
        if db.execute(
            "SELECT 1 FROM documents WHERE sha256 IN (SELECT value FROM json_each(?))",
            (json.dumps([r.sha256 for r in items]),),
        ).fetchone():
            raise ValueError("Un extracto ya existe en otra colección.")
    with CorpusCatalog(master) as catalog, closing(init_corpus_text(text)) as target:
        catalog.register_root(
            root_id=root_id,
            label=LABEL,
            connector_type="local_folder",
            base_path=str(directory.resolve()),
            is_readonly=True,
            config={"collection_id": COLLECTION},
        )
        catalog.ensure_collection(
            COLLECTION,
            title=LABEL,
            description=(
                "Extractos para contraste. Las referencias de localización requieren revisar "
                "el original. Una designación por sí sola no acredita continuidad en el cargo."
            ),
        )
        run = catalog.start_ingest_run(root_id)
        stats = catalog.upsert_records(
            root_id=root_id, run_id=run, records=items, deactivate_missing=False
        )
        catalog.finish_ingest_run(run, root_id, stats, status="completed")
        count = 0
        unique = {item.sha256: item for item in items}
        for row in unique.values():
            doc = catalog.conn.execute(
                "SELECT doc_id FROM documents WHERE sha256=? AND extract_status='pending' "
                "AND sensitivity='institutional_general' AND lane='documental' AND case_id IS NULL",
                (row.sha256,),
            ).fetchone()
            if not doc:
                raise ValueError("El alcance del extracto cambió al catalogarlo.")
            result = extract_plain_file(
                directory / row.storage_path, row.ext, doc[0], row.sha256, verify_digest=True
            )
            if result.status != "ready":
                raise ValueError("Lectura incompleta de un extracto.")
            blocks = _save_extraction_outcome(catalog.conn, target, result)
            if not blocks:
                raise ValueError("Un extracto no tiene pasajes.")
            count += blocks
        target.commit()
        catalog.conn.commit()
    return {
        "documents": len(unique),
        "locations": len(items),
        "blocks": count,
        "scope": dict(Counter(r.source_tags["scope"] for r in unique.values())),
        "manifest": hashlib.sha256(manifest.read_bytes()).hexdigest(),
    }


def register_original(folder: Path, inventory: Path, extract_id: str):
    """Registrar un único PDF de custodia antes de indexar una copia independiente."""
    import pymupdf

    from pqrs_claro.automatic_provenance import _matches_projection, _projection, _read
    from pqrs_claro.corpus_master import doc_id_from_sha256

    folder = folder.resolve(strict=True)
    stage = ensure_stage(folder)
    master = folder / "corpus_master.sqlite"
    if (master.resolve(strict=True) != master or master.stat().st_nlink != 1
            or stage["stamp"] != _stamp(Path(stage["source"]))
            or (folder / "vector_index").exists()):
        raise ValueError("Se requiere una copia independiente y estable, previa a la indexación.")

    with closing(readonly(master)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """SELECT d.*,l.storage_path,l.source_tags_json,r.base_path,r.connector_type
               FROM documents d JOIN document_locations l USING(doc_id)
               JOIN storage_roots r USING(root_id)
               WHERE d.doc_id=? AND d.doc_family='institutional_act' AND d.case_id IS NULL
                 AND d.sensitivity='institutional_general' AND d.ext='.txt'
                 AND d.is_latest=1 AND d.extract_status='ready' AND l.is_active=1
                 AND r.is_readonly=1 AND r.connector_type='local_folder'""",
            (extract_id,),
        ).fetchall()
        if len(rows) != 1:
            raise ValueError("Se necesita un extracto vigente con ubicación inequívoca.")
        rec = rows[0]
        tags = json.loads(rec["source_tags_json"])
        directory = Path(rec["base_path"]).resolve(strict=True)
        text = (directory / rec["storage_path"]).resolve(strict=True)
        if text.parent != directory or text.name != rec["storage_path"]:
            raise ValueError("Ruta de extracto incompatible.")
        data = _read(text, rec["bytes"], rec["sha256"]).decode("utf-8-sig")
        manifest = directory.with_suffix(".jsonl").read_text("utf-8-sig")
        (row,) = [v for line in manifest.splitlines()
                  if line and (v := json.loads(line))["filename"] == text.name]
        if (tags["scope"] not in {"appointment", "possession"}
                or row["sha256"] != rec["sha256"] or row["doc_date"] != rec["doc_date"]
                or any(row[k] != tags[k] for k in ("scope", "original_sha256", "ranges", "pages"))):
            raise ValueError("El manifiesto no corresponde al extracto.")
        sha, size = row["original_sha256"], row["original_bytes"]
        path = Path(row["original_path"]).resolve(strict=True)
        roots = db.execute(
            "SELECT root_id,base_path FROM storage_roots "
            "WHERE is_readonly=1 AND connector_type='espejo_z_pg'"
        )
        (root_id, base), = [(r, Path(b).resolve()) for r, b in roots
                            if Path(b).is_absolute() and path.is_relative_to(Path(b).resolve())]
        logical = f"custodia/{sha}.pdf"
        if (path.suffix.lower() != ".pdf" or not Path(row["original_path"]).is_absolute()
                or db.execute("SELECT 1 FROM documents WHERE sha256=? OR doc_id=?",
                              (sha, doc_id_from_sha256(sha))).fetchone()
                or db.execute("SELECT 1 FROM document_locations WHERE root_id=? AND logical_path=?",
                              (root_id, logical)).fetchone()
                or db.execute("SELECT 1 FROM collections WHERE collection_id='custodia-originales' "
                              "AND (enabled_by_default!=0 OR default_sensitivity!='restricted_pii')"
                              ).fetchone()):
            raise ValueError("El PDF ya existe o su registro de custodia es incompatible.")
    with closing(readonly(inventory)) as audit:
        match = audit.execute(
            """SELECT count(*) FROM binarios b JOIN procedencias p USING(sha256)
               WHERE b.sha256=? AND b.ruta_destino=? AND b.bytes=? AND b.extension='pdf'
                 AND b.presente=1 AND b.coincide_tamano=1 AND b.sensible=0
                 AND p.id=? AND p.aprobado=1 AND p.sensible=0""",
            (sha, str(path), size, row["source_row"]),
        ).fetchone()
        if match != (1,):
            raise ValueError("El inventario independiente no acredita el original.")
    with pymupdf.open(stream=_read(path, size, sha), filetype="pdf") as pdf:
        if pdf.needs_pass or not _matches_projection(data, tags, pdf):
            raise ValueError("El PDF no acredita los pasajes del extracto.")
    record = SourceRecord(
        sha256=sha, bytes=size, ext=".pdf", logical_path=logical,
        storage_path=path.relative_to(base).as_posix(), original_filename=path.name,
        collection_id="custodia-originales", sensitivity="restricted_pii",
    )
    with CorpusCatalog(master) as catalog:
        run = catalog.start_ingest_run(root_id)
        stats = catalog.upsert_records(
            root_id=root_id, run_id=run, records=[record], deactivate_missing=False
        )
        if (stats["docs_new"] != 1 or stats["locations_deactivated"] or stats["errors_count"]
                or stats["pii_excluded"] != 1
                or not _projection(catalog.conn, rec, directory, tags)):
            catalog.finish_ingest_run(run, root_id, stats, status="failed")
            raise ValueError("Registro no verificable. Descartar la copia de preparación.")
        catalog.finish_ingest_run(run, root_id, stats)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("--custody-doc", help="Identificador del extracto ya catalogado")
    parser.add_argument("--inventory", type=Path, help="Inventario independiente del archivo")
    args = parser.parse_args()
    base = args.work.resolve()
    if args.custody_doc is None and args.inventory is None:
        result = install(base / "corpus", base / "institucional", base / "institucional.jsonl")
    elif args.custody_doc and args.inventory:
        result = register_original(base / "corpus", args.inventory, args.custody_doc)
    else:
        parser.error("La custodia requiere --custody-doc y --inventory juntos.")
    print(json.dumps(result))
