"""Check the standalone FIAGA guides without a running application."""

from pathlib import Path

from playwright.sync_api import expect, sync_playwright

GUIDES = Path(__file__).resolve().parents[1] / "docs" / "diagramas"


def test_diagram_navigation_and_pool_resize():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        page = browser.new_page(reduced_motion="reduce", offline=True)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto((GUIDES / "fiaga-diagramas.html").as_uri())
        expect(page.locator("#board .node").first).to_be_visible()
        page.locator('#tabs [data-open="pool"]').click()
        page.locator("#tryPool").click()
        choice = page.locator("#poolChoice")
        expect(choice.locator("option")).to_have_count(4)
        results = set()
        for index in range(4):
            choice.select_option(index=index)
            result = page.locator("#poolResult").inner_text()
            results.add(result)
            for width in (390, 1280):
                page.set_viewport_size({"width": width, "height": 820})
                page.evaluate("new Promise(done => requestAnimationFrame(done))")
                expect(choice).to_have_value(str(index))
                assert page.locator("#poolResult").inner_text() == result
                expect(page.locator("#board .node.active")).to_be_in_viewport()
        assert len(results) == 4
        page.locator('#content [data-id="comparar"]').click()
        expect(choice).to_have_count(0)
        expect(page.locator("#node-comparar.active")).to_be_in_viewport()
        assert not errors
        browser.close()


def test_flow_export_matches_published_pseudocode():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        page = browser.new_page(reduced_motion="reduce", offline=True)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto((GUIDES / "fiaga-flujos.html").as_uri())
        expect(page.locator("#chapters [data-book]")).to_have_count(5)
        with page.expect_download() as download:
            page.locator("#saveSteps").click()
        actual = download.value.path().read_text(encoding="utf-8-sig")
        expected = (GUIDES / "fiaga-pseudocodigo.txt").read_text(encoding="utf-8-sig")
        assert actual == expected
        assert not errors
        browser.close()
