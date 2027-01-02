"""Confianza de lectura por fragmento. Nunca sustituye la revisión del expediente."""

import hashlib
import json
import sqlite3
from contextlib import ExitStack, closing

from .corpus_master import open_corpus_master
from .evidence_windows import load_pages, public_alias
from .ocr_text import has_ocr_text
from .text_trust import visual_range_matches

_NORMS = {"institutional_norm", "national_norm"}
_FLAGS = ("identity_conflict", "review_only", "partial_extract", "row_example",
          "mention_only", "locator_only", "is_external_case_antecedent", "origin_case_id")


def _warning_scope(master, text, doc):
    """La página nativa limpia se trata aparte solo si el inventario está completo."""
    key = (doc["doc_id"], doc["sha256"], doc["extractor_version"])
    record = master.execute(
        """SELECT page_count FROM documents WHERE doc_id=? AND sha256=? AND extractor_version=?
           AND needs_review=1 AND error_code IS NULL AND extract_status=?""",
        (*key, doc["extract_status"]),
    ).fetchone()
    if not record or not record[0]:
        return "unresolved"
    count, first, last, alerts = text.execute(
        """SELECT count(*), min(p.page_no), max(p.page_no), sum(p.needs_review)
           FROM document_pages p JOIN document_text_meta m USING(doc_id)
           WHERE m.doc_id=? AND m.sha256=? AND m.extractor_version=?
             AND m.any_page_needs_review=1 AND m.page_count=?""",
        (*key, record[0]),
    ).fetchone()
    if count != last or count != record[0] or first != 1 or not alerts:
        return "unresolved"
    return "some_pages" if 0 < alerts < count else "all_pages"


def _window_warnings(db, row):
    """Una ventana no puede borrar la alerta de un segmento al perder el ID de unidad."""
    if db is None:
        return []
    start, end = row["line_start"], row["line_end"]
    return [(max(start, a), min(end, b)) for a, b in db.execute(
        """SELECT DISTINCT s.line_start, s.line_end
           FROM norm_units u JOIN norm_unit_segments s USING(unit_id)
           JOIN norm_documents d USING(doc_id)
           WHERE u.doc_id=? AND d.sha256=? AND d.version=? AND s.page=?
             AND s.line_end>=? AND s.line_start<=?
             AND (s.needs_review=1 OR s.method!='native' OR s.source_id!=u.doc_id)
           ORDER BY s.line_start, s.line_end""",
        (row["source_id"], row["sha256"], row["version"], row["page"], start, end),
    )]


def _unit_ok(db, row, unit, *, visual=False):
    """Cotejar los segmentos citados de una unidad que puede abarcar varias páginas."""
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
        if (start != expected or stop < start or method != row.get("method")
                or (not visual and (review or method != "native"))):
            return False
        texts.append(text)
        expected = stop + 1
    return expected == end + 1 and "\n".join("".join(texts).splitlines()) == row["quote"]


def _visual_scope(norms, row, page):
    """Vision coteja el texto. Nunca resuelve discrepancias de identidad o vigencia."""
    meta = row.get("retrieval_metadata") or {}
    unit = meta.get("unit_id")
    if (row.get("method") != page.get("method") or row.get("method") not in {"ocr", "native"}
            or row.get("extraction_status") not in {"ready", "partial"}
            or meta.get("partial_extract")
            or not row.get("extraction_revision")
            or row.get("validity") in {"repealed", "superseded"}
            or meta.get("catalog_validity") in {"repealed", "superseded"}
            or meta.get("article_status") == "derogado"
            or meta.get("inferred_doc_status") == "derogada_o_sustituida"):
        return False
    if norms is None:
        return not unit
    edition = norms.execute(
        """SELECT version, sha256, extraction_revision, extraction_status, is_latest,
                  catalog_validity, inferred_doc_status FROM norm_documents WHERE doc_id=?""",
        (row["source_id"],),
    ).fetchone()
    if not edition:
        return not unit
    if (edition[:5] != (row["version"], row["sha256"], row["extraction_revision"],
                        row["extraction_status"], 1)
            or edition[5] in {"repealed", "superseded"}
            or edition[6] == "derogada_o_sustituida"):
        return False
    # La alerta OCR de los segmentos es precisamente lo que se va a cotejar.
    # Una unidad citada debe pertenecer a estas líneas y a esta edición.
    for source, method, status in norms.execute(
        """SELECT s.source_id, s.method, u.article_status
           FROM norm_units u JOIN norm_unit_segments s USING(unit_id)
           WHERE u.doc_id=? AND s.page=? AND s.line_end>=? AND s.line_start<=?""",
        (row["source_id"], row["page"], row["line_start"], row["line_end"]),
    ):
        if source != row["source_id"] or method != row["method"] or status == "derogado":
            return False
    return not unit or _unit_ok(norms, row, unit, visual=True)


def _confidence(row, doc, page, norms, public, scope):
    localized = scope == "some_pages"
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
    # Cada motivo se liga a la huella del pasaje. Los intervalos son absolutos y
    # se limitan a lo observado, sin afirmar que el resto de la página esté libre.
    reasons, ranges = [], []

    def alert(reason, first=start, last=end):
        if reason not in reasons:
            reasons.append(reason)
        if type(first) is int and type(last) is int and 1 <= first <= last <= len(lines):
            ranges.append(dict(reason=reason, line_start=first, line_end=last))

    if not literal:
        alert("literal_mismatch")
    if "\ufffd" in quote or "\x00" in quote:
        alert("damaged_text")
    if page.get("method") != "native" or row.get("method") != "native":
        alert("non_native_text")
    if (page.get("char_count") != len(page.get("literal_text", ""))
            or page.get("line_count") != len(lines)):
        alert("invalid_page_counts")
    if (row.get("extraction_status") != doc["extract_status"]
            or not page.get("extractor_version")
            or page["extractor_version"] != doc["extractor_version"]
            or page.get("sha256") != doc["sha256"] or not row.get("extraction_revision")
            or (not unit and row["extraction_revision"] != doc["extractor_version"])):
        alert("edition_mismatch")
    if (doc["extract_status"] not in {"ready", "partial"}
            or (doc["extract_status"] == "partial" and not localized)
            or meta.get("partial_extract")):
        alert("incomplete_extraction")
    extraction_risk = bool(reasons)
    if page_review:
        if page.get("method") == "native":
            alert("native_page_review")
        elif page.get("method") == "ocr":
            alert("ocr_page_review")
        else:
            alert("unverified_page")

    # Una alerta de origen desconocido no se atribuye a otra página por descarte.
    before = len(reasons)
    if any(meta.get(k) or row.get(k) for k in _FLAGS) or row.get("review_status") == "rejected":
        alert("restricted_fragment")
    expected_review = document_review or page_review
    page_clean_localized = (
        localized and not page_review and not extraction_risk
        and page.get("method") == "native" and row.get("method") == "native"
    )
    review_mismatch = (
        type(row.get("needs_review")) is not bool
        if page_clean_localized
        else row.get("needs_review") is not expected_review
    )
    if (review_mismatch
            or bool(doc["needs_review"]) != bool(page.get("any_page_needs_review"))
            or (document_review and not page_review and not localized)):
        alert("unresolved_review")
    if not extraction_risk and not page_review:
        if unit is None:
            for first, last in _window_warnings(norms, row):
                alert("segment_review", first, last)
        elif not _unit_ok(norms, row, unit):
            alert("unverified_unit")
    fragment_review = len(reasons) > before
    if "restricted_fragment" in reasons:
        action = "check_restrictions"
    elif "edition_mismatch" in reasons or "literal_mismatch" in reasons:
        action = "refresh_source"
    elif "invalid_page_counts" in reasons or "damaged_text" in reasons:
        action = "reextract"
    elif "non_native_text" in reasons:
        action = "verify_ocr"
    elif page_review or extraction_risk or "unresolved_review" in reasons:
        action = "compare_original"
    elif fragment_review:
        action = "check_segment"
    else:
        action = "none"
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
                extraction_risk=extraction_risk, literal=literal, review_scope=scope,
                review_reasons=reasons, review_ranges=ranges, review_action=action)


def _restore_anchor(row, proof, doc, page, norms, scope):
    """Deshacer solo una ampliación que invadió un segmento externo dudoso."""
    meta = row.get("retrieval_metadata") or {}
    anchor = meta.get("window_anchor")
    if (meta.get("window_kind") != "same_page" or not isinstance(anchor, str)
            or meta.get("unit_id") is not None or meta.get("explicit_article")
            or row.get("needs_review") or row.get("version") != 1
            or row.get("validity") in {"superseded", "repealed"}):
        return row, proof
    parts = anchor.rsplit(":", 2)
    if (len(parts) != 3 or parts[0] != f"{row['source_id']}:{row['page']}"
            or not all(0 < len(v) <= 6 and v.isdecimal() for v in parts[1:])):
        return row, proof
    start, end = map(int, parts[1:])
    if (not row["line_start"] <= start <= end <= row["line_end"]
            or any(r["line_start"] <= end and r["line_end"] >= start
                   for r in proof["review_ranges"])):
        return row, proof
    # Un identificador en los metadatos no acredita por sí solo el rango inicial.
    # Admitir solo una unidad completa e inequívoca en el mismo índice autorizado.
    units = norms.execute(
        """SELECT u.unit_id FROM norm_units u JOIN norm_unit_segments s USING(unit_id)
           JOIN norm_documents d USING(doc_id)
           WHERE u.doc_id=? AND s.page=? AND s.line_start=? AND s.line_end=?
             AND u.is_subchunk=0 AND u.any_segment_needs_review=0
             AND COALESCE(u.article_status,'')!='derogado'
             AND COALESCE(d.inferred_doc_status,'')!='derogada_o_sustituida'
             AND COALESCE(d.catalog_validity,'unknown')=?
             AND (SELECT count(*) FROM norm_unit_segments WHERE unit_id=u.unit_id)=1
           LIMIT 2""",
        (row["source_id"], row["page"], start, end, row["validity"]),
    ).fetchall()
    if len(units) != 1:
        return row, proof
    lines = page["literal_text"].splitlines()
    # Nunca ensamblar trozos ni aceptar una transcripción proporcionada por el cliente.
    original = dict(row, chunk_id=anchor, line_start=start, line_end=end,
                    quote="\n".join(lines[start-1:end]))
    if not _unit_ok(norms, original, units[0][0]):
        return row, proof
    checked = _confidence(original, doc, page, norms, True, scope)
    if checked["status"] != "clean":
        return row, proof
    checked["discarded_window"] = dict(chunk_id=row["chunk_id"],
                                       review_ranges=proof["review_ranges"])
    return original, checked


def _fingerprint(row, proof):
    """Invalidar el diagnóstico si cambian la cita, la edición o sus controles."""
    meta = row.get("retrieval_metadata") or {}
    fields = ("source_id", "document_id", "version", "sha256", "chunk_id", "page", "line_start",
              "line_end", "quote", "title", "category", "collection_id", "case_id", "is_latest",
              "validity", "extraction_revision", "extraction_status", "method", "needs_review",
              "review_status", "retrieval_channel")
    values = [row.get(k) for k in fields] + [meta.get("unit_id")]
    if "visual_scope_ok" in proof:
        values.extend((row.get("location_kind"), meta.get("article_status"),
                       meta.get("inferred_doc_status"), meta.get("catalog_validity")))
    if proof.get("status") == "vision_verified":
        values.extend((row.get("ocr_vision_verified"), row.get("ocr_verification")))
    values.extend((k, proof[k]) for k in sorted(proof) if k != "fingerprint")
    encoded = json.dumps(values, ensure_ascii=False, sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def apply_visual_verdict(row, audit):
    """Resolver solo la alerta de transcripción en esta copia del pasaje."""
    meta = row.get("retrieval_metadata") or {}
    proof = meta.get("passage_confidence")
    result = dict(row, ocr_verification=audit)
    if (not audit.get("verified") or row.get("review_status") == "rejected"
            or row.get("validity") in {"repealed", "superseded"}
            or row.get("is_latest") is False):
        return result
    if not proof:
        # El flujo anterior y los documentos de expediente carecen de ficha pública.
        # Conservan el cotejo institucional sin generar una admisión diagnóstica.
        if "passage_confidence" in meta or any(row.get(k) or meta.get(k) for k in _FLAGS):
            return result
        return dict(result, needs_review=False, ocr_vision_verified=True)
    if (any(row.get(k) or meta.get(k) for k in _FLAGS)
            or row.get("is_latest") is not True
            or proof.get("literal") is not True
            or proof.get("fragment_review") is not False
            or proof.get("fingerprint") != _fingerprint(row, proof)):
        return result
    if proof.get("status") == "document_review_only":
        if (proof.get("page_review") is not False or proof.get("extraction_risk") is not False
                or proof.get("other_page_review") is not True
                or proof.get("review_scope") != "some_pages"
                or proof.get("review_reasons")):
            return result
    else:
        allowed = {"native_page_review"} if row.get("method") == "native" else {
            "non_native_text", "ocr_page_review"
        }
        reasons = set(proof.get("review_reasons") or [])
        partial_ok = (
            proof.get("document_partial") is True
            and not meta.get("partial_extract")
            and reasons == (allowed | {"incomplete_extraction"})
        )
        if (proof.get("status") != "page_review" or proof.get("visual_scope_ok") is not True
                or proof.get("page_review") is not True
                or proof.get("review_scope") not in {"all_pages", "some_pages"}
                or (reasons != allowed and not partial_ok)):
            return result
    verified = dict(result, needs_review=False, ocr_vision_verified=True)
    if (not visual_range_matches(verified)
            or audit.get("quote_sha256") != hashlib.sha256(row["quote"].encode()).hexdigest()):
        return result
    checked = dict(
        proof,
        status=("document_review_only" if proof.get("status") == "document_review_only"
                else "vision_verified"),
        page_review=False, extraction_risk=False,
        review_reasons=[], review_ranges=[], review_action="none",
        original_review=proof,
    )
    checked["fingerprint"] = _fingerprint(verified, checked)
    return {**verified, "retrieval_metadata": {**meta, "passage_confidence": checked}}


def diagnostic_eligible(row):
    """Solo para el ensayo público, tras reautorizar. No aprueba un soporte de producción."""
    meta = row.get("retrieval_metadata") or {}
    proof = meta.get("passage_confidence") or {}
    return (
        proof.get("public_norm") is True and row.get("category") in _NORMS
        and not row.get("case_id") and not any(meta.get(k) or row.get(k) for k in _FLAGS)
        and proof.get("literal") is True
        and (proof.get("status") in {"clean", "document_review_only"}
             or (proof.get("status") == "vision_verified" and visual_range_matches(row)
                 and isinstance(row.get("quote"), str)
                 and row["ocr_verification"].get("quote_sha256")
                 == hashlib.sha256(row["quote"].encode()).hexdigest()))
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
        scopes = {}
        flagged = {sid for sid, _ in pages if docs[sid]["needs_review"]}
        if flagged:
            text = stack.enter_context(closing(retriever._open_text()))
            scopes = {sid: _warning_scope(master, text, docs[sid]) for sid in flagged}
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
            scope = scopes.get(sid, "unresolved" if doc["needs_review"] else "none")
            proof = _confidence(row, doc, page, norms, public[sid], scope)
            if proof["page_review"] and proof["literal"]:
                proof["visual_scope_ok"] = _visual_scope(norms, row, page)
            if proof["review_reasons"] == ["segment_review"] and public[sid]:
                row, proof = _restore_anchor(row, proof, doc, page, norms, scope)
            proof["fingerprint"] = _fingerprint(row, proof)
            meta = {**(row.get("retrieval_metadata") or {}), "passage_confidence": proof}
            result.append({**row, "retrieval_metadata": meta})
        return result
