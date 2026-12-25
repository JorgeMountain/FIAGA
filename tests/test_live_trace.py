"""Pruebas en memoria de las mediciones del piloto, sin credenciales ni red."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from openai import OpenAI

from pqrs_claro import tabular_answers
from pqrs_claro.external_connectors import SECOP_II_CONTRATOS_URL, SecopIIConnector
from pqrs_claro.retrieval_tabular import TabularLane
from pqrs_claro.secop_lookup import SecopLookups
from pqrs_claro.unified_retriever import UnifiedRetriever
from scripts.live_trace import LiveTrace

PRIVATE = "nunca-debe-aparecer"


def events(trace, name):
    data = trace.summary()
    assert PRIVATE not in json.dumps(data, allow_nan=False)
    return [e for e in data["events"] if e["stage"] == name]


def test_lookup_counts_one_query_for_two_requests_and_distinguishes_http():
    def fake_get(*args, **kwargs):
        return SimpleNamespace(status_code=200, json=lambda: [])

    lookups = SecopLookups(SecopIIConnector(http_get=fake_get, app_token=PRIVATE))
    try:
        with LiveTrace() as trace:
            handle = lookups.submit("CO1.PCCNTR.7654321")
            assert handle is lookups.submit("CO1.PCCNTR.7654321")
            assert lookups.result(handle)["status"] == "not_found"
            assert lookups.result(handle)["status"] == "not_found"
    finally:
        lookups.close()
    assert [e["reused"] for e in events(trace, "secop_submit")] == [False, True]
    [lookup] = events(trace, "secop_lookup")
    assert lookup["status"] == "not_found" and lookup["duration_ms"] >= 0
    assert lookup["attempted"] and not lookup["error"]
    assert len(events(trace, "secop_reuse")) == 1
    assert len(events(trace, "secop_json")) == 1
    assert not events(trace, "secop_http")
    assert "7654321" not in json.dumps(trace.summary())


def test_transport_counts_only_official_destinations_and_never_saves_parameters(monkeypatch):
    def fake_transport(self, request):
        if request.url.host == "api.openai.com":
            raise httpx.ReadTimeout(PRIVATE)
        return httpx.Response(429, json={"error": PRIVATE})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", fake_transport)
    transport = object.__new__(httpx.HTTPTransport)
    with LiveTrace() as trace:
        for url in [
            SECOP_II_CONTRATOS_URL,
            "https://www.datos.gov.co/other",
            "https://other.invalid/resource/jbjy-vk9h.json",
            SECOP_II_CONTRATOS_URL.replace("https:", "http:"),
        ]:
            request = httpx.Request("GET", url, params={"q": PRIVATE}, headers={"X-Key": PRIVATE})
            assert transport.handle_request(request).status_code == 429
        with pytest.raises(httpx.ReadTimeout, match=PRIVATE):
            transport.handle_request(
                httpx.Request("POST", "https://api.openai.com/v1/responses", content=PRIVATE)
            )
    [attempt] = events(trace, "secop_http")
    assert attempt["status"] == 429 and attempt["error"]
    assert trace.summary()["stages"]["openai_http"]["errors"] == 1
    assert httpx.HTTPTransport.handle_request is fake_transport


def test_automatic_query_and_search_are_distinct_and_return_original_objects(monkeypatch):
    row = {"filename": PRIVATE + ".XLSX", "retrieval_metadata": {"lane": "tabular"}}
    sheet = dict(row, sheet_total_rows=180, matched_count=9)
    report = {"tabular_result": {"value": PRIVATE}}
    diagnostics = dict(
        total_ms=73, plan_ms=5, rerank_ms=10, vector_search={"status": "ready", "ms": 30}
    )

    def retrieve(engine, text):
        candidates = engine._search_tabular()
        return SimpleNamespace(candidates=candidates[:1], diagnostics=diagnostics)

    monkeypatch.setattr(UnifiedRetriever, "retrieve", retrieve)
    monkeypatch.setattr(TabularLane, "_search_tabular", lambda s: [row, {"filename": "t.csv"}])
    monkeypatch.setattr(TabularLane, "query_tabular_sheet", lambda s, name: sheet)
    monkeypatch.setattr(tabular_answers, "_attach", lambda *args: report)
    engine = object.__new__(UnifiedRetriever)
    with LiveTrace() as trace:
        assert engine.retrieve(PRIVATE).candidates[0] is row
        assert engine.query_tabular_sheet(PRIVATE) is sheet
        assert tabular_answers._attach(PRIVATE) is report
    [rag] = events(trace, "rag")
    assert rag["local_ms"] == 58 and rag["excel_candidates"] == 1 and rag["vector_ready"]
    [search] = events(trace, "tabular_search")
    assert search["rows"] == 2 and search["excel_rows"] == 1
    [query] = events(trace, "tabular_query")
    assert query["excel"] and query["scanned"] == 180 and query["matched"] == 9
    assert events(trace, "tabular_auto")[0]["attached"]


def test_concurrent_provider_calls_are_counted_and_arguments_are_omitted(monkeypatch):
    entered, release = Event(), Event()

    def fake(self, prompt):
        entered.set()
        assert release.wait(timeout=10)
        return SimpleNamespace(
            output=PRIVATE, usage=SimpleNamespace(input_tokens=8, output_tokens=4)
        )

    monkeypatch.setattr(OpenAI, "request", fake)
    client = object.__new__(OpenAI)
    with LiveTrace() as trace, ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(client.request, PRIVATE) for _ in range(3)]
        assert entered.wait(timeout=10)
        assert trace.summary()["stages"]["openai_call"]["pending"] >= 1
        release.set()
        assert all(job.result().output == PRIVATE for job in futures)
    stats = trace.summary()["stages"]["openai_call"]
    assert stats["count"] == 3 and stats["pending"] == stats["errors"] == 0
    assert stats["total_ms"] >= 0 and trace.summary()["wall_ms"] >= 0
    assert sum(row["input_tokens"] for row in events(trace, "openai_call")) == 24
    assert not events(trace, "openai_http")


def test_process_lock_and_cleanup_after_failure():
    original = UnifiedRetriever.retrieve
    with pytest.raises(ValueError, match=PRIVATE):
        with LiveTrace():
            with pytest.raises(RuntimeError), LiveTrace():
                pass
            raise ValueError(PRIVATE)
    assert UnifiedRetriever.retrieve is original
    with LiveTrace() as next_run:
        assert next_run.summary()["events"] == []
