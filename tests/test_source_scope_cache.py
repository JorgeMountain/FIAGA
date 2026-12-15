"""Alternancia y límites LRU de las proyecciones RA sin leer datos de trabajo."""

import os
import sqlite3
from contextlib import closing

import pytest
from test_source_semantic import CountingModel

from pqrs_claro import source_compiled_cache, source_resident_cache, source_semantic
from pqrs_claro.config import Settings
from pqrs_claro.models import DomainError
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.source_service import SourceService
from pqrs_claro.storage import Conflict


@pytest.fixture
def service(tmp_path, monkeypatch):
    library = SourceLibrary(tmp_path, None)
    for i in range(11):
        library.save_collection({"id": str(i)})
        library.add(
            f"acta{i}.txt", f"Reglas de matrícula para el semestre {i}.".encode(),
            title=f"Calendario {i}", origin="Simulado", category="institutional_norm",
            collection_id=str(i),
        )
    model_dir = tmp_path / "semantic" / "models" / source_semantic.MODEL_REVISION
    for filename in source_semantic.MODEL_ARTIFACTS:
        path = model_dir / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"Modelo de prueba")
    monkeypatch.setattr(source_semantic, "_load_model", lambda *a, **kw: CountingModel())
    instance = SourceService(Settings(data_dir=tmp_path), None, library)
    try:
        yield instance
    finally:
        instance.close()


def prepare(service, count, *, case_id="expediente", excluded="entrada"):
    scope = service.library.link_collections(case_id, list(map(str, range(count))))
    state, sources, chunks, entry = service._search_snapshot(case_id)
    request = {
        "id": "P1", "title": "Calendario", "description": "Indique las reglas de matrícula.",
        "case_id": case_id, "allowed_collection_ids": scope,
    }
    result = service.prepare_search(
        {"id": case_id, "sha256": excluded}, [request], {}, state, sources, chunks, entry,
        service.watch_catalog(case_id, state),
    )
    assert all(c.get("collection_id") in scope or c.get("case_id") == case_id
               for c in result.rows)
    assert all(c["sha256"] != excluded for c in result.rows)
    return result.find(request), result.semantic.diagnostics


def test_six_eleven_six_reuses_verified_snapshot_and_dense_matrix(service, tmp_path):
    six, start = prepare(service, 6)
    eleven, expanded = prepare(service, 11)
    assert not start["ra_cache_hit"] and not expanded["ra_cache_hit"]
    assert len(six) == 6 and len(eleven) == 11
    again, hot = prepare(service, 6)
    assert again == six and hot["ra_cache_hit"] and hot["matrix_reused"]
    other, fresh = prepare(service, 11, case_id="otro")
    assert other == eleven and fresh["ra_cache_hit"] and fresh["matrix_reused"]
    assert len(service._indexes.entries) == 2
    assert len(list((tmp_path / "ra-index").glob("*.ra"))) == 2

    service._indexes.clear()
    for count, original in ((11, eleven), (6, six)):
        result, stats = prepare(service, count)
        assert not stats["ra_cache_hit"] and stats["ra_disk_hit"]
        assert result == original


def test_compact_offsets_match_retained_bytes_and_fit_two_scopes(service):
    from pqrs_claro.source_ra import dense_bytes

    for n in (6, 11):
        prepare(service, n)
    for entry in service._indexes.entries:
        retained = 0
        for part in entry.dense.engine.dense.values():
            assert part.rows.itemsize == 4
            retained += part.rows.nbytes + part.index.ntotal * part.index.d * 4
        assert entry.dense.size == entry.footprint()[1] == retained
    budget = 512 * 1024**2
    counts = (104947, 243128)
    assert sum(dense_bytes(n, 384 * 4) for n in counts) <= budget
    assert sum(counts) * (384 * 4 + 8) > budget
    assert dense_bytes(2**31, 384 * 4, 1) == 1540
    assert dense_bytes(2**31 + 1, 384 * 4, 1) == 1544


def test_most_recent_hit_wins_on_both_tiers(service, tmp_path):
    root = tmp_path / "ra-index"
    six, _ = prepare(service, 6)
    for path in root.glob("*.ra"):
        os.utime(path, (1000, 1000))
    prepare(service, 11)
    os.utime(root / "compiled-2.ra", (2000, 2000))
    assert prepare(service, 6)[1]["ra_cache_hit"]
    prepare(service, 7)
    assert [len(e.scope) for e in service._indexes.entries] == [7, 6]
    assert len(list(root.glob("*.ra"))) == 2
    service._indexes.clear()
    restored, progress = prepare(service, 6)
    assert restored == six and progress["ra_disk_hit"]
    assert not prepare(service, 11)[1]["ra_disk_hit"]


def test_private_evidence_never_goes_to_disk_or_lingers_in_lru(service, tmp_path):
    before, _ = prepare(service, 6)
    path = tmp_path / "ra-index" / "compiled.ra"
    content = path.read_bytes()
    service.library.add(
        "privado.txt", b"Soporte individual de matricula.", title="Matrícula privada",
        category="case_evidence", origin="Ficticio", case_id="privado",
    )
    private, status = prepare(service, 11, case_id="privado")
    assert any(c.get("case_id") == "privado" for c in private)
    assert not status["ra_cache_hit"] and not status["ra_disk_hit"]
    assert list(path.parent.glob("*.ra")) == [path] and content == path.read_bytes()
    actual, _ = prepare(service, 6)
    assert actual == before
    assert all(e.shared for e in service._indexes.entries)


def test_cold_slot_rechecks_exclusion_revocation_and_original_hash(service):
    six, _ = prepare(service, 6)
    eleven, _ = prepare(service, 11)
    excluded = six[0]["sha256"]
    filtered, first = prepare(service, 6, excluded=excluded)
    assert len(filtered) == 5 and not first["ra_cache_hit"]
    assert prepare(service, 11)[1]["ra_cache_hit"]
    assert prepare(service, 6, excluded=excluded)[1]["ra_cache_hit"]

    state = service.library.retrieval_generation("expediente")
    check = service.watch_catalog("expediente", state)
    check()
    service.library.link_collections("expediente", [])
    with pytest.raises(Conflict):
        check()

    path = service.library.original(eleven[0]["source_id"])
    path.write_bytes(b"x" * path.stat().st_size)
    with pytest.raises(DomainError):
        prepare(service, 11)
    assert all(len(e.scope) != 11 for e in service._indexes.entries)


def test_stale_vector_revision_never_restores_old_faiss(service, tmp_path):
    before, _ = prepare(service, 6)
    prepare(service, 11)
    with closing(sqlite3.connect(tmp_path / "semantic/embeddings.sqlite")) as conn, conn:
        conn.execute("DELETE FROM embeddings")
    restored, stats = prepare(service, 6)
    assert stats["ra_cache_hit"] and stats["encoded"] == 6 and not stats.get("matrix_reused")
    assert restored == before
    assert service._indexes.entries[-1].dense.engine is None


def test_caps_refuse_large_slots_without_blocking_search(service, tmp_path, monkeypatch):
    before, _ = prepare(service, 6)
    path = tmp_path / "ra-index" / "compiled.ra"
    original = path.read_bytes()
    service._indexes.clear()
    monkeypatch.setattr(source_compiled_cache, "MAX_FILE_BYTES", 16)
    monkeypatch.setattr(source_resident_cache, "MAX_RESIDENT_BYTES", 16)
    result, stats = prepare(service, 6)
    assert result == before and not stats["ra_disk_hit"] and not stats["ra_cache_hit"]
    assert not service._indexes.entries
    assert path.read_bytes() == original and list(path.parent.iterdir()) == [path]


def test_corrupt_second_slot_does_not_damage_primary(service, tmp_path):
    six, _ = prepare(service, 6)
    eleven, _ = prepare(service, 11)
    service._indexes.clear()
    path = tmp_path / "ra-index" / "compiled-2.ra"
    raw = path.read_bytes()
    path.write_bytes(raw[:-1])
    result, stats = prepare(service, 11)
    assert result == eleven and not stats["ra_disk_hit"]
    # Una construcción en frío puede numerar los términos en otro orden.
    # Se exige restauración íntegra, misma clasificación y mismas citas.
    service._indexes.clear()
    result, stats = prepare(service, 11)
    assert result == eleven and stats["ra_disk_hit"]
    result, stats = prepare(service, 6)
    assert result == six and stats["ra_disk_hit"]


def test_matrix_budget_keeps_text_but_releases_old_faiss(service):
    before, _ = prepare(service, 6)
    prepare(service, 11)
    indexes = service._indexes
    a, b = indexes.entries
    matrix_budget = a.footprint()[1]
    assert a.dense.engine and b.dense.engine and matrix_budget > 0
    # La sesión de B todavía puede estar en uso. El límite de la caché no
    # debe vaciar la matriz de esa sesión al dejar de retenerla.
    indexes.publish(a, matrix_budget)
    assert len(indexes.entries) == 2
    assert indexes.entries[1].vectors is b.vectors and b.vectors
    assert indexes.entries[1].dense.engine is None
    assert sum(e.footprint()[1] for e in indexes.entries) <= matrix_budget
    assert b.dense.engine is not None
    result, stats = prepare(service, 6)
    assert result == before and stats["ra_cache_hit"] and not stats.get("matrix_reused")
    assert stats["encoded"] == 0 and stats["matrix_builds"] == 1


def test_stale_generation_rebuilds_only_the_changed_projection(service, tmp_path):
    six, _ = prepare(service, 6)
    prepare(service, 11)
    service.library.add(
        "nuevo.txt", b"Calendario de matricula actualizado.", title="Calendario nuevo",
        origin="Ficticio", category="institutional_norm", collection_id="10",
    )
    result, stats = prepare(service, 6)
    assert result == six and stats["ra_cache_hit"]
    result, stats = prepare(service, 11)
    assert len(result) == 12 and not stats["ra_cache_hit"] and not stats["ra_disk_hit"]
    assert [len(e.scope) for e in service._indexes.entries] == [11, 6]
    assert len(list((tmp_path / "ra-index").glob("*.ra"))) == 2
