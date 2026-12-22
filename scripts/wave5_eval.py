"""Banco local de recuperación y verificación de citas. Ver docs/medicion-ola5.md."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

from pqrs_claro.corpus_vectors import index_signature, preload_index
from scripts.check_retrieval_benchmark import digest, read
from scripts.retrieval_rubric import latency
from scripts.wave3_eval import Packet, _code, _hits, _key, _keys, _peak_memory_mb
from scripts.wave5_eval_checks import Verifier
from scripts.wave5_eval_sample import SCHEMA

PROTOCOL = "fiaga-wave5-v1"
CUTS = (1, 5, 10, 24)


def _save(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("x", encoding="utf8") as target:
        json.dump(value, target, indent=2, ensure_ascii=False)


def load_sample(path):
    content = read(path)
    if content["schema"] != SCHEMA or digest(content["samples"]) != content["seal"]:
        raise ValueError("Muestra modificada.")
    samples = [Packet(**p) for p in content["samples"]]
    seen = set()
    for sample in samples:
        for req in sample.requests:
            key = (sample.case["id"], req["id"])
            if (
                key in seen
                or req["case_id"] != key[0]
                or req["allowed_collection_ids"] != sample.scope
                or req["reference_date"] != sample.reference["cutoff"]
            ):
                raise ValueError("Petición repetida o permisos incoherentes.")
            seen.add(key)
    return samples, content["seal"]


def groups(rows):
    by = {"serie": rows}
    for row in rows:
        group = row["group"]
        if group != "control":
            by.setdefault("reales", []).append(row)
            if group != "ampliacion":
                by.setdefault("piloto_previo", []).append(row)
            by.setdefault(group, []).append(row)
        else:
            by.setdefault("controles", []).append(row)
        by.setdefault("tipo/" + row["topic"], []).append(row)
    return by


def metrics(rows):
    _keys(rows)
    positive = [r for r in rows if r["requirements"]]
    negative = [r for r in rows if not r["requirements"]]
    ranks = [x for r in positive for x in r["ranks"]]
    if any(type(x) is not int or x < 0 or x > 24 for x in ranks):
        raise ValueError("Rango fuera del límite de la prueba.")
    tops = {}
    for k in CUTS:
        tops[str(k)] = {
            "localized": len(_hits(positive, k)),
            "any": sum(any(0 < x <= k for x in r["ranks"]) for r in positive),
            "complete": sum(all(0 < x <= k for x in r["ranks"]) for r in positive),
        }

    def reciprocal(values):
        return round(sum(1 / x for x in values if x) / len(values), 5) if values else None

    times = [r["elapsed"] for r in rows]
    return dict(
        questions=len(rows),
        positive=len(positive),
        negative=len(negative),
        requirements=len(ranks),
        tops=tops,
        mrr=reciprocal([min((x for x in r["ranks"] if x), default=0) for r in positive]),
        mean_rr_requirement=reciprocal(ranks),
        reasons=dict(Counter(reason for r in rows for reason in r["reasons"])),
        negative_empty=sum(not r["count"] for r in negative),
        negative_false_links=sum(r["false_link"] for r in negative),
        verified=sum(r["count"] for r in rows),
        masked=sum(r["echoes"] for r in rows),
        review=sum(r["review"] for r in rows),
        posterior=sum(r["posterior"] for r in rows),
        elapsed=latency(times),
        total_ms=round(sum(times), 2),
        vector=latency([r["vec_ms"] for r in rows]),
    )


def compare(old, new):
    if (
        old["protocol"] != new["protocol"]
        or old["seal"] != new["seal"]
        or _keys(old["rows"]) != _keys(new["rows"])
        or [_key(r) for r in old["rows"]] != [_key(r) for r in new["rows"]]
        or old["vector"]["model"] != new["vector"]["model"]
        or old["pair"] != new["pair"]
        or old.get("query_seal") != new.get("query_seal")
        or (old["pair"] and (old["side"], new["side"]) != ("a", "b"))
    ):
        raise ValueError("Las muestras, el orden, los permisos o el protocolo no coinciden.")
    result = {}
    prev = groups(old["rows"])
    for group, current in groups(new["rows"]).items():
        previous = prev[group]
        a, b = metrics(previous), metrics(current)
        shifted = []
        elapsed = []
        identical = 0
        for p, q in zip(previous, current, strict=True):
            if p["topic"] != q["topic"]:
                raise ValueError("Cambió la tipología de la pregunta.")
            identical += p["literal_hash"] == q["literal_hash"]
            elapsed.append(round(q["elapsed"] - p["elapsed"], 2))
            for ref, x, y in zip(p["requirements"], p["ranks"], q["ranks"], strict=True):
                if x != y:
                    shifted.append((_key(p), ref, x, y))
        result[group] = dict(
            before=a,
            after=b,
            lost={str(k): sorted(_hits(previous, k) - _hits(current, k)) for k in CUTS},
            gained={str(k): sorted(_hits(current, k) - _hits(previous, k)) for k in CUTS},
            changed_rank=shifted,
            identical_lists=identical,
            slower=sum(d > 0 for d in elapsed),
            delta_ms={
                k: round(b["elapsed"][k] - a["elapsed"][k], 2) for k in ("median_ms", "p95_ms")
            },
            slowest=sorted(
                [(d, _key(row)) for d, row in zip(elapsed, current, strict=True) if d > 0],
                reverse=True,
            )[:4],
        )
    return dict(
        groups=result,
        pair=old["pair"],
        same_code=old["code"] == new["code"],
        preload_ms=[old["preload_ms"], new["preload_ms"]],
    )


def check_parity(old, new):
    """Exige evidencia idéntica al refactorizar sobre la misma generación."""
    if not old.get("pair") or not old.get("query_seal") or old["vector"] != new["vector"]:
        raise ValueError("Se requiere un par alternado sobre la misma generación y consultas.")
    counters = ("external_calls", "llm_calls")
    if any(report.get(key) != 0 for report in (old, new) for key in counters):
        raise ValueError("Se requiere una medición exclusivamente local.")
    comparison = compare(old, new)
    check_traces(old, new)
    comparison["identical_traces"] = len(old["rows"])
    return comparison


def check_traces(old, new):
    """Comparar la misma evidencia en dos ejecuciones sin incluir tiempos."""
    timings = {"elapsed", "vec_ms"}
    required = {"literal_hash", "result_hash", "support", "review", "ranks", "false_link"}
    for i, (a, b) in enumerate(zip(old["rows"], new["rows"], strict=True), start=1):
        for row in (a, b):
            if (
                not required.issubset(row)
                or not isinstance(row["support"], list)
                or len(row["support"]) != row["count"]
            ):
                raise ValueError(f"Falta la traza de evidencia de la consulta {i}. Use --trace.")
        changed = sorted(
            key for key in (a.keys() | b.keys()) - timings
            if key not in a or key not in b or a[key] != b[key]
        )
        if changed:
            raise ValueError(f"Cambió la consulta {i} en {', '.join(changed)}.")


class Alternation:
    """Dos procesos independientes. Cada pareja alterna AB, BA para repartir el orden."""

    def __init__(self, directory, side):
        self.directory = directory
        self.side = side
        self.other = "b" if side == "a" else "a"

    def _wait(self, name):
        limit = time.monotonic() + 300
        while not (self.directory / name).is_file():
            if (self.directory / (self.other + ".failed")).is_file():
                raise RuntimeError("El otro proceso se detuvo.")
            if time.monotonic() > limit:
                raise TimeoutError("El otro proceso no alcanzó el punto de sincronización.")
            time.sleep(0.015)

    def ready(self, token):
        self.directory.mkdir(parents=True, exist_ok=True)
        _save(self.directory / (self.side + ".json"), token)
        (self.directory / (self.side + ".ready")).touch(exist_ok=False)
        self._wait(self.other + ".ready")
        if read(self.directory / (self.other + ".json")) != token:
            raise ValueError("Protocolos incompatibles entre procesos.")

    def before(self, i):
        first = "a" if i % 2 == 0 else "b"
        if self.side != first:
            self._wait(f"{i}-{first}")
        elif i:
            self._wait(f"{i - 1}-{self.other}")

    def after(self, i):
        (self.directory / f"{i}-{self.side}").touch(exist_ok=False)


def measure(sample_file, corpus, pair_dir=None, side=None, *, trace=False):
    samples, seal = load_sample(sample_file)
    signature = index_signature(corpus)
    if signature["status"] != "ready":
        raise ValueError("Se necesita una generación híbrida lista.")
    gate = Alternation(pair_dir, side) if pair_dir else None
    out = dict(
        protocol=PROTOCOL,
        seal=seal,
        code=_code(),
        vector=signature,
        started=datetime.now().isoformat(),
        side=side,
        pair=str(pair_dir.resolve()) if gate else None,
        rows=[],
        external_calls=0,
        llm_calls=0,
    )
    t = time.perf_counter()
    if preload_index(corpus, None) != "ready":
        raise ValueError("No se completó la precarga local.")
    out["preload_ms"] = round(1000 * (time.perf_counter() - t), 2)
    print("Precarga", out["preload_ms"], flush=True)
    with ExitStack() as stack:
        verifier = stack.enter_context(Verifier(corpus, samples))
        verifier.validate_negatives()
        jobs = []
        for sample in samples:
            index = stack.enter_context(sample.open(corpus))
            for req in sample.requests:
                jobs.append((sample, req, index))
        # Registrar también el texto ya construido por la sesión. Un cambio en la
        # expansión de contexto no debe pasar por una comparación del mismo insumo.
        out["query_seal"] = digest([idx.texts[r["id"]] for _, r, idx in jobs])
        if gate:
            gate.ready(
                dict(
                    seal=seal,
                    protocol=PROTOCOL,
                    count=len(jobs),
                    model=signature["model"],
                    queries=out["query_seal"],
                )
            )
        for i, (sample, req, index) in enumerate(jobs):
            if gate:
                gate.before(i)
            t = time.perf_counter()
            found = index.retrieve(req, limit=24)
            elapsed = round(1000 * (time.perf_counter() - t), 2)
            vec = index.diagnostics["vector_search"][req["id"]]
            if vec.get("status") != "ready":
                raise ValueError("Se perdió la vía vectorial.")
            row = dict(
                verifier.score(sample, req, found),
                elapsed=elapsed,
                vec_ms=vec["ms"],
                scored=vec["scored"],
            )
            if trace:
                # Fuera del intervalo medido. Distingue localización de uso probatorio.
                row["support"] = [
                    {
                        "doc": c["source_id"],
                        "review": bool(c.get("needs_review")),
                        "flags": {
                            key: c["retrieval_metadata"][key]
                            for key in ("review_only", "mention_only", "identity_conflict",
                                        "act_heading", "document_heading", "object_scope",
                                        "row_example", "execution_purpose", "locator_only")
                            if c["retrieval_metadata"].get(key)
                        },
                    }
                    for c in found
                ]
            out["rows"].append(row)
            print(i + 1, row["id"], row["request"], elapsed, row["ranks"], row["count"], flush=True)
            if gate:
                gate.after(i)
    if signature != index_signature(corpus) or out["code"] != _code():
        raise ValueError("Cambió la generación o el código durante la ejecución.")
    out["groups"] = {k: metrics(rows) for k, rows in groups(out["rows"]).items()}
    out["peak_process_mb"] = _peak_memory_mb()
    out["finished"] = datetime.now().isoformat()
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path)
    parser.add_argument("--corpus", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pair-dir", type=Path)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--side", choices=("a", "b"))
    parser.add_argument("--compare", type=Path, nargs=2, metavar=("BEFORE", "AFTER"))
    parser.add_argument(
        "--parity", action="store_true", help="Exigir las mismas citas, orden y revisión"
    )
    args = parser.parse_args()
    if args.output.exists():
        parser.error("La salida ya existe.")
    if args.compare:
        verify = check_parity if args.parity else compare
        _save(args.output, verify(*(read(path) for path in args.compare)))
        return
    if args.parity:
        parser.error("--parity requiere --compare y dos mediciones con --trace.")
    if not args.corpus or not args.sample or bool(args.pair_dir) != bool(args.side):
        parser.error("Indique muestra y corpus. En pares indique también carpeta y lado.")
    for path in (args.output, args.pair_dir):
        if path and path.resolve().is_relative_to(args.corpus.resolve()):
            parser.error("La evaluación se guarda fuera del corpus.")
    try:
        output = measure(args.sample, args.corpus, args.pair_dir, args.side, trace=args.trace)
        _save(args.output, output)
        print("Final", output["groups"]["serie"]["elapsed"], flush=True)
    except BaseException:
        if args.pair_dir:
            args.pair_dir.mkdir(exist_ok=True, parents=True)
            (args.pair_dir / (args.side + ".failed")).touch()
        raise


if __name__ == "__main__":
    main()
