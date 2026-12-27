"""Reservar al lector los bloques complementarios de un acta ya localizada."""

from collections import Counter
from contextlib import closing

from .act_evidence import kind
from .field_routing import flat
from .retrieval_local import _identifiers, _secop_ids
from .source_validity import extract_date_intervals


def _date_keys(text, cutoff):
    return {
        start.isoformat() for start, end, _ in extract_date_intervals(text)
        if start == end and (not cutoff or start.isoformat() <= cutoff)
    }


def _date_field(quote, target, cutoff):
    """La fecha del encabezado no sustituye la de un campo del acta."""
    lines = quote.splitlines()
    for i, line in enumerate(lines):
        if kind(line) == target:
            field = " ".join(lines[max(0, i - 1):i + 1])
            if "fecha" in flat(field).split() and len(keys := _date_keys(field, cutoff)) == 1:
                return keys
    return set()


def _original_blocks(engine, master, candidates, scope, case_id, input_sha, dossier, project):
    selected = {}
    for row in candidates:
        meta = row["retrieval_metadata"]
        if (meta.get("contract_match") == "project_only"
                and meta.get("doc_family") in {"act", "contract_record"}
                and not any(meta.get(k) for k in (
                    "review_only", "identity_conflict", "partial_extract", "mention_only"))
                and not row.get("needs_review") and not row.get("origin_case_id")):
            selected[row["source_id"]] = row["sha256"]
    if not selected or len(selected) > 8:
        return []
    docs = engine._authorize_doc_ids(
        master, set(selected), allowed_collections=scope, case_id=case_id, input_sha=input_sha
    )
    authorized = {}
    with closing(engine._open_text()) as db:
        blocks = []
        for did, doc in docs.items():
            if (doc["sha256"] != selected[did] or doc.get("case_id") or doc.get("needs_review")
                    or doc["lane"] != "documental" or doc["extract_status"] != "ready"
                    or doc["doc_family"] not in {"act", "contract_record"}):
                continue
            title = " ".join(doc.get(k) or "" for k in (
                "original_filename", "title", "logical_path"))
            ids = _identifiers(title)
            refs = ids.get("secop_id", set())
            if ids.get("project_code") != project or len(refs) != 1:
                continue
            rows = db.execute(
                """SELECT b.block_id, p.literal_text FROM document_blocks b
                   JOIN document_pages p ON p.doc_id=b.doc_id AND p.page_no=b.page_no
                   JOIN document_text_meta m ON m.doc_id=b.doc_id
                   WHERE b.doc_id=? AND b.page_no=1 AND m.sha256=? AND p.method='native'
                   AND p.needs_review=0 ORDER BY b.seq LIMIT 12""", (did, doc["sha256"]),
            ).fetchall()
            if not rows:
                continue
            page = rows[0][1]
            if (_secop_ids(page) != refs
                    or _identifiers(page).get("project_code", project) != project
                    or not dossier.inspect(doc, page, date_context=page)):
                continue
            authorized[did] = doc
            blocks.extend(r[0] for r in rows)
        if not blocks:
            return []
        return engine._materialize_blocks(
            db, blocks, authorized, dict.fromkeys(blocks, 5.0), dossier, case_id,
        )


def _group(rows, target, cutoff):
    headers = [r for r in rows if r["line_start"] == 1
               and r["retrieval_metadata"].get("doc_family") == "act"
               and kind(r["quote"][:520]) == target and _secop_ids(r["quote"])]
    if len(headers) != 1:
        return []
    header = headers[0]
    dates = [(r, keys) for r in rows if r["source_id"] == header["source_id"]
             and r["line_start"] > 1 and (keys := _date_field(r["quote"], target, cutoff))]
    if len(dates) != 1:
        return []
    detail, keys = dates[0]
    # Una mención en otro original solo aporta contexto al lector. No identifica el
    # instrumento ni reemplaza las líneas de la fecha en el propio documento.
    context = [r for r in rows if r["retrieval_metadata"].get("doc_family") == "contract_record"
               and r["sha256"] != header["sha256"] and kind(r["quote"]) == target
               and _secop_ids(r["quote"]) == _secop_ids(header["quote"])
               and keys.intersection(_date_keys(r["quote"], cutoff))]
    return [header, detail, *(context if len(context) == 1 else [])]


def reserve_act_passages(engine, master, query, dossier, fused, scope, case_id, input_sha,
                         limit, max_per_doc):
    """Conservar las reservas y los topes del lector sin promover project_only a exact."""
    target = kind(query)
    project = dossier.ids.get("project_code")
    if (not target or "fecha" not in flat(query).split() or not project or len(project) != 1
            or len(dossier.ids) != 1 or _identifiers(query).get("project_code") != project
            or limit < 4 or (max_per_doc is not None and max_per_doc < 2)):
        return fused
    rows = _original_blocks(engine, master, fused, scope, case_id, input_sha, dossier, project)
    group = _group(rows, target, dossier.cutoff)
    if not group:
        return fused
    protected = [r for r in fused if any(r["retrieval_metadata"].get(k) for k in
                 ("coverage_priority", "identity_conflict", "contradiction"))]
    seen = {r["chunk_id"] for r in protected}
    counts = Counter(r["source_id"] for r in protected)
    cap = max_per_doc or 3
    for row in group:
        if row["chunk_id"] in seen:
            continue
        if len(protected) >= min(limit, 30) or counts[row["source_id"]] >= cap:
            return fused
        row["retrieval_metadata"]["coverage_priority"] = True
        protected.append(row)
        seen.add(row["chunk_id"])
        counts[row["source_id"]] += 1
    for row in fused:
        if row["chunk_id"] not in seen and counts[row["source_id"]] < cap:
            protected.append(row)
            counts[row["source_id"]] += 1
    return protected[:max(30, limit)]
