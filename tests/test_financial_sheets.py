"""Control sintético del rescate granular de libros en revisión."""

from zipfile import ZipFile

import pytest

from pqrs_claro import financial_sheets as fs


def _source(tmp_path, data):
    original = tmp_path / "original.xlsx"
    fs._write(original, data)
    return original


def _edit(path, member, before, after):
    with ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    assert before in parts[member]
    parts[member] = parts[member].replace(before, after)
    with ZipFile(path, "w") as z:
        for n, b in parts.items():
            z.writestr(n, b)


def test_filtered_projection_keeps_original_coordinates(tmp_path):
    original = _source(
        tmp_path,
        {
            1: {1: {0: "Nombre", 1: "Salario"}, 2: {0: "Persona Privada", 1: "320000"}},
            2: {
                4: {
                    0: "Cédula",
                    1: "Fecha de pago",
                    2: "Valor pagado",
                    3: "Cuenta bancaria",
                    4: "Contrato",
                    5: "Contratista",
                    6: "Observaciones",
                    7: "Correo personal",
                },
                8: {
                    0: "1098765432",
                    1: "2025-10-14",
                    2: "1098765432",
                    3: "111100002222",
                    4: "CO1.PCCNTR.6543210",
                    5: "María Ejemplo",
                    6: "Se pagó a la cuenta personal",
                    7: "test@example.org",
                },
                10: {1: "2025-10-17", 2: "89000", 5: "Sin vínculo", 6: "Comunicación interna"},
                13: {1: "2025-10-18", 2: "200000", 6: "Comprobante de nómina"},
            },
        },
    )
    before = fs._digest(original)
    projected, stats = fs.project(original, "Comprobantes")
    assert stats["rows"] == 2
    assert set(projected) == {2}
    assert projected[2][8] == {1: "2025-10-14", 4: "CO1.PCCNTR.6543210", 5: "María Ejemplo"}
    assert projected[2][10] == {1: "2025-10-17", 2: "89000"}
    output = tmp_path / "clean.xlsx"
    fs._write(output, projected)
    fs._validate(output, projected)
    assert fs._digest(original) == before
    with ZipFile(output) as z:
        assert not any(n.endswith(".bin") or "docProps" in n for n in z.namelist())
        data = b"".join(z.read(n) for n in z.namelist())
        assert b"1098765432" not in data and b"test@example.org" not in data
        assert b"111100002222" not in data and b"Sin v" not in data
        assert b'r="E8"' in data and b'r="C10"' in data


@pytest.mark.parametrize(
    "key",
    [
        "NIT",
        "C.C.",
        "Nombre",
        "Detalles",
        "Telefono",
        "Celular",
        "Referencia",
        "No. cuenta bancaria",
        "Cuenta de ahorros",
        "Fecha de nacimiento",
        "Observaciones",
        "Salario",
        "EPS",
        "Valor de nómina",
        "Cuenta de mayor",
        "Nº identificación",
    ],
)
def test_no_ambiguous_headers(key):
    assert not fs._kind(key)


def test_ledger_amount_is_not_payment(tmp_path):
    original = _source(
        tmp_path,
        {
            1: {
                1: {
                    0: "Nº documento de pago",
                    1: "Fecha de actualización del control presu",
                    2: "Contra presupuesto p. importe verific. en",
                    3: "Referencia",
                    4: "Cuenta de mayor",
                },
                2: {
                    0: "8901234567",
                    1: "2025-01-01",
                    2: "-14900",
                    3: "1122334455",
                    4: "1234567890",
                },
            }
        },
    )
    data, stats = fs.project(original, "Egresos")
    assert stats["rows"] == 1
    assert data[1][2] == {0: "8901234567", 1: "2025-01-01", 2: "-14900"}
    assert data[1][1][2] == "Contra presupuesto p. importe verific. en"


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("amount", "=1+4"),
        ("amount", "+1"),
        ("party", "Usuario@example.org"),
        ("amount", "3101234567"),
        ("contract", "CC-99999999"),
        ("doc", "tel3011234567"),
        ("project", "Nombre de una persona"),
        ("date", "2025-02-31"),
        ("party", "Empleado CC"),
    ],
)
def test_no_untrusted_values(kind, value):
    assert not fs._value(kind, value)


def test_ignore_hidden_and_formula_cells(tmp_path):
    data = {
        1: {0: "Fecha", 1: "Valor", 2: "Contrato"},
        2: {0: "2025-02-21", 1: "500", 2: "456-2025"},
        8: {0: "2025-02-22", 1: "800", 2: "457-2025"},
    }
    path = _source(tmp_path, {1: data, 2: data})
    _edit(path, "xl/workbook.xml", b'name="Hoja 2"', b'name="Hoja 2" state="veryHidden"')
    sheet = "xl/worksheets/sheet1.xml"
    _edit(path, sheet, b'<row r="8">', b'<row r="8" hidden="1">')
    _edit(
        path,
        sheet,
        b'<c r="B2" t="inlineStr"><is><t>500</t></is></c>',
        b'<c r="B2"><f>250*2</f><v>500</v></c>',
    )
    data, stats = fs.project(path, "Comprobantes")
    assert (
        stats["rows"] == 1
        and stats["hidden"] == 1
        and data[1][2] == {0: "2025-02-21", 2: "456-2025"}
    )


def test_hash_and_output_guard(tmp_path):
    original = _source(
        tmp_path, {1: {1: {0: "Fecha", 1: "Valor"}, 2: {0: "2025-01-31", 1: "40000"}}}
    )
    folder = tmp_path / "out"
    folder.mkdir()

    def job(sha):
        row = (
            "doc_test",
            sha,
            ".xlsx",
            "Pagos",
            "excluded",
            "excluded_pii",
            tmp_path,
            original.name,
        )
        return row, tmp_path, folder, None, False

    with pytest.raises(ValueError):
        fs._item(job("0" * 64))
    entry = fs._item(job(fs._digest(original)))
    assert entry["stats"]["rows"] == 1 and entry["filename"].startswith("FIAGA-Matriz-")
    assert fs._digest(folder / entry["filename"]) == entry["sha256"]
    with pytest.raises(FileExistsError):
        fs._item(job(fs._digest(original)))
