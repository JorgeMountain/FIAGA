"""Los extractos parciales solo orientan la búsqueda dentro de su colección de origen."""

import sqlite3

from .financial_provenance import COLLECTION, verified_pair

FAMILY = "financial_extract"
ROOT = "finanzas_p4_extractos_v1"


def in_scope(db, item, input_sha=None):
    if item["doc_family"] != FAMILY:
        return True
    excluded = (input_sha or "").lower()
    if (
        item["collection_id"] != COLLECTION
        or not item["needs_review"]
        or item["sha256"] == excluded
    ):
        return False
    try:
        # Comprobar tanto el derivado como el origen conservado en el catálogo. Una
        # segunda procedencia nunca puede hacer reaparecer el escrito de entrada.
        rows = db.execute(
            f"""SELECT f.source_sha!=? AND f.extract_sha=? AND {verified_pair(db)}
               FROM financial_extracts f LEFT JOIN documents o ON o.doc_id=f.source_id
               LEFT JOIN documents d ON d.doc_id=f.doc_id
               WHERE f.doc_id=?""",
            (excluded, item["sha256"], COLLECTION, item["doc_id"]),
        ).fetchall()
    except sqlite3.OperationalError:
        return False
    return bool(rows) and all(allowed for (allowed,) in rows)


def prioritize_details(candidates):
    """Evita llenar las primeras posiciones con títulos sin datos del pago."""
    detailed = []
    locator = None
    for candidate in candidates:
        meta = candidate["retrieval_metadata"]
        if meta.get("doc_family") == FAMILY:
            meta["partial_extract"] = True
            candidate["needs_review"] = True
            if candidate["title"].startswith(("Localizador financiero ·", "Localizador OCR ·")):
                meta["locator_only"] = True
                meta["review_only"] = True
                if locator is None:
                    locator = candidate
                continue
        detailed.append(candidate)
    return detailed + ([locator] if locator else [])


def reference_review(bridge, scope, payload, fingerprint):
    """Pistas internas por número de contrato. Nunca se vuelven citas o pagos automáticos."""
    import hashlib
    import json
    import re
    from collections import Counter
    from contextlib import closing

    from .corpus_master import open_corpus_master
    from .dossier_links import LINK_TABLE, _labelled_ids

    if (
        COLLECTION not in scope["allowed_collection_ids"]
        or not payload
        or hashlib.sha256(payload).hexdigest() != fingerprint
        or not getattr(bridge, "master_db", None)
    ):
        return {}
    data = json.loads(payload)
    rows = [*data.get("rows", []), *data.get("other_rows", [])]
    keys = Counter()
    decisions = {}
    for row in rows:
        ref = str(row.get("referencia_del_contrato") or "").strip().upper().replace("/", "-")
        if not re.fullmatch(r"\d{1,8}-(?:19|20)\d{2}|(?:19|20)\d{2}-\d{1,8}", ref):
            continue
        keys[ref] += 1
        decisions[ref] = row.get("classification", {}).get("decision")
    eligible = {k for k, n in keys.items() if n == 1 and decisions[k] in {"include", "pending"}}
    if not eligible:
        return {}
    with closing(open_corpus_master(bridge.master_db, readonly=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='financial_extracts'"
        ).fetchone():
            return {}
        hits = list(
            db.execute(
                f"""
            SELECT x.ref,d.doc_id,d.sha256 FROM {LINK_TABLE} x JOIN documents d USING(doc_id)
            WHERE x.kind='contract_no' AND x.ref IN (SELECT value FROM json_each(?))
              AND d.doc_family=? AND d.sha256=x.sha256 AND d.needs_review=1
              AND d.is_latest=1 AND d.case_id IS NULL AND d.sensitivity='contractual_general'
              AND d.catalog_validity!='superseded' AND d.title NOT LIKE 'Localizador financiero%'
              AND d.title NOT LIKE 'Localizador OCR%'
              ORDER BY x.ref,d.doc_id LIMIT 100""",
                (json.dumps(sorted(eligible)), FAMILY),
            )
        )
        approved = {
            (ref, did, sha)
            for ref, did, sha in hits
            if sha != scope["input_sha"]
            and in_scope(
                db,
                dict(
                    doc_family=FAMILY,
                    doc_id=did,
                    sha256=sha,
                    needs_review=True,
                    collection_id=COLLECTION,
                ),
                scope["input_sha"],
            )
        }
    if not approved:
        return {}
    from .models import DomainError

    # Materializar juntas las fuentes autorizadas sin volver a abrir el
    # catálogo para cada referencia. Un cambio de permisos invalida el lote.
    try:
        sources, chunks = bridge.resolve_selected(
            sorted({did for _, did, _ in approved}), scope["case_id"], [COLLECTION], verify_sha=True
        )
    except (KeyError, OSError, ValueError, DomainError, sqlite3.Error):
        return {}
    checks = {v["id"]: v["sha256"] for v in sources}
    observed = {
        (ref, c["source_id"])
        for c in chunks
        for kind, ref in _labelled_ids(c["quote"])
        if kind == "contract_no"
    }
    found = {
        (ref, did)
        for ref, did, sha in approved
        if checks.get(did) == sha and (ref, did) in observed
    }
    if not found:
        return {}
    return {
        "references": len({ref for ref, _ in found}),
        "extracts": len({did for _, did in found}),
        "pending": len({ref for ref, _ in found if decisions[ref] == "pending"}),
    }
