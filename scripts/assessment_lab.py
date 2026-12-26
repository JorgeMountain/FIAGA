"""Repetición en sombra del lector sobre una bandeja privada congelada."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from pqrs_claro.config import ROOT, Settings
from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_vectors import index_signature
from pqrs_claro.performance_metrics import operation, read_metrics
from pqrs_claro.retrieval_normative import _normalize_norm_category
from pqrs_claro.source_assessment import OpenAISourceAssessor
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.source_passages import SourceAnalysisError
from pqrs_claro.source_scope import source_in_scope
from scripts.audit_live_pqrs import audit
from scripts.compare_ia_latency import TOKENS, totals
from scripts.compare_live_pqrs import real_cases
from scripts.latency_evidence import _blocks, _contracts, _coverage, _locations
from scripts.live_pqrs import read, write
from scripts.retrieval_rubric import latency

PROFILES = {"A": (False, False), "B": (True, False), "C": (False, True), "D": (True, True)}
# Rotar la primera consulta y el predecesor inmediato de cada perfil.
ORDERS = ("ABDC", "BCAD", "CDBA", "DACB")


def profile_orders(profiles):
    """Balancear la posición de cada variante, preservando el diseño original de cuatro."""
    sequence = "".join(profiles)
    if (not sequence or len(set(sequence)) != len(sequence)
            or not set(sequence) <= PROFILES.keys()):
        raise ValueError("Seleccione perfiles distintos de A, B, C y D.")
    if len(sequence) == 4:
        mapping = str.maketrans("ABCD", sequence)
        return tuple(order.translate(mapping) for order in ORDERS)
    return tuple(sequence[i:] + sequence[:i] for i in range(len(sequence)))


def matches_category(library, row, original):
    """El puente infiere por ruta. La vía normativa consulta la unidad estructurada."""
    if (row.get("retrieval_channel") != "N_v2"
            or not (row.get("retrieval_metadata") or {}).get("unit_id")):
        return row["category"] == original["category"]
    if (original["category"] not in {"institutional_norm", "national_norm"}
            or row["retrieval_metadata"]["lane"] != "normative"):
        return False
    uri = library.corpus.norm_db.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        records = db.execute(
            "SELECT d.categoria FROM norm_units u JOIN norm_documents d ON d.doc_id=u.doc_id "
            "WHERE u.unit_id=? AND d.doc_id=? AND d.sha256=? AND d.is_latest=1 "
            "AND COALESCE(d.catalog_validity,'unknown')!='superseded'",
            (row["retrieval_metadata"]["unit_id"], row["source_id"], row["sha256"]),
        ).fetchall()
    return (len(records) == 1
            and _normalize_norm_category(records[0][0], row["title"]) == row["category"])


def load_snapshot(file, library, case_id, points, excluded):
    data = file.read_bytes()
    if file.is_symlink() or hashlib.sha256(data).hexdigest() != file.stem:
        raise ValueError("Cambió la captura privada.")
    record = json.loads(data)
    request = record["inputs"]["request"]
    rows = record["inputs"]["candidates"]
    if (request["case_id"] != case_id or request["id"] not in points
            or record["reference"]["request_id"] != request["id"]
            or set(request["allowed_collection_ids"]) != set(library.linked_collections(case_id))
            or any(not source_in_scope(request, r) or r["sha256"] in excluded for r in rows)):
        raise ValueError("El expediente o los permisos cambiaron.")
    if rows:
        _, originals = library.snapshot(case_id, source_ids={r["source_id"] for r in rows},
                                        chunk_ids={r["chunk_id"] for r in rows})
        index = {r["chunk_id"]: r for r in originals}
        fields = ("source_id", "sha256", "version", "collection_id", "case_id",
                  "page", "line_start", "line_end", "quote")
        for r in rows:
            original = index.get(r["chunk_id"])
            if (not original or any(r.get(k) != original.get(k) for k in fields)
                    or not matches_category(library, r, original)):
                raise ValueError("Un fragmento congelado ya no coincide con el original.")
    return record


def inputs(run, settings):
    manifest, cases = real_cases(run, audit(run, settings))
    if (manifest.get("frozen_assessments") is not True
            or any(manifest.get(k, False) is not False for k in (
                "compact_assessment", "low_assessment", "low_preanalysis", "adaptive_assessment",
                "adaptive_preanalysis"))
            or manifest["model"] != settings.model
            or manifest["source_service_tier"] != settings.source_service_tier):
        raise ValueError("Se requiere la referencia habitual con el mismo modelo y servicio.")
    frozen = []
    for alias, (case, _) in cases.items():
        path = run / alias
        folder = path / "frozen"
        trace = read(path / "trace.json")["stages"].get("assess", {})
        files = sorted(folder.glob("*.json"))
        if (folder.resolve().parent != path.resolve() or len(files) != trace.get("count", 0)
                or trace.get("errors") or trace.get("pending")):
            raise ValueError("Faltan evaluaciones en la captura.")
        upload = read(path / "upload.json")
        points = {p["id"] for p in read(path / "identified.json")["identification"]["requests"]}
        excluded = {upload["sha256"], case["original_sha"], *case.get("exclude", [])}
        library = SourceLibrary(path / "data", None,
                                corpus=UnifiedCorpusBridge(settings.resolved_corpus_dir))
        for file in files:
            entry = load_snapshot(file, library, upload["id"], points, excluded)
            frozen.append((entry, library))
    if not frozen:
        raise ValueError("No hay evaluaciones.")
    return manifest, frozen


def score(request, result):
    sources = {s["chunk_id"]: s for s in result["supports"]}
    expected, valid, exact = _locations(result, sources)
    summary = result["sufficiency"]
    checks = summary["requirement_checks"]
    contract = _contracts(result, sources, set())
    contract["blocks"] = _blocks(result["checks"])
    contract["statuses"] = Counter((c["requirement_id"], c["status"]) for c in checks)
    contract["uncertainties"] = Counter(
        (frozenset(u["requirement_ids"]), u["basis"]) for u in summary["uncertainties"]
    )
    contract["locations"] = Counter(
        (loc["kind"], loc["chunk_id"], loc["page"], loc["passage_line_start"],
         loc["passage_line_end"]) for loc in result.get("citation_locations", [])
    )
    try:
        linked = _coverage(request, result, result)
    except (IndexError, ValueError, KeyError, TypeError):
        linked = False
    return dict(citations=expected, valid=valid, invalid=int(not exact or not linked),
                covered=sum(bool(c["coverage_indexes"]) for c in checks),
                supported=sum(c["status"] == "supported" for c in checks),
                complete=int(summary["coverage_complete"]),
                verifications=contract["verifications"].total(),
                contradictions=contract["contradictions"].total(),
                blocks=contract["blocks"].total()), contract


def compare_scores(original, trial):
    flags = []
    for key, baseline in original.items():
        if baseline != trial[key]:
            flags.append(key + "_changed")
            if isinstance(baseline, Counter) and baseline - trial[key]:
                flags.append(key + "_lost")
    return flags


def replay(settings, folder, number, profile, frozen, library, payloads):
    compact, low = PROFILES[profile]
    reader = OpenAISourceAssessor(
        settings.api_key, settings.model, service_tier=settings.source_service_tier,
        provenance_checker=library.provenance_receipt, compact_assessment=compact,
        low_reasoning=low,
    )
    key = f"trial-{number}-{profile}"
    (folder / "files" / key).mkdir(parents=True)
    parse = reader.client.responses.parse
    first = True

    def checked(**kw):
        nonlocal first
        if first:
            first = False
            payloads.add(hashlib.sha256(kw["input"].encode()).digest())
            if len(payloads) != 1:
                raise ValueError("Cambió la entrada entre los perfiles.")
        return parse(**kw)

    try:
        with patch.object(reader.client.responses, "parse", checked), operation(
            "trial", root=folder, case_id=key
        ):
            start = perf_counter()
            try:
                result = reader.assess(**deepcopy(frozen["inputs"]))
            except SourceAnalysisError:
                result = None
            seconds = round(perf_counter() - start, 6)
    finally:
        reader.close()
    calls = [e for e in read_metrics(folder, key)["events"] if e["operation"] == "sources.assess"]
    if not calls or any(
        e.get("requested_compact_assessment") is not compact
        or e["requested_reasoning_effort"] != ("low" if low else None) for e in calls
    ):
        raise ValueError("Faltan mediciones o cambió el esquema o el esfuerzo de razonamiento.")
    times = dict(seconds=seconds, calls=len(calls), failed=int(result is None),
                 provider_s=round(sum(c["seconds"] for c in calls), 6))
    for k in (*TOKENS, "http_attempts", "http_retries"):
        times[k] = sum(c[k] for c in calls) if all(type(c[k]) is int for c in calls) else None
    return times, result


def run_lab(settings, folder, frozen, profiles=tuple(PROFILES)):
    orders = profile_orders(profiles)
    rows = []
    for number, (entry, library) in enumerate(frozen, 1):
        question = entry["inputs"]["request"]
        reference, contract = score(question, entry["reference"])
        order = orders[(number - 1) % len(orders)]
        row = {"reference": reference, "profiles": {}, "order": order}
        payloads = set()
        contracts = {}
        for profile in order:
            times, result = replay(settings, folder, number, profile, entry, library, payloads)
            if result is None:
                flags, quality = ["assessment_failed"], None
            else:
                quality, other = score(question, result)
                contracts[profile] = other
                flags = compare_scores(contract, other)
                if quality["invalid"] or reference["invalid"]:
                    flags.append("invalid_citations_or_links")
            row["profiles"][profile] = dict(times=times, quality=quality, flags=flags)
            print(number, profile, times["seconds"], "s", len(flags), flush=True)
        if "A" in profiles:
            for profile, trial in row["profiles"].items():
                trial["flags_vs_A"] = (
                    compare_scores(contracts["A"], contracts[profile])
                    if "A" in contracts and profile in contracts else ["assessment_failed"]
                )
        rows.append(row)
    summary = {}
    for profile in profiles:
        values = [row["profiles"][profile] for row in rows]
        times = [v["times"] for v in values]
        summary[profile] = dict(
            **totals(times), **latency([t["seconds"] * 1000 for t in times]),
            compact_assessment=PROFILES[profile][0], low_assessment=PROFILES[profile][1],
            quality=(totals([v["quality"] for v in values])
                     if all(v["quality"] is not None for v in values) else None),
            alerts=Counter(f for v in values for f in v["flags"]),
        )
        if "A" in profiles:
            summary[profile]["alerts_vs_A"] = Counter(f for v in values for f in v["flags_vs_A"])
    return {"rows": rows, "profiles": summary, "reference": totals([r["reference"] for r in rows]),
            "review_required": any(v["alerts"] or v.get("alerts_vs_A") for v in summary.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--profiles", nargs="+", choices=tuple(PROFILES), default=tuple(PROFILES),
                        help="A habitual, B compacto, C esfuerzo bajo, D compacto y bajo. "
                             "Use --profiles A B para aislar el esquema sin esfuerzo bajo.")
    args = parser.parse_args()
    try:
        profile_orders(args.profiles)
    except ValueError as exc:
        parser.error(str(exc))
    settings = Settings.load()
    folder = args.output.resolve()
    if any(folder.is_relative_to(p.resolve()) for p in (
        ROOT, settings.data_dir, settings.resolved_corpus_dir, args.reference
    )):
        parser.error("Use una carpeta privada e independiente.")
    manifest, frozen = inputs(args.reference, settings)
    print(len(frozen), "lecturas verificadas", flush=True)
    if not args.live:
        return
    if not settings.api_key:
        parser.error("Falta la configuración del proveedor.")
    folder.mkdir(parents=True)
    report = run_lab(settings, folder, frozen, args.profiles)
    if manifest["index"] != index_signature(settings.resolved_corpus_dir,
                                            settings.data_dir / "semantic"):
        raise ValueError("Cambió el índice del piloto.")
    write(folder / "summary.json", report)
    if report["review_required"]:
        raise SystemExit("Hay diferencias que requieren revisión.")


if __name__ == "__main__":
    main()
