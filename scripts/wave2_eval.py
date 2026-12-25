"""Comparación local P33 y P34. Ejecutar con python -m scripts.wave2_eval.

No hay red, generación de respuesta ni reordenamiento por IA. La referencia de SECOP
se abre después de la recuperación y del barrido documental, nunca como consulta.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import time
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from pqrs_claro.corpus_vectors import index_signature, preload_index
from pqrs_claro.source_context import build_source_requests
from scripts.check_retrieval_benchmark import digest, hits, normalized, read, session

BLOCKS = ("oficios-pqrs-z-p2", "actas-z-p3", "dependencias-ascon", "dependencias-ceset-asesoria")
POINTS = ("P33", "P34")
MATRIX = "matrices-y-controles"
EXCLUDED = {"dependencias-apoyo-varios", "otrs-pqrs", "restringido-pii"}
CODE = re.compile(r"(?<![a-zA-Z0-9])CO1\.PCCNTR\.[0-9]+(?![a-zA-Z0-9]|\.[0-9])", re.I)
DECISIONS = ("include", "pending", "exclude")


def _db(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


def _codes(text):
    return {x.upper() for x in CODE.findall(text)}


def _reference(previous, audit):
    """Coteja las dos decisiones de alcance con sus respectivos archivos congelados."""
    refs = {
        "P" + str(r["point"]): r["secop"]
        for r in read(audit)["results"]
        if "P" + str(r["point"]) in POINTS
    }
    files = {
        hashlib.sha256(p.read_bytes()).hexdigest(): p
        for p in (previous / "local" / "library").glob("*/secop-inventory.json")
    }
    labels, fingerprints = {}, {}
    for point in POINTS:
        info = refs[point]
        fingerprint = info["inventory_sha256"]
        path = files.get(fingerprint)
        if path is None:
            raise ValueError("No se acredita el inventario local de SECOP II.")
        data = read(path)
        outcomes = {}
        for key in ("rows", "other_rows"):
            for row in data[key]:
                code = row["id_contrato"]
                decision = row["classification"]["decision"]
                if (
                    code in outcomes
                    or not CODE.fullmatch(code)
                    or decision not in DECISIONS
                    or (decision == "include") != (key == "rows")
                ):
                    raise ValueError("Inventario ambiguo o con clasificación inválida.")
                outcomes[code] = decision
        review = info["classification"]
        expected = {
            "include": review["included"],
            "pending": review["pending"],
            "exclude": review["excluded"],
        }
        if (
            Counter(outcomes.values()) != expected
            or len(outcomes) != review["reviewed"]
            or review["reviewed"] != 507
            or info["count"] != review["included"]
        ):
            raise ValueError("No coinciden las fichas y el resumen de clasificación.")
        labels[point], fingerprints[point] = outcomes, fingerprint
    if labels["P33"].keys() != labels["P34"].keys():
        raise ValueError("Las dos preguntas no comparten el universo clasificado.")
    return labels, fingerprints


def _scan(corpus, input_sha):
    """Lectura de páginas y filas registradas, no de títulos, rutas o metadatos de SECOP."""
    with _db(corpus / "corpus_master.sqlite") as master:
        rows = master.execute(
            """
            SELECT DISTINCT d.doc_id,d.sha256,d.needs_review,l.collection_id,d.lane
            FROM documents d JOIN document_locations l USING(doc_id)
            JOIN collections c USING(collection_id)
            WHERE l.collection_id IN (?,?,?,?) AND d.is_latest=1 AND d.case_id IS NULL
              AND l.is_active=1 AND d.sha256!=? AND d.catalog_validity!='superseded'
              AND d.extract_status IN ('ready','partial') AND d.lane!='excluded'
              AND d.sensitivity!='restricted_pii' AND l.sensitivity_override!='restricted_pii'
              AND c.default_sensitivity NOT IN ('restricted_pii','case_private')
              AND c.enabled_by_default=1 ORDER BY d.doc_id
        """,
            (*BLOCKS, input_sha),
        ).fetchall()
    # Comparar la huella registrada en la tienda de extracción con la del catálogo.
    members, codes, clean = defaultdict(set), {}, {}
    with _db(corpus / "corpus_text.sqlite") as pages, _db(corpus / "tabular_store.sqlite") as tabs:
        for did, sha, review, collection, lane in rows:
            members[collection].add(sha)
            if sha in codes:
                continue
            codes[sha], clean[sha] = set(), set()
            if lane == "tabular":
                matches = tabs.execute(
                    """
                    SELECT r.row_text,0 FROM workbook_sheets w
                    JOIN sheet_rows r USING(sheet_id) JOIN workbooks b USING(doc_id)
                    WHERE w.doc_id=? AND b.sha256=? AND instr(upper(r.row_text),'CO1.PCCNTR.')>0
                """,
                    (did, sha),
                )
            else:
                matches = pages.execute(
                    """
                    SELECT p.literal_text,p.needs_review FROM document_pages p
                    JOIN document_text_meta m USING(doc_id)
                    WHERE p.doc_id=? AND m.sha256=? AND instr(upper(p.literal_text),'CO1.PCCNTR.')>0
                """,
                    (did, sha),
                )
            for text, partial in matches:
                values = _codes(text)
                codes[sha].update(values)
                if not (review or partial):
                    clean[sha].update(values)
    members["total"] = set(codes)
    return members, codes, clean


def _retrieve(corpus, case, scope, cutoff):
    reqs = build_source_requests(case, allowed_collection_ids=scope, reference_date=cutoff)
    selected = {r["id"]: r for r in reqs if r["id"] in POINTS}
    found, queries, timings = {}, {}, {}
    with session(case, [], scope, reqs, corpus, "hybrid") as index:
        for point in POINTS:
            req = selected[point]
            query = index.texts[point]
            if normalized(query) != normalized(req["description"]) or _codes(query):
                raise ValueError("La consulta ya no corresponde al numeral literal.")
            queries[point] = digest(query)
            started = time.perf_counter()
            result = index.retrieve(req, limit=24)
            timings[point] = round((time.perf_counter() - started) * 1000, 2)
            vector = index.diagnostics["vector_search"][point]
            if vector["status"] != "ready":
                raise ValueError("No se permitió la ruta de respaldo sin vectores.")
            for c in result:
                if (
                    c.get("case_id") is not None
                    or c.get("origin_case_id") is not None
                    or c.get("collection_id") not in scope
                    or c["sha256"] == case["sha256"]
                ):
                    raise ValueError("La recuperación incluye una fuente no admisible.")
            # Las planillas de reparto pueden repetir la pregunta. Un acierto
            # ahí no cuenta, y tampoco adelanta al siguiente en la clasificación.
            found[point] = [
                None
                if "repartoresponsabilidades" in normalized(c.get("filename", ""))
                or any(
                    normalized(r["description"])[:115] in normalized(c["quote"])
                    for r in selected.values()
                )
                else c
                for c in result
            ]
            print(
                point,
                "consultado",
                len(result),
                "resultados",
                found[point].count(None),
                "ecos omitidos",
                flush=True,
            )
    return found, queries, timings


def _decisions(codes, reference):
    measures = Counter(reference.get(code, "outside") for code in codes)
    return {k: measures[k] for k in (*DECISIONS, "outside")}


def _top(found, reference, checks, codes):
    raw = [c or {"source_id": ""} for c in found]
    ranks = [next((rank for rank, _ in hits(check, raw)), 0) for check in checks]
    report = {
        "returned": len(found),
        "echoes_excluded": found.count(None),
        "reference_ranks": ranks,
    }
    for k in (5, 10, 24):
        top = [c for c in found[:k] if c]
        ids = {c["sha256"] for c in top}
        excerpts = {v for c in top for v in _codes(c["quote"])}
        whole = {v for sha in ids for v in codes.get(sha, ())}
        report[str(k)] = {
            "documents": len(ids),
            "blocks_documents": len(ids.intersection(codes)),
            "collections": dict(Counter(r["collection_id"] for r in top)),
            "excerpt_ids": _decisions(excerpts, reference),
            "blocks_document_ids": _decisions(whole, reference),
            "matrix_requirements": sum(0 < n <= k for n in ranks) if ranks else None,
        }
    return report


def _coverage(members, codes, clean, labels):
    # Posiciones internas sobre el mismo inventario congelado, sin divulgar los códigos.
    positions = {code: i for i, code in enumerate(sorted(labels["P33"]))}
    result = {}
    for collection in (*BLOCKS, "total"):
        docs = members.get(collection, set())
        ids = {v for sha in docs for v in codes[sha]}
        verified = {v for sha in docs for v in clean[sha]}
        result[collection] = {
            "eligible": len(docs),
            "docs_with_id": sum(bool(codes[sha]) for sha in docs),
            "docs_matching": sum(bool(codes[sha].intersection(positions)) for sha in docs),
            "explicit_ids": len(ids),
            "matches": {k: _decisions(ids, ref) for k, ref in labels.items()},
            "without_review_flag": {k: _decisions(verified, ref) for k, ref in labels.items()},
            "inventory_positions": sorted(positions[x] for x in ids if x in positions),
            "positions_without_review": sorted(positions[x] for x in verified if x in positions),
        }
    return result


def _compare(before, after, labels):
    if before["control"] != after["control"]:
        raise ValueError("Las consultas, evidencia de control, permisos o modelo cambiaron.")
    ordered = sorted(labels["P33"])
    result = {}
    for block, observed in after["blocks"].items():
        diff = {}
        for key in ("inventory_positions", "positions_without_review"):
            first = set(before["blocks"][block][key])
            last = set(observed[key])
            for direction, delta in (("gained", last - first), ("lost", first - last)):
                codes = {ordered[i] for i in delta}
                diff[key + "_" + direction] = {q: _decisions(codes, labels[q]) for q in POINTS}
        result[block] = diff
    return result


def _retrieval_change(before, after):
    """Distinguir los identificadores visibles en resultados de los del documento entero."""
    changes = {}
    for mode, current in after["retrieval"].items():
        prior = before["retrieval"][mode]
        changes[mode] = {}
        for point in POINTS:
            changes[mode][point] = levels = {}
            for k in ("5", "10", "24"):
                old, new = prior[point][k], current[point][k]
                levels[k] = {
                    key: new[key] - old[key] if old[key] is not None else None
                    for key in ("documents", "blocks_documents", "matrix_requirements")
                }
                for key in ("excerpt_ids", "blocks_document_ids"):
                    levels[k][key] = {d: new[key][d] - old[key][d] for d in (*DECISIONS, "outside")}
    return changes


def evaluate(corpus, pilot, previous, audit, baseline=None):
    case, scope, ref = [
        read(pilot / name) for name in ("R01.json", "scope.json", "R01-reference.json")
    ]
    if (
        set(scope).intersection(EXCLUDED)
        or not set(BLOCKS).issubset(scope)
        or MATRIX not in scope
        or not case["sha256"]
    ):
        raise ValueError("El ámbito congelado no coincide con el piloto previsto.")
    scopes = {"independent": [c for c in scope if c != MATRIX], "retrospective": scope}
    signature = index_signature(corpus)
    if signature["status"] != "ready" or preload_index(corpus, None) != "ready":
        raise ValueError("Hace falta una generación local íntegra y vigente.")
    control = {
        "protocol": 1,
        "model": signature["model"],
        "pilot": digest([case, scope, ref]),
        "scopes": scopes,
        "queries": {},
    }
    results = {}
    for name, allowed in scopes.items():
        results[name], control["queries"][name], cost = _retrieve(
            corpus, case, allowed, ref["cutoff"]
        )
        results[name]["ms"] = cost
    members, codes, clean = _scan(corpus, case["sha256"])
    if index_signature(corpus) != signature:
        raise ValueError("El corpus cambió durante la evaluación.")
    labels, control["secop"] = _reference(previous, audit)
    for name, res in results.items():
        for point in POINTS:
            checks = [c for c in ref["checks"] if c["request_id"] == point]
            if len(checks) != (2 if point == "P33" else 1):
                raise ValueError("Faltan referencias documentales del piloto.")
            res[point] = _top(
                res[point], labels[point], checks if name == "retrospective" else [], codes
            )
    report = {
        "control": control,
        "vector_index": signature,
        "retrieval": results,
        "blocks": _coverage(members, codes, clean, labels),
        "limitations": [
            "Un escrito, dos puntos. Sin valoración de suficiencia ni exactitud jurídica.",
            "El corte independiente excluye matrices y controles posteriores. No mide sus campos.",
            "El retrospectivo solo contrasta tres campos parciales de la matriz de Ingeniería.",
            "Una mención en el documento puede estar fuera del fragmento recuperado.",
            "La clasificación previa por IA no acredita modalidad, pago o vigencia.",
        ],
    }
    if baseline:
        before = read(baseline)
        report["change"] = _compare(before, report, labels)
        report["retrieval_delta"] = _retrieval_change(before, report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", required=True, type=Path)
    parser.add_argument("--pilot", type=Path, default=Path("output/qa/rag-vectorial/piloto"))
    parser.add_argument("--previous", required=True, type=Path)
    parser.add_argument(
        "--audit", type=Path, default=Path("output/qa/motor-tabular-33-34/resultado.json")
    )
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists() or any(
        output.is_relative_to(p.resolve()) for p in (args.corpus, args.pilot, args.previous)
    ):
        raise ValueError("Elija una salida privada nueva fuera de las entradas.")
    data = evaluate(args.corpus, args.pilot, args.previous, args.audit, args.baseline)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
    print("Dos numerales evaluados. Sin llamadas externas.")


if __name__ == "__main__":
    main()
