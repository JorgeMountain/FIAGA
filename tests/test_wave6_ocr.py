"""Verificación local del censo, la lectura y la publicación de derivados OCR."""

import pytest

from scripts.wave6_install import certify, reading, receipt
from scripts.wave6_ocr import DPI, ENGINE, load, save, validate
from scripts.wave6_review import project


def sample():
    item = dict(doc="doc_" + ("b" * 24), sha="b" * 64, pages=2)
    rec = dict(
        item,
        dpi=DPI,
        engine=ENGINE,
        pages=[
            [
                1,
                "ocr",
                "Universidad de Antioquia\nInforme de ejecución del contrato.\nASCON-24-704",
            ],
            [2, "blank", ""],
        ],
    )
    return item, rec


def test_all_pages_in_order_and_no_placeholders():
    item, rec = sample()
    validate(rec, item)
    with pytest.raises(ValueError):
        validate(dict(rec, sha="a" * 64), item)
    with pytest.raises(ValueError):
        validate(dict(rec, pages=rec["pages"][1:]), item)
    with pytest.raises(ValueError):
        validate(dict(rec, pages=list(reversed(rec["pages"]))), item)
    rec["pages"][1] = [2, "ocr", "[ilegible]"]
    with pytest.raises(ValueError):
        validate(rec, item)


def test_missing_page_cannot_become_full_text(tmp_path):
    _, r = sample()
    assert project(r, "Proyecto", tmp_path) == ("direct", None)
    r["pages"][1] = [2, "unreadable", ""]
    kind, entry = project(r, "Proyecto", tmp_path)
    assert kind == entry["tipo"] == "localizador"
    assert entry["locations"] and all(
        x["page"] == 1 and x["method"] == "ocr" for x in entry["locations"]
    )
    assert "Solo localización" in (tmp_path / entry["filename"]).read_text(encoding="utf8")
    r["pages"][0] = [1, "ocr", "Firma"]
    assert project(r, "Proyecto", tmp_path) == ("no_text", None)


def test_private_data_not_in_ocr_hint(tmp_path):
    _, r = sample()
    email = "coordinador@example.test"
    r["pages"][1] = [2, "ocr", "Correo personal " + email]
    kind, entry = project(r, "Proyecto", tmp_path)
    assert kind == "localizador"
    published = (tmp_path / entry["filename"]).read_text(encoding="utf8")
    assert "ASCON-24-704" in published and email not in published


def test_validate_receipt_requires_last_pass_and_rejects_changes(tmp_path):
    item, r = sample()
    for part in ("review", "indra", "complete", "receipts"):
        (tmp_path / part).mkdir()
    r.update(kind="no_text", entry=None, pages=[[1, "unreadable", ""], [2, "blank", ""]])
    name = r["sha"] + ".json.gz"
    save(r, tmp_path / "review" / name)
    assert reading(tmp_path, item) is None
    rec = sample()[1]
    rec.update(kind="direct", entry=None, indra=[[1, "unreadable", "ocr", True]])
    latest = tmp_path / "indra" / name
    save(rec, latest)
    assert certify((tmp_path, item, "Proyecto")) == "direct"
    cert, final = receipt(tmp_path, item)
    assert final["pages"] == rec["pages"] and cert["recovered"] == 1
    rec = load(latest)
    rec["pages"][0][2] += " cambio"
    save(rec, latest)
    with pytest.raises(ValueError, match="cambió"):
        receipt(tmp_path, item)


def test_coverage_separates_locators_and_rejects_prior_losses():
    from scripts.wave6_verify import contrast

    before = {"a": "contenido", "b": "needs_ocr", "c": "needs_ocr", "d": "referencia"}
    after = dict(before, b="referencia", c="original_indexado")
    result = contrast(before, after, {"b", "c"})
    assert result["post"]["indexed"] == 4 and result["post"]["evidence"] == 2
    assert result["ocr"]["references"] == 1
    with pytest.raises(ValueError):
        contrast(before, dict(after, a="referencia"), {"b", "c"})
    with pytest.raises(ValueError):
        contrast(before, after, {"b"})
