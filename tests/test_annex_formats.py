from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from docx import Document

from pqrs_claro.annex_formats import generated_file, public_secop_file
from pqrs_claro.models import DomainError


def _xml(payload):
    with ZipFile(BytesIO(payload)) as archive:
        assert all(part.date_time == (1980, 1, 1, 0, 0, 0) for part in archive.infolist())
        return "".join(
            archive.read(name).decode("utf-8")
            for name in archive.namelist()
            if name.endswith((".xml", ".rels"))
        )


def _book(payload):
    with ZipFile(BytesIO(payload)) as archive:
        book = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        sheets = {}
        for number, sheet in enumerate(book.findall(".//{*}sheet"), 1):
            data = ElementTree.fromstring(archive.read(f"xl/worksheets/sheet{number}.xml"))
            assert not data.findall(".//{*}f")
            assert data.find(".//{*}autoFilter") is not None
            sheets[sheet.get("name")] = [
                ["".join(cell.itertext()) for cell in row] for row in data.findall(".//{*}row")[3:]
            ]
        return sheets


@pytest.fixture
def points():
    excerpt = dict(
        title="Acta de inicio",
        filename="acta.pdf",
        page=4,
        line_start=9,
        line_end=10,
        quote="El plazo de ejecución es de 90 días. Valor aprobado de $ 1.250.000 COP.",
        source_id="src-privada",
        chunk_id="frag-privado",
        case_id="caso-privado",
    )
    second = dict(
        title="frag-privado",
        filename=r"C:\privado\Anexo.xlsx",
        sheet_name="Costos",
        excel_row_num=8,
        quote="Pago de 650.000 pesos en 2025.",
    )
    return [
        dict(
            label="P1",
            request="Dígame cuánto dura el proyecto",
            answer="El plazo es de 90 días.",
            evidence=[excerpt, excerpt.copy()],
            notes="revisión interna",
        ),
        dict(label="2.1", answer="Se aprobó un pago de 650.000 pesos.", evidence=[excerpt, second]),
        dict(label="P3", answer="Sin respaldo", evidence=[]),
    ]


@pytest.mark.parametrize("kind", ["table", "budget", "report"])
def test_reproducible_and_excludes_private_fields(kind, points):
    payload = generated_file(kind, points[0]["request"], points)
    assert payload == generated_file(kind, points[0]["request"], points)
    xml = _xml(payload)
    for private in (
        "src-privada",
        "frag-privado",
        "caso-privado",
        "revisión interna",
        "Sin respaldo",
        points[0]["request"],
        "C:\\privado",
    ):
        assert private not in xml
    assert "Acta de inicio" in xml
    assert "Anexo.xlsx" in xml


def test_report_compares_cited_answers_and_numbers_shared_passages(points):
    payload = generated_file("report", "Plazos y pagos", points)
    doc = Document(BytesIO(payload))
    assert doc.core_properties.title == "Plazos y pagos"
    summary, passages = doc.tables
    assert len(summary.rows) == len(passages.rows) == 3
    assert [cell.text for cell in summary.rows[1].cells] == ["Punto 1", points[0]["answer"], "1"]
    assert [cell.text for cell in summary.rows[2].cells] == [
        "Punto 2.1",
        points[1]["answer"],
        "1, 2",
    ]
    assert passages.cell(1, 1).text == "Acta de inicio\nPág. 4, líneas 9–10"
    assert passages.cell(1, 2).text == points[0]["evidence"][0]["quote"]
    assert passages.cell(2, 1).text == "Anexo.xlsx\nHoja Costos, fila 8"


def test_comparison_references_and_safe_literals(points):
    points[0]["answer"] = "\t=1+1"
    points[1]["evidence"][1].update(title="@Nombre", quote="+2+3\x00")
    sheets = _book(generated_file("table", "-Control", points))
    assert list(sheets) == ["Comparativo", "Evidencias"]
    assert sheets["Comparativo"][0][2] == "'=1+1"
    assert "Fechas y plazos" in sheets["Comparativo"][0][1]
    assert sheets["Evidencias"][0][:2] == ["1", "Punto 1, Punto 2.1"]
    assert sheets["Evidencias"][1][3:] == ["'@Nombre", "Hoja Costos, fila 8", "'+2+3"]


@pytest.mark.parametrize(
    "private",
    [
        "Revisión interna de la solicitud.",
        "Usuario correo@example.org",
        "Cédula 12345",
        "Ver fuente src-privada.",
        "Respuesta de s2.",
        "Dígame cuánto dura el proyecto.",
    ],
)
def test_discards_unsupported_answers_if_any_reference_is_suppressed(points, private):
    point = points[0]
    point["evidence"].append(dict(source_id="s2", title="Otra fuente", quote=private))
    payload = generated_file("table", "Plazos", [point])
    assert private not in _xml(payload)
    assert _book(payload)["Comparativo"][0][2] == point["evidence"][0]["quote"]


def test_amounts_preserve_context_and_avoid_inferred_values_or_totals(points):
    points[1]["evidence"].append(
        dict(
            title="Adición",
            quote="Presupuesto de 30 millones de pesos. Transporte USD 15.25. "
            "Materiales COP $ 123.456,78. Cuota del 15 %. Vigencia 2024.",
        )
    )
    sheets = _book(generated_file("budget", "Presupuesto", points))
    assert list(sheets) == ["Desglose", "Evidencias"]
    assert [row[2:5] for row in sheets["Desglose"]] == [
        ["$ 1.250.000 COP", "COP", "1250000"],
        ["650.000 pesos", "pesos", "650000"],
        ["30 millones de pesos", "pesos", ""],
        ["USD 15.25", "USD", "15.25"],
        ["COP $ 123.456,78", "COP $", "123456.78"],
    ]
    assert [row[0] for row in sheets["Desglose"]] == ["1", "2", "3", "3", "3"]
    assert "Transporte" in sheets["Desglose"][3][1]


def test_no_amount_in_citation_even_when_present_in_answer():
    rows = [
        dict(answer="Se pagaron $100.", evidence=[dict(title="Acta", quote="Avance 45 % en 2025.")])
    ]
    with pytest.raises(DomainError, match="moneda"):
        generated_file("budget", "", rows)


@pytest.mark.parametrize("kind", ["table", "budget", "report", "otro"])
def test_no_uncited_file(kind):
    with pytest.raises(DomainError):
        generated_file(kind, "", [dict(answer="Texto", evidence=[dict(quote="Sin fuente")])])


@pytest.fixture
def inventory():
    row = dict(
        id_contrato="CO1.PCCNTR.1234567",
        nombre_entidad="INSTITUTO DE PRUEBA",
        documento_proveedor="890980040",
        fecha_de_firma="2025-03-24",
        valor_del_contrato="1300",
        nombre_supervisor="Nora Sánchez",
        objeto_del_contrato="Programa de pruebas",
        classification=dict(decision="include", reason="decisión privada", quote="nota privada"),
    )
    meta = dict(
        nit="890980040",
        start="2025-01-01",
        end="2025-12-31",
        count=1,
        scope="Bloque C",
        complete=True,
        provisional=True,
        pages=3,
        scanned=2,
        queried_at="2026-03-01T11:12:13Z",
        other_rows=[dict(id_contrato="CO1.PCCNTR.99999")],
        classification={"model": "modelo privado"},
        inventory_sha256="a" * 64,
    )
    return [row], meta


@pytest.mark.parametrize("roles", [True, False])
def test_public_inventory_only_contains_included_contracts_and_public_notes(inventory, roles):
    rows, meta = inventory
    meta["public_roles"] = roles
    payload = public_secop_file(rows, meta)
    assert payload == public_secop_file(rows, meta)
    assert list(_book(payload)) == ["Inventario", "Resumen anual", "Alcance y brechas"]
    xml = _xml(payload)
    for private in (
        "CO1.PCCNTR.99999",
        "Revisión",
        "Por clasificar",
        "clasificación",
        "modelo privado",
        "decisión privada",
        "nota privada",
        "a" * 64,
    ):
        assert private not in xml
    for item in (
        rows[0]["id_contrato"],
        meta["queried_at"],
        "Corte provisional",
        "Valor ejecutado",
        "Efectivo girado",
        "Plazos y prórrogas",
        "interventoría",
        "consultoría",
    ):
        assert item in xml
    assert ("Nora Sánchez" in xml) is roles


def test_public_inventory_rejects_mismatched_or_ineligible_rows(inventory):
    rows, meta = inventory
    for data, updates in [
        ([], {"count": 0}),
        (rows * 2, {"count": 2}),
        (rows, {"count": 3}),
        (rows, {"end": "2020-01-01"}),
        (rows, {"nit": "1234"}),
        ([dict(rows[0], id_contrato="otro")], {}),
        ([dict(rows[0], classification={"decision": "pending"})], {}),
    ]:
        with pytest.raises(DomainError):
            public_secop_file(data, meta | updates)
