"""Mide recuperación local con consultas y permisos congelados entre generaciones.

Ejecutar con python -m scripts.wave3_eval desde la raíz del proyecto. No se envían
consultas a SECOP ni a servicios de IA. Se evalúa la recuperación del RAG local,
no el cálculo de agregados de Excel, la generación de respuestas ni su corrección.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pqrs_claro.corpus_vectors import index_signature, preload_index
from pqrs_claro.source_context import build_source_requests
from pqrs_claro.unified_retriever import UnifiedRetriever
from scripts.check_retrieval_benchmark import digest, hits, normalized, read, session
from scripts.retrieval_rubric import latency, validate_split

CUTS = (5, 10, 24)
PROTOCOL = "fiaga-local-3a-v1"
GROUPS = ("historico", "piloto")


@dataclass
class Packet:
    group: str
    case: dict
    scope: list
    reference: dict
    requests: list

    def open(self, corpus):
        return session(self.case, [], self.scope, self.requests, corpus, "hybrid")

    def signature(self, req):
        return digest([self.case, self.scope, self.reference, req])


def packets(path):
    """La reserva se excluye antes de abrir expedientes o referencias."""
    samples = []
    for group in GROUPS:
        root = path / group
        entries = read(root / "manifest.json")["cases"]
        validate_split(entries)
        for entry in entries:
            if entry["split"] != "development":
                continue
            case, scope, ref = [read(root / entry[k]) for k in ("case", "scope", "reference")]
            if case["id"] != entry["id"] or not case.get("sha256") or entry.get("chunks"):
                raise ValueError(
                    "Se necesitan escritos identificados del piloto sin anexos locales."
                )
            reqs = build_source_requests(
                case, allowed_collection_ids=scope, reference_date=ref["cutoff"]
            )
            checks = ref["checks"]
            seen = {(c["request_id"], c["requirement_id"]) for c in checks}
            if (
                not reqs
                or len(seen) != len(checks)
                or {r["id"] for r in reqs} != {i for i, _ in seen}
            ):
                raise ValueError("Las peticiones y sus referencias no coinciden.")
            samples.append(Packet(group, case, scope, ref, reqs))
    if not samples or len({p.case["sha256"] for p in samples}) != len(samples):
        raise ValueError("Faltan escritos o hay originales repetidos.")
    return samples


def _score(packet, req, found):
    if any(
        c["collection_id"] not in packet.scope
        or c.get("case_id")
        or c.get("origin_case_id")
        or c["sha256"] == packet.case["sha256"]
        for c in found
    ):
        raise ValueError("Se devolvió un documento fuera del ámbito autorizado.")
    # Un eco del enunciado se invalida sin adelantar las posiciones que siguen.
    echoes = [
        normalized(q["description"])[:115]
        for q in packet.requests
        if len(normalized(q["description"])) >= 115
    ]
    masked = [
        {"source_id": ""}
        if "repartoresponsabilidades" in normalized(c.get("filename", ""))
        or any(echo in normalized(c["quote"]) for echo in echoes)
        else c
        for c in found
    ]
    checks = [c for c in packet.reference["checks"] if c["request_id"] == req["id"]]

    def ranks(items):
        return [next((rank for rank, _ in hits(check, items)), 0) for check in checks]

    return {
        "id": packet.case["id"],
        "group": packet.group,
        "request": req["id"],
        "requirements": [c["requirement_id"] for c in checks],
        "ranks": ranks(masked),
        "raw": ranks(found),
        "echoes": sum(not c["source_id"] for c in masked),
        "result_hash": digest([c["chunk_id"] for c in found]),
        "signature": packet.signature(req),
    }


def _one(packet, idx, req):
    start = time.perf_counter()
    found = idx.retrieve(req, limit=24)
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    vec = idx.diagnostics.get("vector_search", {}).get(req["id"], {})
    if vec.get("status") != "ready":
        raise ValueError("La evaluación requiere el índice híbrido activo.")
    return dict(
        **_score(packet, req, found), elapsed=elapsed, vec_ms=vec["ms"], scored=vec["scored"]
    )


def _key(row):
    return (row["group"], row["id"], row["request"])


def _keys(rows):
    fingerprints = {_key(r): (r["signature"], tuple(r["requirements"])) for r in rows}
    if not fingerprints or len(fingerprints) != len(rows):
        raise ValueError("La medición está vacía o repite una consulta.")
    return fingerprints


def _hits(rows, k):
    return {
        (*_key(r), field)
        for r in rows
        for field, rank in zip(r["requirements"], r["ranks"], strict=True)
        if 0 < rank <= k
    }


def summarize(rows):
    """Cobertura micro por requisito y completa por pregunta. P95 por rango superior."""
    _keys(rows)
    return {
        "cases": len({r["id"] for r in rows}),
        "questions": len(rows),
        "requirements": sum(len(r["requirements"]) for r in rows),
        "hits": {str(k): len(_hits(rows, k)) for k in CUTS},
        "complete": {
            str(k): sum(bool(r["ranks"]) and all(0 < x <= k for x in r["ranks"]) for r in rows)
            for k in CUTS
        },
        "masked_echoes": sum(r["echoes"] for r in rows),
        "elapsed": latency([r["elapsed"] for r in rows]),
        "vector": latency([r["vec_ms"] for r in rows]),
    }


def groups(rows):
    groups = {"all": rows}
    for r in rows:
        groups.setdefault(r["group"], []).append(r)
    return groups


def compare(old, new):
    if (
        _keys(old["rows"]) != _keys(new["rows"])
        or old["vector"]["model"] != new["vector"]["model"]
        or old["protocol"] != new["protocol"]
    ):
        raise ValueError("Cambió la muestra, el protocolo, el ámbito o el modelo de vectores.")
    result = {}
    old_groups = groups(old["rows"])
    for group, rows in groups(new["rows"]).items():
        prev = old_groups[group]
        times = summarize(rows)["elapsed"]
        then = summarize(prev)["elapsed"]
        result[group] = {
            "time_delta_ms": {k: round(times[k] - then[k], 3) for k in ("median_ms", "p95_ms")},
            "lost": {str(k): sorted(_hits(prev, k) - _hits(rows, k)) for k in CUTS},
            "gained": {str(k): sorted(_hits(rows, k) - _hits(prev, k)) for k in CUTS},
        }
    return result


def _peak_memory_mb():
    if sys.platform == "win32":
        try:
            import win32api
            import win32process
        except ImportError:
            return None
        rss = win32process.GetProcessMemoryInfo(win32api.GetCurrentProcess())["PeakWorkingSetSize"]
        return round(rss / 1024**2, 1)
    return None


def _burst(jobs, corpus, baseline):
    # Una sesión por hilo. El cronómetro de ráfaga arranca al liberarse la barrera.
    reference = {_key(r): r for r in baseline}
    marks = {}

    def start():
        marks["time"] = time.perf_counter()
        marks["cpu"] = time.process_time()

    barrier = threading.Barrier(len(jobs), action=start, timeout=60)

    def worker(task):
        p, r = task
        with p.open(corpus) as idx:
            barrier.wait()
            row = _one(p, idx, r)
            previous = reference[_key(row)]
            if row["signature"] != previous["signature"]:
                raise ValueError("La consulta no coincide con la medida en serie.")
            return {
                "key": _key(row),
                "elapsed": row["elapsed"],
                "serial_ms": previous["elapsed"],
                "stable": previous["result_hash"] == row["result_hash"],
                "same_ranks": previous["ranks"] == row["ranks"],
            }

    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        results = list(pool.map(worker, jobs))
    return {
        "n": len(jobs),
        "wall_ms": round((time.perf_counter() - marks["time"]) * 1000, 2),
        "cpu_seconds": round(time.process_time() - marks["cpu"], 2),
        "peak_process_mb": _peak_memory_mb(),
        "times": latency([r["elapsed"] for r in results]),
        "serial": latency([r["serial_ms"] for r in results]),
        "identical_lists": sum(r["stable"] for r in results),
        "identical_ranks": sum(r["same_ranks"] for r in results),
        "points": results,
    }


def _tasks(samples):
    all_rows = [(p, q) for p in samples for q in p.requests]
    priority = [
        pair for pair in all_rows if pair[0].group == "piloto" and pair[1]["id"] in ("P33", "P34")
    ]
    rest = [pair for pair in all_rows if pair not in priority]
    return priority + rest


def _sample_keys(samples):
    return {
        (p.group, p.case["id"], req["id"]): (
            p.signature(req),
            tuple(
                c["requirement_id"] for c in p.reference["checks"] if c["request_id"] == req["id"]
            ),
        )
        for p in samples
        for req in p.requests
    }


def _serial(samples, corpus):
    rows = []
    for p in samples:
        with p.open(corpus) as index:
            for req in p.requests:
                row = _one(p, index, req)
                rows.append(row)
                print(len(rows), p.case["id"], req["id"], row["elapsed"], row["ranks"], flush=True)
    return rows


def _code():
    pkg = Path(inspect.getfile(UnifiedRetriever)).parent
    return digest({
        p.relative_to(pkg).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in pkg.rglob("*.py")
    })


def measure(path, corpus, serial=None, levels=()):
    tests = packets(path)
    version = index_signature(corpus)
    if version["status"] != "ready":
        raise ValueError("Índice desactualizado o ilegible.")
    output = {
        "protocol": PROTOCOL,
        "code": _code(),
        "started": datetime.now().isoformat(),
        "vector": version,
        "llm_calls": 0,
        "external_calls": 0,
    }
    t = time.perf_counter()
    if preload_index(corpus, None) != "ready":
        raise ValueError("Falló la precarga del índice.")
    output["preload_ms"] = round((time.perf_counter() - t) * 1000, 2)
    print("Precarga (ms)", output["preload_ms"], flush=True)
    if serial:
        if (
            serial["vector"] != version
            or serial["protocol"] != PROTOCOL
            or serial["code"] != output["code"]
            or _keys(serial["rows"]) != _sample_keys(tests)
        ):
            raise ValueError("La serie debe usar el mismo índice, código, protocolo y muestra.")
        output["rows"] = serial["rows"]
        output["preload_for_bursts_ms"] = output["preload_ms"]
        output["preload_ms"] = serial["preload_ms"]
        output["started"] = serial["started"]
    else:
        output["rows"] = _serial(tests, corpus)
    output["groups"] = {k: summarize(rows) for k, rows in groups(output["rows"]).items()}
    output["bursts"] = []
    jobs = _tasks(tests)
    for n in levels:
        if n < 1 or n > min(10, len(jobs)):
            raise ValueError("Concurrencia no válida.")
        print("Ráfaga", n, flush=True)
        item = _burst(jobs[:n], corpus, output["rows"])
        print(item["times"], item["identical_lists"], item["peak_process_mb"], flush=True)
        output["bursts"].append(item)
    if version != index_signature(corpus) or output["code"] != _code():
        raise ValueError("El índice o el código cambiaron durante la medición.")
    output["peak_process_mb"] = _peak_memory_mb()
    output["finished"] = datetime.now().isoformat()
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pilot", type=Path, default=Path("output/qa/rag-vectorial"))
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--serial", type=Path)
    parser.add_argument("--burst", nargs="+", type=int, choices=range(1, 11))
    args = parser.parse_args()
    if args.output.exists() or args.output.resolve().is_relative_to(args.corpus.resolve()):
        parser.error("Usa un archivo nuevo fuera de la carpeta del corpus.")
    if args.serial and not args.burst:
        parser.error("Para reutilizar una ejecución en serie indica también --burst.")
    result = measure(
        args.pilot, args.corpus, read(args.serial) if args.serial else None, args.burst or ()
    )
    if args.baseline:
        result["comparison"] = compare(read(args.baseline), result)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as target:
        json.dump(result, target, indent=2, ensure_ascii=False)
    print(result["groups"], flush=True)


if __name__ == "__main__":
    main()
