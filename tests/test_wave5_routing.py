"""Enrutamiento por intención y columnas sobre libros de control ficticios."""

import json
import sqlite3
from contextlib import closing

import pytest

from pqrs_claro.field_routing import _examples, route, suggested_rows


@pytest.fixture
def store():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE documents(doc_id,sha256,lane,sensitivity,extract_status);
            CREATE TABLE workbooks(doc_id,filename,sha256);
            CREATE TABLE workbook_sheets(sheet_id,doc_id,sheet_name,columns_json,
                                         row_count,sheet_index);
            CREATE TABLE sheet_rows(sheet_id,excel_row_num,row_text,row_json,
                                    PRIMARY KEY(sheet_id,excel_row_num));
            CREATE VIRTUAL TABLE rows_fts USING fts5(
                sheet_id UNINDEXED,doc_id UNINDEXED,excel_row_num UNINDEXED,row_text);
        """)
        yield db


def add_book(db, doc, rows, name="Contratos"):
    db.execute("INSERT INTO documents VALUES(?,?,'tabular','control_matrix','ready')", (doc, doc))
    db.execute("INSERT INTO workbooks VALUES(?,'Control.xlsx',?)", (doc, doc))
    db.execute(
        "INSERT INTO workbook_sheets VALUES(?,?,?,?,?,1)",
        (doc, doc, name, json.dumps(list(rows[0])), len(rows)),
    )
    for n, row in enumerate(rows, 1):
        text = " | ".join(f"{k}: {v}" for k, v in row.items())
        db.execute("INSERT INTO sheet_rows VALUES (?,?,?,?)", (doc, n, text, json.dumps(row)))
        db.execute("INSERT INTO rows_fts VALUES (?,?,?,?)", (doc, doc, n, text))


@pytest.mark.parametrize(
    "prompt",
    [
        "Entregue los 8 contratos con personas naturales de mayor valor mensual.",
        "Reporte las 15 empresas que acumulan mayor monto por sus contratos.",
        "Detalle los importes de los pedidos vigentes.",
        "Enumere los convenios con valores más altos.",
        "Top 12 proveedores por importe contractual.",
    ],
)
def test_rankings_and_amounts_activate_tables(prompt):
    decision = route(prompt)
    assert decision.contract and decision.matrix and not decision.specific
    assert "amount" in decision.fields


def test_distinguishes_payments_and_does_not_guess_specific_identifiers(store):
    paid = route("Indique los 5 contratos con mayores importes pagados.")
    assert "paid" in paid.fields and "amount" not in paid.fields and paid.matrix
    assert not route("Explique el valor probatorio de los contratos.").matrix
    assert not route("Cite el reglamento de contratación de la Universidad de la Sierra.").matrix
    assert not route("Los 8 estudiantes con mayor promedio del curso.").matrix
    request = "Relacione los importes de los contratos del pedido 4500123456."
    assert route(request).specific
    assert not suggested_rows(store, store, request, {"libro"})


def test_ranking_uses_real_cells_and_not_sheet_numbers(store):
    def rows(n):
        return [
            {"Nombre": "Sociedad Delta", "N° Contrato": "R-14", "Valor": "350000"} for _ in range(n)
        ]

    target = rows(12)
    target[0]["Valor"] = "Ver anexo 33"
    target[1]["Valor"] = ""
    add_book(store, "a", target, "Corte")
    add_book(store, "b", rows(45), "General")
    prompt = "Entregue los 12 contratos con mayor importe."
    result = suggested_rows(store, store, prompt, {"a", "b"})
    key = max(result, key=lambda k: result[k][1])
    assert key[0] == "a" and key[1] > 2 and "amount" in result[key][2]
    assert result == suggested_rows(store, store, prompt, {"a", "b"})


def test_off_sample_exact_counterparty_beats_note_and_rechecks_version(store):
    rows = [
        {"Contraparte": "Otra empresa", "Convenio": "R-1", "Nota": "Alcaldía de Páramo"}
        for _ in range(600)
    ]
    for row in rows[2:]:
        row["Nota"] = ""
    rows[9]["Contraparte"] = "Alcaldía de Páramo"
    add_book(store, "a", rows)
    add_book(store, "b", [rows[9]])
    assert 10 not in {n for n, *_ in _examples(store, "a")}
    q = "¿Qué convenios celebraron con la Alcaldía de Páramo?"
    assert route(q).matrix and "party" in route(q).fields
    selected = suggested_rows(store, store, q, {"a"})
    assert list(selected) == [("a", 10)]
    assert "party" in selected["a", 10][2]
    assert not suggested_rows(store, store, q, set())
    store.execute("UPDATE workbooks SET sha256='diferente' WHERE doc_id='a'")
    assert not suggested_rows(store, store, q, {"a"})
    assert list(suggested_rows(store, store, q, {"b"})) == [("b", 1)]


def test_plural_focus_can_show_distinct_counterparties_without_counting_them(store):
    add_book(
        store,
        "a",
        [
            {"Contraparte": v, "Número de convenio": "A", "Valor acumulado": "1500"}
            for v in ("Delta", "Delta", "Municipio de Pradera", "Tercero")
        ],
    )
    result = suggested_rows(
        store,
        store,
        "¿Cuáles convenios tuvo con Delta y con la Alcaldía de Pradera, por valor acumulado?",
        {"a"},
    )
    assert len(result) == 2 and ("a", 3) in result
    assert sum(("a", i) in result for i in (1, 2)) == 1
    assert all("party" in v[2] and "amount" in v[2] for v in result.values())


def test_large_sheet_is_sampled_across_the_middle_without_raising_the_limit(store):
    add_book(store, "a", [{"N° Contrato": i, "Valor": 0} for i in range(2000)])
    rows = [n for n, _, cells in _examples(store, "a", include_cells=False) if cells is None]
    assert len(rows) == 64
    assert rows == sorted(set(rows)) and (rows[0], rows[-1]) == (1, 2000)
    assert any(900 < n < 1100 for n in rows)
