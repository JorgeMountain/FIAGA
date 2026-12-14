"""Reproducción local de la preparación con lecturas guardadas y sin acceso a red."""

import json
import os
import shutil
import sqlite3
import sys
import threading
from argparse import ArgumentParser
from collections import Counter, defaultdict, deque
from contextlib import closing
from copy import deepcopy
from functools import wraps
from pathlib import Path
from time import perf_counter as clock
from time import sleep

import ormsgpack as msg

BASE = Path(__file__).resolve().parent / "local"
QA = BASE / "qa-alcance-32"


def offline(event, args):
    if event == "socket.connect":
        raise RuntimeError("Ensayo sin red")


def read(name, sql, args=()):
    with closing(sqlite3.connect((QA / (name + ".sqlite")).as_uri() + "?mode=ro", uri=True)) as db:
        return list(db.execute(sql, args))


def copy_data(dest):
    dest.mkdir(exist_ok=False)
    (dest / "semantic").mkdir()
    for name in ["expedientes", "biblioteca", "semantic/embeddings", "semantic/preparation"]:
        origin = QA / (name + ".sqlite")
        with (
            closing(sqlite3.connect(origin.as_uri() + "?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(dest / (name + ".sqlite"))) as clone,
        ):
            source.backup(clone)
    for db, tables in (
        ("expedientes", ["preparations"]),
        ("biblioteca", ["source_runs", "source_run_progress"]),
    ):
        with closing(sqlite3.connect(dest / (db + ".sqlite"))) as conn, conn:
            for t in tables:
                conn.execute("DELETE FROM " + t)
    for folder in ("files", "ra-index", "semantic/models"):
        shutil.copytree(QA / folder, dest / folder)


def history(name, cid, req):
    rows = read(
        name + "_checkpoints",
        "SELECT checkpoint FROM checkpoints WHERE thread_id LIKE ? ORDER BY checkpoint_id",
        (cid + ":" + req + ":%",),
    )
    return [msg.unpackb(r[0])["channel_values"] for r in rows]


class Replay:
    def __init__(self, cid, qs, timed):
        from pqrs_claro.performance_metrics import read_metrics

        self.sources = {q: history("source", cid, q)[-1] for q in qs}
        self.drafts = {q: history("draft", cid, q) for q in qs}
        self.delays = defaultdict(deque)
        self.errors = []
        self.timed = timed
        for e in read_metrics(QA, cid)["events"]:
            if e["kind"] == "provider" and e["request_id"]:
                self.delays[e["request_id"], e["operation"]].append(e["seconds"])
        self.calls = Counter()
        self.lock = threading.Lock()

    def delay(self, q, name):
        with self.lock:
            seconds = self.delays[q, name].popleft()
            self.calls[name] += 1
        if self.timed:
            sleep(seconds)

    def assess(self, request, candidates):
        q = request["id"]
        expected = self.sources[q]
        assert len(candidates) == 24
        if candidates != expected["candidates"] or request != expected["request"]:
            self.errors.append(
                (
                    q,
                    "inputs",
                    sum(a != b for a, b in zip(candidates, expected["candidates"])),
                    request != expected["request"],
                )
            )
            if [r["chunk_id"] for r in candidates] != [
                r["chunk_id"] for r in expected["candidates"]
            ]:
                raise AssertionError("Orden distinto")
        self.delay(q, "sources.assess")
        return deepcopy(expected["finding"])

    def plan(self, request, finding):
        q = request["id"]
        state = self.drafts[q][-1]
        if request != state["request"] or finding != state["finding"]:
            self.errors.append(
                (
                    q,
                    "draft",
                    [k for k in finding if finding[k] != state["finding"].get(k)],
                    request != state["request"],
                )
            )
        self.delay(q, "draft.planselection")
        return deepcopy(state["plan"])

    def write(self, request, finding, plan):
        q = request["id"]
        state = self.drafts[q][-1]
        assert (request, finding, plan) == (state["request"], state["finding"], state["plan"])
        self.delay(q, "draft.draftselection")
        return deepcopy(next(x["draft"] for x in self.drafts[q] if "draft" in x))

    def check(self, request, finding, plan, draft):
        q = request["id"]
        self.delay(q, "draft.checks")
        state = (
            self.drafts[q][-1]
            if not self.delays[q, "draft.checks"]
            else next(x for x in self.drafts[q] if "checks" in x)
        )
        assert draft == state["draft"] and plan == state["plan"]
        return deepcopy(state["checks"])

    def repair(self, request, finding, plan, draft, checks):
        q = request["id"]
        self.delay(q, "draft.citationrepair")
        state = self.drafts[q][-1]
        result = deepcopy(state["draft"])
        for key in ("removed_request_scope_indices", "added_unit_ids"):
            result["_" + key] = state["repair"].get(key, [])
        return result


def measure(st):
    from pqrs_claro import source_semantic, source_service

    events = []
    epoch = clock()

    def watch(obj, name, prefix):
        if not hasattr(obj, name):
            return
        original = getattr(obj, name)

        @wraps(original)
        def call(*args, **kwargs):
            a = clock()
            try:
                return original(*args, **kwargs)
            finally:
                b = clock()
                events.append(
                    (
                        prefix + "." + name,
                        round(a - epoch, 5),
                        round(b - a, 5),
                        threading.current_thread().name.rsplit("_", 1)[0],
                    )
                )
                if b - a > 2 or (name == "save" and prefix == "prep"):
                    print(
                        "trace",
                        round(b - epoch, 2),
                        prefix,
                        name,
                        round(b - a, 3),
                        kwargs.get("stage", ""),
                        flush=True,
                    )

        setattr(obj, name, call)

    for obj, prefix, names in (
        (
            st.library,
            "lib",
            "scoped eligible snapshot verify_originals original save_run save_run_progress "
            "latest_run retrieval_generation sector_labels_snapshot",
        ),
        (
            st.sources,
            "src",
            "_search_snapshot _inputs_bundle _checked_map _fingerprint_base_inputs "
            "get progress start run prepare_search",
        ),
        (st.drafts, "draft", "_current _validation_key _inputs get progress start run"),
        (st.reviews, "review", "_inputs get start"),
        (st.preparation, "prep", "save wait"),
        (st.semantic_preparation, "queue", "enqueue"),
        (source_semantic.SemanticIndex, "sem", "prepare passage_vectors"),
        (source_service, "source", "digest catalog_audit retrieve apply_evidence_contract"),
    ):
        for name in names.split():
            watch(obj, name, prefix)
    return epoch, events


def run(opts):
    from pqrs_claro.app import create_app
    from pqrs_claro.config import Settings
    from pqrs_claro.source_library import digest

    cid = (QA / "solicitado.lock").read_text().strip()
    original = json.loads(read("biblioteca", "SELECT body FROM source_run_progress")[0][0])
    assert original["case_id"] == cid
    qs = [r["request_id"] for r in original["results"]]
    replay = Replay(cid, qs, opts.wait)
    dest = BASE / ("latencia-" + opts.name)
    assert opts.name.isalnum() and dest.resolve().parent == BASE.resolve() and not dest.exists()
    copy_data(dest)
    settings = Settings(
        data_dir=dest,
        model=original["reader_policy"]["model"],
        api_key="",
        management_enabled=False,
        initial_review_enabled=False,
        source_concurrency=5,
        draft_concurrency=5,
    )
    st = create_app(
        settings, interface="recorrido", source_assessor=replay, draft_engine=replay
    ).state
    st.library.root = QA / "library"
    st.semantic_preparation.thread = threading.current_thread()
    svc = st.sources
    case = st.store.get(cid)
    assert case["status"] == "confirmed" and not st.library.latest_run(cid)
    t = clock()
    warm = {"id": "qa-verificacion", "sha256": case["sha256"]}
    state, sources, chunks, entry = svc._search_snapshot(warm["id"])
    assert digest({**state, "case_id": cid}) == original["index_generation"]

    def scope():
        assert svc._generation(warm["id"]) == digest(state)

    h = svc.prepare_search(warm, [], {}, state, sources, chunks, entry, scope, preload=True)
    print("warm", h, len(sources), len(chunks), round(clock() - t, 3), flush=True)
    assert h["status"] == "ready" and h["from_disk"]
    del sources, chunks, entry
    start, events = measure(st)
    st.preparation.start(cid, case["version"])
    while cid in st.preparation.active:
        sleep(0.1)
        assert clock() - start < 450
    total = clock() - start
    job = st.preparation.get(cid)
    report = {
        "elapsed": round(total, 3),
        "timed": opts.wait,
        "events": list(events),
        "calls": replay.calls,
        "status": job["status"],
    }
    (dest / "times.json").write_text(json.dumps(report), encoding="utf8")
    print(
        "seconds",
        report["elapsed"],
        job["status"],
        replay.calls,
        "discrepancies",
        replay.errors[:2],
    )
    for event in sorted({r[0] for r in report["events"]}):
        times = [r[2] for r in report["events"] if r[0] == event]
        print(event, len(times), round(sum(times), 3), round(max(times), 3))
    current = st.library.latest_run(cid, compact=True)
    print(
        "progress",
        current.get("retrieval_progress", {}).get("prepared"),
        [r["status"] for r in current["results"]],
    )
    assert job["status"] == "ready" and not replay.errors and sum(replay.calls.values()) == 42
    assert not any(replay.delays.values())
    assert current["results"] == original["results"]
    previous = {
        json.loads(b)["request_id"]: json.loads(b)
        for (b,) in read("revisiones", "select body from review_requests")
    }
    rows = st.reviews.get(cid)["requests"]
    assert len(previous) == len(rows) == len(qs) == 10
    for r in rows:
        for key in (
            "paragraphs",
            "status",
            "pending",
            "approval",
            "available_supports",
            "sufficiency",
        ):
            assert r[key] == previous[r["request_id"]][key], key
    print("MATCH 240 candidates, findings, 10 drafts and reviews", flush=True)


if __name__ == "__main__":
    sys.addaudithook(offline)
    if not __debug__ or os.getenv("OPENAI_API_KEY") or os.getenv("PQRS_CLARO_API_KEY"):
        raise RuntimeError("Usa Python sin optimización y un entorno de prueba sin claves")
    ap = ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("--wait", action="store_true")
    run(ap.parse_args())
