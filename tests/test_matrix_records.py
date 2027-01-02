"""El alcance y cada párrafo se deben poder reproducir sin una evaluación de IA."""

from copy import deepcopy
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest

from pqrs_claro.draft_service import _GuardedEngine
from pqrs_claro.matrix_records import records_paragraphs, records_plan, select_records
from pqrs_claro.models import DomainError
from pqrs_claro.tabular_answers import _hash, scoped_plan
from pqrs_claro.tabular_export import export_report

DESCRIPTION = (
    "Listar los convenios interadministrativos ejecutados por la Facultad de Ciencias "
    "con el Instituto Regional (IR) y la Agencia Ambiental en 2022 y 2023, "
    "incluyendo objeto, número y estado."
)
REQUEST = dict(id="P", case_id="C", description=DESCRIPTION, allowed_collection_ids=["A"])
COLS = dict(id="Contrato", unit="Dependencia", value="Valor total", party="Contraparte",
            date="Fecha de suscripción")


def row(party="Agencia Ambiental", unit="Facultad de Ciencias", **extra):
    data = {"Contrato": "A-23", "Fecha de inicio": "2023-01-15",
            "Fecha de suscripción": "2022-12-15", "Dependencia": unit, "Contraparte": party,
            "Valor total": "3500", "Objeto": "Adecuar la sala", "Estado": "En ejecución"}
    return dict(data={**data, **extra}, excel_row_num=12)


def test_membership_is_exact_and_execution_is_not_inferred_from_signature():
    plan = records_plan(REQUEST)
    assert plan["parties"] == ["agencia ambiental", "instituto regional ir"]
    cols = COLS.copy()
    hits, field, excluded = select_records(
        plan, [row(), row("Agencia Ambiental Sur"), row(unit="Facultad de Ciencias Sociales"),
               row("Regional"), row("Instituto Regional (IR)")], cols,
    )
    assert hits == [row(), row("Instituto Regional (IR)")]
    assert excluded == {"outside_scope": 3}
    assert field == "Fecha de inicio" and field != cols["date"]
    for invalid in ("", "2021-12-31", "2024-01-01"):
        summary = dict(**plan, records=[row(**{field: invalid})],
                       columns={**cols, "date": field}, exclusions={})
        assert not records_paragraphs(summary, "doc")


@pytest.mark.parametrize("other", [
    DESCRIPTION.replace("2023", "2025"), DESCRIPTION.replace("ejecutados", "firmados"),
    DESCRIPTION.replace("en 2022", "en el primer semestre de 2022"),
    DESCRIPTION.replace("y estado", "y estado en SECOP II"),
    DESCRIPTION + " Excluir los que no hayan terminado.",
])
def test_skip_unsupported_filters_even_if_an_identification_omits_them(other):
    assert records_plan(dict(REQUEST, description=other)) is None
    if "ejecutados" in other:
        assert records_plan(dict(REQUEST, source_refs=[{"quote": other}])) is None


def test_ambiguous_date_column_or_mismatched_source_is_not_a_filter():
    req = dict(REQUEST, source_refs=[{"quote": DESCRIPTION.replace("Ciencias", "Salud")}])
    assert records_plan(req) is None
    with pytest.raises(ValueError):
        select_records(records_plan(REQUEST), [row(**{"Fecha del acta de inicio": "2022-01-01"})],
                       COLS.copy())


def test_only_reproduced_paragraphs_of_this_request_use_the_scoped_report(monkeypatch):
    cols = COLS.copy()
    plan = dict(scoped_plan(REQUEST), sheet_id="sheet")
    rows, cols["date"], excluded = select_records(plan, [row()], cols)
    summary = dict(mode="records", records=rows, columns=cols, exclusions=excluded,
                   start=plan["start"], end=plan["end"], unit="Facultad de Ciencias")
    trace = dict(plan=plan, purpose="records", summary=summary, summary_hash=_hash(summary))
    support = dict(chunk_id="doc", collection_id="A", tabular_query=trace)
    finding = dict(request_id="P", tabular_result=summary, supports=[support])
    paragraphs = records_paragraphs(summary, "doc")
    assert "15 de enero de 2023" in paragraphs[1]["text"]
    assert "$3.500 COP" in paragraphs[1]["text"]
    draft = dict(status="needs_evidence", paragraphs=paragraphs,
                 pending=[dict(description="Confirmar ejecución")])
    state = dict(draft=draft, checks=dict(local_checks=[], issues=[], status="needs_changes"))
    calls = []
    monkeypatch.setattr("pqrs_claro.tabular_answers.report_for_attachment",
                        lambda *a, **kw: calls.append(a[1]))
    check = _GuardedEngine(None, None).check_partial
    checked = check(None, "C", REQUEST, finding, deepcopy(state))
    assert calls == ["C"]
    assert checked["checks"]["local_checks"][-1]["code"] == "matrix_statements_verified"
    assert checked["checks"]["status"] != "passed"
    for request in (dict(REQUEST, allowed_collection_ids=[]),
                    dict(REQUEST, description=DESCRIPTION.replace("Ciencias", "Salud"))):
        with pytest.raises(ValueError):
            check(None, "C", request, finding, deepcopy(state))
    state["draft"]["paragraphs"][1]["text"] += " El valor se pagó."
    with pytest.raises(ValueError):
        check(None, "C", REQUEST, finding, state)


def test_disputed_value_is_flagged_only_on_the_matching_row_of_the_reproduced_sheet():
    rows = [row(), dict(row(Contrato="B-23"), excel_row_num=13)]
    report = dict(
        rows=rows, columns={**COLS, "date": "Fecha de inicio"},
        fields=["Contrato", "Fecha de inicio", "Valor total"], mode="records",
        totals={"count": len(rows)}, filename="fuente.xlsx", sheet_name="Convenios",
        unit="Facultad de Ciencias", start="2022-01-01", end="2023-12-31",
        exclusions={}, sha256="e" * 64,
    )
    workbook = export_report(report, disputed=(13,))
    assert workbook == export_report(report, disputed=(13,))
    assert workbook != export_report(report)
    with ZipFile(BytesIO(workbook)) as z:
        data = ElementTree.fromstring(z.read("xl/worksheets/sheet1.xml"))
        lines = [" ".join(r.itertext()) for r in data.findall(".//{*}row")]
        marked, = [line for line in lines if "Discrepancia" in line]
        assert "B-23" in marked and "A-23" not in marked
        assert any("A-23" in line for line in lines)
    with pytest.raises(DomainError):
        export_report(report, disputed=(14,))
