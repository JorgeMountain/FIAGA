"""Smoke test every standalone diagram, including changes to embedded JavaScript."""

from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

DOCS = Path(__file__).resolve().parents[1] / "docs"


def test_standalone_diagram_pages():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        page = browser.new_page(offline=True, reduced_motion="reduce")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        for html in sorted(DOCS.rglob("*.html")):
            page.goto(html.as_uri())
            page.evaluate("new Promise(done => requestAnimationFrame(done))")
            assert page.title().strip(), html.name
            assert page.locator("body").inner_text().strip(), html.name
            assert not errors, (html.name, errors)
            if html.name == "fiaga-flujos.html":
                published = html.with_name("fiaga-pseudocodigo.txt").read_text("utf-8-sig")
                assert page.evaluate("allText5()") == published
        browser.close()


def test_diagram_images():
    for path in DOCS.rglob("*"):
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
            with Image.open(path) as image:
                image.verify()
