"""Repetir solo las demoras del par original, con sesiones nuevas y el orden alternado."""

import argparse
import json
import time
from pathlib import Path

from pqrs_claro.corpus_vectors import index_signature, preload_index
from scripts.wave3_eval import _code
from scripts.wave5_eval import Alternation, Verifier, load_sample


def repeat(work, side, folder):
    base = work / "eval"
    a, b = [json.loads((base / (f + ".json")).read_text(encoding="utf8")) for f in "ab"]
    sample, seal = load_sample(base / "muestra.json")
    reference = a if side == "a" else b
    if (
        seal != reference["seal"]
        or _code() != reference["code"]
        or index_signature(folder) != reference["vector"]
    ):
        raise ValueError("Cambió la muestra, la versión del buscador o el índice")
    selected = [
        i
        for i, (x, y) in enumerate(zip(a["rows"], b["rows"], strict=True))
        if y["elapsed"] > x["elapsed"]
    ]
    requests = [(s, r) for s in sample for r in s.requests]
    if preload_index(folder, None) != "ready":
        raise ValueError("Vectores inaccesibles.")
    gate = Alternation(base / "latency-pair", side)
    rows = []
    with Verifier(folder, sample) as verifier:
        gate.ready(dict(seal=seal, selected=selected))
        for j, i in enumerate(selected):
            for lap in range(2):
                s, r = requests[i]
                orig = reference["rows"][i]
                # Una tanda AB y otra BA por pregunta. Nunca dos búsquedas simultáneas.
                step = 2 * j + lap
                gate.before(step)
                with s.open(folder) as engine:
                    start = time.perf_counter()
                    found = engine.retrieve(r, limit=24)
                    elapsed = round((time.perf_counter() - start) * 1000, 2)
                    if engine.diagnostics["vector_search"][r["id"]].get("status") != "ready":
                        raise ValueError("Se perdió la vía vectorial")
                    if verifier.score(s, r, found)["literal_hash"] != orig["literal_hash"]:
                        raise ValueError("La repetición produjo citas distintas.")
                rows.append(dict(id=orig["id"], request=orig["request"], ms=elapsed))
                print(lap, orig["id"], orig["request"], elapsed, flush=True)
                gate.after(step)
    if _code() != reference["code"] or index_signature(folder) != reference["vector"]:
        raise ValueError("Se modificó la versión durante el diagnóstico")
    with (base / f"latency-{side}.json").open("x", encoding="utf8") as f:
        json.dump(rows, f)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("side", choices=("a", "b"))
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        repeat(args.work, args.side, args.folder.resolve())
    except BaseException:
        directory = args.work / "eval/latency-pair"
        directory.mkdir(exist_ok=True, parents=True)
        (directory / (args.side + ".failed")).touch()
        raise
