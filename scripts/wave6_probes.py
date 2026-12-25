"""Controles adicionales, independientes del conjunto fijo. No evalúan la exactitud del OCR."""

import argparse
import json
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

from pqrs_claro.archive_hints import NAME, dossier_keys, lookup
from pqrs_claro.corpus_vectors import _stamp, preload_index
from pqrs_claro.financial_access import COLLECTION
from pqrs_claro.retrieval_local import DossierQuery
from pqrs_claro.unified_retriever import UnifiedRetriever
from pqrs_claro.wave3_dossiers import _labelled_ids
from pqrs_claro.wave3_financial import _readonly
from scripts.retrieval_rubric import latency
from scripts.wave5_eval_checks import Verifier
from scripts.wave6_ocr import census, load


def select(work, n=6):
    """Primeros SHA de cada clase con un solo código inequívoco en su transcripción."""
    counts = Counter()
    used = set()
    selected = []
    for row in sorted(census(work), key=lambda x: x["sha"]):
        name = row["sha"] + ".json.gz"
        receipt = load(work / "receipts" / name)
        kind = receipt["kind"]
        if kind not in {"direct", "localizador"} or counts[kind] >= n:
            continue
        rec = load(work / receipt["location"] / name)
        keys = set()
        for _, _, text in rec["pages"]:
            keys.update(_labelled_ids(text))
            if len(keys) > 1:
                break
        if len(keys) != 1:
            continue
        key, value = keys.pop()
        if (
            value in used
            or key != "project_code"
            or not value.startswith(("ASCON-", "BUPPE-", "EDNOF"))
        ):
            continue
        if kind == "localizador":
            text = (work / "complete" / rec["entry"]["filename"]).read_text(encoding="utf8")
            if (key, value) not in _labelled_ids(text.split("Pistas temáticas")[0]):
                continue
        selected.append({"sha": row["sha"], "kind": kind, "key": value})
        counts[kind] += 1
        used.add(value)
        if len(selected) == 2 * n:
            break
    return selected


def probe(work):
    folder = work / "corpus"
    selected = json.loads((work / "eval/ocr-controls.json").read_text(encoding="utf8"))
    if not selected or preload_index(folder, None) != "ready":
        raise ValueError("Faltan controles o índice vectorial")
    stamp = _stamp(folder)
    results = []
    with (
        UnifiedRetriever(folder) as engine,
        Verifier(folder, []) as check,
        closing(_readonly(folder / NAME)) as hints,
    ):
        for row in selected:
            query = f"Localice el documento del proyecto {row['key']}."
            dossier = DossierQuery.from_query(query)
            if not dossier:
                raise ValueError("No se pudo extraer la clave de control")
            started = time.perf_counter()
            result = engine.retrieve(
                query,
                limit=24,
                allowed_collection_ids=[COLLECTION],
                use_ai_planner=False,
                use_ai_reranker=False,
            )
            seconds = round((time.perf_counter() - started) * 1000, 2)
            position = 0
            for i, item in enumerate(result.candidates, 1):
                if item["collection_id"] != COLLECTION or not check._literal(item):
                    raise ValueError("Falló la ubicación de una cita.")
                if item["sha256"] == row["sha"]:
                    if row["kind"] != "direct" or not item["needs_review"]:
                        raise ValueError("El OCR o sus permisos no se conservaron.")
                    if not position and ("project_code", row["key"]) in _labelled_ids(
                        item["quote"]
                    ):
                        position = i
            if row["kind"] == "localizador":
                pairs = list(dossier_keys(dossier))
                located = lookup(folder, [COLLECTION], None, pairs)
                matches = any(
                    hints.execute(
                        "SELECT 1 FROM locators WHERE origin='locator' "
                        "AND kind=? AND value=? AND sha256=?",
                        (*pair, row["sha"]),
                    ).fetchone()
                    for pair in pairs
                )
                if lookup(folder, [], None, pairs):
                    raise ValueError("El localizador no respeta la colección")
                found = bool(located.get("locator") and matches)
            else:
                found = bool(position)
            results.append(dict(kind=row["kind"], found=found, position=position, ms=seconds))
            print(len(results), results[-1], flush=True)
    if stamp != _stamp(folder):
        raise ValueError("Cambió la generación")
    return dict(stamp=stamp, results=results, elapsed=latency([r["ms"] for r in results]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["select", "probe"])
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    work = args.work.resolve()
    if args.action == "select":
        rows = select(work)
        with (work / "eval/ocr-controls.json").open("x", encoding="utf8") as f:
            json.dump(rows, f)
        print(Counter(r["kind"] for r in rows))
    else:
        measured = probe(work)
        (work / "eval/ocr-checked.json").write_text(json.dumps(measured), encoding="utf8")
