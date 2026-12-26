"""Cotejar nombramientos fechados con el cargo y la unidad de la solicitud."""

import re

from .field_routing import flat
from .retrieval_local import _CUTOFF, _iso, _labelled_date
from .source_scope import tokenize

_OFFICE = re.compile(r"\b((?:vice)?decan|(?:vice)?rector)(?:o|a|atura|ia)?\b")
_TOPIC = re.compile(
    r"\b(?:quien|nombre|designacion|nombramiento|ejerce|titular|ocupa|posesion|"
    r"encargo|identidad|identificacion|cargo)\b"
)


def current_office_gap(request, supports, sufficiency, missing):
    """Acotar la cobertura al ejercicio en la fecha, conservando las citas del acto."""
    if not supports or not all(
        (s.get("doc_family") or (s.get("retrieval_metadata") or {}).get("doc_family"))
        == "institutional_act"
        and (s.get("provenance_receipt") or {}).get("origin") == "institutional_extract"
        for s in supports
    ):
        return None
    if any(item.get("reason_code") == "fact_confirmation" for item in missing):
        return None
    current = re.compile(
        r"\b(?:actual(?:mente)?|a la fecha|hoy|en ejercicio|quien (?:ejerce|ocupa|desempena))\b"
    )
    query = flat(request.get("description") or "")
    if not _OFFICE.search(query) or not current.search(query):
        return None
    requirements = sufficiency.get("request_requirements", [])
    targeted = {r["id"] for r in requirements if current.search(flat(r["text"]))}
    if not targeted and len(requirements) == 1:
        targeted.add(requirements[0]["id"])
    msg = "Los actos de vinculación no demuestran la continuidad en la fecha consultada."
    gap = dict(
        kind="fact", reason_code="fact_confirmation", stage="evidence", basis="content_gap",
        description="Confirmar con la dependencia quién ejercía el cargo en la fecha solicitada.",
        affected_claim="Ejercicio efectivo del cargo en la fecha de la petición.",
        why_unresolved=msg,
    )
    chunks = [s["chunk_id"] for s in supports]
    affected = [c for c in sufficiency.get("requirement_checks", [])
                if c["requirement_id"] in targeted and c.get("status") == "supported"]
    if affected:
        # missing_indexes addresses the evaluated rows, never the operational
        # list, which can already include normalized or additional checks.
        evaluated = sufficiency.setdefault("evaluated_gaps", [])
        index = len(evaluated)
        evaluated.append({**gap, "source_chunk_ids": list(chunks)})
        for check in affected:
            check.update(status="pending", explanation=msg, missing_indexes=[index])
    sufficiency["coverage_complete"] = False
    return dict(
        **gap, linked_source_ids=list(dict.fromkeys(s["source_id"] for s in supports)),
        linked_chunk_ids=chunks,
    )


def appointments(engine, master, query, scope, case_id, input_sha, reference_date):
    """Reservar hasta dos actos, nunca inferir posesión ni continuidad en el cargo."""
    text = flat(query)
    offices = set(_OFFICE.findall(text))
    if not offices or not _TOPIC.search(text):
        return []
    cutoff = _labelled_date(_CUTOFF, text) or _iso(reference_date)
    ids = [
        row[0]
        for row in master.execute(
            """SELECT doc_id FROM documents WHERE doc_family='institutional_act'
            AND lane='documental' AND case_id IS NULL AND doc_date IS NOT NULL
            AND (? IS NULL OR doc_date<=?) ORDER BY doc_date DESC, doc_id""",
            (cutoff, cutoff),
        )
    ]
    if not ids:
        return []
    allowed = engine._authorize_doc_ids(
        master,
        set(ids),
        allowed_collections=scope,
        case_id=case_id,
        input_sha=input_sha,
    )
    blocks = []
    with_db = engine._open_text()
    try:
        for did in ids:
            if did not in allowed:
                continue
            row = allowed[did]
            title = flat(row["title"])
            if not offices.intersection(_OFFICE.findall(title)):
                continue
            unit = re.search(r"\bfacultad de (.+)", title)
            if unit and not set(tokenize(unit[1])).intersection(tokenize(text)):
                continue
            for bid, body in with_db.execute(
                "SELECT block_id,clean_text FROM document_blocks WHERE doc_id=? ORDER BY seq",
                (did,),
            ):
                literal = flat(body)
                if offices.intersection(_OFFICE.findall(literal)) and re.search(
                    r"\b(nombrar|designar|encargar)\b", literal
                ):
                    blocks.append(bid)
                    break
            if len(blocks) == 2:
                break
        if not blocks:
            return []
        result = engine._materialize_blocks(
            with_db, blocks, allowed, dict.fromkeys(blocks, 6.0), None, case_id, copy_ids=blocks
        )
        for row in result:
            row["retrieval_metadata"]["appointment"] = True
        return result
    finally:
        with_db.close()
