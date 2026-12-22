"""Flujo local en Chrome con un contrato simulado y sin fuentes iniciales."""

import check_redaction_browser as redaction
import httpx
from playwright.sync_api import expect, sync_playwright
from test_automatic_secop import CID, Assessor
from test_draft_service_api import FakeDraftEngine
from test_external_connectors import _SAMPLE_SECOP_ROW, _petition_pdf
from test_preparation import wait
from test_review_service_api import FakeReviewEngine

from pqrs_claro.config import ROOT, Settings
from pqrs_claro.external_connectors import SecopIIConnector
from pqrs_claro.unified_app import create_unified_app


def _contract_case(app, **kwargs):
    case = app.state.store.create("contrato.pdf", _petition_pdf())
    request = dict(
        id="P1",
        label="1",
        title="Confirmar convenio",
        description=f"Informar estado y objeto del convenio {CID}.",
        source_refs=[dict(page=1, line_start=1, line_end=1, quote=f"Confirmar convenio {CID}")],
    )
    return app.state.store.update(
        case["id"],
        status="confirmed",
        identification={"subject": "SECOP", "requests": [request]},
    ), None


def test_secop_verified_then_incomplete_after_recalculation(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setattr(redaction, "prepared_case", _contract_case)
    row = dict(_SAMPLE_SECOP_ROW)
    calls = []

    def get(url, *, params, headers, timeout):
        calls.append(params["id_contrato"])
        return httpx.Response(200, json=[row])

    app = create_unified_app(
        Settings(
            data_dir=tmp_path,
            api_key="",
            management_enabled=True,
            initial_review_enabled=True,
            draft_with_advisory_checks=True,
        ),
        source_assessor=Assessor(),
        draft_engine=FakeDraftEngine(),
        review_engine=FakeReviewEngine(),
        external_connectors={"secop_ii": SecopIIConnector(http_get=get, app_token="")},
    )
    case, _ = redaction.seed(app, count=1, fiaga=True)
    cid = case["id"]
    assert not app.state.library.list(cid)
    with (
        redaction.local_server(app) as url,
        httpx.Client(base_url=url, trust_env=False, headers={"X-Fiaga-Actor": "admin"}) as api,
        sync_playwright() as pw,
        pw.chromium.launch(channel="chrome") as browser,
    ):

        def prepare():
            api.post(
                f"/api/cases/{cid}/preparation", json={"version": case["version"]}
            ).raise_for_status()
            assert wait(app, api, cid)["status"] in {"ready", "waiting_review"}

        def open_view(width):
            page = browser.new_page(viewport={"width": width, "height": 940})
            page.route(
                "**/*",
                lambda r: r.continue_() if r.request.url.startswith(url + "/") else r.abort(),
            )
            page.route(
                "**/data.json",
                lambda r: r.fulfill(
                    path=ROOT / "src/pqrs_claro/static/demo/data.json",
                    content_type="application/json",
                ),
            )
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{url}/?case={cid}&view=revision-fiaga&step=2", wait_until="networkidle")
            return page, page.locator("#redaction-context .secop-activity")

        errors = []
        prepare()
        for width in (390, 1366):
            page, block = open_view(width)
            expect(block.locator("summary")).to_have_text(f"ID verificado · {CID}")
            block.locator("summary").click()
            expect(block).to_contain_text("Consulta enviada")
            expect(block.locator('a[href^="https://community.secop.gov.co/"]')).to_have_count(1)
            link = block.locator('a[href^="/api/sources/"]')
            expect(link).to_have_count(1)
            assert CID in api.get(link.get_attribute("href")).raise_for_status().text
            assert block.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
            expect(page.locator('[data-action="fiaga-external-search"]')).to_have_count(0)
            page.reload(wait_until="networkidle")
            expect(block.locator("summary")).to_contain_text("ID verificado")
            page.close()
        assert calls == [CID]
        # La versión anterior del borrador queda desactualizada. El mapa nuevo sigue vigente.
        row.pop("estado_contrato")
        prepare()
        page, block = open_view(1366)
        expect(block.locator("summary")).to_contain_text("Evidencia incompleta")
        block.locator("summary").click()
        expect(block).to_contain_text("La ficha oficial omite un dato solicitado")
        assert calls == [CID, CID] and not errors
