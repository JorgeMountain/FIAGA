"""Apertura de originales antes de usar el cotejo visual y al reconstruir las citas."""

import sqlite3
from contextlib import closing
from shutil import copyfile

import pytest

from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_connectors import ingest_biblioteca_sqlite
from pqrs_claro.corpus_master import CorpusCatalog, doc_id_from_sha256
from pqrs_claro.corpus_text import extract_corpus_text
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.models import DomainError
from pqrs_claro.source_library import SourceLibrary
from tests.test_corpus_extraction import _make_text_pdf


@pytest.fixture()
def moved(tmp_path):
    origin = tmp_path / "origin"
    local = SourceLibrary(origin, PDFExtractor())
    local.save_collection({"id": "normas"})
    pdf = tmp_path / "norma.pdf"
    _make_text_pdf(pdf, ["Regla de prueba. El plazo para responder es de tres días hábiles."])
    source = local.add(
        pdf.name, pdf.read_bytes(), title="Regla de prueba", category="institutional_norm",
        origin="Prueba local", collection_id="normas",
    )
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    master = corpus / "corpus_master.sqlite"
    with CorpusCatalog(master) as catalog:
        ingest_biblioteca_sqlite(catalog, local.db)
    extract_corpus_text(master, corpus / "corpus_text.sqlite", workers=1)
    relocated = tmp_path / "relocated"
    origin.rename(relocated)
    bridge = UnifiedCorpusBridge(corpus, library_data_dir=relocated)
    library = SourceLibrary(tmp_path / "work", PDFExtractor(), corpus=bridge)
    library.link_collections("case", ["normas"])
    sid = doc_id_from_sha256(source["sha256"])
    candidate = {**library.get(sid, "case")["source"], "source_id": sid}
    return library, candidate, relocated / "library" / source["id"] / "original.pdf"


def test_relocated_original_has_same_identity_for_vision_viewer_and_citations(moved):
    library, candidate, pdf = moved
    sid = candidate["source_id"]
    with pytest.raises(DomainError):
        UnifiedCorpusBridge(library.corpus.corpus_dir).original(sid, "case", ["normas"])
    library.authorize_original(candidate, "case")
    assert library.original_for_candidate(candidate, "case") == library.original(sid, "case") == pdf
    sources, chunks = library.snapshot("case", source_ids=[sid])
    assert sources[0]["sha256"] == candidate["sha256"]
    assert chunks and chunks[0]["source_id"] == sid
    library.verify_selection("case", [sid])
    library.link_collections("case", [])
    with pytest.raises(DomainError):
        library.authorize_original(candidate, "case")
    with pytest.raises(KeyError):
        library.original(sid, "case")
    with pytest.raises(DomainError):
        library.verify_selection("case", [sid])


def test_mismatch_blocks_even_when_catalog_has_a_second_copy(moved, tmp_path):
    library, candidate, pdf = moved
    for change in ({"sha256": "a" * 64}, {"version": 2}, {"document_id": "otro"}):
        with pytest.raises(DomainError):
            library.authorize_original({**candidate, **change}, "case")
    old_path = tmp_path / "origin" / "library" / pdf.parent.name / pdf.name
    old_path.parent.mkdir(parents=True)
    copyfile(pdf.parents[2] / "biblioteca.sqlite", tmp_path / "origin" / "biblioteca.sqlite")
    old_path.write_bytes(b"Otro original")
    with pytest.raises(DomainError, match="cambió"):
        library.original_for_candidate(candidate, "case")
    old_path.unlink()
    pdf.write_bytes(b"Cambio en la copia que se ha trasladado")
    with pytest.raises(DomainError):
        library.original_for_candidate(candidate, "case")
    with pytest.raises(DomainError):
        library.verify_selection("case", [candidate["source_id"]])


@pytest.mark.parametrize("tamper", ["collection", "version", "path", "missing", "connector"])
def test_metadata_and_boundaries_of_relocated_library(moved, tamper):
    library, candidate, pdf = moved
    if tamper in {"collection", "version"}:
        database = pdf.parents[2] / "biblioteca.sqlite"
        sql = {
            "collection": "UPDATE sources SET body=json_set(body,'$.collection_id','otra')",
            "version": "UPDATE sources SET version=2",
        }[tamper]
    else:
        database = library.corpus.master_db
        sql = {
            "path": "UPDATE document_locations SET storage_path='../norma.pdf'",
            "missing": "UPDATE document_locations SET storage_path=NULL",
            "connector": "UPDATE storage_roots SET connector_type='local_folder'",
        }[tamper]
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(sql)
    with pytest.raises(DomainError):
        library.authorize_original(candidate, "case")
    with pytest.raises(DomainError):
        library.verify_selection("case", [candidate["source_id"]])


def test_legacy_requires_current_edition_but_history_can_still_be_viewed(tmp_path):
    library = SourceLibrary(tmp_path, PDFExtractor())

    def add(text, document_id=None):
        return library.add(
            "norma.txt", text.encode(), title="Norma", origin="Prueba",
            category="national_norm", document_id=document_id,
        )

    src = add("Plazo ordinario de tres días.")
    row = {**src, "source_id": src["id"]}
    assert library.original_for_candidate(row, "case") == library.original(src["id"], "case")
    with pytest.raises(DomainError):
        library.authorize_original({**row, "version": 2}, "case")
    add("Plazo ordinario de cuatro días.", src["document_id"])
    with pytest.raises(DomainError):
        library.authorize_original(row, "case")
    assert library.original(src["id"], "case").is_file()
