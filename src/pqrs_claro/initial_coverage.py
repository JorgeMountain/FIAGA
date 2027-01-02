"""Cotejo de anexos del propio expediente antes de la primera lectura."""

import re

from .administrative_search import administrative_probe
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


def _redundant_norms(request, candidates, protected):
    """Solo abrir espacio si otra fila anterior conserva íntegro el mismo pasaje."""
    def norm(row):
        return (row.get("category") in _NORMS and source_in_scope(request, row)
                and row.get("method") == "native" and not row.get("needs_review")
                and row.get("sha256") and row.get("source_id") and row.get("is_latest")
                and row.get("validity") != "superseded" and row.get("quote")
                and row.get("page") and row.get("line_start") and row.get("line_end")
                and not (row.get("retrieval_metadata") or {}).get("review_only"))

    identity = ("source_id", "sha256", "version", "page", "collection_id", "case_id")
    for i in reversed(range(1, len(candidates))):
        row = candidates[i]
        meta = row.get("retrieval_metadata") or {}
        if (not norm(row) or row.get("chunk_id") in protected or row.get("document_identity_rank")
                or any(meta.get(k) for k in (
                    "direct_norm_match", "explicit_article", "coverage_priority", "contradiction",
                    "identity_conflict", "document_heading", "act_heading", "related_key",
                ))):
            continue
        text = " ".join(row["quote"].split())
        if any(norm(prev) and all(prev.get(k) == row.get(k) for k in identity)
               and prev["line_start"] <= row["line_start"] <= row["line_end"] <= prev["line_end"]
               and text in " ".join(prev["quote"].split()) for prev in candidates[:i]):
            yield i


def initial_candidates(request, candidates, case_passages, document_map=None, *, protected=()):
    """Devolver pasajes originales, sin adjuntar el mapa ni fabricar nuevas citas."""
    if not case_passages or len(candidates) > 24:
        return candidates, 0
    if document_map is not None:
        if document_map.get("case_id") != request.get("case_id"):
            return candidates, 0
        allowed = {d["source_id"] for d in document_map["documents"] if d["status"] == "readable"}
        case_passages = [p for p in case_passages if p.get("source_id") in allowed]
    probe = administrative_probe(request, document_map)
    if probe:
        seen = {c["chunk_id"] for c in candidates}
        extra = probe.select(request, case_passages, candidates, seen)
        if extra:
            vacancies = 24 - len(candidates)
            remove = set()
            if len(extra) > vacancies:
                for i in _redundant_norms(request, candidates, protected):
                    remove.add(i)
                    if len(remove) + vacancies == len(extra):
                        break
            extra = extra[:vacancies + len(remove)]
            kept = [c for i, c in enumerate(candidates) if i not in remove]
            return [*kept, *extra], len(extra)
        if probe.references or len(candidates) == 24:
            return candidates, 0
        # Mantener el complemento previo para huecos libres y preguntas breves.
        # Una pista temática débil nunca desplaza una fila ni cambia de página.
        case_passages = [p for p in case_passages if _eligible(request, p) and probe.has_topic(p)]
    extra = initial_attachments(request, candidates, case_passages)
    return [*candidates, *extra], len(extra)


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
