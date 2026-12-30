"""Unión de pistas semánticas autorizadas con pasajes literales del buscador unificado."""

from __future__ import annotations

import math
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing

from .corpus_tabular import open_tabular_store
from .corpus_text import open_corpus_text
from .financial_access import COLLECTION as ARCHIVE
from .retrieval_local import DossierQuery

# Fijado con la muestra sintética antes de abrir la reserva real. Con el codificador
# local, una petición sin respaldo produjo semejanzas accidentales hasta 0,17.
MIN_COSINE = 0.20


def _allowed_ids(master, scope, case_id, input_sha, lanes, *, allow_norms):
    # Una fila del vectorizador no otorga acceso al documento. Aplicar los permisos
    # ANTES del top-k evita que documentos ajenos desplacen los del expediente.
    eligible = set(lanes)
    if allow_norms and "documental" in lanes:
        # El almacén de bloques también cubre normas sin estructura norm_v2.
        eligible.add("normative")
    if not eligible or not scope:
        return set()
    cols = ",".join("?" for _ in scope)
    kinds = ",".join("?" for _ in eligible)
    # El archivo general incluye muchos más documentos que libros. En este ámbito
    # recorrer las ubicaciones por colección obliga a abrir casi todo el catálogo.
    # Acotar primero por carril, y luego buscar solo los alias del libro. No forzar
    # el orden sin el índice por doc_id, ni en colecciones pequeñas sin archivo.
    locations = "JOIN document_locations l"
    collections = "JOIN collections c"
    if (
        eligible == {"tabular"}
        and ARCHIVE in scope
        and master.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND tbl_name='document_locations' "
            "AND name='idx_locations_doc_id'"
        ).fetchone()
    ):
        locations = "CROSS JOIN document_locations l INDEXED BY idx_locations_doc_id"
        collections = "CROSS JOIN collections c"
    sql = f"""
        SELECT d.doc_id
        FROM documents d
        {locations} ON d.doc_id=l.doc_id AND l.is_active=1
        {collections} ON c.collection_id=l.collection_id
        WHERE l.collection_id IN ({cols}) AND d.lane IN ({kinds})
          AND d.extract_status IN ('ready', 'partial')
          AND d.sensitivity!='restricted_pii' AND l.sensitivity_override!='restricted_pii'
          AND c.default_sensitivity!='restricted_pii' AND l.collection_id!='restringido-pii'
          AND d.is_latest=1 AND d.catalog_validity!='superseded'
          AND ((d.sensitivity!='case_private' AND l.sensitivity_override!='case_private'
                AND c.default_sensitivity!='case_private')
               OR d.case_id=?)
          AND (? IS NULL OR d.sha256!=?)
    """
    args = [*scope, *eligible, case_id, input_sha, input_sha]
    return {r[0] for r in master.execute(sql, args)}


def _blocks(engine, hits, docs, dossier, case_id):
    scores = {}
    by_chunk = {}
    with closing(open_corpus_text(engine.text_db, readonly=True)) as text:
        for hit in hits:
            row = text.execute(
                """
                SELECT b.page_no, b.line_start, b.line_end FROM document_blocks b
                JOIN document_text_meta m ON b.doc_id=m.doc_id
                WHERE b.block_id=? AND b.doc_id=? AND m.sha256=?
                """,
                (hit["key"], hit["doc_id"], hit["sha256"]),
            ).fetchone()
            if row is None:
                continue
            cid = f"{hit['doc_id']}:{row['page_no']}:{row['line_start']}:{row['line_end']}"
            by_chunk.setdefault(cid, hit)
            scores[hit["key"]] = hit["score"]
        if scores:
            for candidate in engine._materialize_blocks(
                text, list(scores), docs, scores, dossier, case_id
            ):
                yield candidate, by_chunk[candidate["chunk_id"]]


def _units(engine, master, hits, scope, case_id, input_sha):
    uri = engine.norm_db.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as norm:
        norm.row_factory = sqlite3.Row
        by_unit = {}
        for hit in hits:
            row = norm.execute(
                """
                SELECT 1 FROM norm_units u JOIN norm_documents n ON n.doc_id=u.doc_id
                WHERE u.unit_id=? AND u.doc_id=? AND n.sha256=? AND n.is_latest=1
                  AND n.catalog_validity!='superseded'
                """,
                (hit["key"], hit["doc_id"], hit["sha256"]),
            ).fetchone()
            if row:
                by_unit.setdefault(hit["key"], hit)
        if by_unit:
            scores = {uid: hit["score"] for uid, hit in by_unit.items()}
            for candidate in engine._materialize_units(
                norm,
                master,
                list(scores),
                scores,
                direct_norm_docs=set(),
                requested_articles=set(),
                exact_articles={},
                allowed_collections=scope,
                case_id=case_id,
                input_sha=input_sha,
            ):
                yield candidate, by_unit[candidate["retrieval_metadata"]["unit_id"]]


def _rows(engine, hits, docs, dossier):
    with closing(open_tabular_store(engine.tabular_db, readonly=True)) as table:
        by_row = {}
        sheets = {}
        for hit in hits:
            sheet, _, row = hit["key"].partition(":")
            if not (sheet.isdecimal() and row.isdecimal() and int(row) > 0):
                continue
            # Varias pistas del mismo libro y hoja comparten una sola comprobación
            # de versión dentro de esta búsqueda. No reutilizar entre expedientes.
            key = (hit["doc_id"], int(sheet), hit["sha256"])
            if key not in sheets:
                sheets[key] = table.execute(
                    """
                    SELECT s.sheet_id FROM workbook_sheets s JOIN workbooks w ON w.doc_id=s.doc_id
                    WHERE s.doc_id=? AND s.sheet_index=? AND w.sha256=?
                    """,
                    key,
                ).fetchone()
            record = sheets[key]
            if record:
                by_row.setdefault((record["sheet_id"], int(row)), hit)
        if by_row:
            top = [(hit["score"], key) for key, hit in by_row.items()]
            for candidate in engine._materialize_rows(table, top, docs, dossier):
                info = candidate["retrieval_metadata"]
                hit = by_row[(info["sheet_id"], info["excel_row_num"])]
                if "header" in hit and not _has_field(info, hit["header"]):
                    # Una columna vacía en esta fila no sustenta la bonificación.
                    if hit["row_cosine"] < MIN_COSINE:
                        continue
                    hit = {**hit, "score": hit["row_cosine"]}
                    del hit["header_cosine"]
                yield candidate, hit


def _has_field(info, field):
    return info["sheet_name"].strip()[:300] == field or any(
        column.strip()[:300] == field and value is not None and str(value).strip()
        for column, value in info["row_data"].items()
    )


def _materialize(
    engine, master, hits, *, scope, lanes, case_id, input_sha, dossier, reference_date
):
    # Segunda comprobación contra el catálogo vivo y la huella de la versión indexada.
    docs = engine._authorize_doc_ids(
        master,
        {h["doc_id"] for h in hits},
        allowed_collections=scope,
        case_id=case_id,
        input_sha=input_sha,
    )
    groups = defaultdict(list)
    for hit in hits:
        meta = docs.get(hit["doc_id"])
        if not meta or meta["sha256"] != hit["sha256"] or hit["lane"] not in lanes:
            continue
        if meta["lane"] != hit["lane"] and not (
            meta["lane"] == "normative" and hit["lane"] == "documental"
        ):
            continue
        groups[hit["lane"]].append(hit)
    streams = []
    if groups["documental"] and engine.text_db.is_file():
        streams.append(_blocks(engine, groups["documental"], docs, dossier, case_id))
    if groups["normative"] and engine.norm_db.is_file():
        streams.append(_units(engine, master, groups["normative"], scope, case_id, input_sha))
    if groups["tabular"] and engine.tabular_db.is_file():
        streams.append(_rows(engine, groups["tabular"], docs, dossier))

    selected = {}
    for stream in streams:
        for candidate, hit in stream:
            if (
                candidate["source_id"] != hit["doc_id"]
                or candidate["sha256"] != hit["sha256"]
                or candidate["case_id"] not in (None, case_id)
            ):
                continue
            meta = docs[hit["doc_id"]]
            info = candidate["retrieval_metadata"]
            if dossier and meta["lane"] != "normative":
                # Una semejanza temática no identifica el pedido o contrato pedido.
                match = info.get("contract_match")
                if match != "exact" and not (
                    match == "project_only" and set(dossier.ids) == {"project_code"}
                ):
                    continue
            cutoff = dossier.cutoff if dossier else reference_date
            if cutoff and any(
                date and str(date)[:10] > cutoff
                for date in (meta["doc_date"], info.get("effective_period_start"))
            ):
                continue
            cid = candidate["chunk_id"]
            if cid not in selected or selected[cid]["semantic_score"] < hit["score"]:
                candidate["semantic_score"] = hit["score"]
                if "header_cosine" in hit:
                    info["header_cosine"] = hit["header_cosine"]
                    info["row_cosine"] = hit["row_cosine"]
                selected[cid] = candidate
    return sorted(selected.values(), key=lambda c: (-c["semantic_score"], c["chunk_id"]))


def _balance_tables(semantic):
    """Intercalar filas pertinentes y texto por rango, sin comparar escalas distintas."""
    rows = [c for c in semantic if "header_cosine" in c["retrieval_metadata"]]
    if not rows:
        return semantic
    rows.sort(key=lambda c: -c["retrieval_metadata"]["header_cosine"])
    merged = [c for c in semantic if "header_cosine" not in c["retrieval_metadata"]]
    for pos, row in enumerate(rows):
        merged.insert(3 * pos + 1, row)
    return merged


def _merge(lexical, semantic, *, limit, max_per_doc, deduplicate):
    """RRF por pasaje. Se preservan las reservas de artículos y vínculos contractuales."""
    if not semantic:
        return lexical
    ranked = {c["chunk_id"]: c for c in lexical}
    scores = {cid: 1 / (12 + rank) for rank, cid in enumerate(ranked, 1)}
    locked = {}
    for candidate in lexical:
        info = candidate["retrieval_metadata"]
        if (
            info.get("coverage_priority")
            or info.get("explicit_article")
            or info.get("direct_norm_match")
            or info.get("contract_match") == "exact"
        ):
            locked[candidate["chunk_id"]] = len(locked)
    # Preservar la primera ronda documental y tabular (3 + 2) cuando el
    # plan detectó una tabla. Las nuevas filas compiten en las demás posiciones.
    if any(c["retrieval_metadata"].get("lane") == "tabular" for c in lexical[:5]):
        for candidate in lexical[:5]:
            locked.setdefault(candidate["chunk_id"], len(locked))
    for rank, candidate in enumerate(semantic, 1):
        cid = candidate["chunk_id"]
        scores[cid] = scores.get(cid, 0) + 0.90 / (12 + rank)
        old = ranked.get(cid)
        source = old or candidate
        ranked[cid] = {
            **source,
            "semantic_score": candidate["semantic_score"],
            "retrieval_metadata": {
                **source["retrieval_metadata"],
                **{
                    k: candidate["retrieval_metadata"][k]
                    for k in ("header_cosine", "row_cosine")
                    if k in candidate["retrieval_metadata"]
                },
                "vector_rank": rank,
                "fusion": "hybrid" if old else "vector",
                "rrf_score": round(scores[cid], 7),
            },
        }
    # La fusión no eleva el cupo de una norma salvo que el análisis previo lo haya
    # necesitado para cubrir varios artículos. Conserva los desacuerdos entre fuentes.
    caps = Counter(c["source_id"] for c in lexical)
    counts = Counter()
    seen_quotes = set()
    results = []
    for cid in sorted(ranked, key=lambda key: (locked.get(key, len(locked)), -scores[key])):
        c = ranked[cid]
        did = c["source_id"]
        cap = max_per_doc if max_per_doc is not None else max(3, caps[did])
        if counts[did] >= cap:
            continue
        signature = (did, " ".join(c["quote"].split()))
        if deduplicate and signature in seen_quotes:
            continue
        seen_quotes.add(signature)
        counts[did] += 1
        results.append(c)
        if len(results) >= limit:
            break
    return results


def augment_candidates(
    engine,
    master,
    query,
    lexical,
    *,
    lanes,
    normative_intent,
    tabular_intent,
    allowed_collections,
    case_id,
    input_sha,
    reference_date,
    limit,
    max_per_doc,
    defer_merge=False,
):
    """Mantener íntegra la vía léxica si el índice adicional está ausente o caducó."""
    if not engine.use_vectors:
        return lexical, {"status": "disabled"}
    if not query.strip():
        return lexical, {"status": "skipped"}
    try:
        index = engine.vector_search
        if index is None:
            from .corpus_vectors import CorpusVectorSearch

            # Los mapas y pesos son compartidos. Los diagnósticos son por consulta.
            index = CorpusVectorSearch(
                engine.corpus_dir, cache_dir=engine.vector_cache_dir,
                parallel=engine.parallel_vectors,
            )
        if not index.available:
            return lexical, {"status": "unavailable", **index.diagnostics}
        dossier = DossierQuery.from_query(query, reference_date)
        # Para un contrato concreto, una norma de materia semejante no acredita
        # hechos del contrato. Solo buscar normas si la petición también las pide.
        allow_norms = not dossier or normative_intent
        if not allow_norms:
            lanes = tuple(lane for lane in lanes if lane != "normative")
        allowed = engine._vector_ids(
            master,
            allowed_collections,
            case_id,
            input_sha,
            lanes,
            allow_norms=allow_norms,
        )
        if not allowed:
            return lexical, {"status": "empty_scope"}
        raw = index.search(query, allowed_ids=allowed, lanes=lanes, limit=32)
        valid = [
            hit
            for hit in raw
            if hit["doc_id"] in allowed
            and hit["lane"] in lanes
            and math.isfinite(hit["score"])
            and hit["score"] >= MIN_COSINE
        ]
        semantic = _materialize(
            engine,
            master,
            valid,
            scope=allowed_collections,
            lanes=lanes,
            case_id=case_id,
            input_sha=input_sha,
            dossier=dossier,
            reference_date=reference_date,
        )
        diagnostics = dict(index.diagnostics)
        if normative_intent and not dossier and engine.dynamic_caps and "normative" in lanes:
            from .norm_topics import topics

            concepts = topics(query)
            if concepts:
                # Los bloques de normas sin estructurar se vectorizan como texto.
                # Acotar la segunda consulta al subconjunto normativo autorizado.
                permitted = allowed & _allowed_ids(
                    master, allowed_collections, case_id, input_sha, ("normative",),
                    allow_norms=True,
                )
                norm_lanes = tuple(lane for lane in lanes if lane != "tabular")
                if permitted:
                    extra = index.search(
                        query + " " + " ".join(t.label for t in concepts),
                        allowed_ids=permitted, lanes=norm_lanes, limit=24,
                    )
                    verified = _materialize(
                        engine, master,
                        [h for h in extra if h["doc_id"] in permitted and h["lane"] in norm_lanes
                         and math.isfinite(h["score"]) and h["score"] >= MIN_COSINE],
                        scope=allowed_collections, lanes=norm_lanes, case_id=case_id,
                        input_sha=input_sha, dossier=None, reference_date=reference_date,
                    )
                    known = {c["chunk_id"] for c in semantic}
                    additional = [c for c in verified if c["chunk_id"] not in known][:8]
                    for pos, item in enumerate(additional):
                        semantic.insert(2 * pos + 1, item)
                    diagnostics["topic_hits"] = len(additional)
                    diagnostics["ms"] = round(
                        diagnostics.get("ms", 0) + index.diagnostics.get("ms", 0), 2
                    )
        if tabular_intent:
            semantic = _balance_tables(semantic)
        summary = {
            "status": "ready", **diagnostics, "min_cosine": MIN_COSINE,
            "verified_hits": len(semantic),
        }
        if defer_merge:
            return semantic, summary
        return merge_deferred(engine, query, lexical, semantic, summary,
                              limit=limit, max_per_doc=max_per_doc)
    except Exception as error:
        return lexical, {"status": "fallback", "error_type": type(error).__name__}


def merge_deferred(engine, query, lexical, semantic, summary, *, limit, max_per_doc):
    if summary.get("status") != "ready":
        return lexical, summary
    try:
        if semantic:
            engine.protect_literal_articles(query, lexical)
        merged = _merge(
            lexical, semantic, limit=limit, max_per_doc=max_per_doc,
            deduplicate=engine.dynamic_caps,
        )
        return merged, {
            **summary,
            "added": sum(c["retrieval_metadata"].get("fusion") == "vector" for c in merged),
        }
    except Exception as error:
        return lexical, {"status": "fallback", "error_type": type(error).__name__}
