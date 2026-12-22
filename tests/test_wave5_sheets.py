"""Casos sintéticos. Los importes son registros de hoja, no pagos acreditados."""

import json
import sqlite3
from contextlib import closing
from io import BytesIO
from zipfile import ZipFile

import pytest

from pqrs_claro import wave2_archive
from pqrs_claro.corpus_master import CorpusCatalog, doc_id_from_sha256
from pqrs_claro.corpus_tabular import extract_xlsx_file, init_tabular_store
from pqrs_claro.corpus_text import init_corpus_text
from pqrs_claro.financial_recovery import _index, _register
from pqrs_claro.financial_sheets import _write
from scripts.wave4_install import load_items
from scripts.wave5_sheets import _hash
from scripts.wave5_sheets_audit import audit
from scripts.wave5_sheets_extract import _choose, _project, _role
from scripts.wave5_sheets_install import (
    _load,
    _review_original,
    _verify_manifest_item,
    install,
    register,
)
from scripts.wave5_sheets_keys import _key, _row_keys, _scan
from scripts.wave5_sheets_matches import _movement, _shape
from scripts.wave5_sheets_overflow import _keys
from scripts.wave5_sheets_overflow import _scan as _overflow
from scripts.wave5_sheets_stage import _sparse, run_one
from scripts.wave5_sheets_suffix import _project as _suffix_project


def test_distinct_reference_kinds():
    assert _suffix_project("ASCON24-123_ANEXO") == ("ascon", "ASCON-24-123")
    assert not _key("proyecto", "ASCON24-123_ANEXO")
    assert not _suffix_project("texto ASCON24-123_ANEXO")
    assert _key("documento pago", "1234567890") == ("payment_doc", "1234567890")
    assert _key("comprobante tesoreria", "123456") == ("receipt", "123456")
    assert _key("proyecto", "ASCON24-123 DEMOSTRACIÓN") == ("ascon", "ASCON-24-123")
    assert _key("proyecto", "EDNOF24-1234") == ("project", "EDNOF24-1234")
    assert _key("contrato", "CO1.PCCNTR.123456") == ("secop_id", "CO1.PCCNTR.123456")
    assert _key("pedido", "4500000001") == ("order_no", "4500000001")
    assert _key("referencia sap", "1234567890") == ("sap_doc", "1234567890")
    assert not _key("identificacion", "1234567890")
    assert not _key("numero de soporte", "1234567890")
    labels = {0: "tipo de soporte", 1: "numero de soporte"}
    assert _row_keys(labels, {0: "Documento de pago", 1: "1234567890"}) == {
        ("payment_doc", "1234567890")
    }
    assert not _row_keys(labels, {0: "Identificación", 1: "1234567890"})


def test_read_visible_coordinates_only(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.wave5_sheets_keys.MAX_ROWS_PER_SHEET", 1)
    rows = {1: {0: "Proyecto", 1: "Documento pago", 2: "Identificación"}}
    rows.update({i: {0: "ASCON-24-123", 1: "1000000001", 2: "1023456789"} for i in range(2, 20)})
    src = _book(tmp_path, rows)
    with ZipFile(src) as z:
        xml = z.read("xl/worksheets/sheet1.xml")
    xml = xml.replace(b"<sheetData>", b'<cols><col min="2" max="2" hidden="1"/></cols><sheetData>')
    xml = xml.replace(b'<row r="17">', b'<row r="17" hidden="1">')
    xml = xml.replace(b'<c r="A18" t="inlineStr">', b'<c r="A18" t="inlineStr"><f>1</f>')
    records = _scan(BytesIO(xml), [])
    assert set(records) == {("ascon", "ASCON-24-123", i) for i in range(2, 20) if i not in {17, 18}}
    found = _overflow(BytesIO(xml), [], _keys({"project": ["ASCON-24-123"]}), limit=16)
    assert found["tail_body"] == 3 and found["tail_hidden"] == 1


def test_compare_requires_same_row_project():
    row = {
        "Código Proyecto": "ASCON24-123",
        "Tipo Movimiento": "EGRESO",
        "Fecha": "2024-01-10",
        "Valor": "600",
        "DOCUMENTO PAGO": "1000000001",
    }
    labels = _shape(row)
    targets = {
        "project": {"ASCON-24-123"},
        "payment": {"1000000001"},
        "sap": set(),
        "contract": set(),
        "receipt": set(),
    }
    key, fields, _ = _movement(row, labels, targets)
    assert key[1] == "egreso" and fields == (("documento pago", "payment", "1000000001"),)
    assert _movement({**row, "Código Proyecto": ""}, labels, targets) is None


def _book(tmp_path, rows, *, index=1):
    src = tmp_path / "source.xlsx"
    _write(src, {index: rows})
    return src


def _data(path):
    return extract_xlsx_file(path, "test", _hash(path), "book.xlsx", ".xlsx")


def _run(tmp_path, path):
    work = tmp_path / "work"
    for name in ("ready", "cache"):
        (work / name).mkdir(parents=True)
    return work, run_one((work, _hash(path), "xlsx", path, ["Contratos/ASCON24-555.xlsx"]))


def test_complete_round_trip_and_changed_packet(tmp_path):
    src = _book(tmp_path, {2: {0: "Contrato", 1: "Valor total"}, 5: {0: "4500000001", 1: "50000"}})
    work, record = _run(tmp_path, src)
    assert record["reason"] == "ready"
    restored = _load(work, record, "original.xlsx")
    assert restored.sheets == _data(src).sheets
    assert restored.doc_id == doc_id_from_sha256(_hash(src))
    assert restored.filename == "original.xlsx"
    (work / "ready" / (record["source_sha"] + ".z")).write_bytes(b"cambio")
    with pytest.raises(ValueError):
        _load(work, record, "original.xlsx")


def test_review_cross_cell_context(tmp_path):
    src = _book(
        tmp_path,
        {
            1: {0: "Concepto", 1: "Código del convenio en la unidad de ejecución"},
            3: {0: "CTA", 1: "12345678"},
        },
    )
    work, rec = _run(tmp_path, src)
    assert rec["reason"] == "ready"
    assert _review_original(work, src, rec, "original.xlsx") == "cross_cell"


def test_sparse_copy_preserves_row_numbers_and_formulas(tmp_path):
    src = _book(tmp_path, {1: {0: "Pedido", 1: "Valor"}, 9: {0: "4500000001", 1: "500"}})
    padded, slim = tmp_path / "padded.xlsx", tmp_path / "slim.xlsx"
    with ZipFile(src) as book, ZipFile(padded, "x") as z:
        for name in book.namelist():
            xml = book.read(name)
            if name.endswith("sheet1.xml"):
                xml = xml.replace(
                    b'<row r="9">',
                    b'<row r="2"><c r="A2"/></row><row r="3" hidden="1"></row>'
                    b'<row r="4"><c r="A4"><f>1+2</f></c></row><row r="9">',
                )
            z.writestr(name, xml)
    _sparse(padded, slim, min_bytes=0)
    with ZipFile(slim) as z:
        xml = z.read("xl/worksheets/sheet1.xml")
        assert b'<row r="2">' not in xml
        assert b'<row r="3" hidden="1">' in xml and b"<f>1+2</f>" in xml
    assert _data(padded).sheets == _data(slim).sheets == _data(src).sheets


def test_projection_preserves_origin_and_removes_identifiers(tmp_path):
    src = _book(
        tmp_path,
        {
            3: {1: "PEDIDO", 2: "CLIENTE", 3: "NIT", 4: "VALOR"},
            9: {1: "4500000001", 2: "PERSONA EJEMPLO", 3: "1023456789", 4: "50000"},
            13: {1: "4500000002", 2: "PERSONA EJEMPLO", 3: "1034567890", 4: "30000"},
        },
        index=2,
    )
    work, record = _run(tmp_path, src)
    item = record["extract"]
    assert item["tipo"] == "evidencia" and item["rows"] == 2
    assert "cache_sha" not in record
    path = work / item["filename"]
    assert path.name == f"FIAGA-Matriz-{_hash(src)[:16]}.xlsx"
    assert _hash(path) == item["sha256"] != _hash(src)
    _verify_manifest_item(work, record, item)
    with ZipFile(path) as z:
        assert z.comment == _hash(src).encode()
        assert all(
            b"PERSONA" not in z.read(n) and b"1023456789" not in z.read(n) for n in z.namelist()
        )
    s = _data(path).sheets[0]
    assert s.header_row_num == 3 and s.sheet_index == 2
    assert [(n, vals) for n, vals, _ in s.rows] == [
        (9, {"PEDIDO": "4500000001", "VALOR": "50000"}),
        (13, {"PEDIDO": "4500000002", "VALOR": "30000"}),
    ]
    with pytest.raises(ValueError):
        _verify_manifest_item(work, record, {**item, "filename": "../source.xlsx"})


@pytest.mark.parametrize("reason", ["hidden", "hidden_column", "hidden_sheet", "formula", "epoch"])
def test_omit_nonvisible_and_cached_cells(tmp_path, reason):
    src = _book(
        tmp_path,
        {
            1: {0: "N° contrato", 1: "Valor total", 2: "NIT"},
            2: {0: "4500000001", 1: "500", 2: "1023456789"},
        },
    )
    path = tmp_path / "modified.xlsx"
    with ZipFile(src) as origin, ZipFile(path, "x") as out:
        for name in origin.namelist():
            text = origin.read(name).decode()
            if "sheet1.xml" in name:
                if reason == "hidden":
                    text = text.replace('<row r="2">', '<row r="2" hidden="1">')
                elif reason == "hidden_column":
                    text = text.replace(
                        "<sheetData>", '<cols><col min="1" max="1" hidden="1"/></cols><sheetData>'
                    )
                elif reason == "formula":
                    text = text.replace(
                        '<c r="B2" t="inlineStr"><is><t>500</t></is></c>',
                        '<c r="B2"><f>1+499</f><v>500</v></c>',
                    )
            if name == "xl/workbook.xml":
                if reason == "hidden_sheet":
                    text = text.replace("<sheet name=", '<sheet state="hidden" name=')
                if reason == "epoch":
                    text = text.replace("<sheets>", '<workbookPr date1904="1"/><sheets>')
            out.writestr(name, text)
    assert not _project(path, _data(path))


def test_exclude_repeated_identifier_and_personal_ledger():
    data = {"Pedido": "4500000001", "NIT": "4500000001", "Valor": "5000"}
    roles = {label: (i, _role(label)) for i, label in enumerate(data) if _role(label)}
    assert not _choose(data, roles, {"NIT"}, set())
    assert not _choose({**data, "NIT": "56789", "Observación": "Nómina"}, roles, {"NIT"}, set())
    assert not _choose({**data, "NIT": "56789", "Valor": "=1+2"}, roles, {"NIT"}, set())


def test_transfer_is_only_a_request(tmp_path):
    src = _book(
        tmp_path,
        {
            1: {
                0: "Código del proyecto pagador",
                1: "Concepto",
                2: "Valor de la transferencia",
                3: "Elija la gestión que se solicita para la transferencia",
                4: "Correo electrónico",
            },
            5: {
                0: "ASCON24-555",
                1: "Reconocimiento por pago de Transporte Pedido 4500000001 Factura TAXI 12345",
                2: "15000",
                3: "Gestión del proceso completo",
                4: "test@example.invalid",
            },
        },
    )
    projected = _project(src, _data(src))
    assert projected[1][5][0] == "ASCON24-555"
    assert "@" not in json.dumps(projected)
    assert "Reconocimiento por pago" in projected[1][5][1]


def test_nominal_rows_not_published(tmp_path):
    src = _book(
        tmp_path,
        {
            1: {0: "Estudiante", 1: "NIT", 2: "Valor", 3: "Fecha"},
            2: {0: "PERSONA EJEMPLO", 1: "1023456789", 2: "500000", 3: "2025-01-02"},
        },
    )
    work, record = _run(tmp_path, src)
    assert record["extract"]["tipo"] == "localizador" and record["reason"] != "ready"
    data = (work / record["extract"]["filename"]).read_text(encoding="utf8")
    assert "PERSONA" not in data and "1023456789" not in data
    assert _hash(src) in data and "Solo localización" in data


def test_integration_staged_catalog_only_unrestricted(tmp_path):
    folder, root, work = (tmp_path / p for p in ("corpus", "mirror", "hojas"))
    for path in (folder, root, work / "cache", work / "ready", work / "status"):
        path.mkdir(parents=True)
    (folder / "origen.json").write_text(json.dumps({"source": str(tmp_path / "original")}))
    master = folder / "corpus_master.sqlite"
    with CorpusCatalog(master) as cat:
        cat.register_root(
            root_id="espejo_z_d", label="Espejo", connector_type="espejo_z_pg", base_path=str(root)
        )
    init_corpus_text(folder / "corpus_text.sqlite").close()
    tab = folder / "tabular_store.sqlite"
    init_tabular_store(tab).close()
    rows, expected, shas = [], {}, []
    root = root / "sin_prioridad"
    root.mkdir()
    for index, material in enumerate(
        (
            {
                1: {1: {0: "Contrato", 1: "Valor"}, 3: {0: "4500000001", 1: "1000"}},
                2: {1: {0: "Encabezado"}},
            },
            {
                1: {
                    1: {0: "Contrato", 1: "Valor", 2: "NIT"},
                    3: {0: "4500000002", 1: "2000", 2: "1023456789"},
                }
            },
            {1: {1: {0: "Contrato", 1: "Valor"}}},
        ),
        1,
    ):
        src = root / str(index)
        _write(src, material)
        sha = _hash(src)
        shas.append(sha)
        src = src.rename(root / (sha + ".xlsx"))
        alias = f"Z:/Contratos/Compra {index}.xlsx"
        rec = run_one((work, sha, "xlsx", src, [alias]))
        (work / "status" / (sha + ".json")).write_text(json.dumps(rec), encoding="utf8")
        rows.append(
            (
                index,
                sha,
                alias,
                4,
                "xlsx",
                src.stat().st_size,
                "unidad",
                "original",
                "copiado",
                str(src),
            )
        )
        if index > 1:
            expected[doc_id_from_sha256(sha)] = (sha, str(root), src.name)
    arc = tmp_path / "archivo.sqlite"
    temp = tmp_path / "temp.sqlite"
    with closing(sqlite3.connect(temp)) as db:
        wave2_archive._capture(db, rows)
    wave2_archive.finish(temp, arc)
    sel = tmp_path / "selection.json"
    sel.write_text(json.dumps(shas))
    assert register(folder, arc, sel)["docs_new"] == 3
    assert register(folder, arc, sel)["registered"] == 3
    with pytest.raises(ValueError, match="procesamiento"):
        install(folder, work, arc, sel)
    (work / "stage.json").write_text("{}")
    counts = install(folder, work, arc, sel)
    assert counts["full_books"] == counts["full_rows"] == counts["full_sheets"] == 1
    assert counts["evidencia"] == counts["localizador"] == 1
    with closing(sqlite3.connect(tab)) as db:
        assert db.execute("SELECT doc_id FROM workbooks").fetchall() == [
            (doc_id_from_sha256(shas[0]),)
        ]
    with closing(sqlite3.connect(master)) as db:
        assert {
            r[0]
            for r in db.execute("SELECT doc_id FROM documents WHERE extract_status='excluded_pii'")
        } == set(expected)
    assert audit(folder, sel)["indexed_rows"] == 1
    entries, markers, _ = load_items(folder, "hojas", expected)
    _register(folder, entries, root="archivo_5_extractos", locators=markers)
    _index(folder, entries)
    assert audit(folder, sel, derivatives=True)["indexed_rows"] == 2
