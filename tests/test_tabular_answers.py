"""De la consulta natural al borrador y el anexo. Sin servicios externos."""

import hashlib
import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from pqrs_claro.annexes import plan_annexes
from pqrs_claro.app import create_app
from pqrs_claro.config import Settings
from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.corpus_tabular import extract_corpus_tabular
from pqrs_claro.corpus_text import open_corpus_text
from pqrs_claro.draft_engine import _supports
from pqrs_claro.draft_service import _recheck_tables, _secop_partial_state
from pqrs_claro.pool_drafts import _draft_result, _source_result
from pqrs_claro.storage import Conflict
from pqrs_claro.tabular_answers import attach_tables, report_for_attachment, table_paragraphs
from pqrs_claro.tabular_report import _inventory, _reconcile

SCOPE = "matrices-y-controles"


@pytest.fixture
def sample(tmp_path):
    root = tmp_path / "libros"
    root.mkdir()
    path = root / "Convenios.csv"
    path.write_text(
        "Número del convenio o contrato interadministrativo;Entidad contraparte;Valor total;"
        "Fecha de suscripción;Valor girado por la entidad;Dependencia que reporta\n"
        "N1;Entidad municipal;1234,50;01/02/2024;0;Facultad de Ciencias\n"
        "N2;Entidad municipal;;2024-05-01;;Facultad de Ciencias\n"
        "N3;Entidad distrital;150;2023-12-01;20;Facultad de Ciencias\n"
        "N4;Entidad distrital;30;;;Facultad de Ciencias\n"
        "N5;Entidad distrital;20;2025-05-20;;Facultad de Ciencias\n",
        encoding="utf-8",
    )
    folder = tmp_path / "corpus"
    folder.mkdir()
    master = folder / "corpus_master.sqlite"
    table = folder / "tabular_store.sqlite"
    with CorpusCatalog(master) as catalog:
        ingest_local_folder(
            catalog,
            root,
            root_id="mat",
            label="Prueba",
            collection_id=SCOPE,
            sensitivity="control_matrix",
        )
    assert extract_corpus_tabular(master, table, workers=1)["rows_written"] == 5
    with closing(open_corpus_text(folder / "corpus_text.sqlite")):
        pass
    with closing(sqlite3.connect(table)) as db:
        sheet = db.execute("SELECT sheet_id FROM workbook_sheets").fetchone()[0]
    app = create_app(Settings(data_dir=tmp_path / "app", corpus_dir=folder))
    with TestClient(app) as client:
        library = app.state.library
        library.link_collections("abc", [SCOPE])
        yield library, client, sheet, path


def _request():
    text = (
        "Indique el número total de convenios interadministrativos de 2024 "
        "por entidad contraparte y su valor total."
    )
    return dict(
        case_id="abc",
        allowed_collection_ids=[SCOPE],
        id="PX",
        description=text,
        label="2",
        title="",
        source_refs=[],
    )


def _finding():
    return dict(request_id="PX", status="no_matches", supports=[], missing=[])


def test_detailed_listing_also_reports_covered_amount_without_filling_blanks(sample):
    lib, _, _, _ = sample
    req = _request()
    req["description"] += " Remitir el listado en una tabla de Excel."
    result = attach_tables(lib, req, _finding())
    paragraphs = table_paragraphs(result)
    line = next(p for p in paragraphs if "$1.234,50" in p["text"])
    assert "Falta la cuantía de 1 fila." in line["text"]
    assert "no acredita pagos" in line["text"]
    assert line["cited_chunk_ids"] == [result["supports"][0]["chunk_id"]]
    assert "$150" not in line["text"]
    result["tabular_result"]["totals"]["value"] = "0"
    assert not table_paragraphs(result)


def test_partial_reproduces_report_and_rejects_a_changed_hash(sample):
    lib, _, _, _ = sample
    req = _request()
    finding = attach_tables(lib, req, _finding())
    state = _secop_partial_state(req, finding)
    _recheck_tables(lib, "abc", finding, state)
    assert state["checks"]["local_checks"][0]["code"] == "tabular_report_verified"
    assert state["checks"]["status"] == "needs_changes"
    finding["supports"][0]["tabular_query"]["report_hash"] = "0" * 64
    with pytest.raises(ValueError):
        _recheck_tables(lib, "abc", finding, _secop_partial_state(req, finding))


def test_attaches_only_with_scope_and_recovers_real_sheet_even_without_hits(sample):
    lib, _, sid, path = sample
    req = _request()
    result = attach_tables(lib, req, _finding())
    report = report_for_attachment(lib, "abc", result["supports"][0])
    assert result["status"] == "needs_evidence"
    assert report["sheet_id"] == sid and len(report["rows"]) == 5
    assert report["totals"]["count"] == 2 and report["totals"]["value"] == "1234.50"
    assert report["totals"]["paid_count"] == 1 and report["totals"]["value_count"] == 1
    assert report["earlier"] == report["undated"] == report["later"] == 1
    assert len(_supports(req, result)) == 1
    state = _secop_partial_state(req, result)
    row = {**req, **_source_result(result), **_draft_result(req, result, state)}
    assert row["gaps"] and "$1.234,50" in row["answer"]
    assert "subtotal de $0 COP" in row["answer"] and "$20 COP" not in row["answer"]
    assert row["sources"][0]["tabular_query"]["summary"] == result["tabular_result"]
    plan = plan_annexes(lib, "abc", [row])
    assert len(plan.defaults) == 1
    book = plan.read(plan.defaults[0])
    with ZipFile(BytesIO(book)) as archive:
        assert archive.testzip() is None
        assert b"1234.50" in archive.read("xl/worksheets/sheet1.xml")
    tampered = deepcopy(result)
    tampered["tabular_result"]["totals"]["value"] = "98"
    assert not table_paragraphs(tampered)
    assert (
        attach_tables(lib, req, _finding(), input_sha=hashlib.sha256(path.read_bytes()).hexdigest())
        == _finding()
    )
    lib.link_collections("abc", [])
    assert attach_tables(lib, req, _finding()) == _finding()
    with pytest.raises(Conflict):
        plan.read(plan.defaults[0])


def test_filters_do_not_guess_missing_period_or_other_entities(sample):
    lib, _, _, _ = sample
    req = _request()
    for text in (
        req["description"].replace("2024", "este periodo"),
        req["description"].replace("de 2024", "suscritos con Bogotá en 2024"),
        "Listado de convenios con Medellín en 2024 por contraparte y valor total.",
        "Listado del contrato CO1.PCCNTR.123456 en 2024 por contraparte y valor total.",
        req["description"].replace("2024", "2024 y 2026"),
        "¿Cuándo se firmó el convenio?",
    ):
        assert attach_tables(lib, dict(req, description=text), _finding()) == _finding()


def test_api_totals_are_independent_of_preview_and_preserve_missing_values(sample):
    _, client, sid, _ = sample
    payload = dict(
        sheet_id=sid,
        group_by=["Entidad contraparte"],
        date_from="2024-01-01",
        date_to="2024-12-31",
        start_column="Fecha de suscripción",
        limit=0,
        sum_columns=["Valor total", "Valor girado por la entidad"],
    )
    url = "/api/corpus/tabular-query"
    res = client.post(url, json=payload)
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["rows"] == [] and out["matched_count"] == 2
    assert out["groups"][0]["excel_rows"] == [2, 3]
    assert out["sums"]["Valor total"]["total"] == "1234.50"
    assert not out["sums"]["Valor girado por la entidad"]["complete"]
    assert client.post(url, json={**payload, "group_by": ["no existe"]}).status_code == 422


def test_join_requires_unique_id_not_process_or_amount_and_reports_conflicts():
    key = "CO1.PCCNTR.123456"
    rec = dict(id_contrato=key, valor_del_contrato="90", fecha_de_firma="2025-06-10")
    payload = json.dumps(dict(rows=[rec])).encode()
    with pytest.raises(ValueError):
        _inventory(payload, "0" * 64)
    inventory = _inventory(payload, hashlib.sha256(payload).hexdigest())
    cols = dict(value="cuantia", date="firma")
    row = dict(official_id=key, excel_row_num=11, data={"cuantia": "80", "firma": "2025-06-09"})
    other = dict(row, official_id="CO1.REQ.123456")
    check = _reconcile([row, other], cols, inventory)
    assert check["matched"] == 1
    assert check["value_conflicts"] == [11] and check["date_conflicts"] == [11]
    assert _reconcile([row, dict(row)], cols, inventory)["matched"] == 0
    assert row["reason"]
