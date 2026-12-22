"""Inventarios de contratación institucional. Todos los datos de prueba son ficticios."""

import json
import time
from datetime import date

import pytest

from pqrs_claro import secop_listing as listings
from pqrs_claro.external_connectors import NIT_FILTER, UDEA_NIT, SecopBudget
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.models import DomainError
from pqrs_claro.secop_listing import ListingQuery, collect, confirmed_receipt, listing_query
from pqrs_claro.secop_partial import partial_answer
from pqrs_claro.secop_preparation import AutomaticSecop
from pqrs_claro.source_library import SourceLibrary

QUERY = ListingQuery(date(2024, 7, 1), date(2025, 2, 10), False, True, True)


def row(number, signed, value, **more):
    return {
        "id_contrato": f"CO1.PCCNTR.{9900000 + number}",
        "nit_entidad": UDEA_NIT,
        "fecha_de_firma": signed,
        "valor_del_contrato": value,
        "justificacion_modalidad_de": "Contratos interadministrativos",
        **more,
    }


def count(n, **more):
    return [{"n": str(n), "ids": str(n), **more}]


def budget():
    return SecopBudget(time.monotonic() + 9)


class Connector:
    def __init__(self, *results):
        self.results = iter(results)
        self.sent = []

    def _get_json(self, params, *, budget):
        assert budget.remaining()
        self.sent.append(params)
        response = next(self.results)
        if isinstance(response, Exception):
            raise response
        return response


def test_listing_cutoff_does_not_treat_file_upload_as_receipt():
    request = {"context": {"document_date": "27 de noviembre de 2026"}}
    raw = "Total de convenios interadministrativos desde el 1 de enero de 2024 a la radicación"
    case = {"created_at": "2026-12-21"}
    assert confirmed_receipt(case, [{"reference_date": "2026-12-21"}]) is None
    assert listing_query(request, raw) == ListingQuery(
        date(2024, 1, 1), date(2026, 11, 27), True, True, True
    )
    assert listing_query({"reference_date": "2026-12-21"}, raw) is None
    case["receipt"] = {"received_date": "2026-12-01"}
    cutoff = confirmed_receipt(case, [{"reference_date": "2026-12-01"}])
    real = listing_query({**request, "secop_received_date": cutoff}, raw)
    assert real.end == date(2026, 12, 1) and not real.provisional
    assert "2026-12-02T00:00:00" in list(real.windows())[-1]


def test_dates_from_heading_but_not_other_questions():
    document = {
        "excerpts": [
            {
                "page": 1,
                "line_start": 1,
                "quote": "Periodo desde el 1 de julio de 2024 al 10 de febrero de 2025.\n"
                "Relación de contratos de 2015.",
            }
        ],
        "question_ranges": [{"page": 1, "line_start": 2, "line_end": 2}],
    }
    request = {
        "context": {"subject": "Convenios interadministrativos", "document_context": document}
    }
    assert listing_query(request, "Listado de los convenios del Bloque C") == QUERY
    assert listing_query(request, "Reglamento general de contratación") is None
    exact = listing_query({}, "Listado de contratos de la UdeA firmados en 2025")
    assert not exact.overlap and not exact.interadmin and len(list(exact.windows())) == 1


def test_paging_both_roles_and_no_double_count_on_midyear_start(monkeypatch):
    monkeypatch.setattr(listings, "PAGE_SIZE", 2)
    earlier = row(
        1,
        "2024-01-05",
        "8.01",
        fecha_de_inicio_del_contrato="2024-02-01",
        fecha_de_fin_del_contrato="2024-07-01",
    )
    provider = row(
        2, "2024-07-01", "11.09", nit_entidad=980002, documento_proveedor="890.980.040-8"
    )
    other = row(3, "2024-09-20", "999", justificacion_modalidad_de="Otro", objeto_del_contrato="X")
    buyer = row(
        4,
        "2024-10-01",
        "10",
        documento_proveedor="111222333",
        tipodocproveedor="CC",
        proveedor_adjudicado="Persona de prueba",
    )
    last = row(5, "2025-02-10", "0")
    conn = Connector(count(5), [earlier], [provider, other], [buyer], [last], count(5))
    result = collect(conn, QUERY, budget())
    meta = result["listing"]
    assert meta["scanned"] == 5 and meta["complete"] and meta["count"] == 4
    assert meta["years"] == [
        {"year": 2024, "count": 2, "value": "21.09"},
        {"year": 2025, "count": 1, "value": "0"},
    ]
    assert meta["prior_count"] == 1 and meta["prior_value"] == "8.01"
    assert meta["signed_value"] == "21.09" and meta["value"] == "29.10"
    assert [p["$offset"] for p in conn.sent[1:-1]] == [0, 0, 2, 0]
    assert all(NIT_FILTER in p["$where"] and "$q" not in p for p in conn.sent)
    assert all(p["$order"] == "id_contrato ASC, :id ASC" for p in conn.sent[1:-1])
    assert "Persona de prueba" not in result["payload"] and "111222333" not in result["payload"]
    assert "objeto_del_contrato" not in json.loads(result["payload"])["other_rows"][0]


@pytest.mark.parametrize("event", ["duplicate", "contradiction", "foreign", "changed", "outage"])
def test_incomplete_never_presents_pages_as_exhaustive(event):
    valid = row(1, "2024-08-25", "12")
    extra = row(2, "2024-12-20", "120")
    rows = [valid, extra]
    if event == "duplicate":
        rows.append(extra)
    if event == "contradiction":
        rows.append({**extra, "valor_del_contrato": "200"})
    if event == "foreign":
        extra["nit_entidad"] = 9876543
    tail = DomainError("Sin red") if event == "outage" else []
    after = count(2, updated="2026-06-07") if event == "changed" else count(2)
    conn = Connector(count(2), [], rows, tail, after)
    result = collect(conn, QUERY, budget())
    meta = result["listing"]
    assert not meta["complete"]
    assert meta["value"] == ("12" if event in {"contradiction", "foreign"} else "132")
    assert "incompleta" in result["evidence_text"]


def test_missing_value_is_not_a_zero():
    conn = Connector(count(1), [], [row(1, "2024-09-01", None)], [], count(1))
    meta = collect(conn, QUERY, budget())["listing"]
    assert "nombre_supervisor" not in conn.sent[1]["$select"]
    assert meta["value"] is None and meta["years"][0]["value"] is None


def test_one_operation_for_two_points_repeated_without_cache(tmp_path):
    library = SourceLibrary(tmp_path, PDFExtractor())
    base = " convenios interadministrativos suscritos en 2025."
    requests = [
        {"id": "P1", "description": "Total de aportes por año de los" + base},
        {"id": "P2", "description": "Listado en tabla con garantías y firmantes de los" + base},
    ]
    record = row(
        1,
        "2025-01-31",
        "100.10",
        nombre_supervisor="Persona Supervisora",
        nombre_ordenador_del_gasto="Sin informar",
        nombre_representante_legal="persona@test.local",
        n_mero_de_documento_supervisor="123456789",
    )
    conn = Connector(*([count(1), [record], count(1)] * 2))
    for repeat in (False, True):
        service = AutomaticSecop(library, conn, "case", requests)
        try:
            operations = set()
            for request in requests:
                service.enrich(request, [])
                finding = service.annotate(request, {"supports": []})
                (log,) = finding["secop_lookups"]
                operations.add(log["operation_id"])
                assert log["duplicate"] == repeat
                meta = log["listing"]
                assert meta["public_roles"] and meta["role_counts"] == {
                    "nombre_supervisor": 1,
                    "nombre_representante_legal": 0,
                    "nombre_ordenador_del_gasto": 0,
                }
                assert "Persona Supervisora" not in finding["supports"][0]["quote"]
                assert log["listing"]["complete"] and finding["secop_pending"]
                answer = partial_answer(request, finding)
                assert answer["status"] == "needs_evidence"
                assert all(p["cited_chunk_ids"] for p in answer["paragraphs"])
                body = " ".join(p["text"] for p in answer["paragraphs"])
                assert ("100,10" if request["id"] == "P1" else "garantías") in body
            assert len(operations) == len(service.staged) == 1
            if not repeat:
                payload = service.staged[0].inventory.decode()
                assert "Persona Supervisora" in payload
                assert "123456789" not in payload and "persona@test.local" not in payload
            library.store_batch(service.staged)
        finally:
            service.close()
    assert len(conn.sent) == 6
    assert "nombre_supervisor" in conn.sent[1]["$select"]
    assert "n_mero_de_documento_supervisor" not in conn.sent[1]["$select"]
    assert len(library.list("case")) == 1
