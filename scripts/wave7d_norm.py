"""Incorpora una edición institucional cotejada en una copia del corpus y verifica el artículo."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tempfile
from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from pqrs_claro.corpus_master import CorpusCatalog, SourceRecord, doc_id_from_sha256
from pqrs_claro.corpus_norm_bridge import build_normative_index_from_corpus
from pqrs_claro.corpus_text import (
    _save_extraction_outcome,
    extract_document_file,
    init_corpus_text,
)
from scripts.wave2 import ensure_stage, readonly

COLLECTION = "normativa-z-p1"


def checked_edition(pdf, metadata):
    url = urlsplit(metadata["url"])
    if (
        metadata.get("reviewed") is not True
        or url.scheme != "https"
        or not (url.hostname or "").endswith(".udea.edu.co")
        or url.username is not None
        or url.port not in (None, 443)
        or pdf.suffix.lower() != ".pdf"
        or not metadata["title"].strip()
    ):
        raise ValueError("Se requiere un PDF institucional revisado de la Universidad.")
    edition = date.fromisoformat(metadata["edition"])
    issued = date.fromisoformat(metadata["issued"])
    if edition < issued or not re.fullmatch(r"[0-9]+[a-z]?", metadata["article"]):
        raise ValueError("Edición o artículo de cotejo inválido.")
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    if sha != metadata["sha256"]:
        raise ValueError("La huella no coincide con el PDF revisado.")
    extracted = extract_document_file(
        doc_id=doc_id_from_sha256(sha), sha256=sha, file_path=pdf, ext=".pdf"
    )
    if (
        extracted.status != "ready"
        or extracted.any_page_needs_review
        or len(extracted.pages) != metadata["pages"]
        or not 1 <= metadata["page"] <= len(extracted.pages)
    ):
        raise ValueError("La versión o la extracción del documento requieren revisión.")
    source = SourceRecord(
        sha256=sha,
        bytes=pdf.stat().st_size,
        ext=".pdf",
        title=metadata["title"],
        original_filename=pdf.name,
        logical_path=f"Universidad de Antioquia/Secretaría General/{pdf.name}",
        storage_path=pdf.name,
        collection_id=COLLECTION,
        lane_hint="normative",
        doc_family_hint="norm",
        sensitivity="public_norm",
        catalog_validity="unknown",
        unit_or_issuer=metadata["issuer"],
        doc_date=issued.isoformat(),
        year=issued.year,
        source_tags={"url": metadata["url"], "edition": edition.isoformat()},
    )
    return source, extracted


def verify_build(previous, candidate, doc_id, metadata):
    with closing(readonly(candidate)) as new, closing(readonly(previous)) as old:
        query = "SELECT doc_id, sha256 FROM norm_documents"
        if set(old.execute(query)) - set(new.execute(query)):
            raise ValueError("La nueva generación descartaría normas del índice anterior.")
        found = new.execute(
            """SELECT d.article_count, u.page_start, u.page_end FROM norm_documents d
               JOIN norm_units u ON d.doc_id=u.doc_id
               WHERE d.doc_id=? AND d.sha256=? AND d.categoria='norma_institucional'
               AND d.catalog_validity='unknown' AND u.article_number=?
               AND ? BETWEEN u.page_start AND u.page_end""",
            (doc_id, metadata["sha256"], metadata["article"], metadata["page"]),
        ).fetchone()
        if not found:
            raise ValueError("El artículo cotejado no quedó en la edición y página previstas.")
        return {"articles": found[0], "page_start": found[1], "page_end": found[2]}


def install(folder: Path, pdf: Path, metadata: dict):
    origin = Path(ensure_stage(folder)["source"])
    pdf = pdf.resolve(strict=True)
    master = folder / "corpus_master.sqlite"
    text = folder / "corpus_text.sqlite"
    norms = folder / "normativa_estructurada.sqlite"
    for file in (master, text, norms):
        if not file.is_file() or file.samefile(origin / file.name):
            raise ValueError("Se necesita una copia independiente de cada índice.")
    if (folder / "vector_index").exists():
        raise ValueError("Preparar la edición antes de generar los vectores de la copia.")
    source, extracted = checked_edition(pdf, metadata)
    root = "norma-publica-" + source.sha256[:24]
    with CorpusCatalog(master) as catalog, closing(init_corpus_text(text)) as pages:
        existing = catalog.conn.execute(
            """SELECT d.title, d.lane, d.sensitivity, d.case_id, d.catalog_validity,
                      l.root_id, l.collection_id, l.storage_path
               FROM documents d LEFT JOIN document_locations l ON d.doc_id=l.doc_id
               WHERE d.sha256=?""",
            (source.sha256,),
        ).fetchall()
        if existing and [tuple(r) for r in existing] != [
            (source.title, "normative", "public_norm", None, "unknown", root, COLLECTION, pdf.name)
        ]:
            raise ValueError("Esta edición ya figura en otro origen o con otra clasificación.")
        catalog.register_root(
            root_id=root,
            label="Secretaría General · Universidad de Antioquia",
            connector_type="local_folder",
            base_path=str(pdf.parent),
            config={"url": metadata["url"], "edition": metadata["edition"]},
        )
        run = catalog.start_ingest_run(root)
        try:
            stats = catalog.upsert_records(root_id=root, run_id=run, records=[source])
            if stats["docs_new"] + stats["docs_dedup"] != 1 or stats["pii_excluded"]:
                raise ValueError("No se incorporó la norma revisada.")
            blocks = _save_extraction_outcome(catalog.conn, pages, extracted)
            if not blocks:
                raise ValueError("No se obtuvieron bloques de la norma.")
            pages.commit()
            catalog.conn.commit()
            with tempfile.TemporaryDirectory(dir=folder, prefix="norma-") as stage:
                candidate = Path(stage) / norms.name
                build_normative_index_from_corpus(master, text, candidate)
                result = verify_build(norms, candidate, extracted.doc_id, metadata)
                candidate.replace(norms)
            catalog.finish_ingest_run(run, root, stats)
        except Exception:
            catalog.finish_ingest_run(run, root, {"errors_count": 1}, status="failed")
            raise
    return {"doc_id": extracted.doc_id, "blocks": blocks, **result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--pdf", required=True, type=Path)
    parser.add_argument("--metadata", required=True, type=Path)
    args = parser.parse_args()
    info = json.loads(args.metadata.read_text(encoding="utf-8-sig"))
    print(json.dumps(install(args.corpus, args.pdf, info)))
