"""Coteja las trazas privadas de 7C sin repetir llamadas externas ni leer respuestas históricas."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

from pqrs_claro.config import Settings
from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_vectors import index_signature
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.tabular_answers import report_for_attachment
from scripts.live_pqrs import ALIAS, fingerprint, read, write


def observations(trace):
    events = trace["events"]
    if any(e.get("measurement_error") or e["ms"] is None for e in events):
        raise ValueError("La traza contiene operaciones incompletas.")
    stages = trace["stages"]

    def measured(kind):
        return stages.get(kind, {}).get("total_ms", 0)

    def rows(kind):
        return [e for e in events if e["stage"] == kind]

    def http(kind):
        return {
            "attempts": len(rows(kind)),
            "ok": sum(200 <= e.get("status", 0) < 300 for e in rows(kind)),
        }

    return dict(
        openai=http("openai_http"),
        secop=http("secop_http"),
        secop_ms=measured("secop_json"),
        secop_lookups=[e.get("status", "error") for e in rows("secop_lookup")],
        rag_calls=len(rows("rag")),
        vector_ready=sum(bool(e.get("vector_ready")) for e in rows("rag")),
        local_ms=round(sum(e.get("local_ms") or 0 for e in rows("rag")), 2),
        rag_ms=measured("rag"),
        sources_ms=measured("sources"),
        assessment_ms=measured("assess"),
        ocr_ms=measured("ocr_check"),
        drafting_ms=measured("drafting"),
        excel_candidates=sum(e.get("excel_candidates", 0) for e in rows("rag")),
        sheet_search_ms=measured("tabular_search"),
        excel_queries=sum(bool(e.get("excel")) for e in rows("tabular_query")),
        sheet_query_ms=measured("tabular_query"),
        tabular_previews=sum(bool(e.get("attached")) for e in rows("tabular_auto")),
    )


def verify_evidence(library, case_id, finding, review, excluded):
    """Distingue los candidatos visibles de los soportes elegidos y los párrafos citados."""
    if finding["request_id"] != review["request_id"]:
        raise ValueError("No coinciden los puntos.")
    docs = finding.get("candidate_documents", [])
    candidates = [
        {**r, "source_id": d["source_id"], "sha256": d["sha256"]} for d in docs for r in d["chunks"]
    ]
    supports = finding["supports"]
    selected = {x["chunk_id"] for x in supports}
    citations = {k for p in review["paragraphs"] for k in p.get("cited_chunk_ids", [])}
    if not citations <= selected:
        raise ValueError("El borrador usa una fuente ajena a sus soportes.")
    all_refs = [*candidates, *supports]
    if all_refs:
        _, blocks = library.snapshot(
            case_id,
            source_ids={r["source_id"] for r in all_refs},
            chunk_ids={r["chunk_id"] for r in all_refs},
        )
        index = {b["chunk_id"]: b for b in blocks}
        for row in all_refs:
            chunk = index.get(row["chunk_id"])
            if (
                not chunk
                or chunk["sha256"] in excluded
                or not row.get("quote")
                or any(
                    chunk.get(k) != row[k]
                    for k in ("source_id", "sha256", "page", "line_start", "line_end", "quote")
                )
            ):
                raise ValueError("Cita distinta al original o procedencia excluida.")
    tables = [s for s in supports if s.get("tabular_query")]
    if bool(tables) != bool(finding.get("tabular_result")):
        raise ValueError("La tabla no coincide con los soportes.")
    for row in tables:
        if finding["tabular_result"] != row["tabular_query"]["summary"]:
            raise ValueError("Resumen de Excel modificado.")
        report_for_attachment(library, case_id, row)
    return {
        "candidates": len(candidates),
        "supports": len(supports),
        "cited": len(citations),
        "paragraphs": len(review["paragraphs"]),
        "evidence_partial": bool(review.get("evidence_partial")),
        "without_citations": sum(not p.get("cited_chunk_ids") for p in review["paragraphs"]),
        "pending": len(review.get("pending", [])),
        "source_status": finding["status"],
        "secop": [v["status"] for v in finding.get("secop_lookups", [])],
        "excel_supports": sum(
            bool(s.get("excel_row_num") or s.get("tabular_query")) for s in supports
        ),
    }


def audit_case(path, item, corpus):
    mapping = read(path / "sources.json")
    review = read(path / "review.json")
    upload = read(path / "upload.json")
    job = read(path / "job.json")
    identified = read(path / "identified.json")
    if (
        any(r.get("stale") for r in (review, job, mapping))
        or any(r.get("case_id") != upload["id"] for r in (mapping, job, review))
        or identified["id"] != upload["id"]
        or review["approved_count"]
        or fingerprint(item["question"]) != item["text_sha"]
    ):
        raise ValueError("Revisión desactualizada, aprobada o ajena al piloto.")
    library = SourceLibrary(path / "data", None, corpus=UnifiedCorpusBridge(corpus))
    excluded = {upload["sha256"], item.get("original_sha"), *item.get("exclude", [])}
    expected = [r["id"] for r in identified["identification"]["requests"]]
    errors = {r["request_id"] for r in mapping["results"] if r["status"] == "error"}
    by = {r["request_id"]: r for r in review["requests"]}
    if (
        not expected
        or len(expected) != len(set(expected))
        or sorted(r["request_id"] for r in mapping["results"]) != sorted(expected)
        or errors != set(job.get("analysis_error_ids", []))
        or len(by) != len(review["requests"])
        or not set(by) <= set(expected)
        or set(expected) - set(by) - errors
    ):
        raise ValueError("Faltan puntos identificados en el análisis o en la revisión.")
    results = []
    for f in mapping["results"]:
        key = f["request_id"]
        if key in errors:
            results.append(dict(source_status="error", analysis_failed=True))
        else:
            results.append(verify_evidence(library, upload["id"], f, by[key], excluded))
    elapsed = read(path / "elapsed.json")
    return {
        "id": item["id"],
        "kind": item["kind"],
        "supplemental": bool(item.get("evidence")),
        "status": job["status"],
        "analysis_errors": len(errors),
        "end_to_end_ms": elapsed["job"],
        "intake_ms": elapsed["intake"],
        "preload_s": read(path / "preload.json")["seconds"],
        "requests": results,
        **observations(read(path / "trace.json")),
    }


def audit(run, settings):
    manifest = read(run / "manifest.json")
    plan = run / "plan.json"
    if hashlib.sha256(plan.read_bytes()).hexdigest() != manifest.get("snapshot", manifest["plan"]):
        raise ValueError("Cambió el plan guardado.")
    corpus = settings.resolved_corpus_dir
    signature = index_signature(corpus, settings.data_dir / "semantic")
    if signature != manifest["index"]:
        raise ValueError("Cambió el índice de la medición.")
    states = read(run / "status.json")
    cases = []
    items = read(plan)
    if len(items) != len(states) or {i["id"] for i in items} != set(states):
        raise ValueError("La serie está incompleta.")
    for item in items:
        label = item["id"]
        if not ALIAS.fullmatch(label) or (run / label).resolve().parent != run.resolve():
            raise ValueError("Alias no válido.")
        if states[label] == "error":
            cases.append(
                dict(
                    id=label,
                    kind=item["kind"],
                    status="error",
                    supplemental=bool(item.get("evidence")),
                )
            )
        else:
            result = audit_case(run / label, item, corpus)
            if result["status"] != states[label]:
                raise ValueError("El estado no coincide con la preparación.")
            cases.append(result)
    return cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    write(args.output, audit(args.run, Settings.load()))
