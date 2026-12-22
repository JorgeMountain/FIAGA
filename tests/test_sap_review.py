"""Cruce con documentos sintéticos. Ninguna prueba necesita el archivo institucional."""

import hashlib
import json
import sqlite3
from collections import Counter
from dataclasses import replace

import pytest

from pqrs_claro import sap_index as index
from pqrs_claro.sap_citations import _hash, paragraphs
from pqrs_claro.sap_review import Link, _join, _paths, _targets, _visible
from pqrs_claro.sap_types import Entry

CID = "CO1.PCCNTR.101001"
PROJECT = ("ascon", "ASCON-24-123")
ROW = ("matrix_row", "34-7")
REF = ("contract_no", "123-2024")
ORDER = ("order_no", "4500123456")
DOC = ("payment_doc", "2500124056")
E = Entry("matrix", "sht_matrix_006:9", (PROJECT, REF, ROW))
C = Entry("matrix", "sht_matrix_011:7", (("secop_id", CID), REF, ROW))
A = Link(CID, PROJECT, "2024-02-01", "2024-12-31", E, C)
INFO = {
    "doc_id": "matrix",
    "sheet_name": "34 Convenios",
    "start": "2024-01-01",
    "end": "2025-05-31",
    "columns": {"id": "Contrato"},
    "rows": [
        dict(
            reason="",
            official_id=CID,
            excel_row_num=7,
            match="ID coincidente",
            data={"Contrato": "123 de 2024"},
        )
    ],
}
T = {
    "34-7": (
        CID,
        REF[1],
        {"fecha_de_inicio_del_contrato": A.start, "fecha_de_fin_del_contrato": A.end},
    )
}


def movement(*keys, day="2024-04-14", number="103428", kind="EGRESO"):
    return Entry(
        "ledger",
        "sht_ledger_001:3",
        (*keys, ("booking_date", day), ("movement", kind), ("operation", "BASE")),
        receipt=number,
    )


def run(items, anchors=(A,), extra=()):
    return _join(anchors, items, INFO, T, set(), extra)[0]


def test_bind_inventory_and_skip_conflicts():
    r = dict(id_contrato=CID, classification={"decision": "include"})
    for data, expected in (
        (dict(rows=[r]), 1),
        (dict(rows=[r], other_rows=[r]), 0),
        (dict(rows=[dict(r, classification={"decision": "pending"})]), 0),
    ):
        b = json.dumps(data).encode()
        assert len(_targets(INFO, b, hashlib.sha256(b).hexdigest())[0]) == expected
    b = json.dumps(dict(rows=[r])).encode()
    with pytest.raises(ValueError):
        _targets(INFO, b, "x")
    report = dict(INFO, rows=[dict(INFO["rows"][0], match="ID coincidente. Cuantía diferente")])
    assert _targets(report, b, hashlib.sha256(b).hexdigest()) == ({}, {CID})


def test_matrix_cross_requires_same_book_row_and_contract():
    assert _paths([E, C], INFO, T)[1] == [A]
    for altered in (
        replace(E, doc_id="other"),
        replace(E, review=True),
        replace(E, refs=(ROW, PROJECT, ("contract_no", "991-2024"))),
        replace(E, refs=(("matrix_row", "34-8"), REF, PROJECT)),
    ):
        assert not _paths([altered, C], INFO, T)[1]
    assert not _paths([E], INFO, T)[1]
    assert not _paths([E, replace(C, review=True)], INFO, T)[1]


def test_orders_payments_and_project_are_distinct():
    record = movement(PROJECT, DOC)
    sap = movement(PROJECT, ORDER, ("payment_doc", "100020003"), number="")
    stats = run([record, replace(record, doc_id="copy"), sap])
    assert stats["payment_documents"] == 2
    assert stats["sap_references"] == 1
    assert stats["accounting_receipts"] == stats["inside_dates"] == 1
    assert stats["direct_sap_receipts"] == stats["direct_payments"] == 0
    assert not run([record, replace(record, review=True)])["direct_payments"]


def test_another_contract_using_same_project_blocks_the_path():
    stats = run(
        [movement(PROJECT, DOC), Entry("other", "x", (PROJECT, ("secop_id", "CO1.PCCNTR.555")))]
    )
    assert stats["ambiguous"] == 1
    assert stats["accounting_receipts"] == stats["contracts"] == 0


def test_join_receipts_by_payment_document_and_exercise():
    sap = movement(PROJECT, ORDER, DOC, number="")
    receipt = movement(DOC)
    assert run([sap], extra=[receipt])["direct_sap_receipts"] == 1
    for other in (
        movement(DOC, day="2025-01-02"),
        movement(("sap_doc", DOC[1])),
        movement(DOC, ("ascon", "ASCON-24-999")),
        replace(receipt, review=True),
    ):
        assert not run([sap], extra=[other])["direct_sap_receipts"]


def test_outside_execution_is_not_outside_the_requested_period():
    stats = run(
        [
            movement(PROJECT, day="2025-02-25"),
            movement(PROJECT, number="101923", day="2025-06-11"),
            movement(PROJECT, number="123456", kind="INGRESO"),
            movement(PROJECT, number="234560", day=""),
            replace(movement(PROJECT, number="456789"), review=True),
        ]
    )
    assert stats["outside_dates"] == stats["accounting_receipts"] == 1
    assert stats["inside_dates"] == 0


def test_direct_payment_has_to_be_unique_even_if_duplicated():
    a = replace(A, ref=ORDER, cross=None)
    paid = replace(movement(ORDER), amount="2500", paid_on="2024-04-15", paid=True)
    assert run([paid, replace(paid, doc_id="copy")], [a])["direct_payments"] == 1
    assert not run([paid, replace(paid, amount="2600")], [a])["direct_payments"]
    assert not run([replace(paid, paid_on="2025-01-03")], [a])["direct_payments"]
    assert not run([replace(paid, refs=(PROJECT,))])["direct_payments"]


def test_index_rejects_stale_version_and_preserves_keys(tmp_path):
    with sqlite3.connect(":memory:") as db:
        db.executescript(index._SCHEMA)
        db.execute("insert into meta values(?,?)", (index.VERSION, index._stamp(tmp_path)))
        index._insert(db, [E, C], {"matrix": "SHA"}, "tabular", Counter())
        assert list(index.candidates(db, [PROJECT, ROW])) == [
            ("tabular", "SHA", E),
            ("tabular", "SHA", C),
        ]
        assert not list(index.candidates(db, [("sap_doc", PROJECT[1])]))
        index.check(db, tmp_path)
        (tmp_path / "corpus_master.sqlite").write_text("changed")
        with pytest.raises(ValueError):
            index.check(db, tmp_path)


def test_no_source_from_input_or_another_case():
    class Bridge:
        def _query_doc_record(self, *args, **kwargs):
            return self.row

    bridge = Bridge()
    scope = dict(case_id="x", allowed_collection_ids=["approved"], input_sha="petition")
    for row in (
        None,
        dict(sha256="petition"),
        dict(sha256="old"),
        dict(sha256="SHA", lane="tabular", case_id="other"),
    ):
        bridge.row = row
        assert not _visible(
            bridge,
            None,
            scope,
            E,
            "petition" if row and row["sha256"] == "petition" else "SHA",
            "tabular",
        )


def test_missing_and_altered_citations_remove_the_example():
    def source(kind, text):
        detail = dict(
            kind=kind,
            reference=REF[1],
            row=ROW[1],
            project="ASCON24-123",
            official=CID,
            literal=_hash(text),
        )
        return dict(chunk_id=kind, source_id="x", quote=text, sap_citation=detail)

    a = source("project", "Proyecto: ASCON24-123")
    b = source("cross", CID)
    assert paragraphs([a, b], "inventory")[0]["cited_chunk_ids"] == [
        "inventory",
        "cross",
        "project",
    ]
    for items in (
        [a],
        [a, b, b],
        [dict(a, quote="ASCON24-123 cambiado"), b],
        [dict(a, needs_review=True), b],
        [dict(a, source_id="y"), b],
    ):
        assert not paragraphs(items, "inventory")
