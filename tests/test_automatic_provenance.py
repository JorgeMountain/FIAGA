"""Comprobaciones locales con binarios ficticios y sin servicios externos."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pymupdf
import pytest

from pqrs_claro import automatic_provenance
from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_master import CorpusCatalog, SourceRecord, doc_id_from_sha256
from pqrs_claro.corpus_text import (
    _save_extraction_outcome,
    extract_pdf_file,
    extract_plain_file,
    init_corpus_text,
)
from pqrs_claro.review_service import ReviewService
from pqrs_claro.source_assessment import OpenAISourceAssessor, _SourceSelection
from pqrs_claro.source_library import SourceLibrary
from scripts.install_institutional import register_original

COL = "evidencia-institucional"
CASE = "caso-ficticio"
LINE = "El evento academico se realizara en el auditorio de la Facultad de Artes."


def corpus(tmp_path, kind="archive", text=LINE, *, registered=True):
    directory = tmp_path / "corpus"
    directory.mkdir(parents=True)
    root = tmp_path / "archivo"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((40, 70), LINE)
        raw = doc.tobytes()
    sha = hashlib.sha256(raw).hexdigest()
    binary = root / "P3" / sha[:2] / (sha + ".pdf")
    if kind == "projection":
        binary = root / "actos" / "2024" / "original.pdf"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(raw)
    path = binary
    config = {}
    lane, family = "documental", "act"
    connector, sensitivity = "espejo_z_pg", "institutional_general"
    tags = {"ubicacion": "espejo_z", "origen": "unidad_z"}
    with (
        CorpusCatalog(directory / "corpus_master.sqlite") as catalog,
        closing(init_corpus_text(directory / "corpus_text.sqlite")) as target,
    ):
        if kind == "projection":
            catalog.register_root(
                root_id="originales",
                label="PDF",
                connector_type=connector,
                base_path=str(root),
            )
            original = SourceRecord(
                sha256=sha,
                bytes=len(raw),
                ext=".pdf",
                logical_path=binary.name,
                original_filename=binary.name,
                collection_id="archivo",
                storage_path=str(binary.relative_to(root)),
                sensitivity=sensitivity,
            )
            if registered:
                run = catalog.start_ingest_run("originales")
                stats = catalog.upsert_records(root_id="originales", run_id=run, records=[original])
                catalog.finish_ingest_run(run, "originales", stats, status="completed")
            root = tmp_path / "extractos"
            root.mkdir()
            family, connector = "institutional_act", "local_folder"
            path = root / "acta.txt"
            path.write_text("[Extracto de la página 1.]\n" + text, encoding="utf-8")
            tags = dict(
                scope="possession",
                original_sha256=sha,
                pages=[1],
                ranges=[dict(page=1, line_start=1, line_end=1)],
            )
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            row = dict(
                **tags,
                filename=path.name,
                sha256=sha,
                doc_date="2024-01-01",
                original_path=str(binary),
                original_bytes=len(raw),
                source_row=8,
            )
            root.with_suffix(".jsonl").write_text(json.dumps(row), encoding="utf-8")
        if kind == "norm":
            connector, sensitivity = "local_folder", "public_norm"
            config = tags = {"url": "https://www.udea.edu.co/ejemplo.pdf", "edition": "2024-01-01"}
            lane, family = "normative", "norm"
        if kind == "inventory":
            connector, sensitivity = "piloto_sqlite", "contractual_general"
            config = dict(catalog_db=str(root / "catalogo.sqlite"))
            with closing(sqlite3.connect(config["catalog_db"])) as db:
                db.execute(
                    "CREATE TABLE documentos(ruta_absoluta, ruta_relativa, sha256, bytes, "
                    "verificado_sha256, sensibilidad, origen, ubicacion)"
                )
                db.execute(
                    "INSERT INTO documentos VALUES (?,?,?,?,1,?,?,?)",
                    (
                        str(path),
                        str(path.relative_to(root)),
                        sha,
                        len(raw),
                        "contractual_y_general",
                        tags["origen"],
                        tags["ubicacion"],
                    ),
                )
                db.commit()
        catalog.register_root(
            root_id="test",
            label="Archivo",
            connector_type=connector,
            base_path=str(root),
            config=config,
        )
        catalog.ensure_collection(COL)
        rec = SourceRecord(
            sha256=sha,
            bytes=path.stat().st_size,
            ext=path.suffix,
            logical_path=path.name,
            original_filename=path.name,
            collection_id=COL,
            storage_path=str(path.relative_to(root)),
            title="Acta del comité de artes",
            sensitivity=sensitivity,
            lane_hint=lane,
            doc_family_hint=family,
            source_tags=tags,
            doc_date="2024-01-01",
        )
        run = catalog.start_ingest_run("test")
        stats = catalog.upsert_records(root_id="test", run_id=run, records=[rec])
        catalog.finish_ingest_run(run, "test", stats, status="completed")
        sid = doc_id_from_sha256(sha)
        extracted = (
            extract_plain_file(path, path.suffix, sid, sha)
            if kind == "projection"
            else extract_pdf_file(path, sid, sha)
        )
        assert _save_extraction_outcome(catalog.conn, target, extracted)
        target.commit()
        catalog.conn.commit()
    lib = SourceLibrary(tmp_path / "data", None, corpus=UnifiedCorpusBridge(directory))
    lib.link_collections(CASE, [COL])
    _, items = lib.snapshot(CASE, source_ids=[sid])
    return lib, binary, items[0]


@pytest.mark.parametrize("kind", ["archive", "projection", "inventory", "norm"])
def test_only_cache_extraction_after_fresh_hash_and_scope(tmp_path, monkeypatch, kind):
    lib, src, row = corpus(tmp_path, kind)
    receipt = lib.provenance_receipt(CASE, row)
    assert receipt and row["review_status"] == "pending"
    assert LINE not in json.dumps(receipt)
    monkeypatch.setattr(automatic_provenance, "_matches_page", lambda *_: pytest.fail("Relectura"))
    fresh = SourceLibrary(tmp_path / "data", None, corpus=lib.corpus)
    assert fresh.provenance_receipt(CASE, row) == receipt
    assert fresh.provenance_receipt("otro", row) is None
    fresh.link_collections(CASE, [])
    assert fresh.provenance_receipt(CASE, row) is None
    fresh.link_collections(CASE, [COL])
    stat = src.stat()
    src.write_bytes(b"x" * stat.st_size)
    os.utime(src, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert fresh.provenance_receipt(CASE, row) is None


@pytest.mark.parametrize(
    "change",
    [
        "DELETE FROM document_locations WHERE root_id='originales'",
        "UPDATE document_locations SET is_active=0 WHERE root_id='originales'",
        "UPDATE storage_roots SET is_readonly=0 WHERE root_id='originales'",
        "UPDATE storage_roots SET connector_type='local_folder' WHERE root_id='originales'",
        "UPDATE documents SET sha256=lower(hex(randomblob(32))) WHERE ext='.pdf'",
        "UPDATE documents SET bytes=bytes+1 WHERE ext='.pdf'",
        "UPDATE documents SET case_id='otro' WHERE ext='.pdf'",
    ],
)
def test_original_registration_is_required_even_after_a_cache_hit(tmp_path, change):
    lib, _, row = corpus(tmp_path, "projection")
    assert lib.provenance_receipt(CASE, row)
    with closing(sqlite3.connect(lib.corpus.master_db)) as db:
        assert db.execute(change).rowcount == 1
        db.commit()
    assert lib.provenance_receipt(CASE, row) is None


@pytest.mark.parametrize("location", ["otra.pdf", "../fuera.pdf", "absoluta"])
def test_manifest_cannot_substitute_an_identical_copy_or_escape_root(tmp_path, location):
    lib, original, row = corpus(tmp_path, "projection")
    assert lib.provenance_receipt(CASE, row)
    path = tmp_path / "archivo" / location
    if location == "absoluta":
        location = str(original)
    else:
        path.write_bytes(original.read_bytes())
    if location != str(original):
        # Una copia dentro de la raíz sin registrar y una fuera de ella con
        # una ruta relativa manipulada deben fallar incluso con igual huella.
        manifest = tmp_path / "extractos.jsonl"
        rec = json.loads(manifest.read_text("utf-8"))
        rec["original_path"] = str(path)
        manifest.write_text(json.dumps(rec), encoding="utf-8")
    if location != "otra.pdf":
        with closing(sqlite3.connect(lib.corpus.master_db)) as db:
            db.execute(
                "UPDATE document_locations SET storage_path=? WHERE root_id='originales'",
                (location,),
            )
            db.commit()
    assert lib.provenance_receipt(CASE, row) is None


def test_register_only_audited_original_without_making_it_searchable(tmp_path):
    from pqrs_claro.corpus_vectors import _stamp

    lib, binary, row = corpus(tmp_path, "projection", registered=False)
    folder = lib.corpus.master_db.parent
    base = tmp_path / "previous"
    base.mkdir()
    (folder / "origen.json").write_text(json.dumps(dict(stamp=_stamp(base), source=str(base))))
    audit = tmp_path / "audit.sqlite"
    sha = hashlib.sha256(binary.read_bytes()).hexdigest()
    original = doc_id_from_sha256(sha)
    with closing(sqlite3.connect(audit)) as db:
        db.executescript("""
            CREATE TABLE binarios(sha256,ruta_destino,bytes,extension,presente,coincide_tamano,
                                  sensible);
            CREATE TABLE procedencias(sha256,id,aprobado,sensible);
        """)
        db.execute("INSERT INTO binarios VALUES (?,?,?,'pdf',1,1,0)",
                   (sha, str(binary), binary.stat().st_size))
        db.execute("INSERT INTO procedencias VALUES (?,8,0,0)", (sha,))
        db.commit()
        with pytest.raises(ValueError, match="inventario"):
            register_original(folder, audit, row["source_id"])
        assert lib.provenance_receipt(CASE, row) is None
        db.execute("UPDATE procedencias SET aprobado=1")
        db.commit()
    stats = register_original(folder, audit, row["source_id"])
    assert stats["docs_new"] == 1 and stats["locations_deactivated"] == 0
    assert lib.provenance_receipt(CASE, row)["origin"] == "institutional_extract"
    assert "custodia-originales" not in lib.corpus.collection_ids()
    assert not lib.corpus.has_source(original)
    for method in (lib.corpus.original, lib.corpus.get):
        with pytest.raises(KeyError):
            method(original, CASE, ["custodia-originales"])
    with pytest.raises(ValueError, match="ya existe"):
        register_original(folder, audit, row["source_id"])


def test_proof_cannot_be_reused_after_content_version_or_permission_changes(tmp_path):
    lib, _, row = corpus(tmp_path)
    proof = lib.provenance_receipt(CASE, row)
    assert proof
    for changes in [
        dict(quote="Otro texto"),
        dict(version=2),
        dict(page=2),
        dict(line_end=2),
        dict(origin_case_id="otra"),
        dict(method="ocr"),
        dict(needs_review=True),
        dict(sha256="7" * 64),
        dict(extraction_revision="futura"),
        dict(is_latest=False),
        dict(collection_id="otra"),
        dict(retrieval_metadata=dict(review_only=True)),
    ]:
        assert lib.provenance_receipt(CASE, dict(row, provenance_receipt=proof, **changes)) is None
    with closing(sqlite3.connect(lib.corpus.master_db)) as db:
        db.execute("UPDATE documents SET is_latest=0")
        db.commit()
    assert lib.provenance_receipt(CASE, row) is None


def test_changed_projection_or_unverified_inventory_never_pass(tmp_path):
    lib, _, row = corpus(tmp_path / "one", "projection", "Texto ajeno al original.")
    assert lib.provenance_receipt(CASE, row) is None
    other, src, item = corpus(tmp_path / "two", "inventory")
    assert other.provenance_receipt(CASE, item)
    with closing(sqlite3.connect(src.parents[2] / "catalogo.sqlite")) as db:
        db.execute("UPDATE documentos SET verificado_sha256=0")
        db.commit()
    assert other.provenance_receipt(CASE, item) is None


def test_forged_index_and_candidate_are_detected_even_with_matching_source_hash(tmp_path):
    lib, _, row = corpus(tmp_path)
    assert lib.provenance_receipt(CASE, row)
    with closing(sqlite3.connect(lib.corpus.text_db)) as db:
        db.execute("UPDATE document_pages SET literal_text=replace(literal_text,'Artes','Letras')")
        db.commit()
    row["quote"] = row["quote"].replace("Artes", "Letras")
    assert lib.provenance_receipt(CASE, row) is None


def test_assessment_skips_only_generic_catalog_check_keeps_authentication(tmp_path):
    lib, _, row = corpus(tmp_path)
    request = dict(
        id="uno",
        case_id=CASE,
        allowed_collection_ids=[COL],
        title="Auditorio",
        description="¿Está autenticada el acta sobre el evento?",
    )
    choice = _SourceSelection.model_validate(
        dict(
            status="needs_evidence",
            summary="El acta está localizada.",
            supports=[
                dict(
                    chunk_id=row["chunk_id"],
                    reason="Identifica el evento.",
                    role="historical_evidence",
                )
            ],
            warnings=[],
            missing=[
                dict(
                    kind="clarification",
                    reason_code="provenance",
                    basis="content_gap",
                    stage="evidence",
                    source_chunk_ids=[row["chunk_id"]],
                    description="Verificar la firma y autenticidad del ejemplar.",
                    affected_claim="El acta lleva firma válida.",
                    why_unresolved="La firma no está verificada.",
                )
            ],
        )
    )
    row["provenance_receipt"] = {"digest": "falso"}
    raw = OpenAISourceAssessor._materialize(choice, request, [row])
    assert "provenance_receipt" not in raw["supports"][0]
    result = OpenAISourceAssessor._materialize(
        choice,
        request,
        [row],
        provenance_checker=lib.provenance_receipt,
    )
    assert result["supports"][0]["provenance_receipt"]["origin"] == "archive"
    assert result["supports"][0]["review_status"] == "pending"
    assert any(
        p["basis"] == "content_gap" and p["reason_code"] == "provenance" for p in result["missing"]
    )
    assert not any(p.get("catalog_check") == "review_status" for p in result["missing"])


def test_review_invalidated_when_pdf_underlying_projection_disappears(tmp_path):
    lib, original, row = corpus(tmp_path, "projection")
    receipt = lib.provenance_receipt(CASE, row)
    assert receipt
    service = SimpleNamespace(library=lib, cases=SimpleNamespace(original=lambda cid: None))
    checked = dict(row, provenance_receipt=receipt)
    case = dict(id=CASE, identification=dict(requests=[dict(id="uno")]))
    base = (case, {}, "vigente", True)
    review = dict(
        case_id=CASE, request_id="uno", base_fingerprint="vigente", available_supports=[checked]
    )
    assert ReviewService._current(service, review, base)
    original.unlink()
    assert lib.original(row["source_id"], CASE).is_file()
    assert not ReviewService._current(service, review, base)
