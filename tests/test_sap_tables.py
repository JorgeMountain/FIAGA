"""Filas sintéticas sin expedientes ni credenciales de la aplicación."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import replace

import pytest

from pqrs_claro.sap_tables import contract_ref, iter_tables, verify_table, verify_tables


@pytest.fixture
def book(tmp_path):
    with closing(sqlite3.connect(tmp_path / "tabular_store.sqlite")) as db:
        db.executescript("""
        CREATE TABLE workbook_sheets(sheet_id TEXT PRIMARY KEY,doc_id TEXT,
            sheet_index INTEGER,columns_json TEXT);
        CREATE TABLE sheet_rows(sheet_id TEXT,excel_row_num INTEGER,row_json TEXT,
            row_text TEXT,PRIMARY KEY(sheet_id,excel_row_num));
        """)
    return tmp_path


def add(book, doc, index, rows):
    sid = f"{doc}:sheet:{index}"
    with closing(sqlite3.connect(book / "tabular_store.sqlite")) as db:
        names = list(dict.fromkeys(h for row in rows for h in row))
        db.execute(
            "INSERT INTO workbook_sheets VALUES (?,?,?,?)", (sid, doc, index, json.dumps(names))
        )
        for n, values in enumerate(rows, 2):
            text = " | ".join(f"{k}: {v}" for k, v in values.items())
            db.execute(
                "INSERT INTO sheet_rows VALUES (?,?,?,?)", (sid, n, json.dumps(values), text)
            )
        db.commit()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" SG 8000-2024 ", "SG-8000-2024"),
        ("21_00001", ""),
        ("Contrato N° 114 de 2024", "114-2024"),
        ("S-CI-314-2025", "S-CI-314-2025"),
        ("21000000-9999-2025", "21000000-9999-2025"),
        ("123/2024", "123-2024"),
        ("2025", ""),
        ("Nombre 11223344", ""),
        ("140-2024 / 140-2025", ""),
        ("CO1.PCCNTR.1234567", ""),
    ],
)
def test_contract_names(raw, expected):
    assert contract_ref(raw) == expected


def test_matrix_projection_only_links_explicit_scope(book):
    detail = {
        "Convenio o referencia": "115 de 2024",
        "Fila en hoja 34": "7",
        "Contrato informado": "123456",
        "Proyecto": "ASCON24-653",
        "CRP del gasto": "1234567890",
    }
    add(
        book,
        "a",
        6,
        [
            {**detail, "Alcance del vínculo": "Convenio y proyecto"},
            {**detail, "Alcance del vínculo": "Solo proyecto"},
            detail,
        ],
    )
    a, b, c = iter_tables(book, {"a"}, Counter())
    assert set(a.refs) == {
        ("contract_no", "115-2024"),
        ("service_contract", "123456"),
        ("ascon", "ASCON-24-653"),
        ("matrix_row", "34-7"),
        ("crp", "1234567890"),
    }
    for other in b, c:
        assert not {"matrix_row", "contract_no"}.intersection(dict(other.refs))
        assert ("service_contract", "123456") in other.refs


def test_crossed_matrix_rejects_conflicts_and_does_not_parse_unrelated_text(book):
    row = {
        "Fila en 34": "8",
        "Convenio o contrato": "456-2025",
        "SECOP II y modalidad documentada": "CO1.PCCNTR.9876543 Convenio firmado.",
        "Observaciones": "Correo de soporte del pedido 4500888999.",
    }
    add(
        book,
        "a",
        11,
        [
            row,
            {**row, "SECOP II y modalidad documentada": "CO1.PCCNTR.9876543, CO1.PCCNTR.0007654"},
        ],
    )
    data = list(iter_tables(book, {"a"}, Counter()))
    assert set(data[0].refs) == {
        ("matrix_row", "34-8"),
        ("secop_id", "CO1.PCCNTR.9876543"),
        ("contract_no", "456-2025"),
    }
    assert all(row.review and "secop_id" not in dict(row.refs) for row in data[1:])


@pytest.mark.parametrize(
    ("label", "code", "expected"),
    [
        ("Proyecto código", "BUPPE2025-51234", ("buppe", "BUPPE-2025-51234")),
        ("Proyecto código", "PI2024-12345", ("project", "PI2024-12345")),
        ("Proyecto código", "EDNOF24-1234", ("project", "EDNOF24-1234")),
        ("Elemento PEP", "CV12345678", ("project", "CV12345678")),
    ],
)
def test_accounting_record_not_transfer(book, label, code, expected):
    row = {
        label: code,
        "Tipo movimiento": "EGRESO",
        "Tipo operación": "BASE",
        "Fecha": "2025-02-03",
        "Valor": "425000",
        "Documento pago": "7123456789",
        "Comprobante Tesorería": "456123",
        "Documento referencia SAP": "2712345678-2025",
        "Referencia SAP": "2512345678",
        "Orden pedido": "4500123456",
    }
    add(book, "a", 2, [row])
    (result,) = iter_tables(book, {"a"}, Counter())
    assert expected in result.refs and ("payment_doc", "7123456789") in result.refs
    assert ("sap_doc", "2712345678-2025") in result.refs
    assert ("sap_ref", "2512345678") in result.refs
    assert ("order_no", "4500123456") in result.refs
    assert ("movement", "EGRESO") in result.refs
    assert ("booking_date", "2025-02-03") in result.refs
    assert (
        result.receipt == "456123" and not result.paid_on and not result.amount and not result.paid
    )


def test_single_order_and_documented_year(book):
    add(
        book,
        "a",
        3,
        [
            {"Pedido SAP": "8000001234"},
            {"No. documento de pago": "7123456789", "Ej. documento pago": "2024"},
            {"No. documento de pago": "7123456789", "Ejercicio": "2025"},
        ],
    )
    a, b, c = iter_tables(book, {"a"}, Counter())
    assert a.refs == (("order_no", "8000001234"),)
    assert ("fiscal_year", "2024") in b.refs
    assert "fiscal_year" not in dict(c.refs)


def test_paid_needs_issuer_receipt_currency_completed_and_dated_transaction(book):
    row = {
        "Pedido SAP": "4500999888",
        "Comprobante de egreso": "123456",
        "Fecha de pago": "12/4/2024",
        "Valor girado": "4500,75",
        "Moneda": "COP",
        "Pagador": "Universidad de Antioquia",
        "Estado del giro": "Realizado",
    }
    reasons = [
        {"Moneda": "USD"},
        {"Pagador": "Contraparte"},
        {"Estado del giro": "Pendiente"},
        {"Fecha de pago": "2025-02-31"},
        {"Valor girado": "0"},
        {"Comprobante de egreso": "NO"},
        {"Observaciones": "Reversado"},
        {"Tipo movimiento": "INGRESO"},
    ]
    add(book, "a", 4, [row, *[{**row, **r} for r in reasons]])
    first, *others = iter_tables(book, {"a"}, Counter())
    assert first.paid and first.amount == "4500.75" and first.paid_on == "2024-04-12"
    assert len(others) == len(reasons) and not any(e.paid for e in others)


def test_scope_integrity_and_multiple_locators(book):
    add(book, "a", 1, [{"Pedido": "4500111122"}, {"Pedido": "4500111133"}])
    add(book, "b", 1, [{"Pedido": "4500111144"}])
    assert not list(iter_tables(book, set(), Counter()))
    a, b = iter_tables(book, {"a"}, Counter())
    assert a.locator == "a:sheet:1:2"
    assert verify_table(book, a)
    assert verify_tables(book, [a, b, replace(a, doc_id="b"), replace(a, paid=True)]) == {a, b}
    assert not verify_table(book, replace(a, locator="bad"))
    with closing(sqlite3.connect(book / "tabular_store.sqlite")) as db:
        db.execute("UPDATE sheet_rows SET row_text='' WHERE excel_row_num=2")
        db.commit()
    assert verify_tables(book, [a, b]) == {b}


def test_same_record_separates_process_and_notice(book):
    add(
        book,
        "a",
        11,
        [
            {
                "Contrato": "123456",
                "CRP": "1000555555",
                "ID del proceso": "CO1.REQ.6543210",
                "Enlace SECOP II": "https://ejemplo.test/?noticeUID=CO1.NTC.9999999",
            }
        ],
    )
    (entry,) = iter_tables(book, {"a"}, Counter())
    assert ("process", "CO1.REQ.6543210") in entry.refs
    assert ("notice", "CO1.NTC.9999999") in entry.refs
    assert not entry.review and not entry.paid


@pytest.mark.parametrize("reason", ["Anulación", "Reverso", "Rechazado", "Devolución", "Anulado"])
def test_reversed_or_voided_documents_are_not_receipts(book, reason):
    add(
        book,
        "a",
        9,
        [
            {
                "Documento pago": "7112345678",
                "Pedido": "4500123456",
                "Comprobante de tesorería": "654321",
                "Tipo movimiento": "EGRESO",
                "Nota": reason,
            }
        ],
    )
    (entry,) = iter_tables(book, {"a"}, Counter())
    assert entry.review and not entry.receipt and not entry.paid
    assert verify_table(book, entry)
