"""El drenaje de la CLI usa la cola real y un modelo local simulado."""

import json
import sqlite3
import threading
from contextlib import closing
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
from test_semantic_preparation import insert_source
from test_source_semantic import CountingModel

from pqrs_claro.retrieval_generation import install_vector_table
from pqrs_claro.semantic_preparation import SemanticPreparation
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.source_semantic import _model_path

script = Path(__file__).resolve().parents[1] / "scripts" / "prepare-semantic-pending.py"
spec = spec_from_file_location("prepare_semantic_pending", script)
drain = module_from_spec(spec)
spec.loader.exec_module(drain)


@pytest.fixture
def pending(tmp_path, monkeypatch):
    library = SourceLibrary(tmp_path, None)
    model = CountingModel()
    worker = SemanticPreparation(library, model_factory=lambda _: model)
    embeddings = worker.cache_dir / "embeddings.sqlite"
    with closing(sqlite3.connect(embeddings)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        install_vector_table(db)
    monkeypatch.setattr(drain, "_load_model", lambda path, *, threads: model)
    return library, worker, model


def seed(library, worker, size):
    with library.connect() as db:
        for i in range(size):
            insert_source(db, f"norma{i:02d}")
    worker.sync_catalog()


def test_readonly_permissions_and_no_recovery(tmp_path, pending, capsys):
    library, worker, model = pending
    with library.connect() as db:
        insert_source(db, "permitido")
        insert_source(db, "externo", category="historical_response", collection_id="X")
        insert_source(db, "en-curso")
        db.execute("INSERT INTO case_source_collections VALUES ('A', 'X')")
    worker.sync_catalog()
    with worker.connect() as db:
        db.execute("UPDATE jobs SET status='preparing' WHERE source_id='en-curso'")
    with library.connect() as db:
        db.execute("DELETE FROM case_source_collections")
        insert_source(db, "no-encolado")
    with drain.Catalog(library.db).connect() as db, pytest.raises(sqlite3.OperationalError):
        db.execute("DELETE FROM sources")
    drain.run(tmp_path, workers=3)
    assert worker.status()["documents"] == {"ready": 1, "inactive": 1, "preparing": 1}
    assert len(model.calls) == 1 and "permitido" in model.calls[0]
    output = capsys.readouterr().out
    assert "permitido" not in output and "externo" not in output


def test_five_workers_one_claim_per_job_and_global_limit(tmp_path, pending, monkeypatch):
    library, worker, model = pending
    seed(library, worker, 16)
    with worker.connect() as db:
        db.executescript("""
            CREATE TABLE claims(source_id TEXT);
            CREATE TRIGGER log_claim AFTER UPDATE OF status ON jobs
            WHEN OLD.status='queued' AND NEW.status='preparing'
            BEGIN INSERT INTO claims VALUES(NEW.source_id); END;
        """)
    barrier = threading.Barrier(5, timeout=10)
    embed = model.embed

    def simultaneous(texts, batch_size):
        barrier.wait()
        return embed(texts, batch_size)

    with monkeypatch.context() as patch:
        patch.setattr(model, "embed", simultaneous)
        drain.run(tmp_path, workers=5, jobs=10)
    assert worker.status()["documents"] == {"ready": 10, "queued": 6}
    drain.run(tmp_path, workers=5)
    assert worker.status()["documents"] == {"ready": 16}
    assert len(model.calls) == len(set(model.calls)) == 16
    with worker.connect() as db:
        assert db.execute("SELECT count(*),count(DISTINCT source_id) FROM claims").fetchone() == (
            16, 16
        )


def test_stop_before_load_and_between_batches_then_resume(tmp_path, pending, monkeypatch):
    library, worker, model = pending
    path = tmp_path / "parar"
    path.touch()
    with monkeypatch.context() as patch:
        patch.setattr(drain, "_load_model", lambda *_a, **_kw: pytest.fail("Carga innecesaria"))
        drain.run(tmp_path, workers=1, stop_file=path)
    path.unlink()
    pages = [{"number": i, "text": f"Párrafo {i}", "method": "native", "needs_review": False}
             for i in range(1, 21)]
    with library.connect() as db:
        insert_source(db, "extenso")
        db.execute("UPDATE sources SET pages=?", (json.dumps(pages),))
    worker.sync_catalog()
    embed = model.embed

    def interrupt(texts, batch_size):
        path.touch()
        return embed(texts, batch_size)

    with monkeypatch.context() as patch:
        patch.setattr(model, "embed", interrupt)
        drain.run(tmp_path, workers=1, stop_file=path)
    assert worker.status()["documents"] == {"queued": 1}
    assert 0 < len(model.calls) < len(pages)
    path.unlink()
    drain.run(tmp_path, workers=1, stop_file=path)
    assert worker.status()["documents"] == {"ready": 1}
    assert len(model.calls) == len(set(model.calls)) == len(pages)


def test_new_failure_stops_without_consuming_or_recovering_other_jobs(
    tmp_path, pending, monkeypatch, capsys
):
    library, worker, model = pending
    seed(library, worker, 5)

    def fail(*args, **kwargs):
        raise ValueError("texto reservado")

    with monkeypatch.context() as patch:
        patch.setattr(model, "embed", fail)
        with pytest.raises(RuntimeError, match="error en el trabajo"):
            drain.run(tmp_path, workers=1)
    assert worker.status()["documents"] == {"error": 1, "queued": 4}
    assert "texto reservado" not in capsys.readouterr().out
    drain.run(tmp_path, workers=2)
    assert worker.status()["documents"] == {"error": 1, "ready": 4}


def test_failure_of_second_worker_releases_both_claims(tmp_path, pending, monkeypatch):
    library, worker, model = pending
    seed(library, worker, 4)
    workers = []
    claimed = threading.Event()

    class FailingWorker(drain.DrainWorker):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            workers.append(self)

        def _prepare_job(self, *args):
            if self is workers[0]:
                claimed.set()
                assert self.stop_event.wait(timeout=5)
                return super()._prepare_job(*args)
            assert claimed.wait(timeout=5)
            raise sqlite3.OperationalError("Fallo de lectura simulado")

    monkeypatch.setattr(drain, "DrainWorker", FailingWorker)
    with pytest.raises(sqlite3.OperationalError, match="Fallo de lectura simulado"):
        drain.run(tmp_path, workers=2)
    assert worker.status()["documents"] == {"queued": 4}
    assert not model.calls


@pytest.mark.parametrize("when", ["load", "encode"])
def test_changed_tokenizer_never_promotes_a_job(tmp_path, pending, monkeypatch, when):
    library, worker, model = pending
    tokenizer = _model_path(worker.cache_dir) / "tokenizer.json"
    tokenizer.parent.mkdir(parents=True)
    tokenizer.write_bytes(b"first")
    seed(library, worker, 3)
    key = worker.vector_key
    embed = model.embed

    def swap(*args, **kwargs):
        tokenizer.write_bytes(b"changed")
        return model if when == "load" else embed(*args, **kwargs)

    if when == "load":
        monkeypatch.setattr(drain, "_load_model", swap)
    else:
        monkeypatch.setattr(model, "embed", swap)
    with pytest.raises(ValueError, match="modelo"):
        drain.run(tmp_path, workers=1)
    assert worker.vector_key != key
    with worker.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs WHERE status!='queued'").fetchone() == (0,)
    with closing(sqlite3.connect(worker.cache_dir / "embeddings.sqlite")) as db:
        assert db.execute(
            "SELECT COUNT(*) FROM embeddings WHERE model_key!=?", (key,)
        ).fetchone() == (0,)
