"""El anexo de la matriz debe poder auditarse sin consultar el expediente real."""

from copy import deepcopy
from datetime import date
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from pqrs_claro.models import DomainError
from pqrs_claro.tabular_export import export_report


def _report():
    fields = [
        "Dependencia que reporta",
        "Número del convenio",
        "Número del proceso en SECOP",
        "Entidad contraparte",
        "Nombre y cargo de quien firmó",
        "Objeto",
        "Fecha de suscripción",
        "Fecha de aprobación de garantías",
        "Fecha del acta de inicio",
        "Plazo inicial",
        "Plazo final",
        "Valor total",
        "Aporte en dinero entidad",
        "Aporte en dinero contraparte",
        "Aporte en especie entidad valorado",
        "Aporte en especie contraparte valorado",
        "Porcentaje o valor reconocido a contraparte",
        "Valor girado por entidad a fecha de corte",
        "Valor ejecutado",
        "Valor pendiente por ejecutar",
        "Supervisor entidad",
        "Supervisor contraparte",
        "Estado",
    ]
    cols = dict(
        unit=fields[0],
        id=fields[1],
        process=fields[2],
        party=fields[3],
        date=fields[6],
        value=fields[11],
        paid=fields[17],
    )
    group = dict(year="2024", count=2, value="1200.50", value_count=1, paid="0", paid_count=1)
    row = {
        fields[1]: "001",
        fields[2]: "CO1.BDOS.12345678",
        fields[3]: "Instituto de Prueba",
        fields[4]: "Ana Ejemplo",
        fields[5]: "Programa de formación",
        fields[6]: "21/02/2024",
        fields[11]: "1.200,50",
        fields[17]: 0,
        fields[20]: "Supervisor 123456785",
        fields[22]: "Terminado",
        "Otra": "Confidencial",
    }
    return dict(
        filename=r"C:\local\matriz.xlsx",
        sheet_name="Convenios",
        sha256="a" * 64,
        start="2024-01-01",
        end="2025-12-31",
        provisional=True,
        fields=fields,
        columns=cols,
        years=[group],
        groups=[dict(group, party=row[fields[3]])],
        totals=group,
        unit="Facultad de Ingeniería",
        warnings=["Revisar la fecha de corte."],
        rows=[
            dict(
                data=row,
                excel_row_num=9,
                year="2024",
                reason="",
                official_id="CO1.PCCNTR.12345678",
                match="Difiere el valor",
            ),
            dict(
                data={fields[1]: "002", fields[3]: row[fields[3]], fields[6]: "2024-03-01"},
                excel_row_num=14,
                year="2024",
                reason="",
            ),
            dict(
                data={fields[1]: "003", fields[6]: "2022-09-03", fields[11]: "999999"},
                excel_row_num=20,
                reason="Firma anterior",
                year="2022",
                match="Revisar",
                official_id="CO1.PCCNTR.12345679",
            ),
            dict(data={fields[1]: "004"}, excel_row_num=25, year="", reason="Sin fecha"),
        ],
    )


def _read(raw):
    sheets = {}
    with ZipFile(BytesIO(raw)) as book:
        tabs = ET.fromstring(book.read("xl/workbook.xml")).findall(".//{*}sheet")
        for i, tab in enumerate(tabs, 1):
            sheet = ET.fromstring(book.read(f"xl/worksheets/sheet{i}.xml"))
            rows = [["".join(c.itertext()) for c in r] for r in sheet.findall(".//{*}row")]
            assert not sheet.findall(".//{*}f")
            assert sheet.find(".//{*}pane").get("state") == "frozen"
            assert len(rows[2]) <= 26
            if len(rows) > 3:
                assert sheet.find(".//{*}autoFilter").get("ref").startswith("A3:")
            sheets[tab.get("name")] = rows
    return sheets


def test_review_separates_unconfirmed_period_and_keeps_numeric_coverage():
    report = _report()
    previous = deepcopy(report)
    raw = export_report(report)
    assert report == previous
    assert raw == export_report(report)
    sheets = _read(raw)
    assert sheets["Resumen anual"][3:] == [
        ["2024", "2", "1", "1200.50", "1", "0"],
        ["Total del período", "2", "1", "1200.50", "1", "0"],
    ]
    assert sheets["Por contraparte"][3] == [
        "2024",
        "Instituto de Prueba",
        "2",
        "1",
        "1200.50",
        "1",
        "0",
        "2",
        "0",
    ]
    details = sheets["En período"]
    assert details[2][1:-2] == report["fields"]
    assert details[3][:2] == ["9", ""]
    assert details[3][2:4] == ["001", "CO1.BDOS.12345678"]
    assert details[3][7] == str((date(2024, 2, 21) - date(1899, 12, 30)).days)
    assert details[3][12] == "1200.50"
    assert details[3][18] == "0" and details[4][18] == ""
    assert details[3][-2:] == ["CO1.PCCNTR.12345678", "Difiere el valor"]
    assert details[3][-3] == "Terminado"
    assert len(details) == 5
    pending = sheets["Pendientes"][3:]
    assert [r[:2] for r in pending] == [["20", "Firma anterior"], ["25", "Sin fecha"]]
    assert "CO1.PCCNTR.12345679" in pending[0][-1]
    assert "999999" in pending[0] and "999999" not in str(sheets["Resumen anual"])
    notes = str(sheets["Alcance y origen"])
    for term in (
        "matriz.xlsx",
        "Convenios",
        "a" * 64,
        "Corte provisional",
        "Cobertura parcial",
        "No sumar",
        "ambas partes",
        "Revisar la fecha de corte.",
    ):
        assert term in notes


@pytest.mark.parametrize("other,expected", [("001", ["1", "0"]), ("", ["1", "1"])])
def test_party_subtotal_distinguishes_repeated_and_missing_numbers(other, expected):
    report = _report()
    report["rows"][1]["data"][report["columns"]["id"]] = other
    row = _read(export_report(report))["Por contraparte"][3]
    assert row[2] == "2" and row[-2:] == expected


def test_roles_and_contacts_withheld_and_no_formulas_or_internal_columns():
    report = _report()
    report["rows"][0]["data"]["Objeto"] = "Contactar por prueba@ejemplo.test"
    report["rows"][0]["data"]["Estado"] = "=1+1"
    report["rows"][-1]["data"]["Supervisor contraparte"] = "Nombre de Prueba"
    sheets = _read(export_report(report))
    for hidden in (
        "Ana Ejemplo",
        "123456785",
        "Nombre de Prueba",
        "prueba@",
        "Confidencial",
        "C:\\",
    ):
        assert hidden not in str(sheets)
    detail = sheets["En período"][3]
    assert detail[5] == detail[21] == "Dato para revisión"
    assert detail[22] == ""
    assert detail[23] == "'=1+1"
    assert "Dato para revisión" in sheets["Pendientes"][-1]


def test_wide_sheet_retains_source_row_and_last_field_and_missing_not_zero():
    report = _report()
    report["fields"].append("Observación")
    report["rows"][0]["data"]["Observación"] = "Revisar la fecha"
    report["rows"][0]["data"].pop(report["columns"].pop("paid"))
    for level in (report["totals"], *report["years"], *report["groups"]):
        level.update(paid=None, paid_count=0)
    sheets = _read(export_report(report))
    assert sheets["En período 2"][3][:2] == ["9", "Revisar la fecha"]
    assert sheets["Pendientes 2"][-1][:2] == ["25", "Sin fecha"]
    assert sheets["Resumen anual"][-1][-2:] == ["0", ""]


def test_mismatched_summary_does_not_generate_an_annex():
    report = _report()
    report["totals"]["count"] += 1
    with pytest.raises(DomainError):
        export_report(report)


def test_redact_repeated_name_but_keep_amount_and_date_comparisons():
    report = _report()
    row = report["rows"][0]
    name = "Ana Ejemplo"
    row["data"]["Nombre y cargo de quien firmó"] = name + ", directora"
    row["data"]["Objeto"] = "Curso de " + name
    row["data"]["Entidad contraparte"] = name
    report["groups"][0]["party"] = name
    row["match"] = (
        "ID coincidente. conciliar valor con SECOP (123456789.99). "
        "conciliar fecha de firma con SECOP (2024-05-09)"
    )
    sheets = _read(export_report(report))
    assert name not in str(sheets)
    assert sheets["En período"][3][-1] == row["match"]
