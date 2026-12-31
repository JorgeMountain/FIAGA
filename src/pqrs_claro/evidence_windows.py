"""Ventanas de texto literal autorizadas para el lector unificado."""

import re
from contextlib import closing

from .corpus_master import open_corpus_master
from .retrieval_query import extract_query_tokens

_PAGE_LIMIT = 4000
_EXTRA_TEXT = 16000
_CATEGORIES = {"institutional_norm", "national_norm"}


def public_alias(master, doc):
    """Comprobar el alias seleccionado. Otra ubicación del mismo PDF no concede acceso."""
    if doc["sensitivity"] != "public_norm" or doc["case_id"]:
        return False
    return master.execute(
        """SELECT 1 FROM document_locations l JOIN collections c USING(collection_id)
           JOIN documents d USING(doc_id)
           WHERE d.doc_id=? AND d.sha256=? AND d.sensitivity='public_norm'
             AND d.is_latest=1 AND d.catalog_validity!='superseded' AND d.case_id IS NULL
             AND l.collection_id=? AND l.logical_path=? AND l.is_active=1
             AND l.sensitivity_override='public_norm'
             AND c.default_sensitivity NOT IN ('restricted_pii','case_private')""",
        (doc["doc_id"], doc["sha256"], doc["collection_id"], doc["logical_path"]),
    ).fetchone() is not None


def load_pages(retriever, rows, *, case_id, allowed_collection_ids, input_sha,
               radius=0, survey=False):
    """Reautorizar antes de leer. El barrido acotado exige un alias público vigente."""
    if survey and not radius:
        raise ValueError("El barrido requiere el control de acceso a páginas vecinas.")
    with closing(open_corpus_master(retriever.master_db, readonly=True)) as master:
        allowed = retriever._resolve_allowed_collections(master, allowed_collection_ids)
        authorized = retriever._authorize_doc_ids(
            master, {r["source_id"] for r in rows}, allowed_collections=allowed,
            case_id=case_id, input_sha=input_sha,
        )
        permitted = {k for k, doc in authorized.items() if not radius or public_alias(master, doc)}
    requested = {(r["source_id"], r["page"] + delta)
                 for r in rows if r["source_id"] in permitted
                 for delta in range(-radius, radius + 1) if r["page"] + delta > 0}
    pages = {}
    if not requested:
        return authorized, pages
    with closing(retriever._open_text()) as db:
        if radius:
            # En normas cortas se puede cotejar el resto del documento. Para textos
            # extensos se conservan únicamente la página del acierto y sus vecinas.
            budget = 256 if survey else 96
            max_pages, max_chars = (128, 500000) if survey else (32, 120000)
            for did in dict.fromkeys(r["source_id"] for r in rows):
                if did not in permitted:
                    continue
                info = db.execute(
                    "SELECT page_count, char_count FROM document_text_meta WHERE doc_id=?",
                    (did,),
                ).fetchone()
                if info and info[0] <= min(budget, max_pages) and info[1] <= max_chars:
                    requested.update((did, n) for n in range(1, info[0] + 1))
                    budget -= info[0]
        for did, number in sorted(requested):
            page = db.execute(
                """SELECT p.doc_id, p.page_no, p.literal_text, p.needs_review, p.method,
                          p.char_count, p.line_count, m.sha256, m.any_page_needs_review,
                          m.extractor_version
                   FROM document_pages p JOIN document_text_meta m ON p.doc_id=m.doc_id
                   WHERE p.doc_id=? AND p.page_no=? AND p.char_count<=64000""",
                (did, number),
            ).fetchone()
            if page:
                pages[did, number] = dict(page)
    return authorized, pages


def _eligible(r):
    meta = r.get("retrieval_metadata") or {}
    return (
        r.get("category") in _CATEGORIES and meta.get("lane") == "normative"
        and not r.get("case_id") and not r.get("origin_case_id")
        and not any(r.get(k) or meta.get(k) for k in (
            "review_only", "partial_extract", "identity_conflict", "row_example",
            "mention_only", "locator_only", "link_source", "is_external_case_antecedent",
        ))
        and not meta.get("window_anchor") and not meta.get("explicit_article")
        and not meta.get("coverage_priority") and meta.get("article_status") != "derogado"
        and meta.get("inferred_doc_status") != "derogada_o_sustituida"
        and r.get("is_latest") is True and r.get("version") == 1
        and r.get("validity") not in {"repealed", "superseded"}
        and r.get("review_status") != "rejected"
        and (r.get("extraction_status") == "ready" or (
            r.get("extraction_status") == "partial" and r.get("needs_review") is True
            and r.get("method") == "native" and not meta.get("unit_id")
        ))
        and r.get("method") in {"native", "ocr"} and r.get("quote")
        and r.get("extraction_revision") and type(r.get("needs_review")) is bool
        and all(type(r.get(k)) is int and r[k] > 0 for k in ("page", "line_start", "line_end"))
    )


def _matches(page, doc):
    return (page and page["sha256"] == doc["sha256"]
            and page["extractor_version"] == doc["extractor_version"]
            and page["char_count"] == len(page["literal_text"])
            and page["line_count"] == len(page["literal_text"].splitlines())
            and page["method"] in {"native", "ocr"} and not page["needs_review"]
            and (doc["extract_status"] == "ready" or (
                doc["extract_status"] == "partial" and page["method"] == "native"
                and doc["needs_review"] and page["any_page_needs_review"]
            ))
            and bool(page["literal_text"].strip())
            and "\ufffd" not in page["literal_text"] and "\x00" not in page["literal_text"])


def _window(lines, start, end):
    """Incluir el ancla íntegra. Nunca cortar una línea ni unir páginas."""
    first, last = start - 1, end
    size = len("\n".join(lines[first:last]))
    if size > _PAGE_LIMIT:
        return None
    while True:
        before = size
        if last < len(lines) and size + 1 + len(lines[last]) <= _PAGE_LIMIT:
            size += 1 + len(lines[last])
            last += 1
        if first and size + 1 + len(lines[first - 1]) <= _PAGE_LIMIT:
            first -= 1
            size += 1 + len(lines[first])
        if size == before:
            break
    return first + 1, last, "\n".join(lines[first:last])


def _candidate(r, doc, page, window):
    start, end, quote = window
    number = page["page_no"]
    # Una página ampliada puede abarcar varios artículos. Su identificador, vigencia
    # particular y epígrafe no se heredan del bloque que llevó hasta ella.
    meta = r["retrieval_metadata"]
    evidence = {k: meta[k] for k in ("lane", "doc_family", "logical_path", "year") if k in meta}
    evidence.update(window_anchor=r["chunk_id"],
                    window_kind="same_page" if number == r["page"] else "other_page")
    return {
        **r, "chunk_id": f"{r['source_id']}:{number}:{start}:{end}",
        "page": number, "line_start": start, "line_end": end, "quote": quote,
        "method": page["method"], "extraction_revision": page["extractor_version"],
        "needs_review": bool(r["needs_review"] or doc["needs_review"]
                             or page["any_page_needs_review"] or page["needs_review"]),
        "retrieval_metadata": evidence,
    }


def _terms(text):
    return {t for t in extract_query_tokens(text) if len(t) >= 4}


def _continues(left, right):
    """Detectar enumeraciones y frases partidas, sin cruzar un encabezado nuevo."""
    first = right.lstrip()
    last = left.rstrip()
    if not first or not last:
        return False
    listing = last.endswith(":") and re.match(r"(?:\d{1,2}|[a-z])[.)]\s|[-•]", first)
    return listing or (last[-1] not in ".!?;" and first[0].islower())


def expand_windows(retriever, query, rows, *, case_id, allowed_collection_ids, input_sha, limit=24):
    """Completar cortes y rescatar páginas pertinentes sin ceder el cupo de otra fuente."""
    original = list(rows)[:max(0, limit)]
    anchors = [r for r in original if _eligible(r)]
    if not anchors:
        return original
    auth, pages = load_pages(retriever, anchors, case_id=case_id,
                             allowed_collection_ids=allowed_collection_ids,
                             input_sha=input_sha, radius=1)
    wanted = _terms(query)
    output, seen, leaders, hits = [], set(), {}, {}
    starts, ends = {}, {}
    budget = _EXTRA_TEXT - _PAGE_LIMIT
    for r in original:
        did, n = r["source_id"], r.get("page")
        candidate = r
        if _eligible(r):
            doc = auth.get(did)
            if not (doc and doc["sha256"] == r["sha256"] and not doc["case_id"]
                    and doc["collection_id"] == r["collection_id"]
                    and doc["doc_id"] == r["document_id"] and doc["is_latest"]
                    and doc["catalog_validity"] == r["validity"]):
                raise ValueError("Cambió la autorización o la versión de la norma.")
            page = pages.get((did, n))
            if (doc["sensitivity"] == "public_norm"
                    and doc["extract_status"] == r["extraction_status"]
                    and r["extraction_revision"] == doc["extractor_version"]
                    and _matches(page, doc) and page["method"] == r["method"]):
                lines = page["literal_text"].splitlines()
                start, end = r["line_start"], r["line_end"]
                if not (1 <= start <= end <= len(lines)
                        and r["chunk_id"] == f"{did}:{n}:{start}:{end}"
                        and "\n".join(lines[start - 1:end]) == r["quote"]):
                    raise ValueError("El fragmento no coincide con el texto autorizado.")
                leaders.setdefault(did, r)
                wider = _window(lines, start, end)
                if wider and len(wider[2]) > len(r["quote"]):
                    view = _candidate(r, doc, page, wider)
                    if view["chunk_id"] in seen or len(wider[2]) - len(r["quote"]) <= budget:
                        candidate = view
                hits.setdefault(did, set()).update(_terms(candidate["quote"]) & wanted)
                if candidate["line_start"] == 1:
                    starts[did, n] = candidate["quote"]
                if candidate["line_end"] == len(lines):
                    ends[did, n] = candidate["quote"]
        if candidate["chunk_id"] not in seen:
            budget -= len(candidate["quote"]) - len(r["quote"])
            seen.add(candidate["chunk_id"])
            output.append(candidate)

    # Si ya se conserva la página, no añadir otra vista de ella. Comparar solo
    # páginas limpias del mismo ejemplar con términos adicionales o texto truncado.
    used = {(r["source_id"], r.get("page")) for r in output}
    budget += _PAGE_LIMIT
    extras = []
    for key, page in pages.items():
        did, n = key
        if did not in leaders or key in used or not _matches(page, auth[did]):
            continue
        terms = _terms(page["literal_text"]) & wanted
        extra = terms - hits[did]
        lines = page["literal_text"].splitlines()
        preceding = ends.get((did, n - 1), "")
        following = starts.get((did, n + 1), "")
        if _terms(preceding) & wanted and _continues(preceding, page["literal_text"]):
            best, continuation = 1, True
        elif _terms(following) & wanted and _continues(page["literal_text"], following):
            best, continuation = len(lines), True
        elif len(terms) >= 2 and extra:
            best = max(range(len(lines)), key=lambda i: len(_terms(lines[i]) & extra)) + 1
            continuation = False
        else:
            continue
        window = _window(lines, best, best)
        if not window or not window[2].strip():
            continue
        extra_hits = _terms(window[2]) & extra
        if not continuation and not extra_hits:
            continue
        extras.append((continuation, len(extra_hits),
                       _candidate(leaders[did], auth[did], page, window)))
    extras.sort(key=lambda e: (-e[0], -e[1], e[2]["chunk_id"]))
    added = set()
    for _, _, candidate in extras:
        did = candidate["source_id"]
        if len(output) >= limit or len(added) >= 4:
            break
        if did in added or len(candidate["quote"]) > budget:
            continue
        # Conservar la página vecina junto al acierto del que procede. Al mezclar
        # apartados se truncaría sistemáticamente si quedara al final de cada lista.
        anchor = leaders[did]
        position = next(i for i, r in enumerate(output)
                        if r["source_id"] == did and r["page"] == anchor["page"])
        output.insert(position + 1, candidate)
        budget -= len(candidate["quote"])
        added.add(did)
    return output
