"""Comprobaciones de la segunda carga de archivo en un corpus sintético privado."""

from __future__ import annotations

import hashlib
from contextlib import closing
from dataclasses import replace

import pytest
from docx import Document

from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog, open_corpus_master, verify_corpus_master
from pqrs_claro.corpus_tabular import init_tabular_store
from pqrs_claro.corpus_text import (
    ExtractedPage,
    ExtractionOutcome,
    extract_corpus_text,
    init_corpus_text,
    open_corpus_text,
    verify_corpus_text,
)
from pqrs_claro.unified_retriever import _map_doc_to_fiaga_category
from pqrs_claro.wave2_classification import classify_evidence
from pqrs_claro.wave2_integrate import apply_conversions, apply_ocr, classify_corpus


@pytest.mark.parametrize(
    ("title", "body", "label", "restricted"),
    [
        (
            "Oficio de contratos",
            "Presento un derecho de petición. Solicito información.",
            "peticion",
            True,
        ),
        ("Oficio", "HistOria clínica para trámite interno.", "reservado", True),
        ("Registro", "Derecho de petición sin dirección conocida.", "correspondencia", True),
        (
            "Respuesta a solicitud",
            "Se incluye una copia de mi cédula de ciudadanía.",
            "reservado",
            True,
        ),
        ("Acta", "ACTA DE LIQUIDACIÓN del convenio", "liquidacion", False),
        ("Contrato", "OTROSÍ al convenio 124", "modificacion", False),
        ("Acta de inicio", "", "inicio", False),
        ("Acta de suspensión", "", "suspension", False),
        ("Soporte", "Comprobante de egreso 12345", "comprobante", False),
        ("Anexo", "Informe de supervisión del contrato 123", "supervision", False),
        ("Respuesta a solicitud", "Un archivo sin señales claras", "oficio", False),
        ("Oficio", "Respuesta a su petición sobre un contrato", "respuesta", False),
    ],
)
def test_decision(title, body, label, restricted):
    result = classify_evidence(title, body, correspondence=True)
    assert (result.label, result.restricted) == (label, restricted)


def _catalog(path, files):
    source = path / "input"
    source.mkdir()
    for name, data in files.items():
        (source / name).write_bytes(data)
    master = path / "corpus_master.sqlite"
    with CorpusCatalog(master) as cat:
        ingest_local_folder(
            cat, source, root_id="w2", label="Archivo", collection_id="oficios-pqrs-z-p2"
        )
    init_corpus_text(path / "corpus_text.sqlite").close()
    init_tabular_store(path / "tabular_store.sqlite").close()
    return master, path / "corpus_text.sqlite"


def test_classification_and_quarantine(tmp_path):
    m, t = _catalog(
        tmp_path,
        {
            "Comunicacion.txt": b"Respetuosamente solicito que se me informe la clave xyz.",
            "Oficio.txt": b"Respuesta a su solicitud sobre la compra de equipos.",
            "General.txt": b"Comunicacion de caracter interno. Invitacion a reunion.",
        },
    )
    extract_corpus_text(m, t, workers=1)
    assert classify_corpus(tmp_path)["newly_blocked"] == 1
    assert classify_corpus(tmp_path)["newly_blocked"] == 0
    with closing(open_corpus_master(m, readonly=True)) as db:
        fam = dict(
            db.execute(
                "SELECT label,doc_family FROM wave2_classification JOIN documents USING(doc_id)"
            )
        )
        assert fam["peticion"] == "restricted_pii"
        assert (
            _map_doc_to_fiaga_category("documental", fam["respuesta"], "", "")
            == "historical_response"
        )
        assert (
            _map_doc_to_fiaga_category("documental", fam["correspondencia"], "", "")
            == "historical_attachment"
        )
    with closing(open_corpus_text(t, readonly=True)) as text:
        assert not text.execute(
            "SELECT doc_id FROM blocks_fts WHERE blocks_fts MATCH 'xyz'"
        ).fetchall()
    assert verify_corpus_text(m, t)["docs_indexed"] == 2
    assert verify_corpus_master(m)["pii_leaks"] == 0


def test_ocr_idempotent_and_preserves_native(tmp_path, monkeypatch):
    m, t = _catalog(tmp_path, {"Documento.pdf": b"a"})
    with closing(open_corpus_master(m)) as db:
        did, sha = db.execute("SELECT doc_id,sha256 FROM documents").fetchone()
        db.execute("UPDATE documents SET extract_status='needs_ocr'")
        db.commit()
    native = ExtractedPage(1, "native", False, "Contenido original verificable.")
    ocr = ExtractedPage(2, "ocr", True, "Acta de inicio del convenio.")
    obj = ExtractionOutcome(did, sha, "partial", "mixed", "C", True, (native, ocr))
    monkeypatch.setattr("pqrs_claro.wave2_ocr.iter_outcomes", lambda folder: [obj])
    assert apply_ocr(tmp_path, tmp_path)["partial"] == 1
    assert apply_ocr(tmp_path, tmp_path)["unchanged"] == 1
    obj = replace(obj, pages=(replace(native, literal_text="Alterado"), ocr))
    with pytest.raises(ValueError, match="nativa"):
        apply_ocr(tmp_path, tmp_path)
    obj = replace(obj, pages=(native, replace(ocr, literal_text="Se amplía el plazo.")))
    assert apply_ocr(tmp_path, tmp_path)["partial"] == 1
    obj = replace(obj, sha256="b" * 64)
    with pytest.raises(ValueError, match="fuente"):
        apply_ocr(tmp_path, tmp_path)
    assert verify_corpus_text(m, t)["pages_indexed"] == 2


def test_derivative_keeps_original_identity(tmp_path, monkeypatch):
    data = b"archival document"
    m, t = _catalog(tmp_path, {"Original.doc": data})
    doc = Document()
    doc.add_paragraph("Informe de interventoría, período de junio.")
    path = tmp_path / "derivado.docx"
    doc.save(path)
    monkeypatch.setattr("pqrs_claro.wave2_convert.converted_path", lambda *a: path)
    assert apply_conversions(tmp_path, tmp_path) == {".doc": 1}
    assert not apply_conversions(tmp_path, tmp_path)
    with closing(open_corpus_master(m, readonly=True)) as db:
        original, derived, ext, review = db.execute(
            "SELECT source_sha,derived_sha,ext,needs_review FROM wave2_derivatives "
            "JOIN documents USING(doc_id)"
        ).fetchone()
        assert (original, derived) == (
            hashlib.sha256(data).hexdigest(),
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        assert (ext, review) == (".doc", 1)
    assert verify_corpus_text(m, t)["docs_indexed"] == 1


def test_case_reference_only_when_unique_and_tagged():
    from pqrs_claro.wave2_classification import explicit_case_reference

    assert explicit_case_reference("Contrato 4567890", "Valor 123456") is None
    assert explicit_case_reference("Radicado 123456", "OTRS 567890") is None
    assert explicit_case_reference("Oficio", "Radicado No. 123456-23") == ("radicado", "123456-23")


def test_review_flag_survives_tabular_retrieval_and_citations(tmp_path):
    from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
    from pqrs_claro.corpus_tabular import extract_corpus_tabular
    from pqrs_claro.unified_retriever import UnifiedRetriever

    m, _ = _catalog(
        tmp_path,
        {
            "Matriz.csv": b"Contrato,Valor,Contratista\n"
            b"4500134128,1345678,Hidrologia\n4500134150,4567890,Suelos\n"
        },
    )
    extract_corpus_tabular(m, tmp_path / "tabular_store.sqlite", workers=1)
    with closing(open_corpus_master(m)) as db:
        db.execute("UPDATE documents SET needs_review=1")
        db.commit()
        did = db.execute("SELECT doc_id FROM documents").fetchone()[0]
    with UnifiedRetriever(tmp_path) as retriever:
        res = retriever.retrieve(
            "Matriz 4500134128 valor contratista",
            lanes=("tabular",),
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        assert res.candidates and res.candidates[0]["needs_review"]
    bridge = UnifiedCorpusBridge(tmp_path)
    assert bridge.get(did)["pages"][0]["needs_review"]
    _, chunks = bridge.resolve_selected([did], None, ["oficios-pqrs-z-p2"])
    assert chunks and all(row["needs_review"] for row in chunks)


def test_single_collection_uses_document_index_before_limit(tmp_path, monkeypatch):
    from pqrs_claro import unified_retriever as engine

    m, t = _catalog(tmp_path, {"Referencia.txt": b"El contrato incluye una prorroga contractual."})
    extract_corpus_text(m, t, workers=1)
    trace = []

    def traced(*args, **kwargs):
        conn = open_corpus_text(*args, **kwargs)
        conn.set_trace_callback(trace.append)
        return conn

    monkeypatch.setattr(engine, "open_corpus_text", traced)
    with engine.UnifiedRetriever(tmp_path, use_vectors=False) as retriever:

        def search(collection):
            return retriever.retrieve(
                "prorroga contractual",
                allowed_collection_ids=[collection],
                lanes=("documental",),
                use_ai_planner=False,
                use_ai_reranker=False,
            ).candidates

        assert search("oficios-pqrs-z-p2")
        assert not search("actas-z-p3")
        assert any(
            "blocks_fts MATCH" in sql and "INDEXED BY idx_locations_doc_id" in sql for sql in trace
        )
        with closing(open_corpus_master(m)) as db:
            db.execute("DROP INDEX idx_locations_doc_id")
        assert search("oficios-pqrs-z-p2")
        assert not search("actas-z-p3")
