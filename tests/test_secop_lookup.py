"""Pruebas sin red del transporte y la caché temporal por preparación de SECOP II."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from pqrs_claro import external_connectors
from pqrs_claro.external_connectors import SecopIIConnector
from pqrs_claro.models import DomainError
from pqrs_claro.secop_lookup import SecopLookups

ID = "CO1.PCCNTR.9999999"
SECOND = "CO1.PCCNTR.9999998"
TOKEN_ENV = "PQRS_CLARO_SOCRATA_APP_TOKEN"


@pytest.fixture(autouse=True)
def isolated_socrata(monkeypatch):
    monkeypatch.setattr(external_connectors, "_SOCRATA", external_connectors._SocrataGate())
    monkeypatch.delenv(TOKEN_ENV, raising=False)

    def offline(*args, **kwargs):
        pytest.fail("El transporte de pruebas no debe usar la red.")

    monkeypatch.setattr(httpx, "get", offline)


def _ok(*ids):
    return httpx.Response(200, json=[{"id_contrato": contract} for contract in ids])


@pytest.mark.parametrize(
    ("endpoint", "send"),
    [
        ("https://www.datos.gov.co/resource/test.json", True),
        ("https://datos.gov.co/resource/test.json", True),
        ("https://www.datos.gov.co.invalid/resource/test.json", False),
        ("https://www.datos.gov.co@ejemplo.invalid/resource/test.json", False),
        ("https://www.datos.gov.co:444/resource/test.json", False),
        ("http://www.datos.gov.co/resource/test.json", False),
    ],
)
def test_token_only_for_official_https(monkeypatch, endpoint, send):
    sent = []

    def get(url, *, params, headers, timeout):
        sent.append(headers.get("X-App-Token"))
        return _ok(ID)

    monkeypatch.setenv(TOKEN_ENV, "test-token")
    connector = SecopIIConnector(http_get=get, endpoint=endpoint)
    with closing(SecopLookups(connector)) as lookups:
        result = lookups.result(lookups.submit(ID))
        assert sent == ["test-token" if send else None]
        assert result["status"] == "verified" and "test-token" not in str(result)


def test_default_token_from_local_config_or_environment(monkeypatch, tmp_path):
    monkeypatch.setattr(external_connectors, "ROOT", tmp_path)
    (tmp_path / ".env.local").write_text(f"{TOKEN_ENV}=local-token\n", encoding="utf-8")
    assert external_connectors.default_connectors()["secop_ii"]._app_token == "local-token"
    monkeypatch.setenv(TOKEN_ENV, "env-token")
    assert external_connectors.default_connectors()["secop_ii"]._app_token == "env-token"


def test_lookup_reuses_id_only_within_preparation_and_not_across_scopes():
    sent = []

    def get(url, *, params, headers, timeout):
        assert "X-App-Token" not in headers and 0 < timeout <= 9
        sent.append(params)
        return _ok(ID)

    connector = SecopIIConnector(http_get=get)
    with closing(SecopLookups(connector)) as lookups:
        first = lookups.submit("  co1.pccntr9999999 ", scope="Entidad A")
        assert lookups.submit(ID, scope="Entidad B") is first
        assert lookups.result(first)["attempted"]
        lookups.result(first)["record"]["fields"].clear()
        assert lookups.result(first)["record"]["fields"]
        assert len(sent) == 1
        ref = lookups.submit("XYZ-444", scope="Entidad A 2024")
        assert lookups.submit("xyz-444", scope=" entidad  A 2024 ") is ref
        other = lookups.submit("XYZ-444", scope="Entidad B 2024")
        assert ref is not other
        for handle in (ref, other):
            result = lookups.result(handle)
            assert result["status"] == "ambiguous" and result["record"] is None
            assert result["candidates"][0]["external_id"] == ID
        assert sent[1:] == [{"referencia_del_contrato": "XYZ-444", "$limit": 10}] * 2
    with closing(SecopLookups(connector)) as other_preparation:
        with pytest.raises(ValueError):
            other_preparation.result(first)
        assert other_preparation.result(other_preparation.submit(ID))["status"] == "verified"
    assert len(sent) == 4


@pytest.mark.parametrize(
    ("query", "rows", "status"),
    [
        (ID, [], "not_found"),
        (ID, [{"referencia_del_contrato": ID}], "ambiguous"),
        (ID, [{"id_contrato": SECOND, "referencia_del_contrato": ID}], "ambiguous"),
        (ID, [{"id_contrato": SECOND}, {"id_contrato": ID}], "verified"),
        (ID, [{"id_contrato": ID}, {"id_contrato": ID, "valor_del_contrato": 8}], "ambiguous"),
        ("CO1.BDOS.9999999", [{"id_contrato": ID}, {"id_contrato": SECOND}], "ambiguous"),
        ("CO1.BDOS.9999999", [{"id_contrato": ID}], "ambiguous"),
        (ID, {"error": "service unavailable"}, "unavailable"),
    ],
)
def test_exact_id_required_even_if_one_candidate(query, rows, status):
    connector = SecopIIConnector(http_get=lambda *a, **kw: httpx.Response(200, json=rows))
    with closing(SecopLookups(connector)) as lookups:
        result = lookups.result(lookups.submit(query))
        assert result["status"] == status
        assert result["attempts"] == 1
        if status == "verified":
            assert result["record"]["external_id"] == ID
        else:
            assert result["record"] is None


def test_manual_import_rejects_ambiguous_references_and_mismatched_ids():
    row = {"id_contrato": ID, "referencia_del_contrato": "ABC-2024"}
    rows = [row]
    connector = SecopIIConnector(http_get=lambda *a, **kw: httpx.Response(200, json=rows))
    assert connector.fetch_by_id("ABC-2024")["external_id"] == ID
    assert connector.fetch_by_id(ID.lower())["external_id"] == ID
    with pytest.raises(DomainError, match="no confirma el ID"):
        connector.fetch_by_id(SECOND)
    rows.append({**row, "id_contrato": SECOND})
    with pytest.raises(DomainError, match="varias coincidencias"):
        connector.fetch_by_id("ABC-2024")
    rows[:] = [{"referencia_del_contrato": ID}]
    with pytest.raises(DomainError, match="no confirma el ID"):
        connector.fetch_by_id(ID)


def test_no_request_without_usable_contract_criteria():
    with closing(SecopLookups(SecopIIConnector())) as lookups:
        for query in ("", "x" * 241, "C.C. 99999999", "correo@ejemplo.invalid 2024"):
            result = lookups.result(lookups.submit(query))
            assert result["status"] == "missing_criteria"
            assert not result["attempted"] and not result["query"]
    with closing(SecopLookups(None)) as lookups:
        result = lookups.result(lookups.submit(ID))
        assert result["status"] == "unavailable" and not result["attempted"]


def test_deadline_covers_all_filters_and_discards_late_http_results():
    timeouts = []
    second_request = threading.Event()
    unblock = threading.Event()

    def get(url, *, params, headers, timeout):
        timeouts.append(timeout)
        if len(timeouts) == 1:
            # En Windows dos lecturas separadas 10 ms pueden caer en el mismo
            # pulso del reloj monotónico. Esperar a que avance el reloj del plazo.
            start = time.monotonic()
            while time.monotonic() == start:
                time.sleep(0.001)
            return _ok()
        second_request.set()
        unblock.wait(3)
        return _ok(ID)

    connector = SecopIIConnector(http_get=get)
    with closing(SecopLookups(connector, timeout=0.25)) as lookups:
        handle = lookups.submit("XYZ-444")
        try:
            assert second_request.wait(1)
            result = lookups.result(handle)
            assert result["status"] == "timeout" and result["attempts"] == 2
            assert result["candidates"] == [] and result["record"] is None
            assert 0 < timeouts[1] < timeouts[0] <= 0.25
        finally:
            unblock.set()
        handle.future.result(timeout=2)
        assert lookups.result(handle) == result


def test_global_limit_includes_manual_requests_and_queue_expiry_prevents_traffic():
    occupied = threading.Barrier(3)
    unblock = threading.Event()
    sent = []

    def get(url, *, params, headers, timeout):
        sent.append(params["id_contrato"])
        if len(sent) <= 2:
            occupied.wait(timeout=3)
            unblock.wait(3)
        return _ok(params["id_contrato"])

    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        closing(SecopLookups(SecopIIConnector(http_get=get))) as lookups,
    ):
        first = lookups.submit(ID)
        second = pool.submit(SecopIIConnector(http_get=get).search, SECOND)
        try:
            occupied.wait(timeout=3)
            with closing(SecopLookups(SecopIIConnector(http_get=get), timeout=0.1)) as other:
                result = other.result(other.submit("CO1.PCCNTR.9999997"))
                assert result["status"] == "queue_timeout" and not result["attempted"]
        finally:
            unblock.set()
        assert lookups.result(first)["status"] == "verified"
        assert second.result()[0]["external_id"] == SECOND
        assert sorted(sent) == sorted([ID, SECOND])


def test_http_retry_after_pauses_all_connectors_then_resumes_in_budget():
    calls = []

    def get(url, *, params, headers, timeout):
        calls.append(time.monotonic())
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return _ok(ID)

    with closing(SecopLookups(SecopIIConnector(http_get=get), timeout=0.4)) as lookups:
        result = lookups.result(lookups.submit(ID))
        assert result["status"] == "unavailable" and result["attempted"]
    with closing(SecopLookups(SecopIIConnector(http_get=get), timeout=0.2)) as other:
        blocked = other.result(other.submit(SECOND))
        assert blocked["status"] == "circuit_open" and not blocked["attempted"]
    with closing(SecopLookups(SecopIIConnector(http_get=get))) as resumed:
        assert resumed.result(resumed.submit(ID))["status"] == "verified"
    assert len(calls) == 2 and calls[1] - calls[0] >= 1
    date = format_datetime(datetime.now(timezone.utc) + timedelta(minutes=1), usegmt=True)
    assert 0 < external_connectors._retry_after(date) <= 60


def test_repeated_failures_pause_requests_without_leaking_exception_text():
    def get(*args, **kwargs):
        raise httpx.ConnectError("secret-test-token")

    with closing(SecopLookups(SecopIIConnector(http_get=get), timeout=0.4)) as lookups:
        for n in range(3):
            result = lookups.result(lookups.submit(f"CO1.PCCNTR.999999{n}"))
            assert result["status"] == "unavailable"
            assert "secret-test-token" not in str(result)
        blocked = lookups.result(lookups.submit(ID))
        assert blocked["status"] == "circuit_open" and not blocked["attempted"]
