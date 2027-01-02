"""Búsqueda de normas, cobertura de artículos y cotejo con páginas originales."""

from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from typing import Any

from .corpus_entities import fold_ascii
from .retrieval_documental import _map_doc_to_fiaga_category
from .retrieval_query import (
    QueryPlan,
    _articles_by_norm,
    _expand_norm_abbreviations,
    _extract_norm_title_refs,
    _extract_requested_articles,
    sanitize_fts_query,
)
from .text_trust import localized_clean_pages


def _normalize_norm_category(raw_category: str | None, title: str, logical_path: str = "") -> str:
    """Traduce `norm_documents.categoria` a la categoría normativa esperada por FIAGA."""
    raw = (raw_category or "").strip().lower()
    if raw in {"national_norm", "norma_nacional"}:
        return "national_norm"
    if raw in {"institutional_norm", "norma_institucional"}:
        return "institutional_norm"
    return _map_doc_to_fiaga_category("normative", "norm", title, logical_path)


def _named_articles(query, titles):
    """Asociar el artículo con el título que lo sigue, sin inferir un número de acto."""
    matches = re.findall(
        r"\bart(?:iculo|\.)\s*(\d{1,4}[a-z]?)\s+del\s+"
        r"(reglamento|estatuto|manual)\s+(?:estudiantil\s+)?de\s+"
        r"(?:la\s+|los\s+|las\s+)?([a-z]{4,})\b",
        fold_ascii(query).lower(),
    )
    for number, kind, topic in dict.fromkeys(matches):
        pattern = re.compile(
            rf"\b{kind}\s+(?:estudiantil\s+)?de\s+(?:la\s+|los\s+|las\s+)?{topic}\b"
        )
        for doc in titles:
            title = re.sub(r"[_+\-./]+", " ", fold_ascii(doc["titulo_original_bd"] or "").lower())
            if pattern.search(title):
                yield doc["doc_id"], number


class NormativeLane:
    """Recupera unidades normativas y completa artículos con bloques documentales autorizados."""

    def _search_normative(
        self,
        master_conn: sqlite3.Connection,
        plan: QueryPlan,
        *,
        allowed_collections: frozenset[str],
        case_id: str | None,
        input_sha: str | None,
    ) -> list[dict[str, Any]]:
        """Recupera artículos estructurados desde `normativa_estructurada.sqlite` (norm_v2)."""
        uri = f"file:{self.norm_db.resolve().as_posix()}?mode=ro"
        norm_conn = sqlite3.connect(uri, uri=True)
        norm_conn.row_factory = sqlite3.Row
        try:
            unit_scores: Counter[str] = Counter()
            doc_scores_norm: Counter[str] = Counter()
            base_queries = list(plan.normative_queries or plan.lexical_queries)[:4]
            requested_articles = _extract_requested_articles([plan.raw_query, *base_queries])
            if self.dynamic_caps:
                requested_articles.update(_extract_requested_articles([plan.raw_query], lists=True))
            abbrev_queries = _expand_norm_abbreviations([plan.raw_query, *base_queries])
            all_queries = [*base_queries, *abbrev_queries[:2]]

            for q_idx, raw_q in enumerate(all_queries):
                for op, boost in (("AND", 2.0), ("OR", 1.0)):
                    fts_expr = sanitize_fts_query(raw_q, operator=op)
                    if not fts_expr:
                        continue
                    try:
                        rows = norm_conn.execute(
                            """
                            SELECT unit_id, doc_id,
                                   bm25(norm_units_fts, 0.0, 0.0, 3.0, 2.5, 1.0, 0.8) AS score
                            FROM norm_units_fts
                            WHERE norm_units_fts MATCH ?
                            ORDER BY score
                            LIMIT 40
                            """,
                            (fts_expr,),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        continue
                    for rank, row in enumerate(rows, 1):
                        delta = (boost / (15.0 + rank)) * (1.15 if q_idx == 0 else 1.0)
                        unit_scores[row["unit_id"]] += delta
                        doc_scores_norm[row["doc_id"]] += delta

            # Busca coincidencias directas por título/archivo en `norm_documents` (cubre nombres
            # sin espacios o abreviados como "AcuerdoSuperior_253", "AS 1 DE 1994", "RR 44946")
            # para priorizar la norma pedida sobre otras normas que solo la citan de paso.
            title_refs = _extract_norm_title_refs([plan.raw_query, *base_queries])
            direct_norm_docs: set[str] = set()
            by_norm = _articles_by_norm(plan.raw_query) if self.dynamic_caps else {}
            exact_articles: dict[str, set[str]] = defaultdict(set)
            by_title = self.dynamic_caps and requested_articles and re.search(
                r"\b(?:reglamento|estatuto|manual)\b", plan.raw_query, re.I
            )
            if title_refs or by_title:
                all_norm_docs = norm_conn.execute(
                    """
                    SELECT doc_id, titulo_original_bd, titulo_completo, numero_norma, anio
                    FROM norm_documents
                    WHERE is_latest = 1 AND catalog_validity != 'superseded'
                    """
                ).fetchall()
                if by_title:
                    for did, number in _named_articles(plan.raw_query, all_norm_docs):
                        if number in requested_articles:
                            doc_scores_norm[did] += 2.4
                            direct_norm_docs.add(did)
                            exact_articles[did].add(number)
                for kind, num, yr in title_refs:
                    num_pat = re.compile(rf"(?<!\d)0*{re.escape(num)}(?!\d)")
                    mod_pat = re.compile(
                        rf"\b(?:modifica\w*|reglament\w*|adicion\w*)\b[^\n]{{0,45}}\b0*{re.escape(num)}\b"
                    )
                    for dr in all_norm_docs:
                        orig_title = dr["titulo_original_bd"] or ""
                        norm_title = re.sub(r"[_+\-./]+", " ", fold_ascii(orig_title).lower())
                        if not num_pat.search(norm_title) and str(dr["numero_norma"] or "") != num:
                            continue
                        if mod_pat.search(norm_title):
                            continue
                        kind_ok = False
                        if kind == "acuerdo_superior":
                            kind_ok = bool(
                                re.search(r"\b(?:acuerdo\s*superior|as|a\s*s)\b", norm_title)
                                or "acuerdosuperior" in norm_title
                            )
                        elif kind == "resolucion_rectoral":
                            kind_ok = bool(
                                re.search(r"\b(?:resolucion\s*rectoral|rr)\b", norm_title)
                            )
                        elif kind == "acuerdo_facultad":
                            kind_ok = "consejo de facultad" in norm_title or "acuerdo" in norm_title
                        elif kind == "ley":
                            kind_ok = bool(re.search(rf"\bley\s+0*{re.escape(num)}\b", norm_title))
                        if not kind_ok:
                            continue
                        yr_match = bool(yr and (yr in norm_title or str(dr["anio"] or "") == yr))
                        yr_bonus = 0.6 if yr_match else 0.0
                        doc_scores_norm[dr["doc_id"]] += 2.4 + yr_bonus
                        direct_norm_docs.add(dr["doc_id"])
                        if not yr or yr_match:
                            exact_articles[dr["doc_id"]].update(by_norm.get((kind, num, yr), ()))

            # Cuando la consulta pide explícitamente un número de artículo (p. ej. "artículo 1"),
            # inyecta las unidades exactas de ese artículo desde los documentos normativos top.
            if requested_articles and doc_scores_norm:
                top_norm_docs = [did for did, _ in doc_scores_norm.most_common(12)]
                for did in direct_norm_docs:
                    if did not in top_norm_docs:
                        top_norm_docs.append(did)
                d_ph = ",".join("?" for _ in top_norm_docs)
                a_list = sorted(requested_articles)
                a_ph = ",".join("?" for _ in a_list)
                for ar in norm_conn.execute(
                    f"""
                    SELECT unit_id, doc_id
                    FROM norm_units
                    WHERE doc_id IN ({d_ph})
                      AND LOWER(TRIM(article_number)) IN ({a_ph})
                    """,
                    [*top_norm_docs, *a_list],
                ):
                    uid, did = ar["unit_id"], ar["doc_id"]
                    base_d = doc_scores_norm[did]
                    boosted = base_d * (2.2 if did in direct_norm_docs else 1.5) + 0.50
                    if boosted > unit_scores[uid]:
                        unit_scores[uid] = boosted

            if not unit_scores:
                return []

            top_uids = [uid for uid, _ in unit_scores.most_common(120)]
            return self._materialize_units(
                norm_conn,
                master_conn,
                top_uids,
                unit_scores,
                direct_norm_docs=direct_norm_docs,
                requested_articles=requested_articles,
                exact_articles=exact_articles,
                allowed_collections=allowed_collections,
                case_id=case_id,
                input_sha=input_sha,
            )
        finally:
            norm_conn.close()

    def _materialize_units(
        self,
        norm_conn,
        master_conn,
        top_uids,
        unit_scores,
        *,
        direct_norm_docs,
        requested_articles,
        exact_articles,
        allowed_collections,
        case_id,
        input_sha,
    ):
        ph = ",".join("?" for _ in top_uids)

        # Recupera las unidades candidatas desde norm_v2 y revalida TODOS los permisos,
        # colección vigente, is_latest, vigencia y restricciones por expediente contra
        # `corpus_master.sqlite` (fuente viva de verdad sin requerir reconstruir norm_v2).
        sql = f"""
            SELECT u.unit_id, u.doc_id, u.article_number, u.article_status,
                   u.article_status_evidence, u.citation_label, u.breadcrumb,
                   u.any_segment_needs_review,
                   d.document_id, d.version, d.sha256,
                   CASE
                       WHEN d.titulo_completo IS NOT NULL
                        AND d.titulo_completo != ''
                        AND d.titulo_completo NOT LIKE '%None%'
                       THEN d.titulo_completo
                       ELSE d.titulo_original_bd
                   END AS title,
                   d.categoria AS category,
                   d.catalog_validity, d.is_latest, d.extraction_status,
                   d.extraction_revision, d.inferred_doc_status, d.norm_role,
                   d.effective_period_start, d.effective_period_end
            FROM norm_units u
            JOIN norm_documents d ON d.doc_id = u.doc_id
            WHERE u.unit_id IN ({ph})
              AND d.is_latest = 1
              AND COALESCE(d.catalog_validity, 'unknown') != 'superseded'
        """
        params: list[Any] = [*top_uids]
        if input_sha:
            sql += " AND d.sha256 != ?"
            params.append(input_sha)

        unit_rows: dict[str, dict[str, Any]] = {}
        for r in norm_conn.execute(sql, params):
            uid = r["unit_id"]
            if uid not in unit_rows:
                unit_rows[uid] = dict(r)
        if not unit_rows:
            return []

        candidate_master_ids = {uinfo["doc_id"] for uinfo in unit_rows.values()}

        authorized_master = self._authorize_doc_ids(
            master_conn,
            candidate_master_ids,
            allowed_collections=allowed_collections,
            case_id=case_id,
            input_sha=input_sha,
        )
        if not authorized_master:
            return []

        clean_pages: set[tuple[str, int]] = set()
        flagged_master = {
            did: auth for did, auth in authorized_master.items() if auth.get("needs_review")
        }
        if flagged_master and getattr(self, "text_db", None) and self.text_db.is_file():
            with closing(self._open_text()) as text_conn:
                clean_pages = localized_clean_pages(text_conn, flagged_master)

        candidates: list[dict[str, Any]] = []
        for uid, uinfo in unit_rows.items():
            auth = authorized_master.get(uinfo["doc_id"])
            if auth is None or uinfo["document_id"] not in (None, "", auth["doc_id"]):
                continue
            if not uinfo.get("sha256") or auth.get("sha256") != uinfo["sha256"]:
                continue
            segs = norm_conn.execute(
                """
                SELECT seq, source_id, page, line_start, line_end, method,
                       needs_review, literal_text
                FROM norm_unit_segments
                WHERE unit_id = ?
                ORDER BY seq
                """,
                (uid,),
            ).fetchall()
            if not segs or any(s["source_id"] != auth["doc_id"] for s in segs):
                continue
            # Conserva solo segmentos contiguos en la primera página para que
            # `page:line_start:line_end` coincida bit a bit con `document_pages`.
            first = segs[0]
            contiguous = [first]
            for seg in segs[1:]:
                if (
                    seg["page"] == first["page"]
                    and int(seg["line_start"]) == int(contiguous[-1]["line_end"]) + 1
                ):
                    contiguous.append(seg)
                else:
                    break
            raw_joined = "".join(s["literal_text"] for s in contiguous)
            literal_quote = "\n".join(raw_joined.splitlines())
            if not literal_quote.strip():
                continue
            l_start = int(contiguous[0]["line_start"])
            l_end = int(contiguous[-1]["line_end"])
            score = float(unit_scores[uid])
            if uinfo["inferred_doc_status"] == "vigente_inferida":
                score *= 1.15
            elif uinfo["inferred_doc_status"] == "derogada_o_sustituida":
                score *= 0.72
            if uinfo["article_status"] == "derogado":
                score *= 0.70

            art_norm = (
                fold_ascii(str(uinfo["article_number"])).lower().strip()
                if uinfo["article_number"] is not None
                else None
            )
            if uinfo["doc_id"] in direct_norm_docs:
                score *= 1.45
            if requested_articles:
                if art_norm and art_norm in requested_articles:
                    score *= 2.1
                elif art_norm is None:
                    score *= 0.45

            method_val = first["method"] if first["method"] in {"native", "ocr"} else "native"
            segment_review = bool(
                uinfo["any_segment_needs_review"]
                or any(s["needs_review"] or s["method"] != method_val for s in contiguous)
            )
            src_id = str(auth["doc_id"])
            page_no = int(first["page"])
            page_clean = (
                (src_id, page_no) in clean_pages
                and method_val == "native"
                and not segment_review
            )
            needs_rev = (
                False
                if page_clean
                else bool(segment_review or first["needs_review"] or auth["needs_review"])
            )
            # Prefiere copias digitales nativas sobre copias OCR cuando existan ambas.
            score *= 0.80 if (method_val == "ocr" or needs_rev) else 1.25

            real_fname = str(auth.get("original_filename") or f"{uinfo['title']}.pdf")
            real_ext = str(auth.get("ext") or ".pdf").lower()
            candidates.append(
                {
                    "id": src_id,
                    "source_id": src_id,
                    "document_id": src_id,
                    "version": int(uinfo["version"] or 1),
                    "sha256": auth["sha256"],
                    "chunk_id": f"{src_id}:{page_no}:{l_start}:{l_end}",
                    "title": uinfo["title"],
                    "filename": real_fname,
                    "category": _normalize_norm_category(uinfo["category"], uinfo["title"]),
                    "collection_id": auth["collection_id"],
                    "case_id": auth.get("case_id"),
                    "validity": auth.get("catalog_validity") or "unknown",
                    "review_status": "pending",
                    "is_latest": bool(auth.get("is_latest")),
                    "extraction_status": (
                        auth.get("extract_status") or uinfo["extraction_status"] or "ready"
                    ),
                    "extraction_revision": uinfo["extraction_revision"] or "norm_v2",
                    "location_kind": "page" if real_ext == ".pdf" else "section",
                    "page": page_no,
                    "line_start": l_start,
                    "line_end": l_end,
                    "quote": literal_quote,
                    "method": method_val,
                    "needs_review": needs_rev,
                    **(
                        {"document_needs_review": True}
                        if bool(auth["needs_review"]) and not needs_rev
                        else {}
                    ),
                    "retrieval_channel": "N_v2",
                    "retrieval_score": round(score, 5),
                    "retrieval_metadata": {
                        "lane": "normative",
                        "unit_id": uid,
                        "direct_norm_match": uinfo["doc_id"] in direct_norm_docs,
                        "explicit_article": art_norm in exact_articles.get(uinfo["doc_id"], ()),
                        "citation_label": uinfo["citation_label"],
                        "breadcrumb": uinfo["breadcrumb"],
                        "article_number": uinfo["article_number"],
                        "article_status": uinfo["article_status"],
                        "article_status_evidence": uinfo["article_status_evidence"],
                        "inferred_doc_status": uinfo["inferred_doc_status"],
                        "norm_role": uinfo["norm_role"],
                        "effective_period_start": uinfo["effective_period_start"],
                        "effective_period_end": uinfo["effective_period_end"],
                    },
                }
            )
        candidates.sort(key=lambda c: (-c["retrieval_score"], c["chunk_id"]))
        return self._verified_unit_quotes(candidates)

    def _verified_unit_quotes(self, candidates):
        """Una clave normativa puede agrupar ediciones. Citar solo la página de la copia exacta."""
        if not candidates or not self.text_db.is_file():
            return []
        checked = []
        pages = {}
        with closing(self._open_text()) as text:
            for candidate in candidates:
                key = (candidate["source_id"], candidate["sha256"], candidate["page"])
                if key not in pages:
                    row = text.execute(
                        """
                        SELECT p.literal_text FROM document_pages p
                        JOIN document_text_meta m ON m.doc_id=p.doc_id
                        WHERE p.doc_id=? AND m.sha256=? AND p.page_no=?
                        """,
                        key,
                    ).fetchone()
                    pages[key] = row["literal_text"].splitlines() if row else []
                lines = pages[key]
                start, end = candidate["line_start"], candidate["line_end"]
                if (
                    1 <= start <= end <= len(lines)
                    and "\n".join(lines[start - 1 : end]) == candidate["quote"]
                ):
                    checked.append(candidate)
        return checked

    def _literal_norm_blocks(self, master, query, structured, scope, case_id, input_sha):
        """Buscar encabezados en copias autorizadas que carecen de unidades estructuradas."""
        wanted = _articles_by_norm(query)
        if not wanted:
            return []
        # Si ya hay una unidad validada de la misma copia y número, conservarla.
        covered = {
            (c["source_id"], str(c["retrieval_metadata"].get("article_number")))
            for c in structured
            if c["retrieval_metadata"].get("explicit_article")
        }
        matches = {}
        for did, title, year in master.execute(
            """SELECT doc_id,title,year FROM documents WHERE lane='normative'
               AND case_id IS NULL AND sensitivity!='restricted_pii' AND is_latest=1
               AND extract_status IN ('ready','partial') ORDER BY doc_id"""
        ):
            title = re.sub(r"[_+./-]+", " ", title or "").strip()
            refs = _extract_norm_title_refs([title])
            if len(refs) != 1 or re.search(r"\b(modifica|adiciona|reglamenta)\w*", title, re.I):
                continue
            kind, number, edition = refs[0]
            years = set(re.findall(r"\b(?:19|20)\d{2}\b", title))
            if edition or year:
                years.add(str(edition or year))
            for key, articles in wanted.items():
                k, num, y = key
                if kind != k or number.lstrip("0") != num.lstrip("0") or (y and years != {y}):
                    continue
                for article in sorted(articles):
                    if (did, article) not in covered:
                        matches.setdefault(did, {})[article] = key
        if not matches:
            return []
        authorized = self._authorize_doc_ids(
            master,
            set(matches),
            allowed_collections=scope,
            case_id=case_id,
            input_sha=input_sha,
        )
        blocks = {}
        seen = set()
        with closing(self._open_text()) as text:
            for did in sorted(authorized):
                for bid, body in text.execute(
                    """SELECT block_id,clean_text FROM document_blocks
                       WHERE doc_id=? AND clean_text LIKE '%art%' ORDER BY seq""",
                    (did,),
                ):
                    headings = _extract_requested_articles(
                        line
                        for line in body.splitlines()
                        if re.match(r"^\s*art(?:[ií]culo\b|\.)", line, re.I)
                    )
                    for article in sorted(headings & matches[did].keys()):
                        key = matches[did][article], article
                        if key in seen or len(blocks) >= 24:
                            continue
                        blocks[bid] = article
                        seen.add(key)
            if not blocks:
                return []
            candidates = self._materialize_blocks(
                text,
                list(blocks),
                authorized,
                dict.fromkeys(blocks, 4.0),
                None,
                case_id,
            )
        self.protect_literal_articles(query, candidates)
        result = []
        for c in candidates:
            meta = c["retrieval_metadata"]
            if not meta.get("explicit_article"):
                continue
            numbers = _extract_requested_articles(
                line
                for line in c["quote"].splitlines()
                if re.match(r"^\s*art(?:[ií]culo\b|\.)", line, re.I)
            )
            matched = numbers & matches[c["source_id"]].keys()
            if not matched:
                continue
            meta["article_number"] = min(matched)
            meta["direct_norm_match"] = True
            result.append(c)
        return result

    @staticmethod
    def protect_literal_articles(query, candidates):
        """Protege artículos explícitos en PDF aunque la norma no tenga índice estructurado."""
        requested = _articles_by_norm(query)
        if not requested:
            return
        for candidate in candidates:
            info = candidate["retrieval_metadata"]
            if info.get("lane") != "normative" or info.get("unit_id"):
                continue
            title = re.sub(r"[_+./-]+", " ", candidate.get("title") or "").strip()
            refs = _extract_norm_title_refs([title])
            if len(refs) != 1 or re.search(r"\b(modifica|adiciona|reglamenta)\w*", title, re.I):
                continue
            kind, number, edition = refs[0]
            years = set(re.findall(r"\b(?:19|20)\d{2}\b", title))
            if edition or info.get("year"):
                years.add(str(edition or info["year"]))
            headings = _extract_requested_articles(
                line
                for line in candidate["quote"].splitlines()
                if re.match(r"^\s*art(?:[ií]culo\b|\.)", line, re.I)
            )
            for (asked_kind, asked_number, year), articles in requested.items():
                if (
                    kind == asked_kind
                    and number.lstrip("0") == asked_number.lstrip("0")
                    and (not year or years == {year})
                    and headings & articles
                ):
                    info["explicit_article"] = True
                    info["coverage_priority"] = True
                    break
