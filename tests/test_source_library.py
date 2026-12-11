"""Biblioteca local real con archivos ficticios; no hace llamadas a OpenAI."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from io import BytesIO

import pymupdf
import pytest
from docx import Document

from pqrs_claro.catalog_labels import ADMISSIONS_COLLECTION
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.models import DomainError
from pqrs_claro.source_library import SourceLibrary, digest


@pytest.fixture
def library(tmp_path):
    return SourceLibrary(tmp_path / "data", PDFExtractor())


def add_text(library, text="EJEMPLO FICTICIO: requisitos del trámite.", **overrides):
    metadata = {
        "title": "Reglas ficticias",
        "category": "institutional_norm",
        "origin": "Documento ficticio local",
        **overrides,
    }
    return library.add("reglas.txt", text.encode("utf-8"), **metadata)


def test_intake_defaults_preserve_empty_selection_and_require_opt_in_after_migration(library):
    library.save_collection({"id": "padre", "default_at_intake": True})
    library.save_collection({"id": "archivo", "parent_collection_id": "padre",
                             "default_at_intake": False})
    library.save_collection({"id": "antigua"})
    library.link_all_collections("antes")
    assert library.linked_collections("antes") == ["antigua", "padre"]
    with library.connect() as conn:
        conn.execute("INSERT INTO source_intake_policy VALUES(1,1)")
    library.save_collection({"id": "posterior"})
    library.save_collection({"id": "archivo", "title": "Archivo actualizado"})
    restored = {c["id"]: c for c in library.collections()}["archivo"]
    assert restored["parent_collection_id"] == "padre" and restored["default_at_intake"] is False
    library.link_all_collections("nuevo")
    assert library.linked_collections("nuevo") == ["padre"]
    assert library.link_collections("nuevo", ["archivo"]) == ["archivo"]
    assert library.link_collections("nuevo", []) == []
    library.link_all_collections("nuevo")
    assert library.linked_collections("nuevo") == []
    library.link_all_collections("antes")
    assert library.linked_collections("antes") == ["antigua", "padre"]


def test_legacy_scope_is_an_indivisible_group_but_new_cases_use_exact_links(library):
    members = ["actas", "individuales", "padre"]
    for cid in [*members, "posterior"]:
        library.save_collection({"id": cid, "default_at_intake": cid == "padre"})
    source = add_text(library, collection_id="actas")
    with library.connect() as conn:
        conn.executemany("INSERT INTO source_scope_legacy_groups VALUES(?,'padre')",
                         [("actas",), ("individuales",)])
        conn.execute("INSERT INTO case_source_intake VALUES('anterior',1)")
    library.link_collections("anterior", members)
    library.save_run(dict(id="r", case_id="anterior", allowed_collection_ids=["padre"],
                          source_snapshot=[dict(id=source["id"], collection_id="padre")],
                          results=[]))
    assert not library.run_scope_revoked("anterior", "r")
    assert library.original(source["id"], "anterior").is_file()
    assert library.link_collections("anterior", ["padre", "actas", "posterior"]) == ["posterior"]
    assert library.run_scope_revoked("anterior", "r")
    with pytest.raises(KeyError):
        library.original(source["id"], "anterior")
    with pytest.raises(DomainError, match="grupo completo"):
        library.link_collections("anterior", ["actas"], extend=True)
    assert library.linked_collections("anterior") == ["posterior"]
    library.link_collections("anterior", members)
    # If an inconsistent partial restore occurs, the captured parent alone cannot
    # authorize retained free text. An old run without explicit links must redact too.
    with library.connect() as conn:
        conn.execute("DELETE FROM case_source_collections WHERE collection_id='individuales'")
    assert library.run_scope_revoked("anterior", "r")
    library.save_run(dict(id="vieja", case_id="anterior", results=[],
                          source_snapshot=[{"id": source["id"], "collection_id": "padre"}]))
    assert library.run_scope_revoked("anterior", "vieja")
    library.link_all_collections("nuevo")
    assert not library.scope_revoked("nuevo", ["padre"])
    with pytest.raises(KeyError):
        library.original(source["id"], "nuevo")
    assert library.link_collections("nuevo", ["actas"], extend=True) == ["actas", "padre"]
    assert library.original(source["id"], "nuevo").is_file()


def pdf_bytes(page_count):
    with pymupdf.open() as document:
        for number in range(1, page_count + 1):
            page = document.new_page()
            page.insert_text(
                (40, 60),
                f"FUENTE FICTICIA. Requisitos y procedimiento de prueba. Pagina {number}.",
            )
        return document.tobytes()


def test_seed_labels_uses_evidence_preserves_sources_and_respects_collection_access(library):
    library.save_collection({"id": ADMISSIONS_COLLECTION, "name": "Admisiones UdeA 2027-1"})
    guide = add_text(
        library,
        "Vicerrectoría de Docencia\nDepartamento de Admisiones y Registro\nCalendario del examen.",
        title="Guía de aspirantes 2027-1", collection_id=ADMISSIONS_COLLECTION,
    )
    agreement = add_text(
        library, "Enviar una copia al Departamento de Admisiones y Registro.",
        title="Acuerdo permanente", collection_id=ADMISSIONS_COLLECTION,
    )
    other = add_text(library, "Texto de otra fuente.", title="Otra fuente 2027-1")
    library.link_collections("case", [ADMISSIONS_COLLECTION])
    before = library.snapshot("case")
    revision = library.catalog_revision()
    digest_before = library.original(guide["id"]).read_bytes()
    assert library.seed_admissions_2027_1() == 2
    assert library.seed_admissions_2027_1() == 0
    assert library.catalog_revision() == revision
    assert library.snapshot("case") == before
    assert library.original(guide["id"]).read_bytes() == digest_before
    assert library.sector_labels("unlinked") == {}
    labels = library.sector_labels("case")
    assert labels == {
        guide["id"]: {"topics": ["Admisiones", "Calendario académico", "Examen de admisión"],
                      "issuer": "Departamento de Admisiones y Registro", "period": "2027-1"},
        agreement["id"]: {"topics": ["Admisiones"], "issuer": None, "period": None},
    }
    assert library.sector_record(other["id"])["revision"] == 0
    filtered = library.catalog_sources("case", topic="Admisiones", issuer="", period="")
    assert [s["id"] for s in filtered] == [agreement["id"]]
    library.update_sector_labels(guide["id"], topics=[], issuer=None, period=None,
                                 expected_revision=1)
    assert library.seed_admissions_2027_1() == 0
    assert library.sector_labels("case")[guide["id"]]["topics"] == []
    library.link_collections("case", [])
    assert not library.sector_labels("case")
    with pytest.raises(KeyError):
        library.sector_record(guide["id"], case_id="case")


def test_new_version_keeps_reviewed_labels_on_original_version(library):
    first = add_text(library)
    update = dict(topics=[" Actas", "actas "], issuer="Decanatura", period="2026-2",
                  expected_revision=0)
    first_record = library.update_sector_labels(first["id"], **update)
    assert first_record["topics"] == ["Actas"]
    assert library.update_sector_labels(first["id"], **update) == first_record
    second = add_text(library, "Otra versión para otro período.", document_id=first["document_id"])
    assert library.sector_record(second["id"])["revision"] == 0
    assert library.sector_record(first["id"]) == first_record
    assert not library.catalog_sources(topic="Actas")[0]["is_latest"]


def test_selected_snapshot_preserves_scope_and_checks_selected_originals(library):
    first = add_text(library, "Primer soporte para la revisión.")
    second = add_text(library, "Otra norma fuera de los candidatos de esta revisión.")
    sources, chunks = library.snapshot("case", source_ids={first["id"]})
    assert [s["id"] for s in sources] == [first["id"]]
    assert {c["source_id"] for c in chunks} == {first["id"]}
    assert library.snapshot("case", source_ids=set()) == ([], [])
    with pytest.raises(DomainError, match="no pertenece"):
        library.snapshot("case", source_ids={"fuente-ajena"})
    library.original(first["id"]).write_bytes(b"Original alterado")
    with pytest.raises(DomainError, match="cambió o falta"):
        library.snapshot("case", source_ids={first["id"]})
    assert library.snapshot("case", source_ids={second["id"]})[0][0]["id"] == second["id"]


def test_collection_reading_counts_reflect_current_extraction_instead_of_import_totals(library):
    library.save_collection({"id":"archivo", "name":"Archivo ficticio",
                             "extraction_counts":{"pending":99}})
    source = add_text(library)
    source.update(collection_id="archivo", extraction_status="pending")
    with library.connect() as connection:
        connection.execute("UPDATE sources SET body=? WHERE id=?",
                           (json.dumps(source),source["id"]))
    assert library.collections()[0]["extraction_counts"] == {"pending":1}
    source["extraction_status"] = "ready"
    with library.connect() as connection:
        connection.execute("UPDATE sources SET body=? WHERE id=?",
                           (json.dumps(source),source["id"]))
    assert library.collections()[0]["extraction_counts"] == {"ready":1}


def test_txt_sections_keep_exact_text_and_all_chunk_references(library):
    lines = [
        f"  Apartado {number:02d}: información ficticia con acentos y espacios "
        "para comprobar citas."
        for number in range(1, 84)
    ]
    payload = ("\ufeff" + "\r\n".join(lines)).encode("utf-8")
    source = library.add(
        "reglas.TXT",
        payload,
        title="Reglas ficticias extensas",
        category="institutional_norm",
        origin="Fixture TXT UTF-8 con BOM",
    )
    result = library.get(source["id"])
    pages = result["pages"]
    assert source["location_kind"] == "section"
    assert source["page_count"] == 3
    assert [page["number"] for page in pages] == [1, 2, 3]
    assert "\n".join(page["text"] for page in pages) == "\n".join(lines)
    assert library.original(source["id"]).read_bytes() == payload
    assert source["sha256"] == hashlib.sha256(payload).hexdigest()

    sources, chunks = library.snapshot("case-a")
    assert [item["id"] for item in sources] == [source["id"]]
    assert len(chunks) > len(pages)
    covered = set()
    for chunk in chunks:
        page_lines = pages[chunk["page"] - 1]["text"].splitlines()
        assert chunk["quote"] == "\n".join(
            page_lines[chunk["line_start"] - 1 : chunk["line_end"]]
        )
        assert chunk["source_id"] == source["id"]
        assert chunk["location_kind"] == "section"
        covered.update(
            (chunk["page"], number)
            for number in range(chunk["line_start"], chunk["line_end"] + 1)
        )
    assert covered == {
        (page["number"], number)
        for page in pages
        for number in range(1, len(page["text"].splitlines()) + 1)
    }


def test_docx_preserves_paragraph_and_table_order(library):
    document = Document()
    document.add_paragraph("EJEMPLO FICTICIO: párrafo anterior a la tabla.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Dato"
    table.cell(0, 1).text = "Valor"
    table.cell(1, 0).text = "Estado"
    table.cell(1, 1).text = "En revisión"
    document.add_paragraph("Párrafo posterior: falta el archivo del acta.")
    output = BytesIO()
    document.save(output)
    source = library.add(
        "registro.docx",
        output.getvalue(),
        title="Registro ficticio",
        category="case_evidence",
        origin="Fixture DOCX",
        case_id="case-a",
    )
    result = library.get(source["id"], "case-a")
    assert source["location_kind"] == "section"
    assert result["pages"][0]["text"] == (
        "EJEMPLO FICTICIO: párrafo anterior a la tabla.\n"
        "Dato | Valor\n"
        "Estado | En revisión\n"
        "Párrafo posterior: falta el archivo del acta."
    )
    assert library.original(source["id"], "case-a").read_bytes() == output.getvalue()


@pytest.mark.parametrize("page_count", [41, 300])
def test_source_pdf_accepts_more_than_petition_limit(library, page_count):
    source = library.add(
        "norma.pdf",
        pdf_bytes(page_count),
        title="Norma ficticia extensa",
        category="national_norm",
        origin="Fixture PDF nativo",
    )
    pages = library.get(source["id"])["pages"]
    assert source["page_count"] == page_count
    assert source["location_kind"] == "page"
    assert [page["number"] for page in pages] == list(range(1, page_count + 1))
    assert f"Pagina {page_count}." in pages[-1]["text"]
    assert all(page["method"] == "native" and not page["needs_review"] for page in pages)


def test_source_pdf_rejects_above_300_before_reading_and_removes_upload(library, monkeypatch):
    def unexpected_read(page):
        pytest.fail("El límite debe comprobarse antes de leer páginas u ofrecer OCR.")

    monkeypatch.setattr(library.pdf_extractor, "_read_page", unexpected_read)
    with pytest.raises(DomainError, match="300 páginas"):
        library.add(
            "excesiva.pdf",
            pdf_bytes(301),
            title="Fuente demasiado extensa",
            category="national_norm",
            origin="Fixture PDF de 301 páginas",
        )
    assert library.list() == []
    assert list(library.root.iterdir()) == []


def test_new_version_keeps_previous_original_and_requires_its_own_review(library):
    old_text = "EJEMPLO FICTICIO. Requisito: constancia de inscripción."
    new_text = old_text + " Nuevo requisito: comprobante de actualización de datos."
    old = add_text(library, old_text)
    library.review(
        old["id"],
        reviewed_by="Responsable ficticio",
        review_note="Se contrastó el original ficticio de la primera versión.",
        validity="current",
    )
    updated = add_text(library, new_text, document_id=old["document_id"])
    assert updated["id"] != old["id"]
    assert updated["version"] == 2
    assert updated["document_id"] == old["document_id"]
    assert updated["review_status"] == "pending"
    assert updated["validity"] == "unknown"
    assert updated["reviewed_by"] is None
    assert not library.get(old["id"])["source"]["is_latest"]
    assert library.get(updated["id"])["source"]["is_latest"]
    assert library.original(old["id"]).read_text(encoding="utf-8") == old_text
    assert library.original(updated["id"]).read_text(encoding="utf-8") == new_text
    sources, chunks = library.snapshot("case-a")
    assert [source["id"] for source in sources] == [updated["id"]]
    assert {chunk["source_id"] for chunk in chunks} == {updated["id"]}
    repeated = add_text(library, new_text, document_id=old["document_id"])
    assert repeated["id"] == updated["id"]
    assert len(library.list()) == 2


def test_case_evidence_requires_scope(library):
    with pytest.raises(DomainError, match="asociarse a un expediente"):
        add_text(library, category="case_evidence")
    assert library.list() == []
    assert list(library.root.iterdir()) == []


def test_other_case_evidence_is_invisible_through_every_read_path(library):
    common = add_text(library)
    own = add_text(library, "Registro ficticio A.", category="case_evidence", case_id="case-a")
    other = add_text(library, "Registro ficticio B.", category="case_evidence", case_id="case-b")
    assert {source["id"] for source in library.list("case-a")} == {common["id"], own["id"]}
    assert {source["id"] for source in library.list()} == {common["id"]}
    for wrong_case in ("case-a", None):
        with pytest.raises(KeyError, match="este expediente"):
            library.get(other["id"], wrong_case)
        with pytest.raises(KeyError, match="este expediente"):
            library.original(other["id"], wrong_case)
    sources, chunks = library.snapshot("case-a")
    assert {source["id"] for source in sources} == {common["id"], own["id"]}
    assert {chunk["source_id"] for chunk in chunks} == {common["id"], own["id"]}


def test_review_changes_snapshot_and_superseded_source_leaves_candidates(library):
    source = add_text(library)
    before_sources, before_chunks = library.snapshot("case-a")
    reviewed = library.review(
        source["id"],
        reviewed_by="Responsable ficticio",
        review_note="Se comprobó la versión del ejemplo.",
        validity="current",
    )
    after_sources, after_chunks = library.snapshot("case-a")
    assert digest(before_sources) != digest(after_sources)
    assert digest(before_chunks) != digest(after_chunks)
    assert after_sources[0]["reviewed_by"] == "Responsable ficticio"
    assert reviewed["review_status"] == "reviewed"
    assert after_chunks[0]["quote"] == before_chunks[0]["quote"]
    assert after_chunks[0]["validity"] == "current"
    library.review(
        source["id"],
        reviewed_by="Otro responsable ficticio",
        review_note="Esta regla fue reemplazada dentro del ejemplo.",
        validity="superseded",
    )
    assert library.snapshot("case-a") == ([], [])
    assert library.original(source["id"]).is_file()


def test_previous_response_is_available_in_library_but_not_evidence_snapshot(library):
    norm = add_text(library)
    before = library.snapshot("case-a")
    previous = add_text(
        library,
        "EJEMPLO FICTICIO: se remitió copia del acta del caso distinto EJEMPLO-999.",
        category="previous_response",
        title="Oficio anterior ficticio para estilo",
    )
    assert {source["id"] for source in library.list()} == {norm["id"], previous["id"]}
    assert library.get(previous["id"])["pages"]
    assert library.snapshot("case-a") == before


def test_tampered_original_blocks_download_and_search_snapshot(library):
    source = add_text(library)
    original = library.original(source["id"])
    original.write_bytes(b"Contenido modificado fuera de la biblioteca.")
    with pytest.raises(DomainError, match="original cambió"):
        library.original(source["id"])
    with pytest.raises(DomainError, match="original cambió"):
        library.snapshot("case-a")



def test_retrieval_generation_tracks_only_visible_sources_scope_and_retrieval_labels(library):
    library.save_collection({"id": "a", "name": "Colección A"})
    library.save_collection({"id": "b", "name": "Colección B"})
    shared = add_text(library, collection_id="a")
    library.link_collections("first", ["a"])
    before = library.retrieval_generation("first")

    add_text(library, "Privado", category="case_evidence", case_id="other")
    add_text(library, "No enlazado", collection_id="b")
    library.link_collections("other", ["a", "b"])
    library.update_sector_labels(shared["id"], topics=["Archivo"], issuer=None, period=None,
                                 expected_revision=0)
    assert library.retrieval_generation("first") == before

    library.update_sector_labels(shared["id"], topics=["Archivo"], issuer="Consejo", period=None,
                                 expected_revision=1)
    relabeled = library.retrieval_generation("first")
    assert relabeled != before
    with library.connect() as conn:
        conn.execute("UPDATE sources SET pages=json_set(pages,'$[0].text','Nueva lectura') "
                     "WHERE id=?", (shared["id"],))
    corrected = library.retrieval_generation("first")
    assert corrected != relabeled
    # Some importers use REPLACE, whose implicit DELETE omits normal delete triggers.
    with library.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO sources SELECT id,document_id,version,"
                     "json_set(body,'$.collection_id','b'),pages FROM sources WHERE id=?",
                     (shared["id"],))
    moved = library.retrieval_generation("first")
    assert moved != corrected
    library.link_collections("first", [])
    assert library.retrieval_generation("first") != moved


def test_materializing_terms_and_vectors_preserves_freshness_but_replacement_drops_cache(library):
    from pqrs_claro.source_preparation import SourcePreparation

    source = add_text(library)
    evidence = library.retrieval_generation("case")
    initial = library.retrieval_cache_revision()
    assert initial is not None
    assert SourcePreparation(library).process_one()
    with sqlite3.connect(library.db.parent / "semantic/embeddings.sqlite") as conn:
        conn.execute("INSERT INTO embeddings VALUES ('test','key',1,x'00')")
    assert library.retrieval_cache_revision() == initial
    reopened = SourceLibrary(library.db.parent, library.pdf_extractor)
    assert reopened.retrieval_cache_revision() == initial
    assert reopened.retrieval_generation("case") == evidence
    with sqlite3.connect(library.db.parent / "semantic/embeddings.sqlite") as conn:
        conn.execute("INSERT OR REPLACE INTO embeddings VALUES ('test','key',1,x'01')")
    replaced = library.retrieval_cache_revision()
    assert replaced != initial
    with library.connect() as conn:
        conn.execute("UPDATE source_index_jobs SET payload='{}' WHERE source_id=?", (source["id"],))
    assert library.retrieval_cache_revision() != replaced
    assert library.retrieval_generation("case") == evidence


def test_broken_optional_vectors_do_not_block_evidence_generation(library):
    source = add_text(library)
    evidence = library.retrieval_generation("case")
    directory = library.db.parent / "semantic"
    directory.mkdir(exist_ok=True)
    (directory / "embeddings.sqlite").write_bytes(b"not a vector database")
    assert library.retrieval_cache_revision() is None
    assert library.retrieval_generation("case") == evidence
    assert library.snapshot("case")[0][0]["id"] == source["id"]


def test_sector_labels_cache_isolates_case_own_documents_and_external_edits(library):
    library.save_collection({"id": "col-a", "name": "Colección A"})
    library.save_collection({"id": "col-b", "name": "Colección B"})
    shared = add_text(library, "Norma compartida.", title="Norma A", collection_id="col-a")
    own_a = add_text(
        library,
        "Soporte privado del expediente A.",
        title="Soporte A",
        category="case_evidence",
        case_id="case-a",
    )
    library.link_collections("case-a", ["col-a", "col-b"])
    library.link_collections("case-b", ["col-a", "col-b"])

    cat_rev_before = library.catalog_revision()
    lbl_rev_before = library.sector_labels_revision()
    library.update_sector_labels(
        shared["id"], topics=["Admisiones"], issuer="Consejo Superior", period="2027-1",
        expected_revision=0,
    )
    # Editing labels bumps sector_labels_revision without bumping catalog_revision.
    assert library.catalog_revision() == cat_rev_before
    assert library.sector_labels_revision() > lbl_rev_before

    # Warm shared cache via case-b, then label case-a's own document.
    dig_b_before = library.sector_labels_retrieval_digest("case-b")
    assert set(library.sector_labels("case-b")) == {shared["id"]}

    library.update_sector_labels(
        own_a["id"],
        topics=["Matrícula"],
        issuer="Facultad de Ingeniería",
        period="2027-2",
        expected_revision=0,
        case_id="case-a",
    )
    # Warm cache via case-a first, then confirm case-b NEVER sees case-a's own document.
    labels_a = library.sector_labels("case-a")
    dig_a = library.sector_labels_retrieval_digest("case-a")
    labels_b = library.sector_labels("case-b")
    dig_b_after = library.sector_labels_retrieval_digest("case-b")

    assert set(labels_a) == {shared["id"], own_a["id"]}
    assert set(labels_b) == {shared["id"]}
    assert own_a["id"] not in labels_b
    assert dig_a != dig_b_after
    assert dig_b_after == dig_b_before

    # Caller mutations to returned dicts/lists must never poison the shared cache.
    labels_b[shared["id"]]["topics"].append("Mutación externa")
    labels_b["inexistente"] = {"topics": ["X"], "issuer": "Y", "period": "2027-1"}
    fresh_b = library.sector_labels("case-b")
    assert fresh_b[shared["id"]]["topics"] == ["Admisiones"]
    assert "inexistente" not in fresh_b

    # External SQLite edits invalidate the cache via triggers on source_sector_labels.
    lbl_rev_mid = library.sector_labels_revision()
    with sqlite3.connect(library.db) as conn:
        conn.execute(
            "UPDATE source_sector_labels SET issuer=?, period=? WHERE source_id=?",
            ("Consejo Académico", "2026/2", shared["id"]),
        )
    assert library.sector_labels_revision() > lbl_rev_mid
    assert library.catalog_revision() == cat_rev_before
    updated_b = library.sector_labels("case-b")
    assert updated_b[shared["id"]]["issuer"] == "Consejo Académico"
    assert updated_b[shared["id"]]["period"] == "2026-2"
    assert library.sector_labels_retrieval_digest("case-b") != dig_b_after

    # Verify covering index sources_scope_id is selected by SQLite for shared and own queries.
    with library.connect() as conn:
        shared_plan = [
            row[3]
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT t.source_id,t.topics,t.issuer,t.period "
                "FROM sources s CROSS JOIN source_sector_labels t ON t.source_id=s.id "
                "WHERE json_extract(s.body,'$.case_id') IS NULL "
                "AND COALESCE(json_extract(s.body,'$.collection_id'),'') IN ('','col-a','col-b')"
            ).fetchall()
        ]
        own_plan = [
            row[3]
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT t.source_id,t.topics,t.issuer,t.period "
                "FROM sources s CROSS JOIN source_sector_labels t ON t.source_id=s.id "
                "WHERE json_extract(s.body,'$.case_id')=? "
                "AND COALESCE(json_extract(s.body,'$.collection_id'),'') IN ('','col-a','col-b')",
                ("case-a",),
            ).fetchall()
        ]
    assert any("COVERING INDEX sources_scope_id" in step for step in shared_plan)
    assert any("COVERING INDEX sources_scope_id" in step for step in own_plan)


def test_sector_labels_gracefully_reads_unmigrated_readonly_db(tmp_path):
    lib = SourceLibrary(tmp_path / "data", PDFExtractor())
    lib.save_collection({"id": "c1", "name": "C1"})
    src = add_text(lib, "Texto.", title="Doc", collection_id="c1")
    lib.link_collections("case-ro", ["c1"])
    lib.update_sector_labels(
        src["id"], topics=["Normativa"], issuer="Secretaría General", period="2027/1",
        expected_revision=0,
    )
    expected_labels = lib.sector_labels("case-ro")
    expected_ret = lib.sector_labels_retrieval_digest("case-ro")
    expected_leg = lib.sector_labels_legacy_digest("case-ro")

    # Drop new index & revision table to simulate an unmigrated read-only database.
    with sqlite3.connect(lib.db) as conn:
        conn.executescript("""
            DROP TRIGGER IF EXISTS sector_labels_rev_added;
            DROP TRIGGER IF EXISTS sector_labels_rev_changed;
            DROP TRIGGER IF EXISTS sector_labels_rev_removed;
            DROP TABLE IF EXISTS source_sector_labels_revision;
            DROP INDEX IF EXISTS sources_scope_id;
        """)

    class ReadOnlyUnmigrated(SourceLibrary):
        def __init__(self, db_path):
            self.db = db_path
            self.root = tmp_path / "data" / "library"
            self.pdf_extractor = None
            self.lock = threading.RLock()

        @contextmanager
        def connect(self):
            conn = sqlite3.connect(f"file:{self.db.as_posix()}?mode=ro", uri=True, timeout=15)
            try:
                yield conn
            finally:
                conn.close()

    ro = ReadOnlyUnmigrated(lib.db)
    assert ro.sector_labels("case-ro") == expected_labels
    assert ro.sector_labels_retrieval_digest("case-ro") == expected_ret
    assert ro.sector_labels_legacy_digest("case-ro") == expected_leg


def test_sector_labels_snapshot_remains_coherent_under_concurrent_edit_and_scope_changes(tmp_path):
    from pqrs_claro.source_library import digest, sector_labels_retrieval_signature

    data_dir = tmp_path / "data"
    writer = SourceLibrary(data_dir, PDFExtractor())
    reader = SourceLibrary(data_dir, PDFExtractor())
    writer.save_collection({"id": "col-a", "name": "Colección A"})
    writer.save_collection({"id": "col-b", "name": "Colección B"})

    shared_a = add_text(writer, "Norma A.", title="Norma A", collection_id="col-a")
    shared_b = add_text(writer, "Norma B.", title="Norma B", collection_id="col-b")
    own_a = writer.add(
        "propio_a.txt",
        b"Documento propio de case-a.",
        title="Propio A",
        category="case_evidence",
        origin="Prueba local",
        case_id="case-a",
    )
    own_b = writer.add(
        "propio_b.txt",
        b"Documento propio de case-b.",
        title="Propio B",
        category="case_evidence",
        origin="Prueba local",
        case_id="case-b",
    )
    writer.link_collections("case-a", ["col-a", "col-b"])
    writer.link_collections("case-b", ["col-a", "col-b"])

    writer.update_sector_labels(
        shared_a["id"], topics=["Admisiones"], issuer="Consejo Académico", period="2027-1",
        expected_revision=0,
    )
    writer.update_sector_labels(
        shared_b["id"], topics=["Posgrado"], issuer="Consejo Superior", period="2026-2",
        expected_revision=0,
    )
    writer.update_sector_labels(
        own_a["id"], topics=["Trámite A"], issuer="Emisor A", period="2027-1",
        expected_revision=0, case_id="case-a",
    )
    writer.update_sector_labels(
        own_b["id"], topics=["Trámite B"], issuer="Emisor Propietario B", period="2026-1",
        expected_revision=0, case_id="case-b",
    )

    # 1) Warm cache on reader and save pre-edit digest.
    warm_labels, (warm_digest, has_warm) = reader.sector_labels_snapshot("case-a")
    assert has_warm is True
    assert warm_labels[own_a["id"]]["issuer"] == "Emisor A"
    assert warm_digest == digest(sector_labels_retrieval_signature(warm_labels))

    # 2) Deterministic concurrent edit during sector_labels_snapshot("case-a"):
    #    fire writer.update_sector_labels() right as case_source_collections is queried.
    fired = {"count": 0}
    orig_connect = reader.connect

    @contextmanager
    def traced_connect():
        with orig_connect() as conn:
            def on_sql(sql):
                if (
                    fired["count"] == 0
                    and "SELECT collection_id FROM case_source_collections" in sql
                ):
                    fired["count"] += 1
                    writer.update_sector_labels(
                        own_a["id"],
                        topics=["Trámite A"],
                        issuer="Emisor B",
                        period="2027-1",
                        expected_revision=1,
                        case_id="case-a",
                    )

            conn.set_trace_callback(on_sql)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    reader.connect = traced_connect
    try:
        labels, (returned_digest, has_labels) = reader.sector_labels_snapshot("case-a")
    finally:
        reader.connect = orig_connect

    assert fired["count"] == 1
    assert has_labels is True
    assert labels[own_a["id"]]["issuer"] in {"Emisor A", "Emisor B"}
    # Digest MUST match the exact labels map returned in this snapshot (never mixed!).
    assert returned_digest == digest(sector_labels_retrieval_signature(labels))

    # Next read observes the committed post-edit snapshot coherently.
    after_labels, (after_digest, _) = reader.sector_labels_snapshot("case-a")
    assert after_labels[own_a["id"]]["issuer"] == "Emisor B"
    assert after_digest == digest(sector_labels_retrieval_signature(after_labels))
    assert after_digest != warm_digest

    # 3) Two cases with the same collections keep distinct own-case documents isolated.
    labels_b, (digest_b, _) = reader.sector_labels_snapshot("case-b")
    assert own_b["id"] in labels_b and own_a["id"] not in labels_b
    assert own_a["id"] in after_labels and own_b["id"] not in after_labels
    assert digest_b == digest(sector_labels_retrieval_signature(labels_b))
    assert digest_b != after_digest

    # 4) Topics-only edit leaves retrieval digest unchanged; issuer/period edits change it.
    writer.update_sector_labels(
        own_a["id"],
        topics=["Trámite A", "Tema extra"],
        issuer="Emisor B",
        period="2027-1",
        expected_revision=2,
        case_id="case-a",
    )
    topics_labels, (topics_digest, _) = reader.sector_labels_snapshot("case-a")
    assert topics_labels[own_a["id"]]["topics"] == ["Tema extra", "Trámite A"]
    assert topics_digest == after_digest

    writer.update_sector_labels(
        own_a["id"],
        topics=["Trámite A", "Tema extra"],
        issuer="Emisor B",
        period="2027-2",
        expected_revision=3,
        case_id="case-a",
    )
    period_labels, (period_digest, _) = reader.sector_labels_snapshot("case-a")
    assert period_labels[own_a["id"]]["period"] == "2027-2"
    assert period_digest == digest(sector_labels_retrieval_signature(period_labels))
    assert period_digest != after_digest

    # 5) Revoking a collection immediately drops its labels and updates the digest.
    writer.link_collections("case-a", ["col-a"])
    revoked_labels, (revoked_digest, _) = reader.sector_labels_snapshot("case-a")
    assert shared_a["id"] in revoked_labels
    assert shared_b["id"] not in revoked_labels
    assert own_a["id"] in revoked_labels
    assert revoked_digest == digest(sector_labels_retrieval_signature(revoked_labels))
    assert revoked_digest != period_digest
    # case-b still sees col-b unaffected.
    still_b, (still_b_digest, _) = reader.sector_labels_snapshot("case-b")
    assert shared_b["id"] in still_b
    assert still_b_digest == digest_b

    # 6) Concurrent edit on a shared document during a cold cache miss must never poison
    #    the shared cache entry under the older revision.
    fresh_reader = SourceLibrary(data_dir, PDFExtractor())
    shared_fired = {"count": 0}
    orig_fresh_connect = fresh_reader.connect

    @contextmanager
    def traced_shared_connect():
        with orig_fresh_connect() as conn:
            def on_sql(sql):
                if (
                    shared_fired["count"] == 0
                    and "json_extract(s.body,'$.case_id') IS NULL" in sql
                ):
                    shared_fired["count"] += 1
                    writer.update_sector_labels(
                        shared_a["id"],
                        topics=["Admisiones"],
                        issuer="Rectoría",
                        period="2027-1",
                        expected_revision=1,
                    )

            conn.set_trace_callback(on_sql)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    fresh_reader.connect = traced_shared_connect
    try:
        mid_labels, (mid_digest, _) = fresh_reader.sector_labels_snapshot("case-b")
    finally:
        fresh_reader.connect = orig_fresh_connect

    assert shared_fired["count"] == 1
    assert mid_labels[shared_a["id"]]["issuer"] in {"Consejo Académico", "Rectoría"}
    assert mid_digest == digest(sector_labels_retrieval_signature(mid_labels))

    final_labels, (final_digest, _) = fresh_reader.sector_labels_snapshot("case-b")
    assert final_labels[shared_a["id"]]["issuer"] == "Rectoría"
    assert final_digest == digest(sector_labels_retrieval_signature(final_labels))
