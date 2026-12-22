"""Recuentos por parte sobre filas de la matriz ya admitidas por FIAGA."""

from copy import deepcopy

import pytest

from pqrs_claro.matrix_fields import coverage, paragraphs, paragraphs_from_coverage


def _report(*rows):
    return dict(
        fields=sorted({k for r in rows for k in r}),
        rows=[{"reason": "", "data": r} for r in rows],
    )


def test_coverage_separates_sides_and_counts_intersections_on_the_same_row():
    a = "Supervisor entidad"
    b = "Supervisor contraparte"
    report = _report(
        {a: "Persona A", "Plazo inicial": "1 mes"},
        {b: "Persona B", "Plazo final": "2 meses"},
        {a: "Persona C", b: "Persona D", "Plazo inicial": "1 mes", "Plazo final": "2 meses"},
        {a: "Persona E", b: "Persona F", "Plazo final": "3 meses"},
        {a: "Sin dato", b: "N/A", "Plazo final": "Pendiente"},
    )
    report["rows"][3]["reason"] = "Firma fuera del periodo"
    previous = deepcopy(report)
    assert coverage(report) == {
        "period_rows": 4,
        "supervisor_entity": 2,
        "supervisor_counterparty": 2,
        "supervisor_both": 1,
        "duration_initial": 2,
        "duration_final": 2,
        "duration_both": 1,
    }
    (text,) = paragraphs(report)
    assert "En 1 fila figuran ambos datos" in text
    assert "Persona" not in text and "giro" not in text
    assert report == previous


def test_coverage_distinguishes_zero_and_absence_and_uses_valid_dates():
    event, signed = "Fecha de aprobación de garantías", "Fecha del acta de inicio"
    amount, balance = "Valor ejecutado", "Valor pendiente por ejecutar"
    report = _report(
        {event: "2026-02-30", signed: "01/02/2026", amount: 0, balance: "0,00"},
        {event: "2025-12-30", signed: "no aplica", amount: None, balance: "desconocido"},
        {event: "", signed: "2026-04-01", amount: "55", balance: "4"},
    )
    totals = coverage(report)
    assert totals["guarantee"] == 1 and totals["start"] == 2
    assert totals["executed"] == totals["balance"] == 2
    assert totals["executed_zero"] == totals["balance_zero"] == 1
    paragraphs_out = paragraphs(report)
    assert len(paragraphs_out) == 2 and paragraphs_out == paragraphs_from_coverage(totals)
    assert "1 fila indica saldo cero" in paragraphs_out[1]


def test_does_not_mix_money_and_in_kind_contributions():
    columns = (
        "Aporte en dinero de la entidad",
        "Aporte en dinero contraparte",
        "Aporte en especie entidad valorado",
        "Aporte en especie de la contraparte valorado",
    )
    report = _report(dict.fromkeys(columns, "5"), {columns[0]: "0", columns[3]: "No aplica"})
    result = coverage(report)
    assert result["cash_entity"] == 2
    assert result["cash_entity_zero"] == 1
    assert result["kind_counterparty"] == result["contribution_all"] == 1
    assert len(paragraphs(report)) == 1


def test_does_not_choose_ambiguous_or_unattributed_columns():
    report = _report(
        {
            "Supervisor entidad": "uno",
            "Supervisor entidad_2": "dos",
            "Supervisor contraparte": "tres",
            "Nombre y cargo de quien firmó": "cuatro",
            "Valor ejecutado según presupuesto": "50",
            "Valor pendiente por ejecutar": "20",
        }
    )
    counts = coverage(report)
    assert "supervisor_entity" not in counts and "executed" not in counts
    assert paragraphs(report) == []
    report["rows"][0]["reason"] = "Duplicado"
    assert coverage(report)["period_rows"] == 0
    assert paragraphs(report) == []


@pytest.mark.parametrize(
    "counts",
    [
        None,
        {"period_rows": "1"},
        {"period_rows": True},
        {"period_rows": 0},
        {"period_rows": 1, "executed": 2, "balance": 0},
        {"period_rows": 1, "executed": 1, "balance": 0, "balance_zero": 1},
        {"period_rows": 1, "duration_initial": 1, "duration_final": 1, "duration_both": 0},
    ],
)
def test_inconsistent_counts_cannot_produce_paragraphs(counts):
    assert paragraphs_from_coverage(counts) == []
