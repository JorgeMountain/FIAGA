"""Verificación de encabezados de actas y códigos en la misma página."""

import re
from contextlib import closing

from .corpus_text import open_corpus_text
from .field_routing import flat
from .retrieval_local import _identifiers

_ACT = re.compile(
    r"\bactas? (?:de )?(inicio|iniciacion|terminacion|liquidacion|suspension|"
    r"reinicio|recibo|seguimiento|entrega|cierre)\b"
)


def kind(text):
    match = _ACT.search(flat(text))
    if not match:
        return None
    return "inicio" if match[1] == "iniciacion" else match[1]


def identity(dossier, meta, page, key, code):
    """Dos valores de una misma serie requieren revisión, aunque existan otros códigos."""
    ids = _identifiers(page)
    if code not in ids.get(key, ()):
        return None
    if key != "project_code":
        return dossier.inspect(meta, page)
    series = code.split("-")[0]
    if any(v != code and v.split("-")[0] == series for v in ids[key]):
        return None
    # Un acta puede identificar un proyecto con su código ALF y el de ASCON.
    # Un código distinto dentro de la misma serie en la ruta impide atribuirla.
    identity_text = " ".join(
        meta.get(k) or "" for k in ("logical_path", "original_filename", "title")
    )
    path_ids = _identifiers(identity_text).get(key, ())
    conflict = any(v != code and v.split("-")[0] == series for v in path_ids)
    actual = dossier.inspect(
        {**meta, "logical_path": "", "original_filename": "", "title": ""}, code, date_context=page
    )
    if not actual:
        return None
    actual["contract_refs"] = sorted({v for k, values in ids.items() if k != key for v in values})
    if conflict:
        actual.update(contract_match="unverified", identity_conflict=True, review_only=True)
    return actual


def acts(engine, master, dossier, query, scope, case_id, input_sha):
    """Devolver el encabezado junto a su código literal. No deducir pagos ni fechas."""
    target = kind(query)
    if not target or not dossier:
        return []
    keys = [(k, v) for k, values in dossier.ids.items() for v in values]
    if len(keys) != 1:
        return []
    key, code = keys[0]
    if key not in ("project_code", "order_no", "contract_no") or code not in _identifiers(
        query
    ).get(key, ()):
        return []
    ids = {
        r[0]
        for r in master.execute(
            """
        SELECT doc_id FROM document_entities
        WHERE entity_type=? AND entity_value_norm=?""",
            (key, code),
        )
    }
    auth = engine._authorize_doc_ids(
        master, ids, allowed_collections=scope, case_id=case_id, input_sha=input_sha
    )
    docs = {
        k: d
        for k, d in auth.items()
        if d["lane"] == "documental"
        and d["doc_family"] == "act"
        and not d["case_id"]
        and d["extract_status"] in ("ready", "partial")
    }
    blocks = {}
    with closing(open_corpus_text(engine.text_db, readonly=True)) as text:
        for did, meta in sorted(docs.items()):
            row = text.execute(
                """
                SELECT b.block_id,p.literal_text FROM document_blocks b
                JOIN document_pages p ON b.doc_id=p.doc_id AND b.page_no=p.page_no
                JOIN document_text_meta m ON b.doc_id=m.doc_id
                WHERE b.doc_id=? AND b.page_no=1 AND m.sha256=? ORDER BY b.seq LIMIT 1
            """,
                (did, meta["sha256"]),
            ).fetchone()
            if not row:
                continue
            bid, page = row
            header = _ACT.search(flat(page[:520]))
            if not header or header.start() > 190 or kind(page[:520]) != target:
                continue
            proof = identity(dossier, meta, page, key, code)
            if not proof:
                continue
            lines = page.splitlines()
            # Recorte continuo, siempre desde la cabecera hasta la línea de identidad.
            length = 0
            for n, line in enumerate(lines, 1):
                length += len(line) + 1
                if length > 3500:
                    break
                if code in _identifiers(line).get(key, ()):
                    blocks[bid] = (page, proof, n)
                    break
            if len(blocks) >= 12:
                break
        if not blocks:
            return []
        found = engine._materialize_blocks(
            text, list(blocks), docs, dict.fromkeys(blocks, 5.0), None, case_id
        )
        claims = {
            did: blocks[bid]
            for bid, did in text.execute(
                "SELECT block_id,doc_id FROM document_blocks WHERE block_id IN ("
                + ",".join("?" for _ in blocks)
                + ")",
                tuple(blocks),
            )
        }
    results = []
    for c in found:
        did = c["source_id"]
        page, proof, n = claims[did]
        end = max(n, c["line_end"])
        quote = "\n".join(page.splitlines()[:end])
        if kind(quote) != target or code not in _identifiers(quote).get(key, ()):
            continue
        c.update(line_start=1, line_end=end, chunk_id=f"{did}:1:1:{end}", quote=quote)
        c["retrieval_metadata"].update(proof, act_heading=target, link_basis="literal")
        if proof.get("review_only"):
            c["needs_review"] = True
        results.append(c)
    return sorted(
        results,
        key=lambda c: (
            bool(c["retrieval_metadata"].get("review_only")),
            c["needs_review"],
            c["chunk_id"],
        ),
    )


_OBJECT = re.compile(
    r"(?im)^\s*objeto(?:\s+del?\s+(?:contrato|pedido|convenio))?\s*[:\-]\s*(\S[^\n]{0,100})"
)


def qualify(text_db, query, dossier, candidates):
    """Contrastar la cabecera real y dar preferencia al objeto literal, si se pidió."""
    target = kind(query)
    if target:
        conflicts = {
            c["source_id"] for c in candidates if c["retrieval_metadata"].get("identity_conflict")
        }
        acts_in_result = {
            c["source_id"] for c in candidates if c["retrieval_metadata"].get("doc_family") == "act"
        }
        headings = {}
        if acts_in_result:
            with closing(open_corpus_text(text_db, readonly=True)) as db:
                for did in acts_in_result:
                    header = db.execute(
                        "SELECT substr(literal_text,1,520) FROM document_pages "
                        "WHERE doc_id=? AND page_no=1",
                        (did,),
                    ).fetchone()
                    if header:
                        headings[did] = kind(header[0])
        for c in candidates:
            info = c["retrieval_metadata"]
            did = c["source_id"]
            if did in conflicts:
                info.update(identity_conflict=True, review_only=True, contract_match="unverified")
                c["needs_review"] = True
            header = headings.get(did)
            if header and header != target and kind(c["quote"]) == target:
                info.update(mention_only=True, review_only=True, document_heading=header)
                c["needs_review"] = True

    if not re.search(r"\bobjeto\b", flat(query)):
        return
    support = []
    for i, c in enumerate(candidates):
        info = c["retrieval_metadata"]
        if (
            info.get("doc_family") != "contract_record"
            or info.get("review_only")
            or info.get("contract_match") not in ("exact", "project_only")
        ):
            continue
        m = _OBJECT.search(c["quote"])
        if not m:
            continue
        modification = bool(re.search(r"^(?:adicion\w*|modific\w*|otrosi|prorroga)\b", flat(m[1])))
        info["object_scope"] = "modificacion" if modification else "objeto_documentado"
        ids = _identifiers(c["quote"])
        literal = any(ids.get(k, set()) & values for k, values in dossier.ids.items())
        anchor = c["source_id"] == candidates[0]["source_id"]
        support.append((modification, not anchor, not literal, i))
    # Conservar el primer anclaje del expediente y los vínculos ya verificados.
    if support:
        indexes = {i for _, _, _, i in sorted(support)[:4]}
        candidates[:] = [
            c
            for i, c in enumerate(candidates)
            if i == 0 or i in indexes or c["retrieval_metadata"].get("coverage_priority")
        ] + [
            c
            for i, c in enumerate(candidates)
            if i and i not in indexes and not c["retrieval_metadata"].get("coverage_priority")
        ]
