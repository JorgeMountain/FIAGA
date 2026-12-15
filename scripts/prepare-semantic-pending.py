"""Drenar trabajos semánticos ya autorizados sin modificar el catálogo ni los casos."""

import argparse
import json
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing, contextmanager
from pathlib import Path
from time import monotonic

from pqrs_claro.semantic_preparation import SemanticPreparation
from pqrs_claro.source_semantic import _load_model, vector_cache_key


class Catalog:
    def __init__(self, path):
        self.db = path.resolve(strict=True)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
            db.execute("PRAGMA query_only=ON")
            yield db

    def catalog_revision(self):
        with self.connect() as db:
            return db.execute(
                "SELECT revision FROM source_catalog_revision WHERE id=1"
            ).fetchone()[0]


class DrainStop(threading.Event):
    """Comparte la parada de la CLI con los controles entre lotes de ONNX."""

    def __init__(self, stop_file):
        super().__init__()
        self.stop_file = stop_file

    def is_set(self):
        if not super().is_set() and self.stop_file and self.stop_file.exists():
            self.set()
        return super().is_set()


class DrainWorker(SemanticPreparation):
    def _save(self, source_id, key, version, status, progress, error=None):
        # process_one() devuelve True también al registrar un error. Detener esta
        # ejecución sin consumir más trabajos ni confundirla con fallos previos.
        failed = status == "error" or (
            status == "queued" and progress.get("cancelled") and not self.stop_event.is_set()
        )
        if failed:
            self.stop_event.set()
        super()._save(source_id, key, version, status, progress, error)
        if failed:
            raise RuntimeError("Se detuvo la preparación semántica por un error en el trabajo")


def run(folder, workers, jobs=None, stop_file=None):
    stop = DrainStop(stop_file)
    if stop.is_set():
        return
    catalog = Catalog(folder / "biblioteca.sqlite")
    cache = folder / "semantic"
    for file in ("preparation.sqlite", "embeddings.sqlite"):
        if not (cache / file).is_file():
            raise ValueError("Inicia primero la preparación local de FIAGA")
    key = vector_cache_key(cache, verify=True)
    # El tokenizador y la sesión ONNX se inicializan antes de crear los hilos.
    # Cada lote de entrada es independiente. La cola reserva una fuente por transacción.
    model = _load_model(cache, threads=1)
    if vector_cache_key(cache, verify=True) != key:
        raise ValueError("El modelo cambió durante la inicialización")

    def factory(path):
        if path != cache or vector_cache_key(cache, verify=True) != key:
            raise ValueError("Cambió la identidad del modelo")
        return model

    queue = [DrainWorker(catalog, cache, model_factory=factory) for _ in range(workers)]
    for worker in queue:
        worker.stop_event = stop
    lock = threading.Lock()
    start = monotonic()
    claimed = finished = 0
    last = start

    def report():
        status = queue[0].status()
        print(json.dumps(dict(seconds=round(monotonic() - start, 2), processed=finished,
                              documents=status["documents"],
                              prepared=status["prepared_fragments"])), flush=True)

    def process(worker):
        nonlocal claimed, finished, last
        while True:
            if worker.vector_key != key:
                raise ValueError("Cambió la identidad del modelo")
            with lock:
                if stop.is_set() or (jobs is not None and claimed >= jobs):
                    return
                claimed += 1
            # No iniciar _loop ni recuperar trabajos de otro proceso.
            worked = worker.process_one()
            if worker.vector_key != key:
                raise ValueError("Cambió la identidad del modelo")
            if not worked:
                return
            with lock:
                finished += 1
                if monotonic() - last >= 30:
                    report()
                    last = monotonic()

    report()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            futures = [pool.submit(process, worker) for worker in queue]
            for future in as_completed(futures):
                future.result()
        finally:
            stop.set()
    report()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 7), default=3)
    parser.add_argument("--jobs", type=int)
    parser.add_argument("--stop-file", type=Path)
    args = parser.parse_args()
    if args.jobs is not None and args.jobs < 1:
        parser.error("El número de trabajos debe ser positivo")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      TOKENIZERS_PARALLELISM="false")
    run(args.data_dir.resolve(strict=True), args.workers, args.jobs, args.stop_file)
