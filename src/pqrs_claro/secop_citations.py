"""Vincular el ID de la constancia a sus rangos, sin ampliar los hechos del lector."""

from collections import Counter
from hashlib import sha256

from .claim_grounding import _matches
from .partial_records import receipt_identity
from .retrieval_local import _secop_ids
from .source_library import make_chunks
from .source_scope import source_in_scope
from .source_sufficiency import coverage_uses
from .source_uncertainties import uncertainty_passages


def _identity(request, source, log, item):
    """Cotejar de nuevo el fragmento contra la constancia preparada para este expediente."""
    metadata = source.get("retrieval_metadata") or {}
    if (not item or source.get("case_id") != request["case_id"]
            or source.get("retrieval_channel") != "secop_ii" or not source_in_scope(request, source)
            or not source.get("is_latest") or source.get("needs_review")
            or source.get("method") != "native" or source.get("origin_selection")
            or source.get("validity") in {"superseded", "repealed"}
            or source.get("secop_inventory") or source.get("tabular_query")
            or source.get("origin_case_id") or metadata.get("catalog_validity") == "superseded"
            or any(metadata.get(k) for k in ("review_only", "partial_extract", "row_example"))
            or type(log.get("version")) is not int or type(source.get("version")) is not int
            or source.get("sha256") != sha256(item.data).hexdigest()):
        return None
    identifier = receipt_identity(source, log)
    if not identifier:
        return None
    chunks = make_chunks(item.source, item.pages)
    if not any(all(k in row and row[k] == source.get(k) for k in (
        "source_id", "chunk_id", "case_id", "version", "sha256", "document_id", "page",
        "line_start", "line_end", "method", "needs_review", "quote",
    )) for row in chunks):
        return None
    # Un objeto contractual largo puede ocupar varios fragmentos. Descartar
    # identificadores ajenos o duplicados incluso fuera del fragmento elegido.
    text = "\n".join(p["text"] for p in item.pages)
    if (_secop_ids(text) != {log["query"]}
            or sum(s.startswith("ID del contrato SECOP II:") for s in text.splitlines()) != 1):
        return None
    return source["quote"].splitlines().index(identifier) + 1


def cite_receipt_ids(request, finding, items, direct):
    """Añadir únicamente la línea de identidad como segunda cita del mismo aspecto."""
    summary = finding.get("sufficiency") or {}
    coverage = list(summary.get("coverage", []))
    if (not items or not request.get("case_id") or request.get("id") != finding.get("request_id")
            or not coverage or finding.get("human_decisions") or finding.get("error")
            or (finding.get("analysis_diagnostic") or {}).get("code")
            not in {"validated", "validated_after_repair"}):
        return finding
    logs = finding["secop_lookups"]
    counts = Counter(entry.get("source_id") for entry in logs)
    verified = {
        entry["source_id"]: entry for entry in logs
        if entry.get("source_id") and counts[entry["source_id"]] == 1
        and entry.get("query") in items and (not direct or entry["query"] in direct)
    }
    rows = finding.get("supports") or []
    supports = {s["chunk_id"]: s for s in rows}
    if not verified or len(supports) != len(rows):
        return finding
    locations = finding.get("citation_locations") or []
    indexed = {}
    for loc in locations:
        if loc.get("kind") != "coverage":
            continue
        key = (loc.get("aspect_index"), loc.get("citation_index"))
        if any(type(i) is not int for i in key) or key in indexed:
            return finding
        indexed[key] = loc
    if len(indexed) != sum(len(row["citations"]) for row in coverage):
        return finding
    additions = []
    identities = {}
    for i, row in enumerate(coverage):
        selected = {}
        mentioned = _secop_ids(row.get("claim") or "")
        for j, citation in enumerate(row["citations"]):
            cid = citation["chunk_id"]
            source = supports.get(cid)
            loc = indexed.get((i, j))
            if not source or not loc or not _matches(loc, source, citation):
                return finding
            log = verified.get(source["source_id"])
            if (not log or (mentioned and log["query"] not in mentioned)
                    or row["use"] not in coverage_uses(source, source.get("role"))):
                continue
            if cid not in identities:
                identities[cid] = _identity(request, source, log, items[log["query"]])
            line = identities[cid]
            if not line:
                continue
            # Si cualquier rango del mismo aspecto ya incluye el ID, no se
            # agrega otra cita, aunque haya más rangos de esa ficha.
            if loc["passage_line_start"] <= line <= loc["passage_line_end"]:
                selected[cid] = None
            else:
                selected.setdefault(cid, loc)
        citations = list(row["citations"])
        for cid, loc in selected.items():
            if loc is None:
                continue
            line = identities[cid]
            quote = supports[cid]["quote"].splitlines(keepends=True)[line - 1]
            additions.append(dict(loc, citation_index=len(citations), passage_line_start=line,
                                  passage_line_end=line, selection="secop_identity"))
            citations.append({"chunk_id": cid, "quote": quote})
        coverage[i] = {**row, "citations": citations}
    if not additions:
        return finding
    updated = {**summary, "coverage": coverage}
    if summary.get("uncertainties"):
        affected = {location["aspect_index"] for location in additions}
        controls = list(summary["uncertainties"])
        for i, control in enumerate(controls):
            covered = control.get("coverage_indexes") or []
            if (not covered
                    or any(type(j) is not int or not 0 <= j < len(coverage) for j in covered)):
                return finding
            if affected.isdisjoint(covered):
                continue
            # El ID añade una cita del mismo fragmento, nunca una fuente ni un
            # requisito. No reconstruir controles que ya eran inconsistentes.
            prior = uncertainty_passages(covered, summary["coverage"], supports)
            if prior != control.get("passages"):
                return finding
            controls[i] = {**control, "passages": uncertainty_passages(covered, coverage, supports)}
        updated["uncertainties"] = controls
    return {**finding, "sufficiency": updated,
            "citation_locations": [*locations, *additions]}
