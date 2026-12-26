"""La matriz conserva el corte confirmado incluso cuando SECOP no responde."""

import time
from functools import partial
from types import SimpleNamespace

import pytest
from test_pool_drafts import engine_and_case  # noqa: F401
from test_pool_secop_initial import _pool
from test_secop_listing import Connector, count, row
from test_source_service_api import start_search, wait_search
from test_tabular_answers import SCOPE, sample  # noqa: F401

from pqrs_claro import tabular_answers
from pqrs_claro.annexes import plan_annexes


@pytest.mark.parametrize("change", ["case", "category", "hash", "summary", "empty"])
def test_provisional_inventory_must_belong_to_this_case_and_report(monkeypatch, change):
    monkeypatch.setattr(tabular_answers, "summary_text", lambda _: "Registro")
    meta = {"inventory_sha256": "a" * 64}
    source = dict(id="id-1", case_id="caso", category="case_evidence", secop_inventory=meta)
    plan = dict(inventory_source=source["id"], inventory_sha256=meta["inventory_sha256"])
    item = SimpleNamespace(source=source, inventory=b"{}", data=b"Registro", duplicate=False)
    if change == "case":
        source["case_id"] = "otro"
    elif change == "category":
        source["category"] = "national_norm"
    elif change == "hash":
        plan["inventory_sha256"] = "b" * 64
    elif change == "summary":
        item.data = b"Otro registro"
    else:
        item.inventory = None
    with pytest.raises(ValueError, match="constancia provisional"):
        tabular_answers._report_inventory(None, "caso", plan, [item])


@pytest.mark.parametrize("service", ["pool", "sources"])
def test_receipt_reaches_table_plan_when_secop_fails(
    engine_and_case,  # noqa: F811
    monkeypatch,
    service,
):
    client, _, drafts = engine_and_case
    received = "2025-05-16"
    monkeypatch.setattr(
        drafts.cases, "create", partial(drafts.cases.create, receipt={"received_date": received})
    )
    _, case_id, _ = _pool(
        engine_and_case,
        "Listado de convenios interadministrativos por contraparte y valor total "
        "desde 2024 hasta la radicación.",
    )
    connector = drafts.sources.secop_connector = Connector(TimeoutError())
    plans = []
    original = tabular_answers.attach_tables

    def observe(library, request, finding, **kwargs):
        plans.append(tabular_answers._period_plan(request))
        return original(library, request, finding, **kwargs)

    monkeypatch.setattr(tabular_answers, "attach_tables", observe)
    if service == "pool":
        result = drafts.initial(case_id)["requests"][0]
    else:
        drafts.identification.run(case_id)
        version = drafts.cases.get(case_id)["version"]
        response = client.post(f"/api/cases/{case_id}/confirm", json={"version": version})
        assert response.status_code == 200, response.text
        start_search(client, response.json())
        result = wait_search(client.app, client, case_id)["results"][0]
    assert connector.sent
    assert result["secop_lookups"][0]["status"] in {"timeout", "unavailable"}
    assert plans == [dict(start="2024-01-01", end=received, provisional=False)]


@pytest.mark.parametrize("service", ["pool", "sources"])
def test_preparation_keeps_verified_totals_in_review_and_annexes(
    engine_and_case, sample, service,  # noqa: F811
):
    client, _, drafts = engine_and_case
    _, cid, _ = _pool(
        engine_and_case,
        "Indique el número total de convenios interadministrativos en 2024 "
        "por entidad contraparte y valor total.",
    )
    drafts.library.corpus = sample[0].corpus
    drafts.library.link_collections(cid, [SCOPE])
    drafts.sources.secop_connector = Connector(
        count(1), [], [row(1, "2024-09-01", "9876")], count(1)
    )
    if service == "pool":
        record = drafts.initial(cid)["requests"][0]
        sources = record["sources"]
        assert record["gaps"]
    else:
        drafts.identification.run(cid)
        path = f"/api/cases/{cid}"
        version = drafts.cases.get(cid)["version"]
        case = client.post(path + "/confirm", json={"version": version}).json()
        start = client.post(path + "/preparation", json={"version": case["version"]})
        assert start.status_code == 202, start.text
        deadline = time.monotonic() + 25
        while cid in client.app.state.preparation.active and time.monotonic() < deadline:
            time.sleep(0.05)
        job = client.get(path + "/preparation").json()
        assert job["status"] == "waiting_review", job
        record = client.get(path + "/review").json()["requests"][0]
        sources = record["available_supports"]
        assert record["pending"]
    anchor = next(s for s in sources if "tabular_query" in s)
    assert anchor["tabular_query"]["summary"]["totals"]["value"] == "1234.50"
    text = " ".join(p["text"] for p in record["paragraphs"])
    assert "$1.234,50 COP" in text and "$9.876 COP" in text, text
    plan = plan_annexes(drafts.library, cid, [record])
    assert len(plan.defaults) == 2, plan.notices
    assert all(plan.read(sid) for sid in plan.defaults)
