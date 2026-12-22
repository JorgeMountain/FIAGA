"""Escenarios sintéticos. Ninguna identidad ni valor del archivo operativo."""

import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from pqrs_claro import sap_treasury as treasury
from pqrs_claro.sap_review import Link
from pqrs_claro.sap_types import Entry

CID = "CO1.PCCNTR.123456"
REPORT = dict(start="2025-01-01", end="2025-12-31")
SCOPE = {"allowed_collection_ids": ["example"], "case_id": "x"}
PROJECT = ("ascon", "ASCON-25-555")
SOURCE = Entry(
    "sheet",
    "id:10",
    (
        PROJECT,
        ("movement", "EGRESO"),
        ("operation", "BASE"),
        ("booking_date", "2025-03-11"),
        ("payment_doc", "1234567890"),
    ),
    "987654",
)
LINK = Link(CID, PROJECT, REPORT["start"], REPORT["end"], SOURCE, None)
SAMPLE = """Comprobante de Egreso: 987654
Documento de pago SAP: 1234567890
Pagador: Universidad de Antioquia
Beneficiario: Proveedor Ficticio
Concepto: Prestación de servicios
Contrato: CO1.PCCNTR.123456
Fecha de pago: 2025-03-14
Valor pagado: COP 100000
Estado: Pagado"""


def _run(monkeypatch, *documents, paths=(LINK,), entry=SOURCE):
    def simulated(bridge, scope, terms, verified):
        for i, doc in enumerate(documents):
            if any(n in doc for n in terms):
                yield "doc" + str(i), 1, "a" * 64, treasury._extract(doc)

    monkeypatch.setattr(treasury, "_hits", simulated)
    audit = {}
    bridge = SimpleNamespace(corpus_dir=".")
    row = (LINK, entry, "2025-03-11", "inside")
    result = treasury.reconcile(bridge, SCOPE, REPORT, paths, [row], [row], audit=audit)
    assert "FICTICIO" not in json.dumps([result, audit]).upper()
    return result


def test_receipt_and_duplicate(monkeypatch):
    r = _run(monkeypatch, SAMPLE, SAMPLE)
    assert r["original_receipts"] == r["verified_payments"] == r["beneficiaries"] == 1
    assert r["receipts_checked"] == r["payment_documents_checked"] == 1
    assert r["duplicates"] == 1 and r["ambiguous"] == 0


@pytest.mark.parametrize(
    "note,kind",
    [
        ("Reverso del comprobante de egreso: 987654", "reversals"),
        ("Devolución del documento de pago SAP: 1234567890", "refunds"),
        ("Anulación de comprobante de egreso 987654", "cancellations"),
    ],
)
def test_follow_up_for_unlisted_receipt(monkeypatch, note, kind):
    source = Entry(SOURCE.doc_id, SOURCE.locator, SOURCE.refs)
    assert _run(monkeypatch, SAMPLE, entry=source)["verified_payments"] == 1
    r = _run(monkeypatch, SAMPLE, note, entry=source)
    assert r[kind] == 1 and r["verified_payments"] == 0


@pytest.mark.parametrize(
    "before,after",
    [
        ("Fecha de pago", "Fecha contable"),
        ("2025-03-14", "2024-03-14"),
        ("2025-03-14", "2025-02-30"),
        ("COP 100000", "COP -10000"),
        ("Universidad de Antioquia", "Otro pagador"),
        ("Pagador:", "No pagador:"),
        ("Proveedor Ficticio", "Universidad de Antioquia"),
        ("Proveedor Ficticio", "Pendiente"),
        ("Estado: Pagado", "Estado: No pagado"),
        ("Concepto", "Observación"),
        ("Contrato: " + CID, "Referencia histórica: " + CID),
        ("Estado: Pagado", "Estado: Pagado\nEstado: Suspendido"),
        ("Estado: Pagado", "Estado: Pagado\nPagador: Entidad ajena"),
        ("Contrato: " + CID, "Proyecto: ASCON-25-555"),
        (CID, "CO1.PCCNTR.123459"),
        ("1234567890", "1234567891"),
        ("987654", "987653"),
        ("Comprobante de Egreso", "Solicitud de Pago"),
        ("Comprobante de Egreso", "Informe financiero\nComprobante de Egreso"),
        ("Estado: Pagado", "Estado: Pagado\nContrato: CO1.PCCNTR.876543"),
        ("Estado: Pagado", "Estado: Pagado\nValor pagado: COP 200000"),
        ("Estado: Pagado", "Estado: Pagado\nBeneficiario: Proveedor Diferente"),
    ],
)
def test_unsafe(monkeypatch, before, after):
    r = _run(monkeypatch, SAMPLE.replace(before, after))
    assert r["verified_payments"] == r["beneficiaries"] == r["advances"] == 0


def test_advance_not_final(monkeypatch):
    r = _run(monkeypatch, SAMPLE.replace("Prestación de servicios", "Anticipo de servicios"))
    assert r["verified_payments"] == 0 and r["advances"] == 1


def test_unique_order(monkeypatch):
    order = ("order_no", "4500000202")
    doc = SAMPLE.replace("Contrato: " + CID, "Pedido SAP: " + order[1])
    a = Link(CID, order, LINK.start, LINK.end, SOURCE, None)
    b = Link(CID + "7", order, LINK.start, LINK.end, SOURCE, None)
    assert _run(monkeypatch, doc, paths=(LINK, a))["verified_payments"] == 1
    assert _run(monkeypatch, doc, paths=(LINK, a, b))["verified_payments"] == 0


@pytest.mark.parametrize(
    "status,expected",
    [("Anulado", "cancellations"), ("Reversado", "reversals"), ("Devuelto", "refunds")],
)
def test_adjustment(monkeypatch, status, expected):
    r = _run(monkeypatch, SAMPLE, SAMPLE.replace("Estado: Pagado", "Estado: " + status))
    assert r[expected] == 1 and r["verified_payments"] == 0


@pytest.mark.parametrize("value", ["100000", "Ficticio", "servicios", "2025-03-14"])
def test_incompatible_copies(monkeypatch, value):
    r = _run(
        monkeypatch, SAMPLE, SAMPLE.replace(value, value + "0" if value == "100000" else "Distinto")
    )
    assert r["ambiguous"] and not r["verified_payments"]


def test_unavailable(tmp_path):
    row = (LINK, SOURCE, "2025-03-11", "inside")
    r = treasury.reconcile(SimpleNamespace(corpus_dir=tmp_path), SCOPE, REPORT, [LINK], [row], [])
    assert r["unavailable"] and not r["verified_payments"]
    assert not list(tmp_path.iterdir())


def test_local_inventory_is_diagnostic_only(tmp_path):
    from scripts.wave3b_treasury import scan

    archive = tmp_path / "archive"
    archive.mkdir()
    inventory = tmp_path / "inventory.sqlite"
    with sqlite3.connect(inventory) as db:
        db.execute("""CREATE TABLE procedencias(id,ruta_original,ruta_destino,sha256,extension,
                    tesoreria,estado,sensible)""")
        for i in range(6):
            p = (tmp_path if i == 3 else archive) / f"persona-{i}.txt"
            payload = f"confidencial {min(i, 4)} 987654".encode()
            p.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            raw = "ASCON_25-555" if i == 0 else "recibo_1234567890"
            db.execute(
                "INSERT INTO procedencias VALUES (?,?,?,?,?,?,?,?)",
                (
                    i,
                    raw,
                    str(p),
                    "f" * 64 if i == 2 else digest,
                    "txt",
                    0,
                    "omitido" if i == 1 else "copiado",
                    int(i == 5),
                ),
            )
    targets = dict(receipts=["987654"], payments=["1234567890"], projects=["ASCON25-555"])
    result = scan(inventory, archive, targets)
    assert result["stats"]["files"] == 3
    assert result["stats"]["txt_outside"] == result["stats"]["txt_changed"] == 1
    assert result["stats"]["matched_files"] == 1
    assert result["stats"]["possible_vouchers"] == 0
    assert not any(s in json.dumps(result) for s in ("confidencial", "persona"))


def test_authentication(tmp_path, monkeypatch):
    import pymupdf

    from pqrs_claro import sap_review

    pdf = tmp_path / "v.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((60, 70), SAMPLE)
        doc.save(pdf)
    with pymupdf.open(pdf) as doc:
        text = doc[0].get_text("text", sort=True)
    sqlite3.connect(tmp_path / "corpus_master.sqlite").close()
    with sqlite3.connect(tmp_path / "corpus_text.sqlite") as db:
        db.executescript("""
        CREATE VIRTUAL TABLE blocks_fts USING fts5(doc_id UNINDEXED,page_no UNINDEXED,clean_text);
        CREATE TABLE document_text_meta(doc_id,sha256,text_origin,any_page_needs_review);
        CREATE TABLE document_pages(doc_id,page_no,method,needs_review,literal_text);
        """)
        for did, method in [("ok", "native"), ("hidden", "native"), ("optical", "ocr")]:
            db.execute("INSERT INTO blocks_fts VALUES (?,1,?)", (did, text))
            db.execute("INSERT INTO document_text_meta VALUES (?, 'xx', ?, 0)", (did, method))
            db.execute("INSERT INTO document_pages VALUES (?,1,?,0,?)", (did, method, text))
    monkeypatch.setattr(
        sap_review, "_visible", lambda b, m, s, e, *_: pdf if e.doc_id == "ok" else False
    )
    row = LINK, SOURCE, "2025-03-11", "inside"
    params = SimpleNamespace(corpus_dir=tmp_path), SCOPE, REPORT, [LINK], [row], []
    stats = treasury.reconcile(*params)
    assert stats["candidate_pages"] == stats["verified_payments"] == 1
    with sqlite3.connect(tmp_path / "corpus_text.sqlite") as db:
        db.execute("UPDATE document_pages SET literal_text=replace(literal_text,'100000','180000')")
    assert treasury.reconcile(*params)["verified_payments"] == 0
