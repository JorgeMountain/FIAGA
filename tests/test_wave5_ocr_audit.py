"""Comparación por huella sin contar dos veces los localizadores ni el OCR."""

import sqlite3
from contextlib import closing

import pytest

from scripts import wave5_ocr_audit as audit
from scripts.wave5_ocr_audit import compare


def test_content_is_distinct_from_lookup_and_pages():
    old = {"a": "excluded_pii", "b": "original_indexado"}
    new = {
        **old,
        "a": "contenido",
        "c": "referencia",
        "d": "original_indexado",
        "e": "needs_ocr",
        "f": "contenido",
    }
    result = compare(old, new, {"c", "d", "e"}, {"f", "g"}, {"c", "e"}, {"d"}, {"h"})
    assert result["pre"]["evidence"] == 1
    assert result["post"]["evidence"] == 4
    assert result["both"]["total"] == 5
    assert result["both"]["indexed"] == 3
    assert result["both"]["unindexed"] == 2
    assert result["both"]["evidence"] == 2
    assert result["both"]["states"]["no_catalogado"] == 1
    assert result["ocr"]["references"] == 1
    assert result["ocr"]["evidence"] == 0
    assert result["word"]["evidence"] == 1
    assert result["recovered_content"] == 1
    assert result["lost_content"] == 0
    assert result["nominal_hints"] == 1


@pytest.mark.parametrize(
    "groups",
    [
        ({"d"}, {"d"}, set(), set(), set()),
        ({"d"}, {"b"}, {"x"}, set(), set()),
        ({"d"}, {"b"}, {"d"}, {"d"}, set()),
        ({"d"}, {"b"}, set(), set(), {"d"}),
        ({"p"}, {"b"}, set(), set(), set()),
    ],
)
def test_inconsistent_sets_rejected(groups):
    with pytest.raises(ValueError):
        compare({"p": "contenido"}, {"d": "contenido"}, *groups)


def test_capture_requires_coherent_indexes_and_reuses_inventory(tmp_path, monkeypatch):
    folder = tmp_path / "corpus"
    folder.mkdir()
    (tmp_path / "vectors-stats.json").write_text("{}")
    path = folder / "archive_hints.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("create table meta(stamp);insert into meta values('stale');")
    called = []
    inventory = tmp_path / "prior"

    def refresh(_):
        called.append("retry")
        with closing(sqlite3.connect(path)) as db:
            db.execute("update meta set stamp=?", (audit._stamp(folder),))
            db.commit()

    monkeypatch.setattr(audit.time, "sleep", refresh)
    monkeypatch.setattr(audit, "catalog", lambda db, root: called.append(root))
    monkeypatch.setattr(audit, "integrate", lambda db, out, reuse: called.append(reuse))
    monkeypatch.setattr(audit, "publish_report", lambda out, reused: called.append(reused))
    audit.audit_when_ready(tmp_path, inventory, 5)
    assert called == ["retry", folder, inventory, True]
