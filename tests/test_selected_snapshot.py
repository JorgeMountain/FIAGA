"""Only the selected versions are materialized, with all normal evidence guards."""

import json
from contextlib import contextmanager

import pytest
from test_library_performance import seed
from test_validation_read_cost import validation  # noqa: F401

from pqrs_claro import source_library
from pqrs_claro.models import DomainError
from pqrs_claro.review_service import ReviewService
from pqrs_claro.source_library import SourceLibrary, SourceScopeError
from pqrs_claro.storage import Conflict


def add(library, name, **fields):
    return library.add(
        name + ".txt", f"Texto de prueba para {name}.".encode(),
        title=name, origin="Prueba", category="institutional_norm", **fields,
    )


def test_draft_selection_rechecks_bytes_and_revocation_during_hash(tmp_path, monkeypatch):
    library = SourceLibrary(tmp_path, None)
    library.save_collection({"id": "area"})
    library.link_collections("case", ["area"])
    private = add(library, "adjunto", case_id="case")
    shared = add(library, "manual", collection_id="area")
    ids = [private["id"], shared["id"]]
    library.verify_selection("case", ids)
    with pytest.raises(SourceScopeError):
        library.verify_selection("other", ids)
    path = library.original(shared["id"], "case")
    original = path.read_bytes()
    path.write_bytes(b"x" * len(original))
    with pytest.raises(DomainError):
        library.verify_selection("case", ids)
    path.write_bytes(original)
    verify = library.verify_originals

    def withdraw(sources):
        verify(sources)
        library.link_collections("case", [])

    monkeypatch.setattr(library, "verify_originals", withdraw)
    with pytest.raises(SourceScopeError):
        library.verify_selection("case", ids)


def test_selected_rows_match_full_snapshot_order_chunks_and_immediate_revocation(tmp_path):
    library = SourceLibrary(tmp_path, None)
    library.save_collection({"id": "linked"})
    library.link_collections("one", ["linked"])
    first = add(library, "public")
    add(library, "unselected")
    local = add(library, "private", case_id="one")
    linked = add(library, "linked", collection_id="linked")
    with library.connect() as conn:
        conn.execute("UPDATE sources SET body=json_remove(body,'$.extraction_status') WHERE id=?",
                     (first["id"],))
        conn.execute("UPDATE sources SET body=json_set(body,'$.extraction_status','partial') "
                     "WHERE id=?", (linked["id"],))

    ids = [first["id"], linked["id"], local["id"], first["id"]]
    sources, chunks = library.snapshot("one")
    assert library.snapshot("one", source_ids=iter(ids)) == (
        [s for s in sources if s["id"] in ids],
        [c for c in chunks if c["source_id"] in ids],
    )
    assert {c["source_id"] for c in chunks} >= set(ids)
    with pytest.raises(SourceScopeError):
        library.snapshot("two", source_ids=[local["id"]])
    library.link_collections("one", [])
    with pytest.raises(SourceScopeError):
        library.snapshot("one", source_ids=ids)


def test_ineligible_or_obsolete_version_rejects_entire_selection(tmp_path):
    library = SourceLibrary(tmp_path, None)
    valid = add(library, "public")
    old = add(library, "old")
    seed(library, "new", document_id=old["document_id"], version=2, case_id="other")
    seed(library, "foreign", case_id="other")
    seed(library, "archive", category="archive_only")
    seed(library, "previous", category="previous_response")
    seed(library, "superseded", validity="superseded")
    seed(library, "pending", extraction_status="pending")
    seed(library, "unknown", extraction_status=None)
    assert [s["id"] for s in library.eligible("one")] == [valid["id"]]
    for denied in (old["id"], "new", "foreign", "archive", "previous", "superseded",
                   "pending", "unknown", "missing"):
        with pytest.raises(SourceScopeError):
            library.snapshot("one", source_ids=[valid["id"], denied])


def test_selected_metadata_uses_id_lookups_without_loading_other_eligible_sources(
    tmp_path, monkeypatch,
):
    library = SourceLibrary(tmp_path, None)
    chosen = add(library, "chosen")
    for index in range(20):
        seed(library, str(index), notes="x" * 2000)
    statements, decoded = [], []
    connect, loads = library.connect, json.loads

    @contextmanager
    def traced():
        with connect() as conn:
            conn.set_trace_callback(statements.append)
            yield conn

    def decode(value, *args, **kwargs):
        decoded.append(value)
        return loads(value, *args, **kwargs)

    monkeypatch.setattr(library, "connect", traced)
    monkeypatch.setattr(source_library.json, "loads", decode)
    assert library.snapshot("one", source_ids=set()) == ([], [])
    assert not decoded
    sources, _ = library.snapshot("one", source_ids=[chosen["id"]])
    assert [s["id"] for s in sources] == [chosen["id"]]
    assert len(decoded) == 2  # Metadata and pages of the chosen document.
    query, = [s for s in statements if s.startswith("SELECT s.body")]
    with connect() as conn:
        plan = conn.execute("EXPLAIN QUERY PLAN " + query).fetchall()
    assert any("SEARCH s " in row[3] and "id=?" in row[3] for row in plan), plan


@pytest.mark.parametrize("change", ["original", "citation"])
def test_review_uses_one_reconciled_snapshot_and_revalidates_on_next_sync(
    validation, monkeypatch, change,  # noqa: F811
):
    env = validation
    case_id, version = env.case["id"], env.case["version"]
    library = env.library
    run = library.latest_run(case_id)
    _, (chunk,) = library.snapshot(case_id)
    candidate = {
        **{key: chunk[key] for key in ("source_id", "document_id", "version")},
        "chunks": [{key: chunk[key] for key in (
            "chunk_id", "quote", "page", "line_start", "line_end", "location_kind",
        )}],
    }
    run["results"][0].update(supports=[], candidate_documents=[candidate], missing=[])
    library.save_run(run)
    original = library.original(chunk["source_id"], case_id)
    snapshot = library.snapshot
    calls = []

    def tracked(current, *, source_ids):
        calls.append((current, source_ids))
        return snapshot(current, source_ids=source_ids)

    monkeypatch.setattr(library, "snapshot", tracked)
    reviews = ReviewService(env.settings, env.cases, library, env.sources, env.drafts)
    try:
        result = reviews.start(case_id, version, before_draft=True)
        support, = result["requests"][0]["available_supports"]
        assert support["origin_selection"] == "candidate"
        assert support["quote"] == chunk["quote"] and support["sha256"] == chunk["sha256"]
        assert calls == [(case_id, {chunk["source_id"]})]
        if change == "original":
            original.write_bytes(b"x" * original.stat().st_size)
            error = DomainError
        else:
            candidate["chunks"][0]["quote"] = "Otra cita"
            library.save_run(run)
            error = Conflict
        with pytest.raises(error):
            reviews.start(case_id, version, before_draft=True)
        assert calls == [(case_id, {chunk["source_id"]})] * 2
    finally:
        reviews.close()
