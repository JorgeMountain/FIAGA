"""Cotejo de anexos del propio expediente antes de la primera lectura."""

import re

from .secop_preparation import _references, contract_ids, is_constancia
from .source_context import _scope_quotes
from .source_documents import numbered_document_references
from .source_scope import source_in_scope, tokenize

_NORMS = {"institutional_norm", "national_norm"}
_ATTACHED = re.compile(
    r"(?<!no )(?<!sin )(?<!el )(?<!al )(?<!del )"
    r"\b(?:adjunto|adjuntamos|anexo|anexamos|aporto|aportamos|acompaño|acompañamos)"
    r"\b[^.!?\n]{1,220}", re.I
)
_GENERIC = frozenset(
    "adjunto adjuntos anexo anexos copia copias documento documentos archivo archivos "
    "peticion respuesta universidad institucional facultad remitir entregar fecha "
    "indicado indicada referido registro anterior tramite".split()
)


def _words(text):
    return {t for t in tokenize(text) if len(t) >= 4 and t not in _GENERIC and t.isalpha()}


def _eligible(request, row):
    meta = row.get("retrieval_metadata") or {}
    return (
        row.get("category") == "case_evidence"
        and row.get("case_id") == request["case_id"]
        and source_in_scope(request, row)
        and row.get("is_latest") and row.get("sha256") and row.get("source_id")
        and row.get("chunk_id") and row.get("extraction_status", "ready") == "ready"
        and row.get("method") == "native" and not row.get("needs_review")
        and row.get("page") and row.get("line_start") and row.get("line_end")
        and not row.get("sheet_name") and not row.get("tabular_query")
        and not is_constancia(row) and row.get("retrieval_channel") != "secop_ii"
        and not meta.get("review_only") and not meta.get("row_example")
        and "superseded" not in (row.get("validity"), meta.get("catalog_validity"))
    )


def initial_attachments(request, candidates, passages):
    """Solo completar huecos. La coincidencia no decide el rol ni acredita el hecho."""
    limit = min(2, 24 - len(candidates))
    if (not passages or not request.get("case_id") or limit <= 0
            or any(c.get("category") not in _NORMS for c in candidates)):
        return []
    own = "\n".join(r.get("quote") or "" for r in request.get("source_refs", []))
    # Con una clave explícita corresponde la ruta de búsqueda por identidad.
    if numbered_document_references(own) or contract_ids(own) or _references(own):
        return []
    doc = (request.get("context") or {}).get("document_context") or {}
    scope = ""
    if doc.get("origin") == "original_petition" and doc.get("status") == "available":
        scope = "\n".join(_scope_quotes(doc))
    asked = _words(own)
    named = _words(" ".join(_ATTACHED.findall(own + "\n" + scope)))
    if not named and len(asked) < 2:
        return []

    # La introducción solo desambigua un anexo mencionado expresamente.
    context = _words(scope) | asked
    seen = {r.get("chunk_id") for r in candidates}
    existing = {r.get("sha256") for r in candidates}
    best = {}
    for row in passages:
        if (row.get("chunk_id") in seen or row.get("sha256") in existing
                or not _eligible(request, row)):
            continue
        seen.add(row["chunk_id"])
        content = _words(row.get("quote") or "")
        direct = len(asked & content)
        title = _words(row.get("title") or "")
        shared = len(context & content)
        mentioned = len(named & title)
        if direct < 2 and not (mentioned and shared >= 2):
            continue
        score = (direct, mentioned, shared)
        key = row["sha256"]
        if key not in best or score > best[key][0]:
            best[key] = (score, row)
    ranked = sorted(best.values(), key=lambda pair: pair[0], reverse=True)
    return [row for _, row in ranked[:limit]]


def initial_coverage(candidates, added, finding):
    """Describe la lista leída y orienta la revisión sin modificar los controles."""
    norms = sum(c.get("category") in _NORMS for c in candidates)
    result = {"candidates": len(candidates), "norms": norms, "added_case_passages": added}
    if (finding.get("status") != "no_matches" or finding.get("supports")
            or not norms or norms != len(candidates)):
        return result

    gaps = finding.get("missing") or []
    if not gaps and finding.get("actions"):
        route = "action"
        message = "Revisar las gestiones pendientes antes de dar por cumplida la solicitud."
    elif any(g.get("kind") == "document" for g in gaps):
        route = "document"
        message = "Cotejar los documentos solicitados con los anexos y el archivo responsable."
    elif any(g.get("kind") == "fact" for g in gaps):
        route = "fact"
        message = "Confirmar los hechos en el registro del expediente con el área responsable."
    else:
        return result
    return {**result, "route": route,
            "notice": f"La primera lectura solo recibió normas. {message}"}
