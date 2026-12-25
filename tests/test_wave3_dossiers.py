"""Pruebas privadas sintéticas de identidad, trazabilidad y alcance sin llamadas de red."""

import json
import sqlite3
from contextlib import closing

import pytest

from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog, open_corpus_master
from pqrs_claro.corpus_text import extract_corpus_text, open_corpus_text
from pqrs_claro.retrieval_local import DossierQuery, _role
from pqrs_claro.unified_retriever import UnifiedRetriever
from pqrs_claro.wave3_dossiers import _labelled_ids, _paired, find_related, rebuild_links
from tests.test_corpus_extraction import _make_text_pdf


def test_recognize_only_typed_identifiers():
    assert _labelled_ids("ASCON25-701, BUPPE 2024-123. Contrato 121-2024.") == {
        ("contract_no", "121-2024"),
        ("project_code", "ASCON-25-701"),
        ("project_code", "BUPPE-2024-123"),
    }
    assert _labelled_ids("pedido SAP N° 4500134128 y contrato CO1.PCCNTR.123.") == {
        ("order_no", "4500134128"),
        ("secop_id", "CO1.PCCNTR.123"),
    }
    assert _labelled_ids("Contrato CO1.PCCNTR.4500134128") == {
        ("secop_id", "CO1.PCCNTR.4500134128")
    }
    assert not _labelled_ids("Valor 4500134128, cuenta 8000000000, contrato 2025, CO1.PCCNTR.1.2")


def test_rejects_mixed_identifiers_in_one_quote_or_title():
    query = DossierQuery.from_query("Pago del contrato CO1.PCCNTR.123")
    assert query.inspect({"title": "CO1.PCCNTR.123"}, "CO1.PCCNTR.123 y CO1.PCCNTR.124") is None
    assert query.inspect({"title": "CO1.PCCNTR.123 y CO1.PCCNTR.124"}) is None
    query = DossierQuery.from_query("Pago de CO1.PCCNTR.123 en ASCON25-111")
    assert query.inspect({"title": "ASCON25-111"}, "Pedido SAP 4500134128") is None
    assert query.inspect({"title": "ASCON25-111"})["contract_match"] == "project_only"


def test_avoid_incidental_cross_references():
    a, b = "CO1.PCCNTR.123", "4500134128"
    assert _paired(f"Contrato {a}. Pedido SAP {b}", a, b)
    assert _paired(f"Pedido {b} corresponde al contrato {a}", a, b)
    assert not _paired(f"{a} no corresponde al pedido {b}", a, b)
    assert not _paired(f"Contrato {a} de otro proyecto. Pedido {b}", a, b)
    assert not _paired(f"Contrato {a}\nPedido ajeno {b}", a, b)


@pytest.mark.parametrize(
    "title,role",
    [
        ("Comprobante_de_egreso_001", "comprobante_egreso"),
        ("Orden de pago Núm. 123", "orden_pago"),
        ("Factura electrónica de venta", "factura"),
        ("CDP 123", "crp_cdp"),
        ("Ejecución financiera", "ejecucion_financiera"),
        ("Acta de liquidación convenio", "liquidacion"),
        ("Prórroga del convenio", "prorroga"),
        ("Acta de inicio convenio", "acta_inicio"),
    ],
)
def test_dossier_roles(title, role):
    assert _role(title) == role


SCOPES = ("dependencias-ascon", "actas-z-p3")
QUERY = "Giros del contrato CO1.PCCNTR.123"
CUTOFF = "2025-02-01"


@pytest.fixture()
def corpus(tmp_path):
    root = tmp_path / "stage"
    root.mkdir()
    (root / "origen.json").write_text(
        json.dumps({"source": str(tmp_path / "prior")}), encoding="utf-8"
    )
    docs = tmp_path / "docs"
    docs.mkdir()
    bills = tmp_path / "payments"
    bills.mkdir()
    _make_text_pdf(
        docs / "Minuta.pdf",
        ["Contrato CO1.PCCNTR.123. Pedido SAP 4500134128. Firmado el 10 de enero de 2025."],
    )
    _make_text_pdf(
        docs / "Acta.pdf",
        ["Acta de inicio. Contrato CO1.PCCNTR.123. Firmado el 20 de enero de 2025."],
    )
    _make_text_pdf(
        docs / "Fuente ajena.pdf",
        ["Dos contratos: CO1.PCCNTR.167 y CO1.PCCNTR.123 en la misma lista."],
    )
    _make_text_pdf(
        bills / "Liquidacion.pdf",
        ["Acta de liquidacion del pedido SAP 4500134128. Firmado el 4 de mayo de 2025."],
    )
    _make_text_pdf(
        bills / "Comprobante.pdf",
        ["Comprobante de egreso. Pedido SAP 4500134128. Firmado el 12 de enero de 2025."],
    )
    _make_text_pdf(
        bills / "Orden de pago.pdf",
        ["Orden de pago del pedido SAP 4500134128. Firmado el 10 de enero de 2025."],
    )
    _make_text_pdf(
        bills / "Factura.pdf", ["Factura del pedido SAP 4500134128. Firmado el 9 de enero de 2025."]
    )
    _make_text_pdf(
        bills / "Giro del homonimo.pdf",
        ["Giros del pedido SAP 4500134199. Mismo proveedor. Mismo proyecto."],
    )
    _make_text_pdf(
        bills / "Cruce.pdf",
        ["Contrato CO1.PCCNTR.999. Pedido SAP 4500134199. Firmado el 10 de enero de 2025."],
    )
    master = root / "corpus_master.sqlite"
    with CorpusCatalog(master) as catalog:
        for folder, collection in zip((docs, bills), SCOPES, strict=True):
            ingest_local_folder(
                catalog,
                folder,
                root_id=folder.name,
                label="Demo",
                collection_id=collection,
                sensitivity="contractual_general",
            )
    extract_corpus_text(master, root / "corpus_text.sqlite", workers=1)
    rebuild_links(root)
    return root


def _links(root, query=QUERY, scope=SCOPES, sha=None, cutoff=CUTOFF):
    q = DossierQuery.from_query(query, cutoff)
    with (
        closing(open_corpus_master(root / "corpus_master.sqlite", readonly=True)) as master,
        closing(open_corpus_text(root / "corpus_text.sqlite", readonly=True)) as text,
    ):
        hits = find_related(master, text, q, scope, sha)
        titles = dict(master.execute("SELECT doc_id,title FROM documents"))
        return {titles[did]: item for did, item in hits.items()}


def test_bridge_expansion_and_time_scope(corpus):
    result = rebuild_links(corpus)
    assert result["documents_with_references"] == 8
    links = _links(corpus)
    assert set(links) == {"Minuta", "Acta", "Comprobante", "Orden de pago", "Factura"}
    assert links["Comprobante"]["match"]["link_source"] == links["Minuta"]["chunk"]
    assert links["Comprobante"]["match"]["contract_match"] == "linked"
    assert links["Acta"]["match"]["contract_match"] == "exact"
    assert set(_links(corpus, scope=SCOPES[:1])) == {"Minuta", "Acta"}
    assert not _links(corpus, scope=SCOPES[1:])
    assert "Liquidacion" in _links(corpus, cutoff="2025-12-01")
    assert "Acta" in _links(corpus, query="Inicio pedido SAP 4500134128")
    with closing(sqlite3.connect(corpus / "corpus_master.sqlite")) as db:
        sha = db.execute("SELECT sha256 FROM documents WHERE title='Minuta'").fetchone()[0]
    assert set(_links(corpus, sha=sha)) == {"Acta"}


def test_retrieval_dossier_roles_and_linked_block_citations(corpus):
    with UnifiedRetriever(corpus, use_vectors=False) as engine:
        hits = engine.retrieve(
            QUERY,
            reference_date=CUTOFF,
            lanes=("documental",),
            allowed_collection_ids=SCOPES,
            use_ai_planner=False,
            use_ai_reranker=False,
        ).candidates
    by_title = {r["title"]: r for r in hits}
    payment = by_title["Comprobante"]
    assert payment["retrieval_metadata"]["dossier_role"] == "comprobante_egreso"
    assert payment["retrieval_metadata"]["link_source"] == by_title["Minuta"]["chunk_id"]
    assert "Liquidacion" not in by_title
    assert "Giro del homonimo" not in by_title
    assert "Fuente ajena" not in by_title
    _, chunks = UnifiedCorpusBridge(corpus).resolve_selected(
        [c["source_id"] for c in hits],
        None,
        SCOPES,
        chunk_ids=[c["chunk_id"] for c in hits],
        verify_sha=True,
    )
    assert {c["chunk_id"]: c["quote"] for c in chunks} == {c["chunk_id"]: c["quote"] for c in hits}


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE documents SET sensitivity='restricted_pii' WHERE title='Minuta'",
        "UPDATE documents SET case_id='case-2' WHERE title='Minuta'",
        "UPDATE documents SET needs_review=1 WHERE title='Minuta'",
        "UPDATE documents SET title='Otro pedido 4500134199' WHERE title='Minuta'",
        "UPDATE documents SET catalog_validity='superseded' WHERE title='Minuta'",
        "UPDATE documents SET sha256='changed' WHERE title='Minuta'",
        "UPDATE wave3_links SET role='peticion_pqrs' WHERE ref='CO1.PCCNTR.123'",
        "UPDATE document_locations SET is_active=0 WHERE original_filename='Minuta.pdf'",
    ],
)
def test_no_bridge_from_review_private_or_stale(corpus, change):
    with closing(sqlite3.connect(corpus / "corpus_master.sqlite")) as master:
        master.execute(change)
        master.commit()
    assert "Comprobante" not in _links(corpus)


def test_each_active_location_must_support_the_same_pair(corpus):
    with closing(sqlite3.connect(corpus / "corpus_master.sqlite")) as master:
        master.execute(
            """INSERT INTO document_locations
                (loc_id, doc_id, root_id, collection_id, logical_path,
                 original_filename, sensitivity_override)
               SELECT 'zzz', doc_id, root_id, collection_id,
                      'Pedido 4500134199/Minuta.pdf', original_filename, sensitivity_override
               FROM document_locations WHERE original_filename='Minuta.pdf'"""
        )
        master.commit()
    assert "Comprobante" not in _links(corpus)


def test_no_bridge_if_competing_secop_id(corpus):
    with closing(sqlite3.connect(corpus / "corpus_text.sqlite")) as t:
        import hashlib

        txt = "Contrato CO1.PCCNTR.999. Pedido SAP 4500134128. Firmado el 10 de enero de 2025."
        t.execute(
            "UPDATE document_pages SET literal_text=? WHERE literal_text LIKE '%CO1.PCCNTR.999%'",
            (txt,),
        )
        t.execute(
            "UPDATE document_blocks SET clean_text=?,literal_sha256=? "
            "WHERE clean_text LIKE '%CO1.PCCNTR.999%'",
            (txt, hashlib.sha256(txt.encode()).hexdigest()),
        )
        t.commit()
    rebuild_links(corpus)
    assert "Comprobante" not in _links(corpus)


def test_no_mutating_active_or_origin(corpus, monkeypatch):
    monkeypatch.setenv("PQRS_CLARO_CORPUS_DIR", str(corpus))
    with pytest.raises(ValueError, match="inactiva"):
        rebuild_links(corpus)


def test_table_coverage_checks_fingerprint_and_never_infers_across_rows(tmp_path):
    from pqrs_claro.corpus_tabular import init_tabular_store
    from scripts.wave3_dossiers import _table_coverage

    with closing(init_tabular_store(tmp_path / "tabular_store.sqlite")) as db:
        db.execute(
            """INSERT INTO workbooks VALUES
               ('one','hash','matriz.xlsx','.xlsx',1,3,'version','2025-04-20')"""
        )
        db.execute(
            """INSERT INTO workbook_sheets VALUES
               ('s','one',1,'Pagos',1,4,3,0,'[]','[]','fingerprint')"""
        )
        db.executemany(
            "INSERT INTO sheet_rows VALUES ('s',?,'{}',?)",
            [
                (1, "Contrato CO1.PCCNTR.123"),
                (2, "Pago sin código"),
                (3, "Contratos CO1.PCCNTR.124 y CO1.PCCNTR.123"),
            ],
        )
        db.commit()
    labels = {"CO1.PCCNTR.123"}
    matched, stats = _table_coverage(tmp_path, {"one": "hash"}, labels)
    assert matched == {"one"}
    assert stats["rows_matching"] == 1
    assert stats["ambiguous_rows"] == 1
    assert _table_coverage(tmp_path, {"one": "stale"}, labels)[0] == set()
