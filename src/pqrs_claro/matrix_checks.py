"""Conciliar el cotejo de una fila con el cálculo posterior del libro autorizado."""

import re

from .evidence_contract import normalize_item, request_scope, source_version
from .source_scope import _plain_lexical_text


def _calculation(item, request, finding, anchor):
    """Solo sustituir el encargo de agregar la misma hoja, nunca un control mixto."""
    linked = set(item.get("linked_chunk_ids", []))
    sheet = anchor["chunk_id"].rsplit(":r", 1)[0]
    rows = {
        s["chunk_id"] for s in finding["supports"]
        if source_version(s) == source_version(anchor)
        and s["chunk_id"].startswith(sheet + ":r") and not s.get("needs_review")
    }
    if (item.get("basis") != "content_gap" or item.get("kind") != "fact"
            or item.get("stage") != "evidence"
            or item.get("reason_code") not in {"fact_confirmation", "document_search"}
            or item.get("resolution") != {"status": "open"}
            or item.get("request_ids") != [request["id"]]
            or item.get("scope_key") != request_scope(request)
            or item.get("linked_source_ids") != [anchor["source_id"]]
            or item.get("source_versions") != [source_version(anchor)]
            or not linked or not linked <= rows):
        return False
    # Solo propuestas inequívocas del lector, nunca controles introducidos por un funcionario.
    fields = ("description", "affected_claim", "why_unresolved", "basis")
    if not any(
        all(g.get(k) == item.get(k) for k in fields)
        and set(g.get("source_chunk_ids", [])) == linked
        for g in finding["sufficiency"].get("evaluated_gaps", [])
    ):
        return False
    text = _plain_lexical_text(item["description"])
    claim = _plain_lexical_text(item.get("affected_claim") or "")
    task = text + " " + claim
    plan = anchor["tabular_query"]["plan"]
    years = {int(y) for y in re.findall(r"\b20\d\d\b", task)}
    expected = set(range(int(plan["start"][:4]), int(plan["end"][:4]) + 1))
    return bool(
        (not years or years == expected)
        and re.search(r"\b(?:matriz|hoja|filas|excel|registros)\b", text)
        and re.search(r"\b(?:contrapartes?|por entidad)\b", task)
        and re.search(r"\b(?:agrup|desglos|desagreg|totaliz|sumar|contar|calcular|conteo)\w*", text)
        and re.search(r"\b(?:valor|valores|cuantia|monto|total|numero|cantidad|conteo)\b", task)
        and not re.search(
            r"\b(?:pag\w*|giro\w*|ejecu\w*|adici\w*|vigen\w*|firmantes?|autenti\w*|"
            r"modalidad\w*|cobertura|duplic\w*|exhaustiv\w*|faltante\w*|comproban\w*|"
            r"liquida\w*|actas?|secop|legal\w*|certifi\w*|expediente\w*|semestre\w*|"
            r"trimestre\w*|mensual\w*|moneda\w*|excep\w*|exclu\w*|adjudic\w*|"
            r"compar\w*|contrast\w*|concilia\w*|diferenci\w*|idoneidad|entreg\w*|"
            r"soportes?|acredit\w*|anex\w*|impuest\w*|presupuest\w*|firmas? digitales?|"
            r"localiz\w*|buscar|obten\w* (?:el |la )?(?:archivo|documento|original|copia)|"
            r"documentos?|archivos?|original(?:es)?|copias?)\b",
            task,
        )
    )


def reconcile_grouping(request, finding, reproduce):
    """Dejar constancia del cálculo sin declarar completa la respuesta ni alterar el lector."""
    if (finding.get("request_id") != request["id"] or finding.get("human_decisions")
            or (finding.get("tabular_result") or {}).get("mode") != "grouped"
            or (finding.get("analysis_diagnostic") or {}).get("code")
            not in {"validated", "validated_after_repair"}
            or not finding.get("checks") or not finding.get("sufficiency")):
        return finding
    anchor = finding["supports"][0]
    checked = [c for c in finding["checks"] if c in finding["missing"]
               and _calculation(c, request, finding, anchor)]
    if not checked:
        return finding
    report = reproduce()
    totals = report["totals"]
    missing = totals["count"] - totals["value_count"]
    description = "Verificar la modalidad de los instrumentos y la cobertura de la matriz."
    if missing:
        description += f" Verificar las cuantías faltantes ({missing} de {totals['count']} filas)."
    residual = normalize_item(request, {
        "kind": "fact", "basis": "content_gap", "stage": "evidence",
        "reason_code": "fact_confirmation", "description": description,
        "linked_chunk_ids": [anchor["chunk_id"]], "linked_source_ids": [anchor["source_id"]],
    }, [anchor])
    reason = (
        f"Se reprodujo la agrupación por año y contraparte sobre {totals['count']} filas "
        f"con fecha de suscripción en el periodo. Hay {totals['value_count']} cuantías "
        "verificadas. El cálculo es parcial."
    )
    decisions = [dict(original=c, decision="matrix_calculated", reason=reason,
                      report_hash=anchor["tabular_query"]["report_hash"],
                      replacement=residual["check_key"]) for c in checked]
    return {
        **finding,
        "summary": reason + " " + description,
        "gap_decisions": [*finding.get("gap_decisions", []), *decisions],
        "checks": [c for c in finding["checks"] if c not in checked] + [residual],
        "missing": [c for c in finding["missing"] if c not in checked] + [residual],
        "warnings": [w for w in finding.get("warnings", [])
                     if w not in {c["description"] for c in checked}],
    }
