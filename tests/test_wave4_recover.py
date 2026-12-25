"""Pruebas sintéticas del rescate puntual sin publicar el expediente completo."""

import hashlib

import pytest

from scripts.wave4_recover import _cell, _excel, _hints, _lines, _publish


def _read(value):
    return list(_lines(value))


def test_pdf_form_and_unrelated_personal_number():
    page = """PEDIDO / CONTRATO
UNIVERSIDAD DE ANTIOQUIA
Nro. Pedido / Contrato:
4500000055
Fecha inicio:
17-05-2024
Fecha fin:
30-11-2024
Nombre y documento del proveedor
PERSONA EJEMPLO 1023456789
Mi correo es persona@ejemplo.invalid
Valor total:
1.500.000"""
    result = _read(page)
    assert (3, 4, "orden", "Nro. Pedido / Contrato:\n4500000055") in result
    assert (5, 6, "fecha", "Fecha inicio:\n17-05-2024") in result
    assert (12, 13, "valor", "Valor total:\n1.500.000") in result
    for a, b, k, v in result:
        assert v in "\n".join(page.splitlines()[a - 1 : b])
        assert not any(x in v for x in ("PERSONA", "1023456789", "@"))


@pytest.mark.parametrize(
    "value",
    [
        "Solicitud de pago\nNro. Pedido / Contrato:\n1023456789",
        "Contrato 21000123-1023456789-2025",
        "Contrato 21000123-102345-2025-1023456789",
        "Nómina. Valor total $ 5.000.000",
        "Identificación de beneficiario 1023456789",
        "Borrador. Valor del contrato $ 1.200.000",
        "Valor total:\n1.000.000",
        "Cédula 1023456789 | correo persona@example.invalid",
    ],
)
def test_not_attached_to_unverified_context(value):
    assert all(
        k == "clase" and not any(ch.isdigit() for ch in literal)
        for _, _, k, literal in _read(value)
    )


def test_topic_and_reference_are_not_results(tmp_path):
    hints = _hints(["Tercero/Pólizas/ASCON24-110/Contrato 4600000201 Persona Ejemplo.docx"])
    assert "ASCON24-110" in hints and "4600000201" in hints
    assert not any("ejemplo" in v.lower() for v in hints)
    result = _publish(tmp_path, dict(source_id="a", source_sha="a" * 64), [], hints)
    assert result["tipo"] == "localizador" and not result["locations"]
    assert "Solo localización" in (tmp_path / result["filename"]).read_text(encoding="utf8")


def test_ocr_is_only_a_locator_and_the_evidence_does_not_include_path(tmp_path):
    literal = "Contrato 4600000201 de 2025"
    cite = dict(method="ocr", page=2, line=4, last_line=4, kind="contrato", literal=literal)
    first = _publish(tmp_path, dict(source_id="b", source_sha="b" * 64), [cite], ["tesoreria"])
    assert first["tipo"] == "localizador"
    cite["method"] = "pdf"
    second = _publish(tmp_path, dict(source_id="c", source_sha="c" * 64), [cite], ["tesoreria"])
    assert second["tipo"] == "evidencia"
    text = (tmp_path / second["filename"]).read_text(encoding="utf8")
    assert literal in text and "tesoreria" not in text
    assert second["locations"][0]["literal_sha256"] == hashlib.sha256(literal.encode()).hexdigest()
    assert "literal" not in second["locations"][0]
    assert not _publish(tmp_path, dict(source_id="d", source_sha="d" * 64), [], [])["sha256"]


def test_no_free_excel_persons():
    assert _cell("N° contrato", "4600000201 de 2025") == "contrato"
    assert _cell("Valor del contrato", "2250000") == "valor"
    assert _cell("Fecha inicio", "2025-03-02") == "fecha"
    assert not _cell("Nombre de la entidad contratante", "Persona Ejemplo")
    assert not _cell("Valor bruto", "50000")
    assert not _cell("NIT Contratante", "1023456789")
    assert not _cell("N° contrato", "1023456789")


def test_extract_sheet(tmp_path):
    from pqrs_claro.financial_sheets import _write

    path = tmp_path / "a.xlsx"
    _write(
        path,
        {
            1: {
                1: {0: "N° contrato", 1: "NIT Contratante", 2: "Valor del contrato"},
                3: {0: "4600000201 de 2025", 1: "1023456789", 2: "2250000"},
            }
        },
    )
    result = list(_excel(path, "x", hashlib.sha256(path.read_bytes()).hexdigest()))
    assert {(d["column"], d["row"]) for d in result} == {("A", 3), ("C", 3)}
    assert all("1023456789" not in d["literal"] for d in result)


def test_only_closed_slices_without_data(tmp_path):
    import json

    from scripts.wave4_recover import _selected, _slices

    root = tmp_path / "batch"
    root.mkdir()
    row = dict(source_id="d", source_sha="a" * 64, filename=None, sha256=None, tipo="sin_datos")
    (root / "slice-001.json").write_text(
        json.dumps([row, {**row, "source_id": "b", "tipo": "localizador"}])
    )
    (root / "manifest.json").write_text(json.dumps([{**row, "source_id": "other"}]))
    assert _selected(_slices(tmp_path)) == {"d": "a" * 64}
    with pytest.raises(ValueError):
        _selected([row, row])
    with pytest.raises(ValueError):
        _selected([{**row, "filename": "derivative.txt"}])


def test_extended_ps_and_negative_context():
    from scripts.wave4_recover import _extra_fields

    label = "ADICIÓN Y PRÓRROGA AL CONTRATO DE PRESTACIÓN DE SERVICIOS N°21000000-\n"
    for suffix in ("01A0001-PS-12345-2025", "011111-PS-12345-2025"):
        text = label + suffix
        assert list(_extra_fields(text, upgrade=True)) == [(1, 2, "contrato", text)]
    assert not list(_extra_fields(label + "1023456789-2025", upgrade=True))
    assert not list(_extra_fields("BORRADOR " + label + "01A0001-PS-12345-2025", upgrade=True))


def test_upgrade_needs_material_field(tmp_path):
    import pymupdf

    from scripts.wave4_recover import _upgrade_job

    p = tmp_path / "original.pdf"
    output = tmp_path / "upgrades"
    output.mkdir()

    def extract(text):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((60, 70), text)
            p.write_bytes(doc.tobytes())
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        return _upgrade_job(("doc_a", sha, ".pdf", p, ["ASCON24-555"], output))

    assert not extract("Contrato SAP: 4500000065")
    assert not list(output.iterdir())
    result = extract("Contrato SAP: 4500000065\nPlazo de ejecución: 12 meses")
    assert result["tipo"] == "evidencia"
    assert "plazo" in {loc["kind"] for loc in result["locations"]}
    with pytest.raises(ValueError):
        _upgrade_job(("doc_a", "a" * 64, ".pdf", p, ["ASCON24-555"], output))


@pytest.mark.parametrize(
    "entry",
    [
        "Reconocimiento por pago de Transporte Pedido 4500000001 Factura TAXI 12345",
        "Reclasificación por pago de servicios de impresión Pedido 4500000002 Factura CC_123",
    ],
)
def test_internal_transfer_project_not_individual(tmp_path, entry):
    from pqrs_claro.financial_sheets import _write
    from scripts.wave4_recover import _transfer_rows

    path = tmp_path / "source.xlsx"
    headers = {
        0: "Código del proyecto pagador",
        1: "Código del proyecto beneficiario",
        2: "Concepto",
        3: "Valor de la transferencia",
        4: "Correo electrónico",
        5: "Elija la gestión que se solicita para la transferencia",
    }
    data = {
        0: "[ASCON24-777] ASCON24-777",
        1: "DEPTO22-11 - FONDO FACULTAD (CV25123456)",
        2: entry,
        3: "12345.67",
        4: "someone@example.invalid",
        5: "Gestión del proceso completo",
    }
    _write(
        path,
        {
            1: {
                1: headers,
                2: data,
                3: {**data, 2: entry + " Pago a Persona Nombre"},
                4: {**data, 0: ""},
                5: {**data, 3: ""},
                6: {**data, 5: ""},
            }
        },
    )
    found = list(_transfer_rows(path, "x", hashlib.sha256(path.read_bytes()).hexdigest()))
    assert {r["row"] for r in found} == {2}
    assert [r["kind"] for r in found] == [
        "proyecto_pagador",
        "proyecto_receptor",
        "concepto_solicitud",
        "valor_solicitado",
        "solicitud",
    ]
    assert found[1]["literal"] == data[1]
    assert all("@" not in r["literal"] and "Persona" not in r["literal"] for r in found)
