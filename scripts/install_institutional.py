"""Incorporar extractos institucionales trazables en una copia de preparación."""

from __future__ import annotations

import argparse
import hashlib
import json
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    base = parser.parse_args().work.resolve()
    print(
        json.dumps(install(base / "corpus", base / "institucional", base / "institucional.jsonl"))
    )
