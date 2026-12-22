"""Pruebas con identificadores ficticios y extracción literal de texto."""

import hashlib
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import replace

import pytest

from pqrs_claro.corpus_text import init_corpus_text
from pqrs_claro.sap_text import _parse, iter_text, verify_text

PROOF = """Comprobante de egreso No. CE-2208
Pedido SAP 4500123456
Contrato 21231234-78912345-2025
Ordenante: Universidad de Antioquia
Estado de pago: pagado
Fecha del pago: 21/12/2025
Valor girado: $ 1.234.567,89 COP"""


def _parse_one(raw):
    return _parse("d", "b", raw)


def test_contract_order_and_proof():
    rows = _parse_one(PROOF)
    assert len(rows) == 1
    result = next(iter(rows))
    assert result.paid and not result.review
    assert result.receipt == "CE-2208"
    assert result.paid_on == "2025-12-21"
    assert result.amount == "1234567.89"
    assert dict(result.refs) == dict(contract_no="21231234-78912345-2025", order_no="4500123456")


@pytest.mark.parametrize(
    "source",
    [
        PROOF.replace("Ordenante", "Beneficiario"),
        PROOF.replace("pagado", "aprobado"),
        PROOF.replace("pagado", "no realizado"),
        PROOF.replace("21/12", "35/12"),
        PROOF.replace("$ 1.234.567,89 COP", "USD 500"),
        PROOF.replace("$ 1.234.567,89 COP", "-100 COP"),
        PROOF.replace("$ 1.234.567,89 COP", "0 COP"),
        PROOF.replace("$ 1.234.567,89 COP", "1.123 COP"),
        PROOF.replace("Valor girado", "Valor contratado"),
        PROOF.replace("Comprobante de egreso", "Orden de pago"),
        PROOF + "\nComprobante de pago 22221",
        PROOF + "\nPedido 8000111222",
        PROOF + "\nValor pagado: 880.000,00 COP",
        PROOF + "\nFecha del pago: 2025-01-01",
        PROOF + "\nPago anulado",
        PROOF + "\nSolicitud de desembolso",
        PROOF + "\nOperación reversada",
        PROOF + "\nBeneficiario: Universidad de Antioquia",
        "Extractos independientes para cotejo\n" + PROOF,
    ],
)
def test_no_false_confirmation(source):
    assert not any(e.paid for e in _parse_one(source))


@pytest.mark.parametrize(
    "source",
    [
        "Contrato 111-2025 y otro pedido 4500123456",
        "Contrato 111-2025\nEste es un asunto diferente.\nPedido 4500123456",
        "Contrato 111-2025, sin relación con el pedido 4500123456",
        "Contrato 111-2025\n\nPedido 4500123456",
        "Contrato 111-2025 y contrato 222-2025 | Pedido 4500123456",
        "Contrato 111-2025. Beneficiario 4500123456",
        "Ejemplo: contrato 111-2025 | pedido 4500123456",
    ],
)
def test_coincidences_not_links(source):
    assert not any(len(e.refs) > 1 for e in _parse_one(source))


def test_never_derive_sap_from_phone_url_or_inner_id():
    for source in [
        "Datos del teléfono 4500112233",
        "https://demo.org/?pedido=4500112233",
        "Contrato 21213244-4500112233-2025",
        "CO1.PCCNTR.4500112233",
        "Orden 45001122333",
        "C.C. 4500112233",
        "Pedido 4500112233-01",
    ]:
        assert not _parse_one(source)


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "Orden de pedido No.4500556677 Contrato 21213244-4500112233-2025",
            {"order_no": "4500556677", "contract_no": "21213244-4500112233-2025"},
        ),
        (
            "Pedido SAP 8000112233, Contrato SG 1234-2024, CO1.REQ.1111222",
            {"order_no": "8000112233", "contract_no": "SG-1234-2024", "process": "CO1.REQ.1111222"},
        ),
        ("Convenio 121 de 2024 ASCON24-112", {"contract_no": "121-2024", "ascon": "ASCON-24-112"}),
        ("PEP A12-3456 Pedido 8000112233", {"project": "A12-3456", "order_no": "8000112233"}),
        (
            "Pedido 4500123456 | Documento SAP 1234567890 ejercicio 2024",
            {"sap_doc": "1234567890-2024", "order_no": "4500123456"},
        ),
        (
            "Contrato de servicios 12345 CRP 1234567890",
            {"service_contract": "12345", "crp": "1234567890"},
        ),
        (
            "Pedido 4500123456 CO1.PCCNTR.1234567",
            {"secop_id": "CO1.PCCNTR.1234567", "order_no": "4500123456"},
        ),
    ],
)
def test_explicit_links(text, expected):
    assert any(dict(row.refs) == expected for row in _parse_one(text))


def test_proof_invalidated_by_reversal_outside_block():
    page = PROOF + "\nNota de tesorería. Operación anulada."
    assert not any(e.paid for e in _parse("d", "b", PROOF, page_text=page))


def _document(folder, doc, text, method="native"):
    with closing(init_corpus_text(folder / "corpus_text.sqlite")) as db:
        with db:
            db.execute(
                """INSERT INTO document_text_meta
            (doc_id,sha256,page_count,char_count,text_origin,ocr_quality_tier,
             extractor_version,extracted_at) VALUES (?,?,1,?,?,?,'test','now')""",
                (doc, "b" * 64, len(text), method, method),
            )
            db.execute(
                "INSERT INTO document_pages VALUES(?,1,?,0,?,?,?)",
                (doc, method, len(text), len(text.splitlines()), text),
            )
            db.execute(
                "INSERT INTO document_blocks VALUES(?,?,1,1,1,?,'',?,?)",
                (
                    "b" + doc,
                    doc,
                    len(text.splitlines()),
                    text,
                    hashlib.sha256(text.encode()).hexdigest(),
                ),
            )
            db.execute("INSERT INTO blocks_fts VALUES(?,?,1,'',?)", ("b" + doc, doc, text))


def test_respects_allowed_docs_review_flags_and_literal_hash(tmp_path):
    _document(tmp_path, "private", PROOF)
    _document(tmp_path, "allowed", PROOF)
    _document(tmp_path, "scan", PROOF, method="ocr")
    assert not list(iter_text(tmp_path, set(), Counter()))
    stats = Counter()
    rows = list(iter_text(tmp_path, {"allowed", "scan"}, stats))
    assert {r.doc_id for r in rows} == {"allowed", "scan"}
    assert stats["text_paid"] == 1
    assert all(verify_text(tmp_path, r) for r in rows)
    row = next(r for r in rows if r.paid)
    assert row.doc_id == "allowed"
    assert not verify_text(tmp_path, replace(row, amount="0"))
    with closing(sqlite3.connect(tmp_path / "corpus_text.sqlite")) as con:
        with con:
            con.execute("UPDATE document_pages SET literal_text='alterado' WHERE doc_id='allowed'")
    assert not verify_text(tmp_path, row)


def test_master_review_overrides_clean_native_receipt(tmp_path):
    _document(tmp_path, "marked", PROOF)
    with closing(sqlite3.connect(tmp_path / "corpus_master.sqlite")) as db:
        with db:
            db.execute("CREATE TABLE documents(doc_id,needs_review)")
            db.execute("INSERT INTO documents VALUES ('marked',1)")
    rows = list(iter_text(tmp_path, {"marked"}, Counter()))
    assert rows and all(e.review and not e.paid for e in rows)
