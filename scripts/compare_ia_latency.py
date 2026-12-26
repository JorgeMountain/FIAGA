"""Comparación emparejada de trazas, sin volver a llamar al proveedor ni divulgar textos."""

import argparse
import math
from collections import defaultdict
from pathlib import Path

from pqrs_claro.config import Settings
from pqrs_claro.performance_metrics import read_metrics
from scripts.audit_live_pqrs import audit
from scripts.compare_live_pqrs import real_cases
from scripts.latency_evidence import compare_evidence
from scripts.live_pqrs import read, write
from scripts.retrieval_rubric import latency

TOKENS = ("input_tokens", "cached_input_tokens", "output_tokens",
          "reasoning_tokens", "visible_output_tokens")
ROUTES = ("fast", "full", "escalate", "cache_hit")


def _timed(event):
    value = event["seconds"]
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _attempts(events, name, low, adaptive):
    """Contabiliza por punto. Una reparación o un acierto no justifican otro punto."""
    grouped = defaultdict(list)
    for event in events:
        grouped[event["operation"]].append(event)
    calls = grouped["assess"]
    routes = {k: len(grouped["adaptive." + k]) for k in ROUTES}
    fast, full, escalated, hits = (routes[k] for k in ROUTES)
    errors = sum(e["status"] != "completed" for e in calls)
    failed = sum(e["status"] == "error" for e in calls)
    raised = sum(e["status"] == "raised" for e in grouped["validate"])
    low_calls = sum(e.get("requested_reasoning_effort") == "low" for e in calls)
    normal_calls = len(calls) - low_calls
    if (any(not _timed(e) for e in events)
            or any(e["status"] != "returned" for e in grouped["prepare"])
            or len(grouped["prepare"]) != len(calls) + hits
            or len(grouped["validate"]) != len(calls) + hits - failed
            or any(e["status"] not in ("raised", "returned") for e in grouped["validate"])
            or raised < errors - failed or raised + failed > escalated):
        raise ValueError("Medición incompleta de la fase " + name)
    if any(
        e.get("api_method") != "responses.parse"
        or e.get("requested_reasoning_effort") not in ("low", None)
        for e in calls
    ):
        raise ValueError("Las llamadas no corresponden al perfil declarado.")
    if not adaptive:
        if any(routes.values()) or (normal_calls if low else low_calls):
            raise ValueError("Las llamadas no corresponden al perfil declarado.")
        return
    # Si la lectura rápida falló antes de validar, solo el reintento ordinario
    # puede cerrar el punto. Un acierto evita el proveedor, conserva los controles.
    limit = 2 if name == "sources" else 1
    if (low or escalated > fast or hits > fast or (name == "preanalysis" and hits)
            or any(e["status"] != "returned" for k in ("full", "escalate", "cache_hit")
                   for e in grouped["adaptive." + k])
            or any(e["status"] not in ("returned", "raised") for e in grouped["adaptive.fast"])
            or sum(e["status"] == "raised" for e in grouped["adaptive.fast"]) > escalated
            or any(e["status"] != "completed" and e.get("requested_reasoning_effort") != "low"
                   for e in calls)
            or not fast <= low_calls + hits <= limit * fast
            or not full + escalated <= normal_calls <= limit * (full + escalated)):
        raise ValueError("Los intentos no corresponden al perfil adaptativo.")


def phase(events, name, low, adaptive=False):
    """Un intento de reparación cuenta de nuevo. No sumar padres e hijos."""
    grouped, by_point = defaultdict(list), defaultdict(list)
    names = {"assess", "prepare", "validate", *("adaptive." + key for key in ROUTES)}
    for event in events:
        prefix, _, key = event["operation"].partition(".")
        if prefix == name and key in names:
            entry = dict(event, operation=key)
            grouped[key].append(entry)
            by_point[event.get("run_id"), event.get("request_id")].append(entry)
    for point in by_point.values():
        _attempts(point, name, low, adaptive)
    calls = grouped["assess"]
    result = {k: len(grouped["adaptive." + k]) for k in ROUTES}
    result["calls"] = len(calls)
    result["low_calls"] = sum(e.get("requested_reasoning_effort") == "low" for e in calls)
    result["normal_calls"] = len(calls) - result["low_calls"]
    result["provider_errors"] = sum(e["status"] != "completed" for e in calls)
    for key in ("assess", "prepare", "validate"):
        result[key + "_s"] = round(sum(e["seconds"] for e in grouped[key]), 6)
    for key in (*TOKENS, "http_attempts", "http_retries"):
        values = [e.get(key) for e in calls]
        result[key] = sum(values) if all(type(v) is int and v >= 0 for v in values) else None
    return result


def _profile(manifest):
    # Antes del desacoplamiento, --compact-assessment solicitaba los dos ajustes.
    compact = manifest.get("compact_assessment", False)
    return dict(compact_assessment=compact, low_assessment=manifest.get("low_assessment", compact),
                low_preanalysis=manifest.get("low_preanalysis", False),
                adaptive_assessment=manifest.get("adaptive_assessment", False),
                adaptive_preanalysis=manifest.get("adaptive_preanalysis", False))


def _measured_phase(events, name, manifest, profile, adaptive, count):
    options = _profile(manifest)
    low = options[profile]
    routed = manifest.get(adaptive, False)
    if type(low) is not bool or type(routed) is not bool or (low and routed):
        raise ValueError("Perfil de medición incoherente.")
    if name == "sources":
        compact = options["compact_assessment"]
        if type(compact) is not bool or (compact and routed):
            raise ValueError("Perfil de medición incoherente.")
        for event in events:
            if event["operation"] != "sources.assess":
                continue
            if ("low_assessment" not in manifest and "requested_compact_assessment" not in event):
                continue  # Trazas antiguas sin medición del esquema.
            expected = event.get("requested_reasoning_effort") == "low" if routed else compact
            if ("requested_reasoning_effort" not in event
                    or event.get("requested_compact_assessment") is not expected):
                raise ValueError("El esquema no corresponde al perfil declarado.")
    result = phase(events, name, low, routed)
    if routed and result["fast"] + result["full"] != count:
        raise ValueError("Falta la ruta de una evaluación adaptativa.")
    result["repairs"] = result["calls"] + result["cache_hit"] - count - result["escalate"]
    maximum = count + result["escalate"] if name == "sources" else 0
    if not 0 <= result["repairs"] <= maximum:
        raise ValueError("Faltan intentos o hay reparaciones no justificadas.")
    return result


def measure(folder, row, manifest):
    events = read_metrics(folder / "data", read(folder / "upload.json")["id"])["events"]
    trace = read(folder / "trace.json")["stages"].get("assess", {})
    count = trace.get("count", 0)
    pre = _measured_phase(events, "preanalysis", manifest, "low_preanalysis",
                          "adaptive_preanalysis", 1)
    sources = _measured_phase(events, "sources", manifest, "low_assessment",
                              "adaptive_assessment", count)
    if trace.get("errors") or trace.get("pending"):
        raise ValueError("Faltan intentos o hay errores de preanálisis o evaluación.")
    for name in ("document", "ground"):
        rows = [e for e in events if e["operation"] == "preanalysis." + name]
        if len(rows) != 1 or rows[0]["status"] != "returned" or not _timed(rows[0]):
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
    if a.get("source_service_tier") != b.get("source_service_tier"):
        raise ValueError("Cambió el nivel de servicio solicitado.")
    if b.get("adaptive_assessment") or b.get("adaptive_preanalysis"):
        if (any(_profile(a).values()) or b.get("low_preanalysis") or b.get("compact_assessment")
                or b.get("low_assessment")):
            raise ValueError("El piloto adaptativo requiere una referencia convencional.")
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
            if any(item[op].get("provider_errors") for op in ("preanalysis", "sources")):
                flags.append(side + ".provider_error")
            if item["secop_ok"] != item["secop_requests"]:
                flags.append(side + ".secop_http")
            if item["openai_ok"] != item["openai_requests"]:
                flags.append(side + ".openai_http")
        if times["before"]["secop_requests"] and not times["after"]["secop_requests"]:
            flags.append("secop_not_repeated")
        if times["before"].get("excel_queries") and not times["after"].get("excel_queries"):
            flags.append("excel_not_repeated")
        cases.append(dict(position=pos, flags=flags, evidence=evidence, **times))
    result = {"cases": cases, "review_required": any(c["flags"] for c in cases),
              "profiles": {"before": _profile(a), "after": _profile(b)}}
    for side in ("before", "after"):
        total = totals([r[side] for r in cases])
        total["evidence"] = totals([r["evidence"][side] for r in cases])
        total["mean_s"] = round(total["job_s"] / len(cases), 6)
        total["wait_pct"] = round(100 * total["wait_s"] / total["intake_s"], 2)
        for name, prefix in (("job_s", ""), ("assessment_s", "assessment_"), ("wait_s", "wait_")):
            distribution = latency([r[side][name] * 1000 for r in cases])
            total[prefix + "p50_s"] = round(distribution["median_ms"] / 1000, 6)
            total[prefix + "p95_s"] = round(distribution["p95_ms"] / 1000, 6)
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
