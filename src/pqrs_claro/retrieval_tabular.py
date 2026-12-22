"""Búsqueda de hojas y filas de cálculo y consulta de hojas completas."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterable
from typing import Any

from .field_routing import suggested_rows
from .retrieval_local import DossierQuery
from .retrieval_query import QueryPlan, sanitize_fts_query


class TabularLane:
    """Recupera filas literales y delega los cálculos sobre la hoja al motor tabular."""

    def _search_tabular(
        self,
        master_conn: sqlite3.Connection,
        plan: QueryPlan,
        *,
        dossier: DossierQuery | None,
        allowed_collections: frozenset[str],
        case_id: str | None,
        input_sha: str | None,
    ) -> list[dict[str, Any]]:
        """Recupera filas exactas de Excel/CSV desde `tabular_store.sqlite`."""
        tab_conn = self._open_tabular()
        try:
            sheet_boost: Counter[str] = Counter()
            row_scores: Counter[tuple[str, int]] = Counter()
            row_to_doc: dict[tuple[str, int], str] = {}

            from .unified_vector_candidates import _allowed_ids

            allowed = _allowed_ids(
                master_conn,
                allowed_collections,
                case_id,
                input_sha,
                ("tabular",),
                allow_norms=False,
            )
            if not allowed:
                return []
            execution = {}
            suggested = (
                suggested_rows(master_conn, tab_conn, plan.raw_query, allowed, execution=execution)
                if not dossier
                else {}
            )
            for key, (did, score, _) in suggested.items():
                row_to_doc[key] = did
                row_scores[key] = 2.5 if key in execution else 0.45 + min(0.85, score / 85)

            queries = plan.tabular_queries or plan.lexical_queries
            # Paso 1: Identifica hojas relevantes por nombre/archivo/columnas (`sheets_fts`).
            sheet_to_doc: dict[str, str] = {}
            for raw_q in queries[:3]:
                for try_op, boost in (("AND", 2.8), ("OR", 1.0)):
                    fts_expr = sanitize_fts_query(raw_q, operator=try_op)
                    if not fts_expr:
                        continue
                    try:
                        s_matches = tab_conn.execute(
                            """
                            SELECT sheet_id, doc_id,
                                   bm25(sheets_fts, 0.0, 0.0, 3.0, 2.5, 2.5, 1.0) AS score
                            FROM sheets_fts
                            WHERE sheets_fts MATCH ?
                            ORDER BY score
                            LIMIT 25
                            """,
                            (fts_expr,),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        continue
                    for rank, srow in enumerate(s_matches, 1):
                        if srow["doc_id"] not in allowed:
                            continue
                        sid = srow["sheet_id"]
                        sheet_to_doc[sid] = srow["doc_id"]
                        sheet_boost[sid] += boost / (15.0 + rank)
                    if s_matches and try_op == "AND":
                        break

            # Paso 2: Busca filas exactas (`rows_fts`) por entidades exactas + consultas tabulares.
            from .retrieval_local import tabular_identifiers

            identifiers = tabular_identifiers(dossier)
            row_search_inputs = identifiers or (
                [val for _et, val in plan.exact_entities[:6]] + list(queries[:3])
            )
            row_ops = (("AND", 2.2),) if identifiers else (("AND", 2.2), ("OR", 1.0))
            for idx, raw_q in enumerate(row_search_inputs):
                for try_op, boost in row_ops:
                    fts_expr = sanitize_fts_query(raw_q, operator=try_op)
                    if not fts_expr:
                        continue
                    try:
                        matches = tab_conn.execute(
                            """
                            SELECT sheet_id, doc_id, excel_row_num, bm25(rows_fts) AS score
                            FROM rows_fts
                            WHERE rows_fts MATCH ?
                            ORDER BY score
                            LIMIT 30
                            """,
                            (fts_expr,),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        continue
                    for rank, mrow in enumerate(matches, 1):
                        if mrow["doc_id"] not in allowed:
                            continue
                        key = (mrow["sheet_id"], int(mrow["excel_row_num"]))
                        row_to_doc[key] = mrow["doc_id"]
                        row_scores[key] += (boost / (15.0 + rank)) * (
                            1.5 if idx < len(plan.exact_entities) else 1.0
                        )
                    if matches and try_op == "AND":
                        break

            # Paso 2b: Cuando la consulta nombra un archivo/hoja exacto (p. ej. PPTO_CGR_407 o
            # CESET-ED-002), incluye filas representativas de las hojas mejor puntuadas aunque
            # sus celdas internas no repitan el nombre del archivo.
            if sheet_boost:
                rows_per_sheet = Counter(sid for sid, _ in row_scores)
                for sid, sscore in sheet_boost.most_common(4):
                    if rows_per_sheet[sid] >= 3:
                        continue
                    did = sheet_to_doc.get(sid)
                    if not did:
                        continue
                    sample_rows = tab_conn.execute(
                        """
                        SELECT excel_row_num
                        FROM sheet_rows
                        WHERE sheet_id = ?
                        ORDER BY excel_row_num
                        LIMIT 5
                        """,
                        (sid,),
                    ).fetchall()
                    for idx_r, srec in enumerate(sample_rows):
                        key = (sid, int(srec["excel_row_num"]))
                        row_to_doc[key] = did
                        row_scores[key] = max(row_scores[key], sscore * (0.95 - 0.05 * idx_r))

            if not row_scores:
                return []

            auth_docs = self._authorize_doc_ids(
                master_conn,
                set(row_to_doc.values()),
                allowed_collections=allowed_collections,
                case_id=case_id,
                input_sha=input_sha,
            )
            if not auth_docs:
                return []

            ranked: list[tuple[float, tuple[str, int]]] = []
            for key, rscore in row_scores.items():
                did = row_to_doc[key]
                meta = auth_docs.get(did)
                if meta is None:
                    continue
                matrix_bonus = 0.25 if meta["sensitivity"] == "control_matrix" else 0.0
                s_bonus = sheet_boost.get(key[0], 0.0) * 0.5
                ranked.append((rscore + matrix_bonus + s_bonus, key))

            ranked.sort(key=lambda x: (-x[0], x[1]))
            top_items = ranked[:35]

            candidates = self._materialize_rows(tab_conn, top_items, auth_docs, dossier)
            for candidate in candidates:
                meta = candidate["retrieval_metadata"]
                suggestion = suggested.get((meta["sheet_id"], meta["excel_row_num"]))
                if suggestion:
                    meta["routed_fields"] = suggestion[2]
                    meta["row_example"] = True
                    key = meta["sheet_id"], meta["excel_row_num"]
                    if key in execution:
                        meta["execution_purpose"] = execution[key]
            return candidates
        finally:
            tab_conn.close()

    @staticmethod
    def _materialize_rows(tab_conn, top_items, auth_docs, dossier):
        sheet_ids = sorted({k[0] for _, k in top_items})
        sh_ph = ",".join("?" for _ in sheet_ids)
        sheet_info = {
            r["sheet_id"]: dict(r)
            for r in tab_conn.execute(
                f"""
                SELECT sheet_id, doc_id, sheet_index, sheet_name, header_row_num, row_count
                FROM workbook_sheets
                WHERE sheet_id IN ({sh_ph})
                """,
                sheet_ids,
            )
        }

        keys = [
            (sid, num)
            for _, (sid, num) in top_items
            if sid in sheet_info and sheet_info[sid]["doc_id"] in auth_docs
        ]
        if not keys:
            return []
        # Hasta 35 pares. Buscar por la clave compuesta para no recorrer la hoja.
        values = ",".join("(?,?)" for _ in keys)
        records = {
            (r["sheet_id"], r["excel_row_num"]): r
            for r in tab_conn.execute(
                f"WITH wanted(sid, num) AS (VALUES {values}) "
                "SELECT sheet_id, excel_row_num, row_json, row_text "
                "FROM wanted CROSS JOIN sheet_rows ON sheet_id=sid AND excel_row_num=num",
                [value for key in keys for value in key],
            )
        }
        candidates: list[dict[str, Any]] = []
        for sc, (sid, rnum) in top_items:
            row_rec = records.get((sid, rnum))
            if not row_rec:
                continue
            sinfo = sheet_info[sid]
            did = sinfo["doc_id"]
            meta = auth_docs[did]
            evidence = dossier.inspect(meta, row_rec["row_text"]) if dossier else {}
            if evidence is None:
                continue
            quote = f"Hoja: {sinfo['sheet_name']} (fila Excel {rnum})\n{row_rec['row_text']}"
            candidates.append(
                {
                    "id": did,
                    "source_id": did,
                    "document_id": did,
                    "version": 1,
                    "sha256": meta["sha256"],
                    "chunk_id": f"{did}:s{sinfo['sheet_index']}:r{rnum}",
                    "title": meta["title"],
                    "filename": meta["original_filename"],
                    "category": "historical_attachment",
                    "collection_id": meta["collection_id"],
                    "case_id": meta["case_id"],
                    "validity": meta["catalog_validity"],
                    "review_status": "pending",
                    "is_latest": bool(meta["is_latest"]),
                    "extraction_status": meta["extract_status"],
                    "extraction_revision": meta["extractor_version"] or "corpus_tabular_v1.0",
                    "location_kind": "section",
                    "page": int(sinfo["sheet_index"]),
                    "line_start": rnum,
                    "line_end": rnum,
                    "quote": quote,
                    "method": "native",
                    "needs_review": bool(meta["needs_review"]),
                    "retrieval_channel": "T_v2",
                    "retrieval_score": round(sc, 5),
                    "retrieval_metadata": {
                        "lane": "tabular",
                        "doc_family": meta.get("doc_family"),
                        **evidence,
                        "sheet_id": sid,
                        "sheet_name": sinfo["sheet_name"],
                        "excel_row_num": rnum,
                        "header_row_num": sinfo["header_row_num"],
                        "sheet_total_rows": sinfo["row_count"],
                        "logical_path": meta["logical_path"],
                        "dossiers": meta.get("dossiers", []),
                        "row_data": json.loads(row_rec["row_json"]),
                    },
                }
            )
        return candidates

    def query_tabular_sheet(
        self,
        sheet_id: str,
        *,
        allowed_collection_ids: Iterable[str] | None = None,
        case_id: str | None = None,
        equals_filters: dict[str, str] | None = None,
        contains_filters: dict[str, str] | None = None,
        sum_column: str | None = None,
        input_sha: str | None = None,
        sum_columns: list[str] | None = None,
        group_by: list[str] | None = None,
        distinct_by: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        start_column: str | None = None,
        end_column: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Consulta toda la hoja autorizada. El límite solo regula la vista de detalle."""
        from .tabular_engine import query_sheet

        return query_sheet(
            self,
            sheet_id,
            case_id=case_id,
            allowed_collection_ids=allowed_collection_ids,
            input_sha=input_sha,
            equals_filters=equals_filters,
            contains_filters=contains_filters,
            sum_column=sum_column,
            sum_columns=sum_columns,
            group_by=group_by,
            distinct_by=distinct_by,
            date_from=date_from,
            date_to=date_to,
            start_column=start_column,
            end_column=end_column,
            limit=limit,
        )
