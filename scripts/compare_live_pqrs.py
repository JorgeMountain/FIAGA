"""Comparar dos series auditadas sin confundir un control o un pendiente con una respuesta."""

import argparse
import hashlib
from pathlib import Path
from statistics import median

from scripts.live_pqrs import read, write


def real_cases(run, metrics):
    manifest = read(run / "manifest.json")
    snapshot = run / "plan.json"
    if hashlib.sha256(snapshot.read_bytes()).hexdigest() != manifest.get(
        "snapshot", manifest["plan"]
    ):
        raise ValueError("El plan de la serie cambió.")
    plan = read(snapshot)
    if [case["id"] for case in plan] != [case["id"] for case in metrics]:
        raise ValueError("Las métricas no pertenecen al mismo plan.")
    cases = {}
    for case, row in zip(plan, metrics, strict=True):
        if case["kind"] != row["kind"] or row.get("supplemental") or case.get("evidence"):
            raise ValueError("Separe los ensayos con evidencia añadida.")
        if case["kind"] != "real":
            continue
        label = case["id"]
        if label in cases or row["status"] == "error" or row["analysis_errors"]:
            raise ValueError("La serie contiene errores o alias repetidos.")
        if row["end_to_end_ms"] <= 0 or not row["requests"]:
            raise ValueError("Faltan mediciones o peticiones.")
        if (
            not row["openai"]["ok"]
            or not row["rag_calls"]
            or row["vector_ready"] != row["rag_calls"]
        ):
            raise ValueError("No consta una ejecución en vivo con el índice disponible.")
        cases[label] = (case, row)
    if not cases:
        raise ValueError("Se requiere al menos un caso real.")
    return manifest, cases


def summarize(row):
    points = row["requests"]
    drafts = [p for p in points if p["paragraphs"]]
    return dict(
        points=len(points),
        drafts=len(drafts),
        cited=sum(bool(p["cited"]) and not p["without_citations"] for p in drafts),
        partial=sum(bool(p.get("evidence_partial")) for p in drafts),
        unresolved=sum(bool(p["pending"]) for p in points),
        ms=row["end_to_end_ms"],
        sources_ms=row["sources_ms"],
        rag_ms=row["rag_ms"],
        openai_requests=row["openai"]["attempts"],
        secop_requests=row["secop"]["attempts"],
    )


def aggregate(items):
    return dict(
        cases=len(items),
        with_drafts=sum(bool(r["drafts"]) for r in items),
        median_ms=median(r["ms"] for r in items),
        **{k: round(sum(r[k] for r in items), 2) for k in items[0]},
    )


def compare(before, after):
    left, previous = before
    right, current = after
    if (
        left["baseline"] != right["baseline"]
        or left["model"] != right["model"]
        or previous.keys() != current.keys()
    ):
        raise ValueError("Cambió la muestra, el banco de exclusión o el modelo.")
    rows = []
    for key, (case, old) in previous.items():
        same, new = current[key]
        if case != same:
            raise ValueError("Las preguntas, fechas, criterios u originales cambiaron.")
        if len(old["requests"]) != len(new["requests"]):
            raise ValueError("Cambió la cantidad de puntos. Revisar su correspondencia.")
        a, b = summarize(old), summarize(new)
        rows.append(dict(id=key, before=a, after=b, delta_ms=round(b["ms"] - a["ms"], 2)))
    a, b = (aggregate([r[side] for r in rows]) for side in ("before", "after"))
    return dict(
        before=a,
        after=b,
        faster=sum(r["delta_ms"] < 0 for r in rows),
        change_percent=round(100 * (b["ms"] / a["ms"] - 1), 1),
        median_change_percent=round(100 * (b["median_ms"] / a["median_ms"] - 1), 1),
        cases=rows,
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("before", type=Path)
    cli.add_argument("after", type=Path)
    cli.add_argument("--before-metrics", type=Path, required=True)
    cli.add_argument("--after-metrics", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    write(
        args.output,
        compare(
            real_cases(args.before, read(args.before_metrics)),
            real_cases(args.after, read(args.after_metrics)),
        ),
    )
