"""Ampliaciones limitadas a vacíos con pistas distintas en originales verificados."""

import re

from .secop_preparation import _references, contract_ids, request_text
from .source_scope import _plain_lexical_text

_DOCUMENT = re.compile(
    r"\b(?:otrosi(?:es)?|adicion(?:es)?|modificacion(?:es)?|prorrogas?|"
    r"acta (?:de )?(?:inicio|recibo|suspension|reinicio|liquidacion|terminacion)|"
    r"informes? (?:de )?(?:supervision|interventoria)|minuta|liquidacion|"
    r"acta (?:de )?posesion|acta (?:de )?evaluacion|criterios de evaluacion|"
    r"plan de actividades|anexo\s+\d+|articulo\s+\d{1,4})\b"
)
_NORM = re.compile(
    r"\b(ley|acuerdo(?: superior| academico)?|decreto|resolucion(?: rectoral| decanal)?)"
    r"\s+(?:(?:no\.?|n[º°]|numero)\s*)?(\d{1,6})(?:\s+de\s+(\d{4}))?\b"
)


def _keys(text):
    return list(
        dict.fromkeys(
            [
                *contract_ids(text),
                *_references(text),
                *(m[0] for m in _NORM.finditer(_plain_lexical_text(text))),
            ]
        )
    )


def _relevant_keys(keys, gaps):
    """Una norma citada como fundamento incidental no dirige la búsqueda de un anexo."""
    named = [m.groups() for m in _NORM.finditer(_plain_lexical_text(gaps))]
    result = []
    for key in keys:
        match = _NORM.fullmatch(key)
        if match:
            kind, number, year = match.groups()
            if not any(
                kind == target and int(number) == int(n) and (not year or not y or year == y)
                for target, n, y in named
            ):
                continue
        result.append(key)
    return result


def followup_query(request, finding, *, feedback=None):
    if feedback:
        # Un vínculo documental ya descubierto prima sobre las pistas genéricas por campo.
        previous = followup_query(request, finding)
        if previous and not feedback.get("matrix"):
            return previous
        from .field_review import field_followup

        raw = request_text(request)
        anchors = list(dict.fromkeys([*contract_ids(raw), *_references(raw)]))
        if not anchors:
            # Solo admitir claves de un soporte inequívoco, nunca de filas de muestra.
            sources = [
                s
                for s in finding.get("supports", [])
                if not s.get("needs_review")
                and s.get("category") not in {"historical_petition", "historical_response"}
                and not s.get("tabular_query")
                and not s.get("sheet_name")
                and not (s.get("retrieval_metadata") or {}).get("row_example")
            ]
            if not feedback.get("matrix"):
                keys = {k for s in sources for k in _keys(s.get("quote", ""))}
                if len(keys) == 1:
                    anchors = list(keys)
        if query := field_followup(request, finding, feedback, anchors):
            return query
        return None if feedback.get("matrix") else previous
    if finding.get("status") == "error" or not finding.get("supports"):
        return None
    sufficiency = finding.get("sufficiency") or {}
    gaps = [
        item
        for item in finding.get("missing", [])
        if item.get("stage", "evidence") == "evidence"
        and item.get("basis") != "metadata_only"
        and item.get("reason_code")
        not in {"transcription", "issued_version", "validity", "provenance", "applicability"}
    ]
    if not gaps and not any(
        row.get("status") == "pending" for row in sufficiency.get("requirement_checks", [])
    ):
        return None
    source = "\n".join(
        row.get("quote", "")
        for row in finding["supports"]
        if not row.get("needs_review")
        and row.get("category") not in {"historical_petition", "historical_response"}
        and not row.get("sheet_name") and not row.get("tabular_query")
        and not (row.get("retrieval_metadata") or {}).get("review_only")
    )
    anchors = _keys(source)
    if not anchors:
        return None
    asked = set(_keys(request_text(request)))
    linked = [key for key in anchors if key in asked]
    if asked and not linked:
        return None
    new = [key for key in anchors if key not in asked]
    if len(contract_ids(source)) > 1:
        new = [key for key in new if not contract_ids(key)]
    gap_text = " ".join(
        str(g.get(k) or "")
        for g in gaps
        for k in ("description", "why_unresolved", "affected_claim")
    )
    # El vínculo debe constar en el pasaje y corresponder al faltante.
    # Nunca construir una ampliación solo con una norma sugerida por la IA.
    new = _relevant_keys(new, gap_text)
    wanted = list(dict.fromkeys(_DOCUMENT.findall(_plain_lexical_text(gap_text))))
    if not new and not (wanted and linked):
        return None
    return " ".join([*linked[:3], *new[:2], *wanted[:3]])[:300]


def _covered(finding):
    return {
        r["requirement_id"]
        for r in (finding.get("sufficiency") or {}).get("requirement_checks", [])
        if r.get("status") == "supported"
    }


def supplement(
    request, first, candidates, query, retrieve, assess, check_scope, *,
    external=(), accepted=None, seen=(),
):
    trace = {"status": "no_new_candidates", "added_candidates": 0, "added_supports": 0}
    retained = {**first, "second_search": trace}
    try:
        extra = retrieve(request, query) if query else []
        old = {r["chunk_id"] for r in candidates}
        # La búsqueda local puede incluir la misma constancia que encontró el lector.
        by_chunk = {r["chunk_id"]: r for r in [*(external or ()), *extra]}
        new = [r for key, r in by_chunk.items() if key not in old and key not in seen]
        if not new:
            return retained
        protected = {r["chunk_id"] for r in first.get("supports", [])}
        keep = [r for r in candidates if r["chunk_id"] in protected]
        if len(keep) >= 24 or {r["chunk_id"] for r in keep} != protected:
            trace["status"] = "retained"
            return retained
        rest = [r for r in candidates if r["chunk_id"] not in protected]
        merged = (keep + new + rest)[:24]
        trace["added_candidates"] = sum(r["chunk_id"] not in old for r in merged)
        if check_scope:
            check_scope()
        updated = assess(request, merged)
        if check_scope:
            check_scope()
        chosen = {s["chunk_id"]: s for s in updated.get("supports", [])}
        if (
            updated.get("status") == "error"
            or not _covered(first) <= _covered(updated)
            or not protected <= chosen.keys()
            or not chosen.keys() <= {c["chunk_id"] for c in merged}
            or any(
                prior.get(k) != chosen[prior["chunk_id"]].get(k)
                for prior in first.get("supports", [])
                for k in ("source_id", "sha256", "page", "line_start", "line_end", "quote")
            )
        ):
            # Nunca trasladar índices de cobertura o citas entre dos evaluaciones.
            trace["status"] = "retained"
            return retained
        if accepted is not None:
            accepted.extend(merged)
        trace.update(status="completed", added_supports=len(chosen.keys() - protected))
        return {**updated, "second_search": trace}
    except Exception:
        if check_scope:
            check_scope()  # Los cambios de permisos o de catálogo invalidan ambas rondas.
        trace["status"] = "failed"
        retained["warnings"] = [
            *first.get("warnings", []),
            "No se completó la búsqueda adicional. Se conservó la evaluación anterior.",
        ]
        return retained
