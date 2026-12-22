"""El motor se prueba contra el esquema y los permisos reales, con libros sintéticos."""

import json
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal

import pytest

from pqrs_claro import tabular_engine as engine
from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.corpus_tabular import extract_corpus_tabular
from pqrs_claro.unified_retriever import UnifiedRetriever

SCOPE = "matrices-y-controles"


@pytest.fixture()
def sample(tmp_path):
    folder = tmp_path / "datos"
    folder.mkdir()
    (folder / "control.csv").write_text(
        "Entidad;Zona;Contrato;Valor;Abono;Inicio;Fin\n"
        "Hidrología;A;001;$ 1.234,50;0.10;31/12/2023;2024-01-01\n"
        "Hidrología;A;001;0,10;0,20;45292;02/01/2024\n"
        "Hidrología;B;001;0,20;0;04/01/2024;05/01/2024\n"
        "Obras;C;002;1.234;0;2024-01-02;2024-01-01\n"
        "Obras;C;;#N/A;0;31/02/2024;2024-05-01\n"
        "Obras;C;003;;0;2024-03-01;\n",
        encoding="utf-8",
    )
    master = tmp_path / "corpus_master.sqlite"
    table = tmp_path / "tabular_store.sqlite"
    with CorpusCatalog(master) as catalog:
        ingest_local_folder(
            catalog,
            folder,
            root_id="mat",
            label="Prueba",
            collection_id=SCOPE,
            sensitivity="control_matrix",
        )
    assert extract_corpus_tabular(master, table, workers=1)["rows_written"] == 6
    with closing(sqlite3.connect(table)) as db:
        (sheet_id,) = db.execute("SELECT sheet_id FROM workbook_sheets").fetchone()
    with UnifiedRetriever(tmp_path) as retriever:
        yield retriever, sheet_id


def _edit(path, sql):
    with closing(sqlite3.connect(path)) as db:
        db.execute(sql)
        db.commit()


def test_legacy_and_multiple_sums_count_all_rows_even_with_small_limit(sample):
    result = engine.query_sheet(
        *sample,
        equals_filters={"Entidad": "hidrologia"},
        contains_filters={"Contrato": "01"},
        group_by=["Entidad", "Zona"],
        distinct_by=["Contrato", "Zona"],
        sum_column="Valor",
        sum_columns=["Valor", "Abono"],
        limit=1,
    )
    assert result["matched_count"] == 3 and result["sheet_total_rows"] == 6
    assert result["sum_total"] == 1234.80 and result["sum_numeric_count"] == 3
    assert result["sums"]["Valor"]["total"] == "1234.80"
    assert result["sums"]["Abono"]["total"] == "0.30"
    assert result["distinct_count"] == 2 and result["distinct_missing_count"] == 0
    assert result["complete"] and result["rows_limited"] and not result["truncated"]
    assert result["header_row_num"] == 1 and result["collection_id"] == SCOPE
    assert len(result["sha256"]) == 64 and result["filename"] == "control.csv"
    assert len(result["rows"]) == 1 and result["rows"][0]["excel_row_num"] == 2
    first, second = result["groups"]
    assert first["key"] == {"Entidad": "Hidrología", "Zona": "A"}
    assert first["excel_rows"] == [2, 3] and first["distinct_count"] == 1
    assert first["sums"]["Valor"]["total"] == "1234.60"
    assert second["sums"]["Valor"]["total"] == "0.20"
    json.dumps(result, allow_nan=False)


def test_no_imputation_of_missing_invalid_or_ambiguous_amounts(sample):
    result = engine.query_sheet(
        *sample,
        equals_filters={"Entidad": "Obras"},
        sum_column="Valor",
        sum_columns=["Abono"],
        distinct_by=["Contrato"],
    )
    assert result["sum_total"] is None and result["sum_numeric_count"] == 0
    assert not result["complete"]
    assert result["distinct_count"] == 2 and result["distinct_missing_count"] == 1
    assert result["sums"]["Valor"] == dict(
        total=None,
        numeric_count=0,
        invalid_count=1,
        ambiguous_count=1,
        missing_count=1,
        complete=False,
    )
    assert result["sums"]["Abono"]["total"] == "0"
    assert result["sums"]["Abono"]["complete"]


def test_inclusive_overlap_and_single_date(sample):
    result = engine.query_sheet(
        *sample,
        start_column="Inicio",
        end_column="Fin",
        date_from="2024-01-01",
        date_to="01/01/2024",
        sum_columns=["Valor"],
    )
    assert [r["excel_row_num"] for r in result["rows"]] == [2, 3]
    assert result["date_invalid_count"] == 2 and result["date_missing_count"] == 1
    assert result["sums"]["Valor"]["total"] == "1234.60"
    assert not result["sums"]["Valor"]["complete"] and not result["complete"]
    result = engine.query_sheet(*sample, start_column="Inicio", date_to="31 de diciembre de 2023")
    assert [r["excel_row_num"] for r in result["rows"]] == [2]


def test_truncated_sheet_not_a_complete_result(sample):
    _edit(sample[0].tabular_db, "UPDATE workbook_sheets SET truncated=1")
    result = engine.query_sheet(*sample, sum_column="Abono", limit=30_000)
    assert result["truncated"] and not result["rows_limited"]
    assert not result["complete"] and not result["sums"]["Abono"]["complete"]
    assert result["sums"]["Abono"]["total"] == "0.30"


def test_exact_decimal_subtotals_with_no_preview(sample):
    _edit(
        sample[0].tabular_db,
        """UPDATE sheet_rows SET row_json=json_set(row_json,'$.Abono',
           '123456789123456789123456789123.00') WHERE excel_row_num=2""",
    )
    result = engine.query_sheet(*sample, sum_columns=["Abono"], limit=0)
    assert not result["rows"] and result["rows_limited"]
    assert result["matched_count"] == 6
    assert result["sums"]["Abono"]["total"] == "123456789123456789123456789123.20"
    assert result["complete"] and result["extract_status"] == "ready"


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE workbook_sheets SET columns_json='[]'",
        "UPDATE workbook_sheets SET row_count=row_count+1",
        "UPDATE sheet_rows SET excel_row_num=1 WHERE excel_row_num=2",
        "UPDATE sheet_rows SET row_json=json_set(row_json,'$.Fuera','dato')",
    ],
)
def test_inconsistent_source_is_rejected_before_returning_any_cells(sample, change):
    _edit(sample[0].tabular_db, change)
    with pytest.raises(ValueError):
        engine.query_sheet(*sample)


def test_scope_order_input_sha_and_hiding_metadata(sample):
    sha = engine.query_sheet(*sample)["sha256"]
    for params in (dict(allowed_collection_ids=[]), dict(input_sha=sha.upper())):
        with pytest.raises(PermissionError) as exc:
            engine.query_sheet(*sample, **params, sum_columns=["Desconocida"])
        assert "control.csv" not in str(exc.value) and "Desconocida" not in str(exc.value)
    _edit(sample[0].tabular_db, "UPDATE workbooks SET sha256='obsoleta'")
    with pytest.raises(PermissionError):
        engine.query_sheet(*sample)


@pytest.mark.parametrize(
    "restriction",
    [
        "UPDATE documents SET sensitivity='restricted_pii'",
        "UPDATE document_locations SET sensitivity_override='restricted_pii'",
        "UPDATE collections SET default_sensitivity='restricted_pii'",
        "UPDATE document_locations SET is_active=0",
        "UPDATE documents SET is_latest=0",
        "UPDATE documents SET catalog_validity='superseded'",
        "UPDATE documents SET extract_status='error'",
    ],
)
def test_permissions_are_checked_against_live_catalog(sample, restriction):
    _edit(sample[0].master_db, restriction)
    with pytest.raises(PermissionError):
        engine.query_sheet(*sample, allowed_collection_ids=[SCOPE])


@pytest.mark.parametrize(
    "restriction",
    [
        "UPDATE documents SET sensitivity='case_private'",
        "UPDATE document_locations SET sensitivity_override='case_private'",
        "UPDATE collections SET default_sensitivity='case_private'",
    ],
)
def test_private_case_scope(sample, restriction):
    _edit(sample[0].master_db, "UPDATE documents SET case_id='owner'")
    _edit(sample[0].master_db, restriction)
    with pytest.raises(PermissionError):
        engine.query_sheet(*sample, case_id="other")
    assert engine.query_sheet(*sample, case_id="owner")["matched_count"] == 6


@pytest.mark.parametrize(
    "db,sql",
    [
        ("master_db", "UPDATE document_locations SET is_active=0"),
        ("tabular_db", "UPDATE workbooks SET sha256='sustituido'"),
    ],
)
def test_change_mid_read_disallows_returning_rows(sample, monkeypatch, db, sql):
    original = engine._amount

    def change(value):
        monkeypatch.setattr(engine, "_amount", original)
        _edit(getattr(sample[0], db), sql)
        return original(value)

    monkeypatch.setattr(engine, "_amount", change)
    with pytest.raises(ValueError, match="durante el cálculo"):
        engine.query_sheet(*sample, sum_column="Valor")


@pytest.mark.parametrize(
    "params",
    [
        {"sum_columns": ["No existe"]},
        {"group_by": "Zona"},
        {"distinct_by": ["No existe"]},
        {"date_from": "2024-01-01"},
        {"date_from": "fecha", "start_column": "Fin"},
        {"date_from": "2025-01-01", "date_to": "2024-12-31", "start_column": "Fin"},
        {"limit": 30_001},
        {"limit": -1},
    ],
)
def test_unknown_fields_and_invalid_bounds_are_not_silent(sample, params):
    with pytest.raises(ValueError):
        engine.query_sheet(*sample, **params)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("$ 1.000.000 COP", "1000000"),
        ("COP 123,45", "123.45"),
        ("1,234.56", "1234.56"),
        ("(2 300,95)", "-2300.95"),
        ("-152.75", "-152.75"),
        (1.234, "1.234"),
        ("123456789123456789.12", "123456789123456789.12"),
        ("0", "0"),
        ("1,234", None),
        ("1.234", None),
        ("12.34.56", None),
        ("12.345.67", None),
        ("3 de 5", None),
        (None, None),
        ("=1+2", None),
        ("NaN", None),
        ("#DIV/0!", None),
    ],
)
def test_money(value, expected):
    assert engine.parse_amount(value) == (Decimal(expected) if expected is not None else None)


@pytest.mark.parametrize(
    "value",
    [
        "45292.9",
        45292,
        "2024-01-01T13:00:00-05:00",
        "01/01/2024",
        "01-ene-2024",
        "1 de enero de 2024",
        "1/1/2024 8:00:00",
    ],
)
def test_calendar(value):
    assert engine.parse_date(value) == date(2024, 1, 1)
