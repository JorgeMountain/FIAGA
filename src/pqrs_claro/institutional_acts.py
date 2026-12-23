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
