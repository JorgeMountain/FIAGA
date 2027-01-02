"""Contrastar acceso a anexos de un mismo instrumento, sin crear soportes ni inferir entrega."""

import hashlib
import re
from collections import defaultdict

from .source_scope import _plain_lexical_text, source_in_scope

_INSTRUMENT = re.compile(
    r"\b(acta|oficio|resolucion|acuerdo|informe|circular)\s+"
    r"(?:(?:n[º°o.]|num(?:ero)?)\.?\s*)?(\d+)\b(?!\s*[-/]\s*\d)"
    r"(?:\s+del?\s+(?:\d{1,2}\s+de\s+[a-z]+\s+de\s+)?((?:19|20)\d{2})\b)?"
)
_ATTACHMENTS = re.compile(r"\b(?:anex[ao]s?|documentos? (?:de )?soporte|soportes?)\b")
_OFFER = re.compile(
    r"\b(?:ponemos|pusimos|se (?:pone|puso|ponen|pusieron)) a (?:su |tu )?disposicion\b"
)
_COUNTER = re.compile(
    r"\b(?:archivo fisico|consulta presencial|acudir personalmente|acudir a la sede)\b"
)
_COST = re.compile(r"\b(?:pago|pagar|cancelar el valor|costo de (?:las )?copias)\b")
_NEGATIVE = re.compile(r"\b(?:no|nunca|sin|gratuit[ao]s?|solicit\w*|pedimos)\b")
_VERSION = ("source_id", "document_id", "version", "sha256", "extraction_revision")
_CHUNK = ("chunk_id", "page", "line_start", "line_end", "quote", "location_kind")


def _eligible(request, row):
    meta = row.get("retrieval_metadata") or {}
    return (
        request.get("case_id") and request["case_id"] == row.get("case_id")
        and row.get("category") == "case_evidence" and source_in_scope(request, row)
        and row.get("is_latest") is True and row.get("method") == "native"
        and row.get("needs_review") is False and row.get("extraction_status", "ready") == "ready"
        and row.get("validity") not in {"superseded", "repealed"}
        and meta.get("catalog_validity") not in {"superseded", "repealed"}
        and not any(meta.get(k) for k in ("partial_extract", "row_example", "review_only"))
        and not row.get("origin_case_id") and not row.get("tabular_query")
        and not row.get("sheet_name") and not row.get("secop_inventory")
        and row.get("retrieval_channel") != "secop_ii"
        and row.get("origin_selection") != "candidate"
        and row.get("lane") != "tabular" and meta.get("lane") != "tabular"
        and all(row.get(k) for k in ("source_id", "document_id", "version", "chunk_id"))
        and re.fullmatch(r"[0-9a-f]{64}", row.get("sha256") or "")
        and all(type(row.get(k)) is int and row[k] > 0 for k in ("page", "line_start", "line_end"))
        and row.get("quote")
        and len(row["quote"].splitlines()) == row["line_end"] - row["line_start"] + 1
    )


def _identity(row):
    return tuple(row.get(k) for k in (*_VERSION, "case_id", "collection_id"))


def _fragments(row, requested):
    lines = row["quote"].splitlines(keepends=True)
    # Una línea normalizada por línea original. Los índices se aplican al texto literal.
    text = "\n".join(_plain_lexical_text(line.rstrip("\r\n")) for line in lines)
    text = re.sub(r"\bno\.?(?=\s*\d)", "nº ", text)
    for sentence in re.finditer(r"[^.!?;]+(?:[.!?;]|$)", text):
        plain = " ".join(sentence[0].split())
        if not _ATTACHMENTS.search(plain) or len(plain) > 1100 or _NEGATIVE.search(plain):
            continue
        refs = set(_INSTRUMENT.findall(plain))
        if len(refs) != 1 or not refs <= requested:
            continue
        offer = bool(_OFFER.search(plain))
        physical = bool(_COUNTER.search(plain) and _COST.search(plain))
        if offer == physical:
            continue
        start = text.count("\n", 0, sentence.start() + len(sentence[0]) - len(sentence[0].lstrip()))
        end = text.count("\n", 0, sentence.start() + len(sentence[0].rstrip())) + 1
        if end - start > 8:
            continue
        yield next(iter(refs)), offer, {
            **{k: row.get(k) for k in (*_VERSION, "collection_id", "chunk_id", "page")},
            "line_start": row["line_start"] + start, "line_end": row["line_start"] + end - 1,
            "quote": "".join(lines[start:end]),
        }


def _pairs(request, rows):
    query = _plain_lexical_text(request.get("description") or "")
    requested = set(_INSTRUMENT.findall(query))
    if not requested or not _ATTACHMENTS.search(query):
        return
    groups = defaultdict(dict)
    for row in rows:
        if _eligible(request, row):
            for ref, offer, fragment in _fragments(row, requested):
                groups[_identity(row), ref].setdefault(offer, fragment)
    for values in groups.values():
        if len(values) == 2:
            yield values[True], values[False]


def reader_pairs(request, aliases):
    """Entregar al lector solo alias ya admitidos y líneas relativas a cada fragmento."""
    by_id = {row["chunk_id"]: (alias, row["line_start"]) for alias, row in aliases.items()
             if row.get("line_start")}

    def local(passage):
        alias, first = by_id[passage["chunk_id"]]
        return dict(chunk_id=alias, line_start=passage["line_start"] - first + 1,
                    line_end=passage["line_end"] - first + 1)

    return [[local(a), local(b)] for a, b in _pairs(request, aliases.values())]


def _anchors(request, finding):
    if (not request.get("id") or finding.get("request_id") != request["id"]
            or finding.get("error") or finding.get("independent_read_conflicts")
            or finding.get("status") not in {"needs_evidence", "references_found"}):
        return {}
    excluded = {sid for item in finding.get("secondary_source_checks", [])
                for sid in item.get("linked_source_ids", [])}
    return {s["source_id"]: s for s in finding.get("supports", [])
            if _eligible(request, s) and s["source_id"] not in excluded}


def _matches(document, anchor):
    return (anchor and document.get("category") == "case_evidence"
            and all(document.get(k) == anchor.get(k) for k in ("document_id", "version"))
            # La rematerialización valida las huellas en los soportes originales.
            and all(document[k] == anchor.get(k) for k in ("sha256", "extraction_revision")
                    if k in document))


def _reference(request, pair):
    return [{**{k: v for k, v in part.items() if k != "quote"},
             "request_id": request["id"], "case_id": request["case_id"],
             "quote_sha256": hashlib.sha256(part["quote"].encode()).hexdigest()}
            for part in pair]


def preserve_review_pairs(request, finding, batches):
    """Conservar el par de una lectura incluso si se retuvo la evaluación de otra ronda."""
    anchors = _anchors(request, finding)
    if not anchors:
        return finding
    docs = {d["source_id"]: d for d in finding.get("candidate_documents", [])
            if _matches(d, anchors.get(d["source_id"]))}
    if not docs:
        return finding
    known = {c["chunk_id"]: c for d in finding.get("candidate_documents", [])
             for c in d.get("chunks", [])}
    reserved = set(known) | {r["chunk_id"] for group in ("supports", "control_refs")
                             for r in finding.get(group, [])}
    refs, extra = [], defaultdict(list)
    for batch in batches:
        rows = {c["chunk_id"]: c for c in batch if c.get("source_id") in docs
                and _identity(c) == _identity(anchors[c["source_id"]])}
        for pair in _pairs(request, rows.values()):
            keys = {part["chunk_id"] for part in pair}
            if len(reserved | keys) > 32:
                continue
            if any(known[k].get(f) != rows[k].get(f) for k in keys & known.keys() for f in _CHUNK):
                continue
            # Rematerializar las dos citas mediante el inventario normal. Los fragmentos
            # del segundo lote también se cotejarán con el original al abrir la revisión.
            for key in sorted(keys - known.keys()):
                source = rows[key]
                known[key] = {f: source.get(f) for f in _CHUNK}
                extra[source["source_id"]].append(known[key])
            reserved.update(keys)
            ref = _reference(request, pair)
            if ref not in refs:
                refs.append(ref)
    if not refs:
        return finding
    documents = [{**doc, "chunks": [*doc["chunks"], *extra[doc["source_id"]]]}
                 if doc["source_id"] in extra else doc for doc in finding["candidate_documents"]]
    return {**finding, "candidate_documents": documents, "review_pairs": refs}


def iter_review_pairs(request, finding):
    """Revalidar identidad, ámbito y líneas del inventario antes de presentar el cotejo."""
    refs = finding.get("review_pairs")
    if not refs:
        return
    anchors = _anchors(request, finding)
    for doc in finding.get("candidate_documents", []):
        anchor = anchors.get(doc.get("source_id"))
        if not _matches(doc, anchor):
            continue
        chunks = [{**anchor, **{k: chunk.get(k) for k in _CHUNK}}
                  for chunk in doc.get("chunks", [])]
        for pair in _pairs(request, chunks):
            if _reference(request, pair) in refs:
                yield pair
