"""Evalúa RA o el corpus unificado en copias controladas, sin red ni modelos remotos.

Conserve casos y resultados privados en output/qa. Consulte docs/BENCHMARK_RAG.md.
"""

import argparse
import hashlib
import inspect
import json
import sys
import time
import unicodedata
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.ra_titles import search_titles
from pqrs_claro.source_context import build_source_requests
from pqrs_claro.source_search import (
    SearchSession,
    UnifiedSearchSession,
    authorized_rows,
    retrieve,
)
from pqrs_claro.source_semantic import SemanticIndex
from pqrs_claro.unified_retriever import UnifiedRetriever

if __package__:
    from .retrieval_rubric import GROUPS, compare, metrics, validate_split
else:
    from retrieval_rubric import GROUPS, compare, metrics, validate_split

VARIANTS = ("base", "synonyms", "caps", "related", "all", "hybrid")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def normalized(text):
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _options(variant):
    # Permite medir exactamente el código anterior con el mismo evaluador.
    if "use_synonyms" not in inspect.signature(UnifiedRetriever).parameters:
        if variant != "base":
            raise ValueError("Este buscador anterior solo admite --variant base")
        return {}
    vectors = "use_vectors" in inspect.signature(UnifiedRetriever).parameters
    if not vectors and variant == "hybrid":
        raise ValueError("Este buscador no admite vectores del corpus.")
    return {
        **({"use_vectors": variant == "hybrid"} if vectors else {}),
        "use_synonyms": variant in {"synonyms", "all", "hybrid"},
        "dynamic_caps": variant in {"caps", "all", "hybrid"},
        "related_documents": variant in {"related", "all", "hybrid"},
    }


@contextmanager
def session(case, chunks, scope, requests, corpus_dir, variant, cache=None):
    rows = authorized_rows(chunks, case["id"], scope, case.get("sha256"))
    titles = search_titles(case, case.get("_ra_titles", {}))
    semantic = SemanticIndex(cache) if cache else None
    if semantic and rows:
        semantic.prepare(rows)
    local = (SearchSession(rows, requests, semantic, titles=titles)
             if rows or not corpus_dir else None)
    if not corpus_dir:
        yield local
        return
    bridge = UnifiedCorpusBridge(corpus_dir)
    if not bridge.is_ready():
        raise ValueError("Falta el catálogo o el índice de texto del corpus de prueba")
    with UnifiedRetriever(corpus_dir, **_options(variant)) as retriever:
        yield UnifiedSearchSession(
            rows, requests, retriever, titles=titles, local_session=local,
            corpus_eligible_count=bridge.eligible_doc_count(case["id"], scope),
            input_sha=case.get("sha256"), use_ai_planner=False, use_ai_reranker=False,
        )


def hits(expected, found):
    """Un requisito suma una sola vez incluso si aparecen varias copias equivalentes."""
    quote = normalized(expected["quote"])
    allowed = set(expected["accepted_source_ids"])
    if not quote or not allowed or not isinstance(expected["accepted_source_ids"], list):
        raise ValueError("Faltan el pasaje o las fuentes de referencia")
    return [
        (i, c["chunk_id"]) for i, c in enumerate(found[:24], 1)
        if c["source_id"] in allowed and quote in normalized(c["quote"])
        and all(c.get(k) == expected[k] for k in ("page", "sha256", "chunk_id") if k in expected)
    ]


def _query(index, request, repeats):
    times, ids = [], None
    for _ in range(repeats):
        started = time.perf_counter()
        found = retrieve(request, index.rows, index=index, semantic=index.semantic, limit=24)
        times.append(round((time.perf_counter() - started) * 1000, 4))
        current = [c["chunk_id"] for c in found]
        if ids is not None and ids != current:
            raise ValueError("Resultados inestables entre repeticiones del mismo caso")
        ids = current
    return found, times


def single(args):
    case, scope, reference = [read(getattr(args, k)) for k in ("case", "scope", "reference")]
    chunks = read(args.chunks) if args.chunks else []
    requests = build_source_requests(case, allowed_collection_ids=scope)
    if set(args.requests or []) - {r["id"] for r in requests}:
        raise ValueError("La selección incluye una petición desconocida")
    results = {"case_id": case["id"], "llm_calls": 0, "rows": [], "checks": []}
    with session(case, chunks, scope, requests, args.corpus_dir, args.variant,
                 args.semantic_cache) as index:
        for request in requests:
            if args.requests and request["id"] not in args.requests:
                continue
            found, times = _query(index, request, args.repeat)
            row = {"request": request, "candidates": found, "seconds": round(times[0]/1000, 3)}
            results["rows"].append(row)
            for expected in reference["checks"]:
                if expected["request_id"] != request["id"]:
                    continue
                ranked = hits(expected, found)
                results["checks"].append({
                    **expected, "new_hits": [cid for _, cid in ranked],
                    "first_rank": ranked[0][0] if ranked else None,
                })
            print(json.dumps({"request_id": request["id"], "seconds": row["seconds"],
                              "candidates": len(found)}, ensure_ascii=False), flush=True)
            write(args.output, results)
        semantic = index.semantic
        checks = results["checks"]
        results["summary"] = {
            "expected_pairs": len(checks),
            "previously_found": sum(bool(c.get("passage_hits")) for c in checks),
            "now_found": sum(bool(c["new_hits"]) for c in checks),
            "found_at_5": sum(bool(c["new_hits"]) and c["first_rank"] <= 5 for c in checks),
            "lost": [{k: c.get(k) for k in ("request_id", "relation", "citation_index")}
                     for c in checks if c.get("passage_hits") and not c["new_hits"]],
            "semantic_warning": semantic.warning if semantic else None,
            "semantic": semantic.diagnostics if semantic else None,
        }
    return results, bool(results["summary"]["lost"])


def _observation(obs):
    """Excluir texto de las consultas, candidatos, borradores y comentarios del evaluador."""
    record = {k: obs[k] for k in ("first_local_ms", "draft_ms", "secop_useful") if k in obs}
    if "secop_useful" in obs and type(obs["secop_useful"]) is not bool:
        raise ValueError("Indique utilidad con un booleano o deje el dato sin evaluar")
    if "secop_lookups" in obs:
        for item in obs["secop_lookups"]:
            attempts = item.get("attempts")
            if (type(attempts) is not int or attempts < 0
                    or item.get("attempted") is not bool(attempts)):
                raise ValueError("Número de intentos de SECOP II ausente o incompatible")
        record["secop_lookups"] = [
            {k: item.get(k) for k in ("status", "attempted", "attempts", "operation_id",
                                      "duration_ms")}
            for item in obs["secop_lookups"]
        ]
    for key, fields in {
        "second_search": ("status", "added_candidates", "added_supports"),
        "review": ("requirements", "resolved", "citations", "verified_citations",
                   "wrong_contracts", "invented_citations", "unsupported_contradictions",
                   "avoidable_pending"),
        "round_review": ("gained_requirements", "lost_evidence", "extra_model_calls"),
    }.items():
        if obs.get(key):
            record[key] = {k: obs[key][k] for k in fields if k in obs[key]}
    return record


def _benchmark_case(entry, root, corpus_dir, variant, repeat, observations):
    case, scope, ref = [read(root / entry[k]) for k in ("case", "scope", "reference")]
    chunks = read(root / entry["chunks"]) if entry.get("chunks") else []
    cutoff = date.fromisoformat(ref["cutoff"]).isoformat()
    if entry["id"] != case["id"]:
        raise ValueError("No coincide el ID del caso con el manifiesto")
    requests = build_source_requests(case, allowed_collection_ids=scope, reference_date=cutoff)
    ids = {r["id"] for r in requests}
    required = ref["secop_required"]
    if set(required) != ids or any(type(x) is not bool for x in required.values()):
        raise ValueError("Anote la necesidad de SECOP II en cada petición")
    keys = {(c["request_id"], c["requirement_id"]) for c in ref["checks"]}
    if len(keys) != len(ref["checks"]) or any(not k[1] for k in keys):
        raise ValueError("Identificador de requisito vacío o repetido")
    insufficient = set(ref.get("insufficient", []))
    if {rid for rid, _ in keys} | insufficient != ids:
        raise ValueError("Anote las evidencias de cada petición o indique su insuficiencia")
    if set(observations) - ids or set(ref.get("distractors", {})) - ids:
        raise ValueError("Observaciones o distractores ajenos a las peticiones evaluadas")
    results = []
    with session(case, chunks, scope, requests, corpus_dir, variant) as index:
        for req in requests:
            rid = req["id"]
            expected = [c for c in ref["checks"] if c["request_id"] == rid]
            found, times = _query(index, req, repeat)
            vector = index.diagnostics.get("vector_search", {}).get(rid, {})
            if variant == "hybrid" and vector.get("status") != "ready":
                raise ValueError(f"No hay búsqueda vectorial verificada en {rid}.")
            distractors = set(ref.get("distractors", {}).get(rid, []))
            rankings = [hits(e, found) for e in expected]
            results.append({
                "id": case["id"], "group": entry["group"], "request_id": rid,
                "requirements": [e["requirement_id"] for e in expected],
                "ranks": [a[0][0] if a else 0 for a in rankings],
                "insufficient": rid in insufficient, "secop_required": required[rid],
                "times_ms": times, "returned": len(found),
                "distractor_ranks": [i for i, c in enumerate(found, 1)
                                     if c["source_id"] in distractors],
                "vector": vector,
                "observation": _observation(observations.get(rid, {})),
            })
    return results, digest([case, chunks, scope, ref])


def batch(args):
    root = args.manifest.parent
    manifest = read(args.manifest)
    validate_split(manifest["cases"])
    subset = [x for x in manifest["cases"] if x["split"] == args.split]
    if not subset:
        raise ValueError("No hay PQRS en la muestra seleccionada")
    observations = read(args.observations) if args.observations else {}
    if set(observations) - {x["id"] for x in subset}:
        raise ValueError("Las observaciones contienen casos fuera de la muestra seleccionada")
    corpus_dir = args.corpus_dir or root / manifest["corpus_dir"]
    if getattr(args, "output", None):
        inputs = ((root / e[k]).resolve() for e in manifest["cases"]
                  for k in ("case", "reference", "scope", "chunks") if e.get(k))
        target = args.output.resolve()
        if target in inputs or target.is_relative_to(corpus_dir.resolve()):
            raise ValueError("La salida sobrescribiría una entrada o modificaría el corpus")
    corpus = UnifiedCorpusBridge(corpus_dir)
    fingerprint = digest(corpus.fingerprint())
    source_dir = Path(inspect.getfile(UnifiedRetriever)).parent
    vector_config = None
    vector_preload_ms = None
    if args.variant == "hybrid":
        from pqrs_claro.corpus_vectors import index_signature, preload_index
        vector_config = index_signature(corpus_dir)
        if vector_config["status"] != "ready":
            raise ValueError("Falta el índice vectorial vigente.")
        started = time.perf_counter()
        if preload_index(corpus_dir, None) != "ready":
            raise ValueError("No se pudo verificar la precarga del índice.")
        vector_preload_ms = round((time.perf_counter() - started) * 1000, 2)
    configuration = digest({
        "vectors": vector_config,
        "variant": args.variant, "corpus": fingerprint,
        "package": {
            p.relative_to(source_dir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(source_dir.rglob("*.py"))
        },
        "manifest": manifest,
    })
    if args.frozen:
        freeze = read(args.frozen)
        if freeze["split"] != "development" or freeze["configuration"] != configuration:
            raise ValueError("Debe conservar el código, manifiesto, corpus y variante congelados")
    rows, samples = [], []
    for entry in subset:
        case_rows, signature = _benchmark_case(
            entry, root, corpus_dir, args.variant, args.repeat, observations.get(entry["id"], {}),
        )
        rows.extend(case_rows)
        samples.append(signature)
    if digest(corpus.fingerprint()) != fingerprint:
        raise ValueError("Cambió el corpus durante la medición")
    if vector_config and index_signature(corpus_dir) != vector_config:
        raise ValueError("El índice vectorial cambió durante la medición.")
    results = {
        "vector_index": vector_config, "vector_preload_ms": vector_preload_ms,
        "dataset": manifest["dataset"], "split": args.split, "variant": args.variant,
        "llm_calls": 0, "network_calls": 0, "corpus": fingerprint,
        "sample": digest([manifest["dataset"], subset, samples]), "configuration": configuration,
        "rows": rows, "summary": metrics(rows),
        "groups": {g: metrics([r for r in rows if r["group"] == g]) for g in GROUPS},
    }
    failed = False
    if args.baseline:
        baseline = read(args.baseline)
        if any(baseline[key] != results[key] for key in ("sample", "corpus", "split")):
            raise ValueError("La línea base usa otra muestra, referencia, permisos o corpus")
        results["comparison"] = compare(rows, baseline)
        failed = bool(results["comparison"]["lost_at_24"])
    return results, failed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--manifest", type=Path)
    mode.add_argument("--case", type=Path)
    for name in ("chunks", "scope", "reference", "semantic-cache", "corpus-dir",
                 "observations", "baseline", "frozen"):
        parser.add_argument(f"--{name}", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--split", choices=("development", "reserved"), default="development")
    parser.add_argument("--variant", choices=VARIANTS, default="all")
    parser.add_argument("--requests", nargs="*")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat debe ser positivo")
    if args.manifest and any((args.chunks, args.scope, args.reference, args.semantic_cache,
                              args.requests)):
        parser.error("Declare los casos, pasajes y referencias en el manifiesto")
    if args.case and (not args.scope or not args.reference or not (args.chunks or args.corpus_dir)):
        parser.error("--case requiere --scope, --reference y --chunks o --corpus-dir")
    if args.case and (args.observations or args.baseline or args.frozen
                      or args.split != "development"):
        parser.error("Las muestras y comparaciones requieren --manifest")
    if args.corpus_dir and args.output.resolve().is_relative_to(args.corpus_dir.resolve()):
        parser.error("Mantenga los resultados fuera del corpus")
    if args.split == "reserved" and not args.frozen:
        parser.error("Para la reserva, indique --frozen con el resultado de desarrollo")
    for source in (args.manifest, args.baseline, args.frozen, args.observations, args.case,
                   args.chunks, args.scope, args.reference):
        if source and source.resolve() == args.output.resolve():
            parser.error("La salida sobrescribiría un archivo de entrada")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    results, failed = batch(args) if args.manifest else single(args)
    write(args.output, results)
    print(json.dumps(results["summary"], ensure_ascii=False), flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
