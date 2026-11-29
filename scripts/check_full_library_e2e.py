"""Bounded end-to-end QA over the full authorized library: retrieval -> reader -> draft.

Uses a read-only snapshot of biblioteca.sqlite and an isolated QA directory for
checkpoints and performance metrics. Never modifies live cases or library data.
Pass --execute to make bounded OpenAI calls; omit it for a free local dry run.
"""

from __future__ import annotations

import argparse
import os
import statistics
import time
from copy import deepcopy
from pathlib import Path

from check_full_library_retrieval import fixture_requests, read, save, sha, source_catalog
from langgraph.checkpoint.sqlite import SqliteSaver
from profile_full_library_retrieval import (
    COMMON,
    ROOT,
    baseline_module,
    export_baseline_ref,
    git_head_info,
    load_full_library,
    prepare_runtime,
)

EXTRA_CASES = [
    {
        "id": "E1-NORM2017",
        "title": "Reglamento interno del Consejo Académico aplicado al periodo 2027-1",
        "introduction": [
            "Consulta ficticia para el periodo académico 2027-1 sobre el contenido del "
            "Reglamento Interno del Consejo Académico disponible en la biblioteca. "
            "No solicito certificar vigencia actual ni remitir copias."
        ],
        "questions": [
            {
                "id": "P1",
                "text": (
                    "Para la programación del periodo 2027-1, ¿con cuánta anticipación debe "
                    "enviarse la citación a una reunión ordinaria del Consejo Académico y con "
                    "cuánta anticipación deben entregarse los documentos de los temas a tratar?"
                ),
            }
        ],
    },
    {
        "id": "E1-NOSUPPORT",
        "title": "Consulta sin respaldo documental en la biblioteca",
        "introduction": [
            "Consulta ficticia para el periodo 2027-1 sobre un supuesto servicio externo. "
            "No adjunto anexos ni solicito actuaciones administrativas."
        ],
        "questions": [
            {
                "id": "P1",
                "text": (
                    "¿Cuál es la tarifa diaria de parqueadero subterráneo para bicicletas "
                    "eléctricas de visitantes externos fijada en la Circular 9999 de 2026 "
                    "y en qué taquilla se paga?"
                ),
            }
        ],
    },
]

DEFAULT_SCENARIOS = [
    "REG-P2",
    "REG-P4",
    "FL-PRE-P2",
    "HO-IND-P1",
    "E1-NORM2017-P1",
    "E1-NOSUPPORT-P1",
]


def build_scenarios(scope, saved):
    from diagnose_retrieval_recall_cutoff import STRESS_CASES

    fixtures = ROOT / "tests/fixtures"
    content = read(fixtures / "full_library_retrieval_content.json")
    holdout = read(fixtures / "full_library_retrieval_holdout_content.json")
    content["cases"].extend(holdout["cases"])
    content["cases"].extend(EXTRA_CASES)
    content["cases"].extend(STRESS_CASES)
    return fixture_requests(content, scope, saved)


def summarize_metrics(metrics_root: Path, case_id: str) -> dict:
    from pqrs_claro.performance_metrics import read_metrics

    report = read_metrics(metrics_root, case_id)
    calls = [event for event in report.get("events", []) if event.get("provider") == "openai"]
    by_op = {}
    for event in calls:
        op = event.get("operation") or "unknown"
        slot = by_op.setdefault(op, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
        slot["calls"] += 1
        slot["input_tokens"] += int(event.get("input_tokens") or 0)
        slot["output_tokens"] += int(event.get("output_tokens") or 0)
    return {
        "openai_calls": len(calls),
        "input_tokens": sum(int(e.get("input_tokens") or 0) for e in calls),
        "output_tokens": sum(int(e.get("output_tokens") or 0) for e in calls),
        "cached_input_tokens": sum(int(e.get("cached_input_tokens") or 0) for e in calls),
        "by_operation": by_op,
    }


def run_e2e(
    output: Path,
    selected_keys: list[str],
    *,
    execute: bool,
    baseline_ref: str | None = None,
):
    from pqrs_claro import source_retrieval, source_semantic
    from pqrs_claro.config import Settings
    from pqrs_claro.draft_engine import OpenAIDraftEngine
    from pqrs_claro.draft_graph import build_draft_graph
    from pqrs_claro.evidence_contract import apply_evidence_contract, catalog_audit
    from pqrs_claro.independent_support import assess_with_independent_support
    from pqrs_claro.performance_metrics import operation
    from pqrs_claro.source_assessment import OpenAISourceAssessor

    output.mkdir(parents=True, exist_ok=True)
    baseline_path, baseline_commit = (
        export_baseline_ref(baseline_ref, output) if baseline_ref else (None, None)
    )
    chunks, terms, scope, manifest, saved = load_full_library(
        COMMON / "profile",
        baseline_path=baseline_path if baseline_path else COMMON / "baseline-master/src/pqrs_claro",
    )
    scenarios = build_scenarios(scope, saved)
    missing_keys = [key for key in selected_keys if key not in scenarios]
    if missing_keys:
        raise SystemExit(f"Unknown scenario keys: {missing_keys}")

    cand_index = source_retrieval.RetrievalIndex(chunks, prepared_terms=terms)
    _, semantic, runtime_setup = prepare_runtime(
        chunks,
        terms,
        COMMON / "profile",
        retrieval_module=source_retrieval,
        semantic_module=source_semantic,
    )
    base_mod = baseline_module("source_retrieval", baseline_path) if baseline_path else None
    base_index = base_mod.RetrievalIndex(chunks, prepared_terms=terms) if base_mod else None
    catalog = source_catalog(scope)

    settings = Settings.load() if execute else None
    assessor = (
        OpenAISourceAssessor(
            settings.api_key, settings.model, service_tier=settings.source_service_tier
        )
        if execute
        else None
    )
    draft_engine = (
        OpenAIDraftEngine(
            settings.api_key,
            settings.model,
            procedure_scope_pilot=settings.procedure_scope_pilot,
        )
        if execute
        else None
    )

    metrics_root = output / "metrics"
    checkpoints_path = output / "draft_checkpoints.sqlite"
    results = []
    try:
        for key in selected_keys:
            request = deepcopy(scenarios[key])
            metric_case = f"e2e-{key}"
            (metrics_root / "files" / metric_case).mkdir(parents=True, exist_ok=True)
            semantic._queries.clear()
            t0 = time.perf_counter()
            candidates = source_retrieval.retrieve(
                request, chunks, index=cand_index, semantic=semantic
            )
            retrieval_seconds = time.perf_counter() - t0
            baseline_diff = None
            if base_mod is not None and base_index is not None:
                semantic._queries.clear()
                b0 = time.perf_counter()
                base_candidates = base_mod.retrieve(
                    request, chunks, index=base_index, semantic=semantic
                )
                base_seconds = time.perf_counter() - b0
                old_ids = [c["chunk_id"] for c in base_candidates]
                new_ids = [c["chunk_id"] for c in candidates]
                baseline_diff = {
                    "baseline_commit": baseline_commit,
                    "baseline_seconds": round(base_seconds, 3),
                    "added": [cid for cid in new_ids if cid not in set(old_ids)],
                    "removed": [cid for cid in old_ids if cid not in set(new_ids)],
                    "top5_baseline": [
                        {
                            "chunk_id": c["chunk_id"],
                            "title": c.get("title"),
                            "page": c.get("page"),
                            "channel": c.get("retrieval_channel"),
                        }
                        for c in base_candidates[:5]
                    ],
                }
            record = {
                "key": key,
                "request": request,
                "retrieval_seconds": round(retrieval_seconds, 3),
                "candidate_count": len(candidates),
                "top5_candidate": [
                    {
                        "chunk_id": c["chunk_id"],
                        "title": c.get("title"),
                        "page": c.get("page"),
                        "method": c.get("method"),
                        "needs_review": c.get("needs_review"),
                        "channel": c.get("retrieval_channel"),
                    }
                    for c in candidates[:5]
                ],
                "ocr_candidates": sum(1 for c in candidates if c.get("method") == "ocr"),
                "baseline_diff": baseline_diff,
            }
            if execute:
                with operation("e2e.scenario", root=metrics_root, case_id=metric_case):
                    r0 = time.perf_counter()
                    raw_finding = assess_with_independent_support(
                        request, candidates, assessor.assess
                    )
                    reader_seconds = time.perf_counter() - r0
                    c0 = time.perf_counter()
                    scoped = catalog_audit(request, raw_finding, catalog, chunks=chunks)
                    finding = apply_evidence_contract(scoped, raw_finding, applications=())
                    contract_seconds = time.perf_counter() - c0
                    d0 = time.perf_counter()
                    draft_finding = deepcopy(finding)
                    draft_finding.setdefault("human_decisions", [])
                    with SqliteSaver.from_conn_string(str(checkpoints_path)) as saver:
                        graph = build_draft_graph(draft_engine, saver)
                        state = graph.invoke(
                            {"request": request, "finding": draft_finding},
                            {"configurable": {"thread_id": f"{key}-{int(d0 * 1000)}"}},
                        )
                    draft_seconds = time.perf_counter() - d0
                draft = state.get("draft") or {}
                checks = state.get("checks") or {}
                repair = state.get("repair")
                pending = draft.get("pending") or []
                metrics = summarize_metrics(metrics_root, metric_case)
                record.update(
                    reader_seconds=round(reader_seconds, 3),
                    contract_seconds=round(contract_seconds, 3),
                    draft_seconds=round(draft_seconds, 3),
                    total_e2e_seconds=round(
                        retrieval_seconds + reader_seconds + contract_seconds + draft_seconds, 3
                    ),
                    finding_status=finding.get("status"),
                    evidence_states=finding.get("evidence_states"),
                    independent_read_status=finding.get("independent_read_status"),
                    independent_read_reason=finding.get("independent_read_reason"),
                    independent_read_detail=finding.get("independent_read_detail"),
                    supports_count=len(finding.get("supports", [])),
                    supports=[
                        {
                            "chunk_id": s["chunk_id"],
                            "title": s.get("title"),
                            "page": s.get("page"),
                            "method": s.get("method"),
                            "needs_review": s.get("needs_review"),
                            "role": s.get("role"),
                        }
                        for s in finding.get("supports", [])
                    ],
                    coverage_complete=(finding.get("sufficiency") or {}).get("coverage_complete"),
                    requirement_checks=(finding.get("sufficiency") or {}).get("requirement_checks"),
                    finding_missing=[
                        {
                            "reason_code": m.get("reason_code"),
                            "stage": m.get("stage"),
                            "blocks_approval": m.get("blocks_approval"),
                            "description": m.get("description"),
                        }
                        for m in finding.get("missing", [])
                    ],
                    draft_status=draft.get("status"),
                    checks_status=checks.get("status"),
                    checks_issues=checks.get("issues", []),
                    local_checks=checks.get("local_checks", []),
                    repair_attempted=bool(repair),
                    repair_status=(repair or {}).get("status") if repair else None,
                    paragraphs=draft.get("paragraphs", []),
                    draft_pending=[
                        {
                            "kind": p.get("kind"),
                            "reason_code": p.get("reason_code"),
                            "stage": p.get("stage"),
                            "blocks_approval": p.get("blocks_approval"),
                            "description": p.get("description"),
                        }
                        for p in pending
                    ],
                    blocking_pending_count=sum(
                        1 for p in pending if p.get("blocks_approval", True) is not False
                    ),
                    metrics=metrics,
                )
            save(output / "scenarios" / f"{key}.json", record)
            results.append(record)
            print(
                key,
                f"ret={record['retrieval_seconds']}s",
                f"ocr_cand={record['ocr_candidates']}",
                *(
                    [
                        f"read={record['reader_seconds']}s",
                        f"draft={record['draft_seconds']}s",
                        f"status={record['finding_status']}/{record['draft_status']}",
                        f"checks={record['checks_status']}",
                        f"supports={record['supports_count']}",
                        f"paras={len(record['paragraphs'])}",
                        f"block_pend={record['blocking_pending_count']}",
                        f"indep={record['independent_read_status']}({record['independent_read_reason']})",
                        f"calls={record['metrics']['openai_calls']}",
                    ]
                    if execute
                    else []
                ),
                flush=True,
            )
    finally:
        if assessor is not None:
            assessor.close()
        if draft_engine is not None:
            draft_engine.close()

    summary = {
        "execute": execute,
        "model": settings.model if settings else None,
        "reader_service_tier": settings.source_service_tier if settings else None,
        "procedure_scope_pilot": settings.procedure_scope_pilot if settings else None,
        "candidate_git": git_head_info(),
        "baseline_ref": baseline_ref,
        "baseline_commit": baseline_commit,
        "corpus_sha256": manifest["corpus_sha256"],
        "sources": manifest["source_count"],
        "chunks": len(chunks),
        "runtime_setup": runtime_setup,
        "code_sha256": {
            str(p.relative_to(ROOT)): sha(p)
            for p in (
                ROOT / "src/pqrs_claro/source_retrieval.py",
                ROOT / "src/pqrs_claro/independent_support.py",
                ROOT / "src/pqrs_claro/source_assessment.py",
                ROOT / "src/pqrs_claro/draft_engine.py",
            )
        },
        "median_retrieval_seconds": round(
            statistics.median(r["retrieval_seconds"] for r in results), 3
        ),
        "total_openai_calls": sum(r["metrics"]["openai_calls"] for r in results) if execute else 0,
        "total_input_tokens": sum(r["metrics"]["input_tokens"] for r in results) if execute else 0,
        "total_output_tokens": (
            sum(r["metrics"]["output_tokens"] for r in results) if execute else 0
        ),
        "scenarios": [
            {
                key_name: row.get(key_name)
                for key_name in (
                    "key",
                    "retrieval_seconds",
                    "reader_seconds",
                    "contract_seconds",
                    "draft_seconds",
                    "total_e2e_seconds",
                    "finding_status",
                    "draft_status",
                    "checks_status",
                    "supports_count",
                    "coverage_complete",
                    "blocking_pending_count",
                    "independent_read_status",
                    "independent_read_reason",
                    "repair_attempted",
                    "metrics",
                )
            }
            for row in results
        ],
    }
    save(output / "e2e-summary.json", summary)
    print("E2E SUMMARY SAVED:", output / "e2e-summary.json", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "output/qa/rag-entrega1-20261128/e2e"
    )
    parser.add_argument("--only", nargs="*", default=DEFAULT_SCENARIOS)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--baseline-ref", default=None)
    args = parser.parse_args()
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    run_e2e(args.output, args.only, execute=args.execute, baseline_ref=args.baseline_ref)


if __name__ == "__main__":
    main()
