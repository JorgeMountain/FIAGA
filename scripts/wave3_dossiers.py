"""Vínculos de la nueva generación. Ejecutar con python -m scripts.wave3_dossiers."""

import argparse
import json
import math
import time
from collections import Counter
from contextlib import closing
from pathlib import Path
from statistics import median

from pqrs_claro.corpus_master import open_corpus_master
from pqrs_claro.corpus_tabular import open_tabular_store
from pqrs_claro.corpus_text import open_corpus_text
from pqrs_claro.dossier_links import LINK_TABLE, find_related, rebuild_links
from pqrs_claro.retrieval_local import DossierQuery


def _financial_sources(master, allowed, input_sha):
    from pqrs_claro.wave3_financial import BATCH, COLLECTION

    if COLLECTION not in allowed:
        return {}
    return dict(
        master.execute(
            """SELECT DISTINCT d.doc_id,d.sha256
               FROM documents d JOIN document_locations l USING(doc_id)
               JOIN collections c USING(collection_id)
               WHERE l.collection_id=? AND l.is_active=1 AND d.is_latest=1
                 AND d.extract_status IN ('ready','partial')
                 AND d.catalog_validity!='superseded' AND d.case_id IS NULL
                 AND c.default_sensitivity NOT IN ('restricted_pii','case_private')
                 AND c.enabled_by_default=1 AND d.sha256!=?
                 AND d.sensitivity NOT IN ('restricted_pii','case_private')
                 AND l.sensitivity_override NOT IN ('restricted_pii','case_private')
                 AND json_extract(l.source_tags_json,'$.pilot')=?""",
            (COLLECTION, input_sha, BATCH),
        )
    )


def _table_coverage(corpus, pilot, labels):
    """Cada fila responde por sí misma. No propagar identificadores por hoja o archivo."""
    from scripts.wave2_eval import _codes

    matched = set()
    codes = set()
    counts = Counter(ambiguous_rows=0, rows_matching=0, rows_with_id=0)
    with closing(open_tabular_store(corpus / "tabular_store.sqlite", readonly=True)) as tb:
        for did, sha in pilot.items():
            for (value,) in tb.execute(
                """
                SELECT s.row_text FROM workbooks w JOIN workbook_sheets h USING(doc_id)
                JOIN sheet_rows s USING(sheet_id)
                WHERE w.doc_id=? AND w.sha256=? AND instr(upper(s.row_text),'CO1.PCCNTR.')>0
                """,
                (did, sha),
            ):
                ids = _codes(value)
                if not ids:
                    continue
                counts["rows_with_id"] += 1
                if len(ids) != 1:
                    counts["ambiguous_rows"] += 1
                elif ids.intersection(labels):
                    counts["rows_matching"] += 1
                    matched.add(did)
                    codes.update(ids)
    return matched, dict(counts, unique_matches=len(codes), workbooks_matching=len(matched))


def evaluate(corpus, previous, audit, pilot):
    """Cotejo retrospectivo de presencia, separado de la recuperación por pregunta."""
    from scripts.wave2_eval import EXCLUDED, _reference, read

    labels, _ = _reference(previous, audit)
    case = read(pilot / "R01.json")
    allowed = [c for c in read(pilot / "scope.json") if c not in EXCLUDED]
    cutoff = read(pilot / "R01-reference.json")["cutoff"]
    found = Counter(codes=0, document_pairs=0, exact=0, linked=0, review=0)
    roles = Counter()
    lookup_ms = []
    decisions = {point: Counter() for point in labels}
    with (
        closing(open_corpus_master(corpus / "corpus_master.sqlite", readonly=True)) as master,
        closing(open_corpus_text(corpus / "corpus_text.sqlite", readonly=True)) as text,
    ):
        pilot_ids = _financial_sources(master, allowed, case["sha256"])
        pilot_counts = Counter()
        pilot_docs = set()
        pilot_hits = set()
        for did, kind in master.execute(f"SELECT doc_id,kind FROM {LINK_TABLE}"):
            if did in pilot_ids:
                pilot_counts[kind] += 1
                pilot_docs.add(did)
        for code in labels["P33"]:
            query = DossierQuery.from_query("Documentos del contrato " + code, cutoff)
            started = time.perf_counter()
            hits = find_related(master, text, query, allowed, case["sha256"])
            lookup_ms.append(1000 * (time.perf_counter() - started))
            if not hits:
                continue
            found["codes"] += 1
            found["document_pairs"] += len(hits)
            for k in labels:
                decisions[k][labels[k][code]] += 1
            for did, hit in hits.items():
                if did in pilot_ids:
                    pilot_hits.add(did)
                found["review"] += int(not hit["verified"])
                found[hit["match"]["contract_match"]] += 1
                roles[hit["match"]["dossier_role"]] += 1
    books, table_stats = _table_coverage(corpus, pilot_ids, labels["P33"])
    return dict(
        checked=len(labels["P33"]),
        **found,
        roles=roles,
        link_lookup_only_ms={
            "median": round(median(lookup_ms), 3),
            "p95": round(sorted(lookup_ms)[math.ceil(0.95 * len(lookup_ms)) - 1], 3),
            "total": round(sum(lookup_ms), 3),
        },
        decisions=decisions,
        financial_documents_with_links=len(pilot_docs),
        financial_by_identifier=pilot_counts,
        financial_text_matching_inventory=len(pilot_hits),
        financial_tables=table_stats,
        financial_matching_inventory=len(pilot_hits | books),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument(
        "--audit", type=Path, default=Path("output/qa/motor-tabular-33-34/resultado.json")
    )
    parser.add_argument("--pilot", type=Path, default=Path("output/qa/rag-vectorial/piloto"))
    parser.add_argument("--evaluate-only", action="store_true")
    args = parser.parse_args()
    corpus = args.folder.resolve()
    result = {}
    if not args.evaluate_only:
        result["links"] = rebuild_links(corpus)
    if args.previous:
        result["coverage"] = evaluate(corpus, args.previous, args.audit, args.pilot)
    if not result:
        parser.error("Se requiere --previous para evaluar.")
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
