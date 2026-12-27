"""Extractos documentales cuyo inciso no participa en una discrepancia abierta."""

from __future__ import annotations

import re

from .act_evidence import kind
from .corpus_entities import detect_role_in_dossier
from .partial_records import _ACT_ID, record_excerpt
from .retrieval_local import _CHANGE, _DATE, _EXTENSION, _SECOP, _identifiers, _secop_ids
from .source_scope import _plain_lexical_text as plain
from .source_scope import tokenize
from .source_validity import extract_date_intervals, parse_date_text


def _independent_checks(summary, disputes):
    """Un vínculo de contexto de un control no determina el inciso al que se refiere."""
    gaps = summary.get("evaluated_gaps") or []
    pending = [c for c in summary["requirement_checks"] if c["status"] == "pending"]
    uncertainties = summary.get("uncertainties") or []
    if not pending or summary.get("coverage_complete") is not False or not (gaps or uncertainties):
        return
    pending_ids = {c["requirement_id"] for c in pending}
    if any(not c.get("missing_indexes") and not c.get("uncertainty_indexes") for c in pending):
        return
    if any(not u.get("requirement_ids") or not set(u["requirement_ids"]) <= pending_ids
           for u in uncertainties):
        return
    controls = {i for c in pending for i in c.get("uncertainty_indexes", [])}
    if any(type(i) is not int for i in controls) or controls != set(range(len(uncertainties))):
        return
    unresolved = {i for c in pending for i in c.get("missing_indexes", [])}
    if any(type(i) is not int for i in unresolved) or unresolved != set(range(len(gaps))):
        return
    linked = [g.get("source_chunk_ids") for g in gaps if g.get("basis") == "contradiction"]
    linked.extend([p["chunk_id"] for p in u.get("passages", [])] for u in uncertainties
                  if u.get("basis") == "contradiction")
    if (len(linked) != len(disputes) or any(not ids for ids in linked)
            or {frozenset(ids) for ids in linked} != {
                frozenset(p["linked_chunk_ids"]) for p in disputes
            }):
        return
    disputed = {i for c in pending for i in c["coverage_indexes"]}
    if any(not u.get("coverage_indexes") or not set(u["coverage_indexes"]) <= disputed
           for u in uncertainties):
        return
    blocked = {c["chunk_id"] for i in disputed for c in summary["coverage"][i]["citations"]}
    if any(not blocked.intersection(ids) for ids in linked):
        return
    for check in summary["requirement_checks"]:
        indexes = check["coverage_indexes"]
        if (check["status"] != "supported" or not indexes or disputed.intersection(indexes)
                or check.get("missing_indexes") or check.get("uncertainty_indexes")):
            continue
        aspects = [summary["coverage"][i] for i in indexes]
        if any(a["use"] != "attributed_content" or not a["citations"]
               or (a.get("application") or {}).get("status") != "not_requested" for a in aspects):
            continue
        citations = [c for a in aspects for c in a["citations"]]
        if not any(c["chunk_id"] in blocked for c in citations):
            yield check["requirement_id"], citations


def _act_fields(query, fragments, disputed, restricted, *, literal_only=False):
    """El identificador debe estar en la cabecera y la fecha en su propio campo literal."""
    target = kind(query)
    if not target or "fecha" not in tokenize(query):
        return None
    headers, fields = [], []
    for source, quote in fragments:
        meta = source.get("retrieval_metadata") or {}
        if ((source.get("doc_family") or meta.get("doc_family")) != "act"
                or source["source_id"] in disputed or source["page"] != 1
                or kind(quote) != target or meta.get("dossier_role") != "acta_" + target):
            continue
        lines = [" ".join(s.split()) for s in quote.splitlines() if s.strip()]
        if (source["line_start"] == 1 and len(lines) >= 2 and _ACT_ID.fullmatch(lines[-1])
                and plain(lines[-2]) == "acta de " + target):
            headers.append((source, lines[-2], lines[-1]))
            continue
        text = " ".join(lines)
        date = re.search(_DATE, plain(text))
        if not date or len(plain(text)) != len(text):
            continue
        label = plain(text)[:date.start()] + " " + plain(text)[date.end():]
        if (restricted.search(label) or tokenize(label) != ["fecha", "suscripcion", "acta", target]
                or "no" in label.split()):
            continue
        fields.append((source, text[date.start():date.end()]))
    if len(headers) != 1 or len(fields) != 1:
        return None
    header, heading, code = headers[0]
    field, date = fields[0]
    if (header["line_end"] >= field["line_start"]
            or any(header.get(k) != field.get(k) for k in
                   ("source_id", "document_id", "version", "sha256", "collection_id"))
            or not parse_date_text(date)):
        return None
    if literal_only:
        text = (f"En el documento con encabezado «{heading}» se lee «{code}». "
                f"El campo de fecha de suscripción consigna «{date}». "
                "Queda pendiente confirmar si el documento corresponde al proyecto "
                "consultado y cotejar la identidad del otro documento.")
    else:
        text = (f"El {heading.lower()} identifica «{code}» y consigna «{date}» "
                "como fecha de suscripción. Queda pendiente verificar los demás "
                "aspectos de la solicitud.")
    return dict(text=text, cited_chunk_ids=[header["chunk_id"], field["chunk_id"]])


def _corroborated(query, fragments, disputed, restricted):
    """Exigir el mismo acto, fecha y referencia en dos originales, sin inferir efectos."""
    words = set(tokenize(query))
    if not {"fecha", "acta"} <= words:
        return None
    dates = set()
    direct, extracts = [], []
    for source, quote in fragments:
        text = " ".join(quote.split())
        intervals = extract_date_intervals(text, mask_norm_citations=False)
        if len(intervals) != 1 or intervals[0][0] != intervals[0][1]:
            return None
        dates.add(intervals[0][0])
        if (len(text) > 600 or any(c in text for c in '«»“”"')
                or restricted.search(plain(_SECOP.sub("", text)))
                or _CHANGE.search(plain(text)) or _EXTENSION.search(plain(text))):
            return None
        meta = source.get("retrieval_metadata") or {}
        family = source.get("doc_family") or meta.get("doc_family")
        if family == "act" and source["source_id"] not in disputed:
            role = detect_role_in_dossier("", text)
            if (role and role == meta.get("dossier_role") and "fecha" in tokenize(text)
                    and set(role.split("_")) <= words):
                direct.append((source, role))
        if _secop_ids(text) and text.endswith(".") and "acta" in tokenize(text):
            extracts.append((source, text))
    if len(dates) != 1 or len(direct) != 1 or len(extracts) != 1:
        return None
    original, role = direct[0]
    other, text = extracts[0]
    if (original["source_id"] == other["source_id"] or original["sha256"] == other["sha256"]
            or not set(role.split("_")) <= set(tokenize(text))):
        return None
    # El identificador procede del pasaje literal. El título y la fecha del
    # original sirven para cotejar, nunca para completar el texto del lector.
    return dict(text=f"El documento indica «{text[:-1]}». "
                     "Queda pendiente verificar los demás aspectos de la solicitud.",
                cited_chunk_ids=[other["chunk_id"], original["chunk_id"]])


def separate_act(request, finding, pending, disputes, sources, documents, restricted):
    """Aislar un control de identidad solo si afecta a otro original y otro inciso."""
    from .evidence_contract import source_version

    summary = finding["sufficiency"]
    gaps = summary.get("evaluated_gaps") or []
    if (finding.get("tabular_result") or len(disputes) != 1 or len(gaps) != 1
            or summary.get("uncertainties") or not request.get("source_refs")
            or not parse_date_text(request.get("reference_date"))):
        return None
    control = disputes[0]
    if (control.get("reason_code") != "source_identity"
            or any(p is not control and (p.get("reason_code") != "search_incomplete"
                   or p.get("linked_source_ids") or p.get("linked_chunk_ids")) for p in pending)
            or any(control.get(k) != gaps[0].get(k) for k in ("reason_code", "stage", "basis"))
            or control.get("linked_chunk_ids") != gaps[0].get("source_chunk_ids")):
        return None
    blocked = [sources.get(cid) for cid in control["linked_chunk_ids"]]
    if any(not row for row in blocked):
        return None
    original = source_version(blocked[0])
    if (not all(original.values()) or any(source_version(r) != original for r in blocked)
            or control.get("source_versions") != [original]
            or control.get("linked_source_ids") != [original["source_id"]]):
        return None
    # Ningún fragmento del documento sometido a cotejo puede acreditar el
    # extracto, ni siquiera otra página que el lector haya usado como contexto.
    return independent_paragraphs(
        request, finding, disputes, sources, documents, restricted, excluded=original,
    )


def independent_paragraphs(request, finding, disputes, sources, documents, restricted, *,
                          excluded=None):
    """Solo documentos históricos ya autorizados y pasajes validados por línea."""
    summary = finding["sufficiency"]
    linked = {cid for p in disputes for cid in p["linked_chunk_ids"]}
    if not linked <= sources.keys():
        return None
    disputed = {sources[cid]["source_id"] for cid in linked}
    queries = {r["id"]: r["text"] for r in request["request_requirements"]}
    original = " ".join(r.get("quote") or "" for r in request.get("source_refs", []))
    identifiers = _identifiers(original or request["description"])
    cutoff = parse_date_text(request.get("reference_date"))
    result = []
    for rid, citations in _independent_checks(summary, disputes):
        query = queries[rid]
        requested = _identifiers(query)
        project, ids = requested.get("project_code"), requested.get("secop_id")
        if not (project or ids) or any(
            len(group) != 1 or group != identifiers.get(key) for key, group in requested.items()
        ):
            continue
        fragments = []
        codes = set()
        if excluded:
            if not project or len(project) != 1 or ids:
                continue
            citations = [c for c in citations if (
                sources.get(c["chunk_id"], {}).get("source_id") != excluded["source_id"]
            )]
            if len(citations) != 2:
                continue
        for citation in citations:
            cid, quote = citation["chunk_id"], citation["quote"]
            if quote not in documents.get(cid, ()):
                break
            source = sources[cid]
            meta = source.get("retrieval_metadata") or {}
            if excluded and (source.get("document_id") in (None, excluded["document_id"])
                             or source.get("sha256") == excluded["sha256"]
                             or not source.get("extraction_revision")
                             or meta.get("contract_match") != "project_only"):
                break
            if (meta.get("identity_conflict") or meta.get("mention_only")
                    or meta.get("contract_match") == "unverified"
                    or cutoff and any(d[1] > cutoff[0] for d in extract_date_intervals(
                        quote, mask_norm_citations=False))):
                break
            title = " ".join(source.get(k) or "" for k in ("title", "filename"))
            catalog = _identifiers(title)
            if (not source.get("sha256") or not source.get("version")
                    or (source.get("doc_family") or meta.get("doc_family"))
                    not in {"act", "contract_record"}
                    or (project and project != catalog.get("project_code"))
                    or len(catalog.get("secop_id", ())) != 1):
                break
            codes.update(catalog["secop_id"])
            codes.update(_secop_ids(source["quote"]))
            codes.update(meta.get("contract_refs") or ())
            fragments.append((source, quote))
        if (len(fragments) != len(citations) or len(codes) != 1
                or (identifiers.get("secop_id") and codes != identifiers["secop_id"])):
            continue
        if excluded:
            if (fragments[0][0]["extraction_revision"] == fragments[1][0]["extraction_revision"]
                    and (literal := _act_fields(
                        query, fragments, disputed, restricted, literal_only=True))):
                result.append(literal)
            continue
        paragraph = (_act_fields(query, fragments, disputed, restricted)
                     or _corroborated(query, fragments, disputed, restricted))
        if paragraph:
            result.append(paragraph)
            continue
        # El extracto de un único documento exige que éste sea independiente
        # de todos los originales vinculados al cotejo.
        for source, quote in fragments:
            if source["source_id"] in disputed:
                continue
            text = record_excerpt(query, source, quote, supported=True, restricted=restricted)
            if text:
                text += " Queda pendiente verificar los demás aspectos de la solicitud."
                result.append(dict(text=text, cited_chunk_ids=[source["chunk_id"]]))
                break
    return result[:4] or None
