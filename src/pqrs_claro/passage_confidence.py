"""Confianza de lectura por fragmento. Nunca sustituye la revisión del expediente."""

import hashlib
import json
import sqlite3
from contextlib import ExitStack, closing

from .corpus_master import open_corpus_master
from .evidence_windows import load_pages, public_alias
from .ocr_text import has_ocr_text

_NORMS = {"institutional_norm", "national_norm"}
_FLAGS = ("identity_conflict", "review_only", "partial_extract", "row_example",
          "mention_only", "locator_only", "is_external_case_antecedent", "origin_case_id")


def _localized_warning(master, text, doc):
    """La página nativa limpia se trata aparte solo si el inventario está completo."""
    key = (doc["doc_id"], doc["sha256"], doc["extractor_version"])
    record = master.execute(
        """SELECT page_count FROM documents WHERE doc_id=? AND sha256=? AND extractor_version=?
           AND needs_review=1 AND error_code IS NULL AND extract_status=?""",
        (*key, doc["extract_status"]),
    ).fetchone()
    if not record or not record[0]:
        return False
    count, first, last, alerts = text.execute(
        """SELECT count(*), min(p.page_no), max(p.page_no), sum(p.needs_review)
           FROM document_pages p JOIN document_text_meta m USING(doc_id)
           WHERE m.doc_id=? AND m.sha256=? AND m.extractor_version=?
             AND m.any_page_needs_review=1 AND m.page_count=?""",
        (*key, record[0]),
    ).fetchone()
    return count == last == record[0] and first == 1 and 0 < alerts < count


def _segments_ok(db, row, unit):
    """Cotejar los segmentos citados de una unidad que puede abarcar varias páginas."""
    if unit is None:
        # Una ventana ya no lleva el identificador del artículo original. El cambio
        # de granularidad no puede borrar una alerta dentro de las líneas visibles.
        if db is None:
            return True
        return db.execute(
            """SELECT 1 FROM norm_units u JOIN norm_unit_segments s USING(unit_id)
               JOIN norm_documents d USING(doc_id)
               WHERE u.doc_id=? AND d.sha256=? AND d.version=? AND s.page=?
                 AND s.line_end>=? AND s.line_start<=?
                 AND (s.needs_review=1 OR s.method!='native' OR s.source_id!=u.doc_id)
               LIMIT 1""",
            (row["source_id"], row["sha256"], row["version"], row["page"],
             row["line_start"], row["line_end"]),
        ).fetchone() is None
    if db is None:
        return False
    expected = row["line_start"]
    end = row["line_end"]
    texts = []
    for start, stop, method, review, text in db.execute(
        """SELECT s.line_start, s.line_end, s.method, s.needs_review, s.literal_text
           FROM norm_unit_segments s JOIN norm_units u USING(unit_id)
           JOIN norm_documents d USING(doc_id)
           WHERE s.unit_id=? AND s.source_id=? AND u.doc_id=? AND s.page=?
             AND s.line_end>=? AND s.line_start<=? AND d.version=? AND d.sha256=?
             AND d.extraction_revision=? AND d.is_latest=1 AND d.extraction_status=?
             AND COALESCE(d.catalog_validity,'unknown')!='superseded'
           ORDER BY s.seq""",
        (unit, row["source_id"], row["document_id"], row["page"], expected, end,
         row["version"], row["sha256"], row["extraction_revision"], row["extraction_status"]),
    ):
        if start != expected or stop < start or review or method != "native":
            return False
        texts.append(text)
        expected = stop + 1
    return expected == end + 1 and "\n".join("".join(texts).splitlines()) == row["quote"]


def _confidence(row, doc, page, norms, public, localized):
    meta = row.get("retrieval_metadata") or {}
    start, end = row.get("line_start"), row.get("line_end")
    quote = row.get("quote") or ""
    lines = page.get("literal_text", "").splitlines()
    unit = meta.get("unit_id")
    literal = (
        type(start) is int and type(end) is int and 1 <= start <= end <= len(lines)
        and row.get("chunk_id") == f"{doc['doc_id']}:{row['page']}:{start}:{end}"
        and "\n".join(lines[start - 1:end]) == quote and has_ocr_text(quote)
    )
    document_review = bool(doc["needs_review"] or page.get("any_page_needs_review"))
    page_review = bool(page.get("needs_review", True))
    extraction_risk = (
        not literal or "\ufffd" in quote or "\x00" in quote
        or page.get("method") != "native" or row.get("method") != "native"
        or page.get("char_count") != len(page.get("literal_text", ""))
        or page.get("line_count") != len(lines)
        or row.get("extraction_status") != doc["extract_status"]
        or doc["extract_status"] not in {"ready", "partial"}
        or (doc["extract_status"] == "partial" and not localized)
        or not page.get("extractor_version")
        or page["extractor_version"] != doc["extractor_version"]
        or page.get("sha256") != doc["sha256"] or meta.get("partial_extract") is True
        or not row.get("extraction_revision")
        or (not unit and row["extraction_revision"] != doc["extractor_version"])
    )
    # Una alerta de origen desconocido no se atribuye a otra página por descarte.
    fragment_review = (
        any(meta.get(k) or row.get(k) for k in _FLAGS)
        or row.get("review_status") == "rejected"
        or row.get("needs_review") is not (document_review or page_review)
        or bool(doc["needs_review"]) != bool(page.get("any_page_needs_review"))
        or (document_review and not page_review and not localized)
        or (not extraction_risk and not page_review and not _segments_ok(norms, row, unit))
    )
    if page_review:
        status = "page_review"
    elif extraction_risk:
        status = "extraction_risk"
    elif fragment_review:
        status = "fragment_review"
    elif document_review:
        status = "document_review_only"
    else:
        status = "clean"
    return dict(status=status, public_norm=public, document_review=document_review,
                document_partial=doc["extract_status"] == "partial",
                other_page_review=localized and not page_review,
                page_review=page_review, fragment_review=fragment_review,
                extraction_risk=extraction_risk, literal=literal)


def _fingerprint(row, proof):
    """Invalidar el diagnóstico si cambian la cita, la edición o sus controles."""
    meta = row.get("retrieval_metadata") or {}
    fields = ("source_id", "document_id", "version", "sha256", "chunk_id", "page", "line_start",
              "line_end", "quote", "title", "category", "collection_id", "case_id", "is_latest",
              "validity", "extraction_revision", "extraction_status", "method", "needs_review",
              "review_status", "retrieval_channel")
    values = [row.get(k) for k in fields] + [meta.get("unit_id")]
    values.extend((k, proof[k]) for k in sorted(proof) if k != "fingerprint")
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def diagnostic_eligible(row):
    """Solo para el ensayo público, tras reautorizar. No aprueba un soporte de producción."""
    meta = row.get("retrieval_metadata") or {}
    proof = meta.get("passage_confidence") or {}
    return (
        proof.get("public_norm") is True and row.get("category") in _NORMS
        and not row.get("case_id") and not any(meta.get(k) or row.get(k) for k in _FLAGS)
        and proof.get("literal") is True
        and proof.get("status") in {"clean", "document_review_only"}
        and all(proof.get(k) is False
                for k in ("page_review", "fragment_review", "extraction_risk"))
        and proof.get("fingerprint") == _fingerprint(row, proof)
    )


def assess_passages(retriever, rows, *, case_id, allowed_collection_ids, input_sha):
    """Volver a leer las páginas del corpus sin promover indicios a soportes."""
    rows = list(rows)
    selected = [r for r in rows if r.get("category") in _NORMS and r.get("source_id")
                and type(r.get("page")) is int and r["page"] > 0]
    if not selected:
        return [r for r in rows if r.get("category") not in _NORMS]
    docs, pages = load_pages(retriever, selected, case_id=case_id,
                             allowed_collection_ids=allowed_collection_ids, input_sha=input_sha)
    with ExitStack() as stack:
        master = stack.enter_context(closing(
            open_corpus_master(retriever.master_db, readonly=True)
        ))
        public = {sid: public_alias(master, doc) for sid, doc in docs.items()}
        localized = set()
        if any(not p["needs_review"] and docs[sid]["needs_review"]
               for (sid, _), p in pages.items()):
            text = stack.enter_context(closing(retriever._open_text()))
            localized = {sid for sid in {s for (s, _), p in pages.items()
                                         if not p["needs_review"] and docs[s]["needs_review"]}
                         if _localized_warning(master, text, docs[sid])}
        norms = None
        if retriever.norm_db.is_file():
            uri = retriever.norm_db.resolve().as_uri() + "?mode=ro"
            norms = stack.enter_context(closing(sqlite3.connect(uri, uri=True)))
        result = []
        for row in rows:
            if row.get("category") not in _NORMS:
                result.append(row)
                continue
            sid = row.get("source_id")
            doc = docs.get(sid)
            if (not doc or sid != row.get("document_id") or row.get("sha256") != doc["sha256"]
                    or doc["collection_id"] != row.get("collection_id")
                    or row.get("case_id") != doc["case_id"] or row.get("is_latest") is not True
                    or row.get("validity") != doc["catalog_validity"]
                    or type(row.get("version")) is not int or row["version"] < 1
                    or (row["version"] != 1
                        and not (row.get("retrieval_metadata") or {}).get("unit_id"))
                    or type(row.get("page")) is not int or row["page"] <= 0):
                continue
            page = pages.get((sid, row["page"]), {})
            proof = _confidence(row, doc, page, norms, public[sid], sid in localized)
            proof["fingerprint"] = _fingerprint(row, proof)
            meta = {**(row.get("retrieval_metadata") or {}), "passage_confidence": proof}
            result.append({**row, "retrieval_metadata": meta})
        return result
