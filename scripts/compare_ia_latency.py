"""Comparación emparejada de trazas, sin volver a llamar al proveedor ni divulgar textos."""

import argparse
import math
from pathlib import Path

from pqrs_claro.config import Settings
from pqrs_claro.performance_metrics import read_metrics
from scripts.audit_live_pqrs import audit
from scripts.compare_live_pqrs import real_cases
from scripts.latency_evidence import compare_evidence
from scripts.live_pqrs import read, write

TOKENS = ("input_tokens", "cached_input_tokens", "output_tokens",
          "reasoning_tokens", "visible_output_tokens")


def phase(events, name, low):
    """Un intento de reparación cuenta de nuevo. No sumar padres e hijos."""
    calls = [e for e in events if e["operation"] == name + ".assess"]
    result = {"calls": len(calls)}
    for key in ("assess", "prepare", "validate"):
        rows = [e for e in events if e["operation"] == name + "." + key]
        if len(rows) != len(calls) or any(
            e["status"] != ("completed" if key == "assess" else "returned")
            or not math.isfinite(e["seconds"]) or e["seconds"] < 0 for e in rows
        ):
            raise ValueError("Medición incompleta de la fase " + name + "." + key)
        result[key + "_s"] = round(sum(e["seconds"] for e in rows), 6)
    if any(
        e.get("api_method") != "responses.parse"
        or e.get("requested_reasoning_effort") != ("low" if low else None)
        for e in calls
    ):
        raise ValueError("Las llamadas no corresponden al perfil declarado.")
    for key in (*TOKENS, "http_retries"):
        values = [e.get(key) for e in calls]
        result[key] = sum(values) if all(type(v) is int and v >= 0 for v in values) else None
    return result


def measure(folder, row, manifest):
    events = read_metrics(folder / "data", read(folder / "upload.json")["id"])["events"]
    pre = phase(events, "preanalysis", manifest.get("low_preanalysis"))
    sources = phase(events, "sources", manifest.get("compact_assessment"))
    trace = read(folder / "trace.json")["stages"].get("assess", {})
    count = trace.get("count", 0)
    if (pre["calls"] != 1 or not count <= sources["calls"] <= 2 * count
            or trace.get("errors") or trace.get("pending")):
        raise ValueError("Faltan intentos o hay errores de preanálisis o evaluación.")
    for name in ("document", "ground"):
        rows = [e for e in events if e["operation"] == "preanalysis." + name]
        if len(rows) != 1 or rows[0]["status"] != "returned":
            raise ValueError("Falta la verificación local del preanálisis.")
        pre[name + "_s"] = rows[0]["seconds"]
    wait = read(folder / "latency.json")["preanalysis_wait_ms"]
    if not 0 < wait <= row["intake_ms"] <= row["end_to_end_ms"]:
        raise ValueError("Espera incompatible con el ingreso.")
    return {
        "job_s": row["end_to_end_ms"] / 1000,
        "intake_s": row["intake_ms"] / 1000,
        "wait_s": wait / 1000,
        "assessment_s": row["assessment_ms"] / 1000,
        "evaluations": count,
        "rag_s": row["rag_ms"] / 1000,
        "ocr_s": row["ocr_ms"] / 1000,
        "openai_requests": row["openai"]["attempts"],
        "openai_ok": row["openai"]["ok"],
        "excel_queries": row["excel_queries"],
        "secop_requests": row["secop"]["attempts"],
        "secop_ok": row["secop"]["ok"],
        "draft_s": row["drafting_ms"] / 1000,
        "sources": sources, "preanalysis": pre,
    }


def totals(rows):
    result = {}
    for key in rows[0]:
        values = [row[key] for row in rows]
        if isinstance(values[0], dict):
            result[key] = totals(values)
        else:
            result[key] = None if None in values else round(sum(values), 6)
    return result


def intake(folder):
    row = read(folder / "intake.json")
    report = row["report"]

    def decisions(item):
        return (item.get("request_id"), item.get("petition_type"), item["proposed_route"],
                sorted((c["key"], c["state"]) for c in item["checks"]))

    return (row["analysis_scope"], row["classification_provider"], row["classification_model"],
            decisions(report["document"]), [decisions(r) for r in report["requests"]])


def compare(before, after, settings):
    a, original = real_cases(before, audit(before, settings))
    b, trial = real_cases(after, audit(after, settings))
    if (any(a[k] != b[k] for k in ("index", "model", "retriever", "baseline", "plan", "snapshot"))
            or list(original) != list(trial) or before.resolve() == after.resolve()):
        raise ValueError("Se requieren dos series distintas con el mismo protocolo y muestra.")
    if a.get("source_service_tier") and a["source_service_tier"] != b.get("source_service_tier"):
        raise ValueError("Cambió el nivel de servicio solicitado.")
    cases = []
    for pos, key in enumerate(original, 1):
        left, right = before / key, after / key
        evidence = compare_evidence(left, right)
        flags = evidence.pop("flags")
        if intake(left) != intake(right):
            flags.append("classification_changed")
        times = {
            "before": measure(left, original[key][1], a),
            "after": measure(right, trial[key][1], b),
        }
        for side, item in times.items():
            if any(item[op][k] is None for op in ("preanalysis", "sources") for k in TOKENS):
                flags.append(side + ".unknown_usage")
            if item["secop_ok"] != item["secop_requests"]:
                flags.append(side + ".secop_http")
            if item["openai_ok"] != item["openai_requests"]:
                flags.append(side + ".openai_http")
        if times["before"]["secop_requests"] and not times["after"]["secop_requests"]:
            flags.append("secop_not_repeated")
        cases.append(dict(position=pos, flags=flags, evidence=evidence, **times))
    result = {"cases": cases, "review_required": any(c["flags"] for c in cases)}
    for side in ("before", "after"):
        total = totals([r[side] for r in cases])
        total["evidence"] = totals([r["evidence"][side] for r in cases])
        total["mean_s"] = round(total["job_s"] / len(cases), 6)
        total["wait_pct"] = round(100 * total["wait_s"] / total["intake_s"], 2)
        result[side] = total
    result["timing_targets_met"] = (
        0 < result["after"]["assessment_s"] <= 45 and result["after"]["mean_s"] <= 40
    )
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("before", type=Path)
    cli.add_argument("after", type=Path)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    report = compare(args.before, args.after, Settings.load())
    write(args.output, report)
    if report["review_required"]:
        raise SystemExit("Revisar diferencias antes de cambiar el perfil de FIAGA.")
