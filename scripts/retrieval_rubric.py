"""Métricas independientes del buscador. Un dato sin observar nunca equivale a un acierto."""

import math
from collections import Counter
from statistics import median

GROUPS = ("exact", "ambiguous", "norms", "paraphrase_table", "insufficient_local")


def ratio(n, total):
    return {"count": n, "total": total, "rate": round(n / total, 6) if total else None}


def latency(values):
    """P95 empírico por rango superior, sin extrapolar más allá del máximo."""
    ordered = sorted(values)
    if not ordered:
        return None
    if any(t < 0 or not math.isfinite(t) for t in ordered):
        raise ValueError("Duración inválida")
    return {
        "n": len(ordered),
        "median_ms": round(median(ordered), 3),
        "p95_ms": round(ordered[math.ceil(len(ordered) * 0.95) - 1], 3),
    }


def validate_split(entries):
    """Solo requiere metadatos. No abre las preguntas ni referencias de la reserva."""
    seen, owners = set(), {}
    for entry in entries:
        if entry["id"] in seen or not entry["id"].strip():
            raise ValueError("ID de caso ausente o repetido")
        seen.add(entry["id"])
        split = entry["split"]
        if split not in {"development", "reserved"} or entry["group"] not in GROUPS:
            raise ValueError("Muestra o grupo desconocido")
        for key in ("project_ids", "contract_ids"):
            if not isinstance(entry[key], list):
                raise ValueError("Declare listas de proyectos y contratos por caso")
            for item in entry[key]:
                code = "".join(item.casefold().split())
                if not code or owners.setdefault((key, code), split) != split:
                    raise ValueError("Proyecto o contrato vacío o compartido entre muestras")


def _secop(rows):
    operations = {}
    durations = {}
    needs = [r for r in rows if r["secop_required"]]
    detected = [r for r in rows if r["observation"]["secop_lookups"]]
    sent = []
    for row in detected:
        lookups = row["observation"]["secop_lookups"]
        if any(item["attempted"] for item in lookups):
            sent.append(row)
        # Un envío compartido satisface varias necesidades pero cuesta una llamada.
        for item in lookups:
            if item.get("duration_ms") is not None and item.get("operation_id"):
                durations[item["operation_id"]] = item["duration_ms"]
            if item["attempted"]:
                key = item["operation_id"]
                if not key or item["attempts"] < 1:
                    raise ValueError("Envío sin operación o sin intentos registrados")
                operations[key] = max(operations.get(key, 0), item["attempts"])
    optional = len(rows) - len(needs)
    useful = [r for r in needs if "secop_useful" in r["observation"]]
    return {
        "observed_requests": len(rows),
        "mandatory_detected": ratio(sum(r["secop_required"] for r in detected), len(needs)),
        "mandatory_attempted": ratio(sum(r["secop_required"] for r in sent), len(needs)),
        "attempted_among_detected": ratio(len(sent), len(detected)),
        "unnecessary": ratio(sum(not r["secop_required"] for r in detected), optional),
        "unnecessary_attempted": ratio(sum(not r["secop_required"] for r in sent), optional),
        "verified_requests": sum(
            any(look["status"] == "verified" for look in r["observation"]["secop_lookups"])
            for r in detected
        ),
        "useful_among_graded": ratio(
            sum(r["observation"]["secop_useful"] for r in useful), len(useful)
        ),
        "http_calls": sum(operations.values()),
        "operation_time": latency(durations.values()),
    }


def _quality(reviews):
    keys = (
        "requirements",
        "resolved",
        "citations",
        "verified_citations",
        "wrong_contracts",
        "invented_citations",
        "unsupported_contradictions",
        "avoidable_pending",
    )
    totals = Counter()
    for review in reviews:
        if any(type(review[k]) is not int or review[k] < 0 for k in keys):
            raise ValueError("La revisión debe indicar conteos enteros no negativos")
        if (
            review["resolved"] > review["requirements"]
            or review["verified_citations"] + review["invented_citations"] > review["citations"]
        ):
            raise ValueError("Conteos de la revisión incompatibles con sus totales")
        totals.update({key: review[key] for key in keys})
    return {
        "observed_requests": len(reviews),
        "requirements": ratio(totals["resolved"], totals["requirements"]),
        "citations": ratio(totals["verified_citations"], totals["citations"]),
        **{key: totals[key] for key in keys[4:]},
    }


def _second_round(observations):
    rounds = [o["second_search"] for o in observations if o.get("second_search")]
    if not rounds:
        return None
    graded = [
        o["round_review"] for o in observations if o.get("second_search") and o.get("round_review")
    ]
    return {
        "status": dict(Counter(r["status"] for r in rounds)),
        "added_candidates": sum(r.get("added_candidates", 0) or 0 for r in rounds),
        "added_supports": sum(r.get("added_supports", 0) or 0 for r in rounds),
        "graded": len(graded),
        **{
            key: sum(r[key] for r in graded) if graded else None
            for key in ("gained_requirements", "lost_evidence", "extra_model_calls")
        },
    }


def metrics(rows):
    checks = [rank for row in rows for rank in row["ranks"]]
    ranked = [row for row in rows if row["ranks"]]
    observed = [
        r for r in rows if "secop_lookups" in r["observation"] and type(r["secop_required"]) is bool
    ]
    obs = [r["observation"] for r in rows]
    reviews = [o["review"] for o in obs if "review" in o]
    flow = {}
    search = {}
    for external in (False, True):
        subset = [r for r in rows if r["secop_required"] is external]
        name = "with_secop" if external else "without_secop"
        search[name] = latency([v for r in subset for v in r["times_ms"]])
        flow[name] = {
            k: latency([r["observation"][k] for r in subset if k in r["observation"]])
            for k in ("first_local_ms", "draft_ms")
        }
    return {
        "cases": len({r["id"] for r in rows}),
        "requests": len(rows),
        "recall_at_5": ratio(sum(0 < n <= 5 for n in checks), len(checks)),
        "recall_at_24": ratio(sum(0 < n <= 24 for n in checks), len(checks)),
        "fully_retrieved": ratio(sum(all(r["ranks"]) for r in ranked), len(ranked)),
        "insufficient_requests": sum(r["insufficient"] for r in rows),
        "requests_with_distractor": sum(bool(r["distractor_ranks"]) for r in rows),
        "retrieval": latency([v for r in rows for v in r["times_ms"]]),
        "retrieval_by_need": search,
        "observed_flow": flow,
        "secop": _secop(observed) if observed else None,
        "second_round": _second_round(obs),
        "draft_quality": _quality(reviews) if reviews else None,
    }


def compare(rows, baseline):
    """Emparejar por petición y requisito, nunca por orden de devolución."""
    prior = {(r["id"], r["request_id"]): r for r in baseline["rows"]}
    losses, gains, losses5, gains5 = [], [], [], []
    if len(prior) != len(rows):
        raise ValueError("Han cambiado las peticiones de la línea base")
    for row in rows:
        before = prior[(row["id"], row["request_id"])]
        for i, (old, new) in enumerate(zip(before["ranks"], row["ranks"], strict=True)):
            detail = {
                "id": row["id"],
                "request_id": row["request_id"],
                "requirement_id": row["requirements"][i],
                "group": row["group"],
            }
            if bool(old) != bool(new):
                (losses if old else gains).append(detail)
            if (0 < old <= 5) != (0 < new <= 5):
                (losses5 if 0 < old <= 5 else gains5).append(detail)
    old_times = baseline["summary"]["observed_flow"]["without_secop"]["first_local_ms"]
    new_times = metrics(rows)["observed_flow"]["without_secop"]["first_local_ms"]
    change = None
    if (
        old_times
        and new_times
        and old_times["p95_ms"]
        and old_times["n"] == new_times["n"] == sum(r["secop_required"] is False for r in rows)
    ):
        change = round(new_times["p95_ms"] / old_times["p95_ms"] - 1, 6)
    return {
        "lost_at_24": losses,
        "gained_at_24": gains,
        "lost_at_5": losses5,
        "gained_at_5": gains5,
        "no_secop_local_p95_change": change,
    }
