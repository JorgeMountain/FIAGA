"""Selección de documentos y expedientes y lectura de bloques literales."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from typing import Any

from .contract_copies import named_copy_blocks
from .corpus_entities import fold_ascii
from .field_routing import route
from .retrieval_local import DossierQuery
from .retrieval_query import QueryPlan, _extract_requested_articles, documentary_expression
from .storage import Conflict
from .text_trust import localized_clean_pages

# Compartir solo el ejecutor. Las tareas no esperan en el grupo de carriles,
# que ya atiende búsquedas vectoriales y tabulares de varios expedientes.
_FTS_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="unified-fts")

_DOSSIER_ROLE_PRIORITY: dict[str, int] = {
    "minuta": 100,
    "acta_inicio": 92,
    "prorroga": 90,
    "adicion_otrosi": 88,
    "liquidacion": 86,
    "estudio_previo": 80,
    "crp_cdp": 76,
    "poliza": 72,
    "resolucion": 70,
    "norma": 70,
    "matriz_control": 68,
    "oficio_comunicacion": 65,
    "peticion_pqrs": 64,
    "informe": 60,
    "acta": 58,
    "factura_pago": 50,
    "soporte": 30,
}


def _map_doc_to_fiaga_category(lane: str, doc_family: str, title: str, logical_path: str) -> str:
    if lane == "normative" or doc_family == "norm":
        probe = f"{title} {logical_path}"
        if re.search(r"\b(?:ley|decreto|constituci[oó]n)\b", probe, re.I):
            return "national_norm"
        return "institutional_norm"
    if doc_family in {"letter_pqrs", "ticket_article", "historical_reply"}:
        return "historical_response"
    return "historical_attachment"


def _channel_code(lane: str, doc_family: str, has_case_id: bool) -> str:
    if has_case_id:
        return "E_v2"
    if lane == "normative":
        return "N_v2"
    if lane == "tabular":
        return "T_v2"
    if doc_family == "act":
        return "D_v2"
    if doc_family == "resolution":
        return "P_v2"
    return "H_v2"


class DocumentalLane:
    """Busca por identificadores y texto. El recuperador autoriza los documentos candidatos."""

    def _read_block_ids(self, master_uri, stamp, context, sql, args):
        # Cada conexión pertenece al hilo que ejecuta la consulta.
        with closing(self._open_text()) as db:
            db.execute("ATTACH DATABASE ? AS master", (master_uri,))
            return self._ranked_ids(db, stamp, context, sql, args)

    def _search_documental(
        self,
        master_conn: sqlite3.Connection,
        plan: QueryPlan,
        *,
        dossier: DossierQuery | None,
        allowed_collections: frozenset[str],
        case_id: str | None,
        input_sha: str | None,
        reference_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """Búsqueda en 2 etapas: Entidades/Dossiers + docs_fts -> blocks_fts + páginas literales."""
        context = (
            allowed_collections,
            case_id,
            input_sha,
            reference_date,
            hashlib.sha256(repr(plan).encode()).digest(),
        )
        pending = {}
        text_conn = self._open_text()
        try:
            doc_scores: Counter[str] = Counter()
            matched_dossier_ids: set[str] = set()

            # Adjunta `corpus_master.sqlite` en solo lectura para filtrar permisos y PII
            # ANTES de aplicar los límites FTS5 (`LIMIT 30` / `LIMIT 35`, hallazgo #17).
            col_list = sorted(allowed_collections)
            col_ph = ",".join("?" for _ in col_list)
            master_uri = f"file:{self.master_db.resolve().as_posix()}?mode=ro"
            text_conn.execute("ATTACH DATABASE ? AS master", (master_uri,))
            auth_params: list[Any] = [*col_list]
            private_case_clause = ""
            if case_id is not None:
                private_case_clause = " OR (md.case_id IS NOT NULL AND md.case_id = ?)"
                auth_params.append(case_id)
            sha_clause = ""
            if input_sha:
                sha_clause = " AND md.sha256 != ?"
                auth_params.append(input_sha)

            # Con una sola colección SQLite puede elegir el índice (colección, activa)
            # y recorrer miles de ubicaciones por cada fragmento de FTS. Buscar por
            # documento acota el trabajo a sus alias y mantiene todos los permisos.
            location_index = ""
            if text_conn.execute(
                "SELECT 1 FROM master.sqlite_master WHERE type='index' "
                "AND tbl_name='document_locations' AND name='idx_locations_doc_id'"
            ).fetchone():
                location_index = "INDEXED BY idx_locations_doc_id "

            # La primera lectura en modo WAL puede crear auxiliares vacíos.
            # Tomar la firma una vez abiertos tanto master como el índice de texto.
            text_conn.execute("SELECT 1 FROM main.sqlite_master LIMIT 1").fetchone()
            stamp = self._text_index_stamp()

            def _auth_exists(doc_col: str) -> str:
                return (
                    f"EXISTS (SELECT 1 FROM master.documents md "
                    f"JOIN master.document_locations ml {location_index}"
                    f"  ON ml.doc_id = md.doc_id AND ml.is_active = 1 "
                    f"WHERE md.doc_id = {doc_col} "
                    f"  AND ml.collection_id IN ({col_ph}) "
                    f"  AND md.sensitivity != 'restricted_pii' "
                    f"  AND ml.sensitivity_override != 'restricted_pii' "
                    f"  AND md.is_latest = 1 "
                    f"  AND COALESCE(md.catalog_validity, 'unknown') != 'superseded' "
                    f"  AND (md.sensitivity != 'case_private'{private_case_clause})"
                    f"{sha_clause})"
                )

            # Etapa 1A: Lookup determinístico por entidades exactas y dossiers (< 5 ms).
            for etype, norm_val in plan.exact_entities:
                for r in text_conn.execute(
                    f"""
                    SELECT e.doc_id FROM master.document_entities e
                    WHERE e.entity_type = ? AND e.entity_value_norm = ?
                      AND {_auth_exists("e.doc_id")}
                    LIMIT 80
                    """,
                    [etype, norm_val, *auth_params],
                ):
                    doc_scores[r["doc_id"]] += 12.0

                for dr in text_conn.execute(
                    f"""
                    SELECT d.dossier_id, dd.doc_id, dd.role_in_dossier
                    FROM master.dossiers d
                    JOIN master.document_dossiers dd ON dd.dossier_id = d.dossier_id
                    WHERE d.dossier_key = ?
                      AND {_auth_exists("dd.doc_id")}
                    LIMIT 120
                    """,
                    [norm_val, *auth_params],
                ):
                    matched_dossier_ids.add(dr["dossier_id"])
                    role_w = _DOSSIER_ROLE_PRIORITY.get(dr["role_in_dossier"], 30) / 10.0
                    doc_scores[dr["doc_id"]] += 10.0 + role_w

            # Etapa 1B: Búsqueda FTS5 a nivel documento (`docs_fts`), pre-filtrada por permisos.
            # rank usa los mismos pesos BM25. FTS5 ordena internamente y aplica los
            # permisos antes de LIMIT sin resolver cada ubicación del conjunto completo.
            docs_auth_sql = _auth_exists("docs_fts.doc_id")
            matrix = "tabular" in plan.lanes and not dossier and route(plan.raw_query).matrix
            block_queries = [
                (expr, op)
                for raw in plan.lexical_queries[:4]
                for op in ("AND", "OR")
                if (expr := documentary_expression(raw, op, matrix=matrix))
            ]

            def anticipate(sql, params):
                if not self.parallel_fts or stamp is None:
                    return
                # OR suele recorrer más bloques. El hilo actual resuelve AND.
                for expr, op in block_queries:
                    if op == "OR" and (sql, expr) not in pending:
                        pending[sql, expr] = _FTS_POOL.submit(
                            self._read_block_ids, master_uri, stamp, context, sql, [expr, *params]
                        )

            def ranked(sql, expr, params):
                task = pending.get((sql, expr))
                if task is not None:
                    try:
                        hits = task.result()
                    except sqlite3.Error:
                        pass  # Repetir la lectura fallida por la ruta normal.
                    else:
                        if self._text_index_stamp() != stamp:
                            raise Conflict("Cambió el índice documental. Actualiza la búsqueda.")
                        return hits
                try:
                    return self._ranked_ids(text_conn, stamp, context, sql, [expr, *params])
                except sqlite3.OperationalError:
                    return ()

            # El filtro global depende de los permisos, no de los ganadores
            # de la primera etapa. Se puede consultar mientras se buscan documentos.
            global_sql = f"""
                SELECT block_id, doc_id FROM blocks_fts
                WHERE blocks_fts MATCH ? AND {_auth_exists("blocks_fts.doc_id")}
                AND rank MATCH 'bm25(0.0, 0.0, 0.0, 2.5, 1.0)'
                ORDER BY rank LIMIT 35
            """
            anticipate(global_sql, auth_params)
            for q_idx, raw_q in enumerate(plan.lexical_queries):
                for op, boost in (("AND", 2.0), ("OR", 1.0)):
                    fts_expr = documentary_expression(raw_q, op, matrix=matrix)
                    if not fts_expr:
                        continue
                    try:
                        rows = text_conn.execute(
                            f"""
                            SELECT doc_id,
                                   rank AS score
                            FROM docs_fts
                            WHERE docs_fts MATCH ?
                              AND {docs_auth_sql}
                            AND rank MATCH 'bm25(0.0, 4.0, 2.0, 3.5, 3.5, 1.5, 2.5)'
                            ORDER BY rank
                            LIMIT 30
                            """,
                            [fts_expr, *auth_params],
                        ).fetchall()
                    except sqlite3.OperationalError:
                        continue
                    for rank, row in enumerate(rows, 1):
                        doc_scores[row["doc_id"]] += (boost * (1.0 / (15.0 + rank))) * (
                            1.15 if q_idx == 0 else 1.0
                        )

            # Expande hermanos clave de los dossiers de los mejores documentos encontrados.
            top_stage1 = [did for did, _ in doc_scores.most_common(20)]
            if top_stage1 and not dossier:
                ph = ",".join("?" for _ in top_stage1)
                for r in master_conn.execute(
                    f"SELECT DISTINCT dossier_id FROM document_dossiers WHERE doc_id IN ({ph})",
                    top_stage1,
                ):
                    matched_dossier_ids.add(r["dossier_id"])

            sibling_docs: set[str] = set()
            related: list[str] = []
            if dossier and matched_dossier_ids:
                # Solo expandir claves aportadas por la pregunta. El contexto de un
                # proyecto grande puede incluir pedidos de varios contratistas.
                keys = sorted({v for values in dossier.ids.values() for v in values})[:24]
                ph = ",".join("?" for _ in keys)
                members = text_conn.execute(
                    f"""
                    SELECT DISTINCT doc.doc_id, doc.title, doc.doc_date, dd.role_in_dossier,
                           ml.original_filename, ml.logical_path
                    FROM master.dossiers d
                    CROSS JOIN master.document_dossiers dd ON dd.dossier_id = d.dossier_id
                    CROSS JOIN master.documents doc ON doc.doc_id = dd.doc_id
                    CROSS JOIN master.document_locations ml {location_index}
                      ON ml.doc_id = doc.doc_id
                    WHERE d.dossier_key IN ({ph})
                      AND doc.lane = 'documental'
                      AND doc.extract_status IN ('ready', 'partial')
                      AND ml.is_active = 1 AND ml.sensitivity_override != 'restricted_pii'
                      AND ml.collection_id IN ({col_ph})
                      AND {_auth_exists("doc.doc_id")}
                    ORDER BY doc.doc_date DESC, doc.doc_id
                    LIMIT 400
                    """,
                    [*keys, *col_list, *auth_params],
                )
                details = {}
                for row in members:
                    match = dossier.inspect(dict(row), fallback_role=row["role_in_dossier"])
                    if match and match["contract_match"] != "unverified":
                        details[row["doc_id"]] = match
                related = dossier.diversify(details)[:8]
                for did in related:
                    doc_scores[did] += 3.0
            elif matched_dossier_ids:
                d_list = sorted(matched_dossier_ids)[:12]
                ph = ",".join("?" for _ in d_list)
                per_dos: dict[str, list[tuple[int, str]]] = defaultdict(list)
                # Empezar por los 12 dossiers. El plan inverso evaluaba el permiso
                # de cada documento del corpus. Conservar el orden del índice previo
                # (carril, estado, fila) para los empates antes de most_common().
                for r in text_conn.execute(
                    f"""
                    SELECT dd.dossier_id, dd.doc_id, dd.role_in_dossier
                    FROM master.document_dossiers dd
                    CROSS JOIN master.documents doc ON doc.doc_id = dd.doc_id
                    WHERE dd.dossier_id IN ({ph})
                      AND doc.lane IN ('documental', 'normative')
                      AND doc.extract_status IN ('ready', 'partial')
                      AND {_auth_exists("doc.doc_id")}
                    ORDER BY doc.lane, doc.extract_status, doc.rowid,
                             dd.dossier_id, dd.role_in_dossier
                    """,
                    [*d_list, *auth_params],
                ):
                    prio = _DOSSIER_ROLE_PRIORITY.get(r["role_in_dossier"], 30)
                    per_dos[r["dossier_id"]].append((prio, r["doc_id"]))
                for _dos_id, members in per_dos.items():
                    members.sort(key=lambda x: (-x[0], x[1]))
                    for prio, did in members[:4]:
                        sibling_docs.add(did)
                        doc_scores[did] += 1.5 + (prio / 50.0)

            # Etapa 2: Búsqueda FTS5 a nivel bloque (`blocks_fts`), scoped + global.
            block_scores: Counter[str] = Counter()
            block_to_doc: dict[str, str] = {}
            links = {}
            if dossier:
                from .dossier_links import find_related

                links = find_related(master_conn, text_conn, dossier, col_list, input_sha)
                for did, link in links.items():
                    bid = link["block"]
                    block_to_doc[bid] = did
                    block_scores[bid] += 0.4
                    doc_scores[did] += 3.0
                related = list(dict.fromkeys([*links, *related]))
            stage1_winners = [did for did, _ in doc_scores.most_common(40)]
            if related:
                stage1_winners = list(dict.fromkeys(related + stage1_winners))[:40]

            if stage1_winners:
                ph = ",".join("?" for _ in stage1_winners)
                scoped_sql = f"""
                    SELECT block_id, doc_id FROM blocks_fts
                    WHERE blocks_fts MATCH ? AND doc_id IN ({ph})
                    AND rank MATCH 'bm25(0.0, 0.0, 0.0, 2.5, 1.0)'
                    ORDER BY rank LIMIT 45
                """
                anticipate(scoped_sql, stage1_winners)

            # Mantener el orden de suma y desempate, incluso con expresiones repetidas.
            for expr, op in block_queries:
                boost = 2.2 if op == "AND" else 1.0
                if stage1_winners:
                    for rank, row in enumerate(ranked(scoped_sql, expr, stage1_winners), 1):
                        bid = row["block_id"]
                        block_to_doc[bid] = row["doc_id"]
                        block_scores[bid] += (boost * 2.0) / (15.0 + rank)
                for rank, row in enumerate(ranked(global_sql, expr, auth_params), 1):
                    bid = row["block_id"]
                    block_to_doc[bid] = row["doc_id"]
                    block_scores[bid] += boost / (20.0 + rank)

            # Si documentos de un dossier exacto no tuvieron hit de bloque, agrega su primer bloque.
            docs_with_blocks = set(block_to_doc.values())
            missing_key_docs = [
                did
                for did in (stage1_winners[:15] + sorted(sibling_docs))
                if did not in docs_with_blocks
            ]
            if missing_key_docs:
                ph = ",".join("?" for _ in missing_key_docs[:25])
                for row in text_conn.execute(
                    f"""
                    SELECT block_id, doc_id
                    FROM document_blocks
                    WHERE doc_id IN ({ph}) AND seq = 1
                    """,
                    missing_key_docs[:25],
                ):
                    bid, did = row["block_id"], row["doc_id"]
                    block_to_doc[bid] = did
                    block_scores[bid] += 0.04

            # Una petición documental también puede precisar contexto normativo.
            # Las disposiciones de referencia no acreditan la entrega del documento.
            from .article_context import academic_topics

            if (
                self.dynamic_caps
                and "normative" in plan.lanes
                and not _extract_requested_articles([plan.raw_query])
            ):
                for topic in academic_topics(fold_ascii(plan.raw_query).lower())[:2]:
                    for bid, did in text_conn.execute(
                        f"""
                        SELECT b.block_id,b.doc_id FROM blocks_fts b
                        CROSS JOIN master.documents md ON md.doc_id=b.doc_id
                        WHERE blocks_fts MATCH ? AND md.lane='normative'
                        AND md.case_id IS NULL AND {_auth_exists("b.doc_id")}
                        AND (b.heading LIKE 'Art_culo %' OR b.heading LIKE 'Art.%')
                        ORDER BY rank LIMIT 6
                        """,
                        [f'"{topic}"', *auth_params],
                    ):
                        block_to_doc[bid] = did
                        block_scores[bid] += 5.5
            copies = {}
            if not dossier:
                copies = named_copy_blocks(
                    text_conn, plan.raw_query, docs_auth_sql, auth_params, reference_date
                )
                for did, blocks in copies.items():
                    for bid in blocks:
                        block_to_doc[bid] = did
                        block_scores[bid] += 0.4
            if not block_scores:
                return []

            # Combina puntuación de bloque + puntuación de documento/dossier Etapa 1.
            candidate_doc_ids = set(block_to_doc.values())
            auth_docs = self._authorize_doc_ids(
                master_conn,
                candidate_doc_ids,
                allowed_collections=allowed_collections,
                case_id=case_id,
                input_sha=input_sha,
            )
            if not auth_docs:
                return []

            ranked_blocks: list[tuple[float, str]] = []
            for bid, bscore in block_scores.items():
                did = block_to_doc[bid]
                meta = auth_docs.get(did)
                if meta is None:
                    continue
                # Si `normative` tiene su propio carril activo, prioriza aquí `documental`
                # sin descartar normas que no hayan sido compiladas en norm_v2.
                year_bonus = 0.08 if (meta.get("year") in plan.year_hints) else 0.0
                d_bonus = min(1.5, doc_scores.get(did, 0.0) * 0.06)
                ranked_blocks.append((bscore + d_bonus + year_bonus, bid))

            ranked_blocks.sort(key=lambda x: (-x[0], x[1]))
            score_map = {bid: sc for sc, bid in ranked_blocks}
            # Reservar un bloque por documento complementario antes del límite global.
            anchors: dict[str, str] = {}
            for _, bid in ranked_blocks:
                did = block_to_doc[bid]
                if did in related:
                    anchors.setdefault(did, bid)
            copy_ids = [bid for did in copies if did in auth_docs for bid in copies[did]]
            top_bids = list(dict.fromkeys([*copy_ids, *anchors.values(), *score_map]))[:45]
            if not top_bids:
                return []

            for did, link in links.items():
                if did in auth_docs:
                    auth_docs[did]["dossier_link"] = link
            return self._materialize_blocks(
                text_conn, top_bids, auth_docs, score_map, dossier, case_id, copy_ids=copy_ids
            )
        finally:
            for task in pending.values():
                task.cancel()
            if pending:
                wait(pending.values())
            text_conn.close()

    @staticmethod
    def _materialize_blocks(
        text_conn, top_bids, auth_docs, score_map, dossier, case_id, *, copy_ids=()
    ):
        """Releer las líneas del original incluso si la pista solo procede del índice vectorial."""
        ph = ",".join("?" for _ in top_bids)
        clean_pages = localized_clean_pages(text_conn, auth_docs)
        rows = text_conn.execute(
            f"""
            SELECT b.block_id, b.doc_id, b.page_no, b.line_start, b.line_end,
                   b.heading, p.literal_text, p.method, p.needs_review
            FROM document_blocks b
            JOIN document_pages p
              ON p.doc_id = b.doc_id AND p.page_no = b.page_no
            WHERE b.block_id IN ({ph})
            """,
            top_bids,
        ).fetchall()

        candidates: list[dict[str, Any]] = []
        priorities = {}
        for row in rows:
            did = row["doc_id"]
            meta = auth_docs.get(did)
            if meta is None:
                continue
            lines = row["literal_text"].splitlines()
            l_start, l_end = int(row["line_start"]), int(row["line_end"])
            if not (1 <= l_start <= l_end <= len(lines)):
                continue
            literal_quote = "\n".join(lines[l_start - 1 : l_end])
            if not literal_quote.strip():
                continue
            evidence = {}
            if dossier and meta["lane"] == "documental":
                link = meta.get("dossier_link")
                if link and link["block"] != row["block_id"]:
                    link = None
                evidence = dossier.inspect(
                    meta,
                    literal_quote,
                    fallback_role=link["match"]["dossier_role"] if link else "",
                    date_context=row["literal_text"] if dossier.cutoff else "",
                )
                if link and evidence:
                    evidence["link_basis"] = "literal"
                    if link["match"]["contract_match"] == "linked":
                        evidence.update(
                            contract_match="linked",
                            link_source=link["match"]["link_source"],
                            link_reference=link["match"]["link_reference"],
                        )
                if (
                    evidence
                    and evidence["contract_match"] == "unverified"
                    and evidence["contract_refs"]
                    and set(dossier.ids) != {"project_code"}
                ):
                    # Un expediente sin vínculo con la clave consultada no acredita
                    # los hechos de otro contrato encontrado por similitud textual.
                    continue
            if evidence is None:
                continue
            other_case_antecedent = bool(meta.get("case_id") and meta["case_id"] != case_id)
            if other_case_antecedent:
                category = (
                    "historical_response"
                    if meta["doc_family"] in {"ticket_article", "correspondence", "oficio"}
                    else "historical_attachment"
                )
            else:
                category = _map_doc_to_fiaga_category(
                    meta["lane"], meta["doc_family"], meta["title"], meta["logical_path"]
                )
            ext = str(meta.get("ext") or "").lower()
            method_val = row["method"] if row["method"] in {"native", "ocr"} else "native"
            page_no = int(row["page_no"])
            page_clean = (did, page_no) in clean_pages and method_val == "native"
            needs_rev = (
                bool(row["needs_review"])
                if page_clean
                else bool(row["needs_review"] or meta["needs_review"])
            )
            block_score = float(score_map[row["block_id"]])
            block_score *= 0.88 if (method_val == "ocr" or needs_rev) else 1.12
            candidates.append(
                {
                    "id": did,
                    "source_id": did,
                    "document_id": did,
                    "version": 1,
                    "sha256": meta["sha256"],
                    "chunk_id": f"{did}:{page_no}:{l_start}:{l_end}",
                    "title": meta["title"],
                    "filename": meta["original_filename"],
                    "category": category,
                    "collection_id": meta["collection_id"],
                    "case_id": None if other_case_antecedent else meta["case_id"],
                    "origin_case_id": meta["case_id"],
                    "validity": meta["catalog_validity"],
                    "review_status": "pending",
                    "is_latest": bool(meta["is_latest"]),
                    "extraction_status": meta["extract_status"],
                    "extraction_revision": meta["extractor_version"] or "corpus_text_v1.0",
                    "location_kind": "page" if ext == ".pdf" else "section",
                    "page": page_no,
                    "line_start": l_start,
                    "line_end": l_end,
                    "quote": literal_quote,
                    "method": method_val,
                    "needs_review": needs_rev,
                    **(
                        {"document_needs_review": True}
                        if bool(meta["needs_review"]) and not needs_rev
                        else {}
                    ),
                    "retrieval_channel": _channel_code(
                        meta["lane"], meta["doc_family"], bool(meta["case_id"])
                    ),
                    "retrieval_score": round(block_score, 5),
                    "retrieval_metadata": {
                        "lane": meta["lane"],
                        **evidence,
                        "doc_family": meta["doc_family"],
                        "logical_path": meta["logical_path"],
                        "heading": row["heading"],
                        "dossiers": meta.get("dossiers", []),
                        "year": meta.get("year"),
                        **(
                            {"issued_on": meta.get("doc_date"),
                             "review_only": meta["doc_family"] == "institutional_locator"}
                            if meta["doc_family"] in {"institutional_act", "institutional_locator"}
                            else {}
                        ),
                        "origin_case_id": meta["case_id"],
                        "is_external_case_antecedent": other_case_antecedent,
                    },
                }
            )
            if row["block_id"] in copy_ids:
                candidate = candidates[-1]
                candidate["retrieval_metadata"]["coverage_priority"] = True
                priorities[candidate["chunk_id"]] = copy_ids.index(row["block_id"])
        candidates.sort(key=lambda c: (-c["retrieval_score"], c["chunk_id"]))
        if priorities:
            candidates.sort(key=lambda c: priorities.get(c["chunk_id"], len(copy_ids)))
        if dossier:
            # Un cruce indirecto solo resulta útil acompañado por la cita original.
            # Si la segunda comprobación descartó su soporte, se retira también el cruce.
            direct = {
                c["chunk_id"]
                for c in candidates
                if c["retrieval_metadata"].get("contract_match") == "exact"
            }
            candidates = [
                c
                for c in candidates
                if not c["retrieval_metadata"].get("link_source")
                or c["retrieval_metadata"]["link_source"] in direct
            ]
            # Prioriza un pasaje literal por tipo y contrato. Mantiene los demás
            # pasajes (incluidas versiones discrepantes) entre los candidatos.
            best = {}
            for cand in candidates:
                info = cand["retrieval_metadata"]
                if info.get("contract_match") in {"exact", "linked", "project_only"}:
                    best.setdefault(cand["source_id"], cand)
            order = dossier.diversify({did: c["retrieval_metadata"] for did, c in best.items()})[:8]
            picked = {best[did]["chunk_id"] for did in order}
            candidates = [best[did] for did in order] + [
                c for c in candidates if c["chunk_id"] not in picked
            ]
            proofs = {
                c["retrieval_metadata"]["link_source"]
                for c in candidates
                if c["retrieval_metadata"].get("link_source")
            }
            if proofs:
                candidates.sort(key=lambda c: c["chunk_id"] not in proofs)
                for c in candidates:
                    if c["chunk_id"] in proofs:
                        c["retrieval_metadata"]["coverage_priority"] = True
        return candidates
