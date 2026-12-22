"""Descarga aislada de inventarios SECOP II, con dos expedientes FIAGA ficticios."""

import time
from datetime import date
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

import httpx
import pytest
from fastapi.testclient import TestClient

from pqrs_claro.app import create_app
from pqrs_claro.config import Settings
from pqrs_claro.external_connectors import UDEA_NIT, SecopBudget, SecopIIConnector
from pqrs_claro.external_evidence import stage_record
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.secop_listing import ListingQuery, collect

INCLUDED = "CO1.PCCNTR.9990001"
UNCLASSIFIED = "CO1.PCCNTR.9990002"


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    common = {
        "nit_entidad": UDEA_NIT,
        "nombre_entidad": "UNIVERSIDAD DE ANTIOQUIA",
        "fecha_de_firma": "2025-02-01T00:00:00.000",
        "estado_contrato": "Terminado",
        "tipodocproveedor": "NIT",
        "proveedor_adjudicado": "Universidad Ficticia",
        "valor_del_contrato": "1234.56",
    }
    rows = [
        dict(common, id_contrato=INCLUDED, tipo_de_contrato="Convenio interadministrativo"),
        dict(common, id_contrato=UNCLASSIFIED, tipo_de_contrato="Otro"),
    ]
    calls = []

    def simulated_get(url, *, params, headers, timeout):
        calls.append(params)
        if "$limit" in params:
            return httpx.Response(200, json=rows)
        return httpx.Response(200, json=[{"n": "2", "ids": "2", "updated": "2026-01-05"}])

    connector = SecopIIConnector(http_get=simulated_get, app_token="")
    app = create_app(
        Settings(data_dir=tmp_path, api_key=""),
        source_extractor=PDFExtractor(),
        external_connectors={"secop_ii": connector},
    )
    with TestClient(app) as client:
        owner, other = [
            app.state.store.create(name, b"PDF ficticio", receipt={"workflow": "fiaga"})["id"]
            for name in ("primero.pdf", "segundo.pdf")
        ]
        query = ListingQuery(date(2025, 1, 1), date(2025, 12, 31), False, True, False)
        budget = SecopBudget(time.monotonic() + 9)
        record = collect(connector, query, budget)
        record["queried_at"] = "2026-01-06T14:30:00-05:00"
        assert record["listing"]["complete"] and record["listing"]["count"] == 1
        assert record["listing"]["scanned"] == 2
        library = app.state.library
        item = stage_record(library, owner, "secop_ii", record)
        library.store_batch([item])
        sid = item.source["id"]
        companion = library.original(sid, owner).parent / "secop-inventory.json"
        yield client, f"/api/sources/{sid}/secop.xlsx", owner, other, companion
        assert len(calls) == 3  # Dos recuentos y una página, sin volver a consultar.


def test_download_exports_only_the_classified_rows_in_inventory(inventory):
    client, path, owner, _, _ = inventory
    response = client.get(path, params={"case_id": owner})
    assert response.status_code == 200
    assert response.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert "no-store" in response.headers["cache-control"]
    assert "attachment" in response.headers["content-disposition"]
    assert "inventario-secop-ii.xlsx" in response.headers["content-disposition"]
    with ZipFile(BytesIO(response.content)) as book:
        assert book.testzip() is None
        workbook = ElementTree.fromstring(book.read("xl/workbook.xml"))
        sheets = [s.get("name") for s in workbook.findall(".//{*}sheet")]
        assert sheets == ["Inventario", "Resumen anual", "Alcance y brechas", "Por clasificar"]
        main = book.read("xl/worksheets/sheet1.xml").decode()
        pending = book.read("xl/worksheets/sheet4.xml").decode()
        assert INCLUDED in main and UNCLASSIFIED not in main
        assert UNCLASSIFIED in pending and INCLUDED not in pending


def test_download_requires_the_owning_case(inventory):
    client, path, _, other, _ = inventory
    assert client.get(path).status_code == 422
    denied = client.get(path, params={"case_id": other}, headers={"X-Fiaga-Actor": "admin"})
    assert denied.status_code == 404
    assert "content-disposition" not in denied.headers
    assert INCLUDED not in denied.text and UNCLASSIFIED not in denied.text


def test_download_rejects_changed_companion_even_with_valid_json(inventory):
    client, path, owner, other, companion = inventory
    original = companion.read_bytes()
    assert b"1234.56" in original
    companion.write_bytes(original.replace(b"1234.56", b"9999.99"))
    assert client.get(path, params={"case_id": other}).status_code == 404
    rejected = client.get(path, params={"case_id": owner})
    assert rejected.status_code == 422
    assert "inventario" in rejected.json()["detail"].lower()
    assert "content-disposition" not in rejected.headers
    assert INCLUDED not in rejected.text and "9999.99" not in rejected.text
