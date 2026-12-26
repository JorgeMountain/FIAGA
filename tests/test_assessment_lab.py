"""Ensayo de captura y comparación sin red ni corpus institucional."""
import sqlite3
from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_adaptive_assessment import selection
from test_assessment_guard import point, source
from test_source_passages import assessor_with

from scripts import assessment_lab as lab
from scripts.assessment_snapshot import capture


def snapshot(tmp_path):
    reader, calls = assessor_with(selection())
    with capture(tmp_path, enabled=True):
        result = reader.assess(point(), [source()])
    assert len(calls) == 1
    file, = (tmp_path / "frozen").glob("*.json")
    library = SimpleNamespace(
        linked_collections=lambda _: [],
        snapshot=lambda *a, **kw: ([], [source()]),
    )
    return file, library, result


def test_frozen_record_has_no_client_and_rechecks_scope_original_and_hash(tmp_path):
    file, library, result = snapshot(tmp_path)
    assert "test-not-real" not in file.read_text(encoding="utf-8")
    args = (file, library, "exp", {"p"}, set())
    record = lab.load_snapshot(*args)
    assert record["reference"] == result
    assert record["inputs"] == dict(request=point(), candidates=[source()])
    with pytest.raises(ValueError, match="permisos"):
        lab.load_snapshot(*args[:-1], {"a" * 64})
    with pytest.raises(ValueError, match="permisos"):
        lab.load_snapshot(file, library, "otro", {"p"}, set())
    library.snapshot = lambda *a, **kw: ([], [source(quote="Otro contenido")])
    with pytest.raises(ValueError, match="original"):
        lab.load_snapshot(*args)
    file.write_bytes(file.read_bytes() + b" ")
    with pytest.raises(ValueError, match="captura"):
        lab.load_snapshot(*args)


def test_changed_line_is_not_offset_by_equal_counts(tmp_path):
    _, _, original = snapshot(tmp_path)
    altered = deepcopy(original)
    altered["citation_locations"][0]["passage_line_start"] = 1
    metrics, before = lab.score(point(), original)
    after_metrics, after = lab.score(point(), altered)
    assert metrics["citations"] == after_metrics["citations"] == metrics["valid"] == 1
    assert not metrics["invalid"] and after_metrics["invalid"]
    assert "locations_lost" in lab.compare_scores(before, after)


def test_normative_category_must_match_authorized_unit_and_hash(tmp_path):
    db = tmp_path / "norm.sqlite"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript("""
            CREATE TABLE norm_documents(doc_id, categoria, sha256, is_latest, catalog_validity);
            CREATE TABLE norm_units(unit_id, doc_id);
            INSERT INTO norm_documents VALUES('d','national_norm','sha',1,'current');
            INSERT INTO norm_units VALUES('u','d');
        """)
    library = SimpleNamespace(corpus=SimpleNamespace(norm_db=db))
    candidate = dict(category="national_norm", retrieval_channel="N_v2", title="Norma",
                     retrieval_metadata=dict(lane="normative", unit_id="u"),
                     source_id="d", sha256="sha")
    catalog = {"category": "institutional_norm"}
    assert lab.matches_category(library, candidate, catalog)
    for change in (dict(sha256="other"), dict(category="institutional_norm"),
                   dict(source_id="wrong"), dict(retrieval_channel="other")):
        assert not lab.matches_category(library, {**candidate, **change}, catalog)
    assert not lab.matches_category(library, candidate, {"category": "historical_attachment"})


def test_rotated_replays_do_not_replace_the_reference(tmp_path, monkeypatch):
    file, library, _ = snapshot(tmp_path)
    entry = lab.load_snapshot(file, library, "exp", {"p"}, set())
    frozen = deepcopy(entry)
    seen = []

    def run(settings, folder, number, profile, record, lib, payloads):
        seen.append(profile)
        return {"seconds": 1, "failed": 0}, record["reference"]

    monkeypatch.setattr(lab, "replay", run)
    report = lab.run_lab(None, tmp_path, [(entry, library)] * 4)
    assert list("".join(lab.ORDERS)) == seen
    assert all({order[i] for order in lab.ORDERS} == set("ABCD") for i in range(4))
    assert not report["review_required"] and entry == frozen
    for row in report["profiles"].values():
        assert row["seconds"] == row["quality"]["valid"] == 4


def test_disabled_capture_has_no_disk_effects(tmp_path):
    with capture(tmp_path, enabled=False):
        pass
    assert not tmp_path.joinpath("frozen").exists()


@pytest.mark.parametrize("flag", ["compact_assessment", "low_reasoning", "adaptive_assessment"])
def test_experimental_reader_cannot_freeze_a_reference(tmp_path, flag):
    reader, calls = assessor_with()
    setattr(reader, flag, True)
    with capture(tmp_path, enabled=True), pytest.raises(ValueError, match="convencional"):
        reader.assess(point(), [source()])
    assert not calls and not list((tmp_path / "frozen").iterdir())


def test_ab_pilot_alternates_only_the_schema_and_reports_concurrent_control(tmp_path, monkeypatch):
    file, library, _ = snapshot(tmp_path)
    entry = lab.load_snapshot(file, library, "exp", {"p"}, set())
    library.provenance_receipt = None
    seen = []

    def reader_factory(*args, compact_assessment, low_reasoning, **kwargs):
        assert low_reasoning is False
        reader, calls = assessor_with(selection(compact_assessment))
        reader.compact_assessment = compact_assessment
        seen.append((compact_assessment, calls))
        return reader

    monkeypatch.setattr(lab, "OpenAISourceAssessor", reader_factory)
    settings = SimpleNamespace(api_key="fake", model="fake", source_service_tier="default")
    report = lab.run_lab(settings, tmp_path, [(entry, library)] * 2, ["A", "B"])
    assert [r["order"] for r in report["rows"]] == ["AB", "BA"]
    assert [compact for compact, _ in seen] == [False, True, True, False]
    assert all("reasoning" not in calls[0] for _, calls in seen)
    assert set(report["profiles"]) == {"A", "B"}
    assert report["profiles"]["B"]["compact_assessment"]
    assert not report["profiles"]["B"]["low_assessment"]
    assert not report["profiles"]["B"]["alerts_vs_A"]
    assert not report["review_required"]


@pytest.mark.parametrize("selection", [[], ["A", "A"], ["X"]])
def test_bad_profile_selection_cannot_trigger_replays(selection):
    with pytest.raises(ValueError, match="perfiles"):
        lab.profile_orders(selection)


def test_low_reference_not_allowed_even_when_schema_is_full(monkeypatch):
    settings = SimpleNamespace(model="m", source_service_tier="default")
    manifest = dict(frozen_assessments=True, model="m", source_service_tier="default",
                    compact_assessment=False, low_assessment=True)
    monkeypatch.setattr(lab, "audit", lambda *_: [])
    monkeypatch.setattr(lab, "real_cases", lambda *_: (manifest, {}))
    with pytest.raises(ValueError, match="habitual"):
        lab.inputs(None, settings)
