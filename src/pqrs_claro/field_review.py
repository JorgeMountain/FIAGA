"""Cobertura por campo de la petición. La suficiencia se decide con citas, no por similitud."""

from __future__ import annotations

import re
from collections import Counter

from .field_routing import BY_NAME, flat, route
from .tabular_engine import parse_amount

_MISSING = re.compile(
    r"^(?:s d|n a|n d|na|no (?:registra|reportado|informado|aplica|disponible)|"
    r"sin (?:dato|informacion|registro)|pendiente|por (?:verificar|confirmar))$"
)
# Cada concepto monetario necesita una columna propia. Los títulos parecidos sirven para
# orientar el buscador pero no acreditan un importe ni una transferencia.
_STRICT = {
    "amount": "value",
    "paid": "paid",
    "process": "process",
    "reference": "id",
    "signed": "date",
    "party": "party",
}
_HINTS = {
    "executed": r"^valor ejecutado\b",
    "balance": r"^(?:valor pendiente|saldo)\b",
    "status": r"^estado\b",
    "start": r"^fecha (?:del acta de )?inicio\b",
    "signature": r"^(?:nombre y cargo de quien firmo|firmante)\b",
    "object": r"^objeto\b",
    "supervisor": r"^supervisor\b",
    "duration": r"^plazo\b",
    "fee": r"^(?:porcentaje|valor) .*administracion",
    "guarantee": r"^fecha .*garantias?\b",
    "contribution": r"^aporte (?:en|de)\b",
    "published": r"^fecha (?:de )?publicacion\b",
}


def requested(request):
    return route(" ".join(str(request.get(k) or "") for k in ("title", "description")))


def _present(value, field):
    if field in ("amount", "paid", "executed", "balance"):
        return parse_amount(value) is not None
    word = flat(str(value)) if value is not None else ""
    return bool(word and not _MISSING.fullmatch(word))


def period_process_count(report):
    col = report["columns"].get("process")
    return (
        sum(_present(r["data"].get(col), "process") for r in report["rows"] if not r["reason"])
        if col
        else 0
    )


def matrix_coverage(request, report):
    """Solo filas admisibles para el periodo. Una celda ausente no representa un cero."""
    rows = [r for r in report["rows"] if not r["reason"]]
    counts = {}
    for field in requested(request).fields:
        if field in _STRICT:
            col = report["columns"].get(_STRICT[field])
            cols = [col] if col else []
        elif field in _HINTS:
            cols = [c for c in report["fields"] if re.search(_HINTS[field], flat(c))]
        else:
            continue
        # Si se piden ambas partes o plazos, conservar los huecos de columnas complementarias.
        present = (
            sum(all(_present(row["data"].get(c), field) for c in cols) for row in rows)
            if cols
            else 0
        )
        counts[field] = {"reported_rows": present, "rows": len(rows), "columns": len(cols)}
    return counts


def field_review(request, finding):
    """Informe auxiliar sin texto libre, valores personales ni decisiones de aprobación."""
    plan = requested(request)
    if not plan.fields or finding.get("status") == "error":
        return {}
    summary = finding.get("tabular_result") or {}
    cross = summary.get("reconciliation", {})
    counts = finding.get("matrix_coverage", {})
    references = Counter()
    review = Counter()
    for item in finding.get("supports", []):
        if any(
            item.get(key) for key in ("tabular_query", "sap_citation", "dossier_citation")
        ) or item.get("category") in {
            "historical_petition",
            "historical_response",
            "previous_response",
        }:
            continue
        seen = flat(item.get("quote", ""))
        for field in plan.fields:
            if BY_NAME[field].pattern.search(seen):
                (review if item.get("needs_review") else references)[field] += 1
    rows = {}
    for k in plan.fields:
        item = counts.get(k, {})
        state = "sin_verificar"
        if review[k]:
            state = "requiere_revision"
        if references[k]:
            state = "cita_candidata"
        if item:
            state = "dato_parcial" if item["reported_rows"] < item["rows"] else "dato_reportado"
        if k == "count" and summary:
            state = "dato_parcial"
        if k == "paid" and (summary or references[k] or review[k]):
            state = "verificar_giros"
        if (
            k == "amount"
            and cross.get("value_conflicts")
            or k == "signed"
            and cross.get("date_conflicts")
        ):
            state = "conciliar"
        rows[k] = dict(
            label=BY_NAME[k].label,
            sources=list(BY_NAME[k].sources),
            state=state,
            candidate_passages=references[k],
            **item,
        )
    verified = [r for r in finding.get("secop_lookups", []) if r.get("status") == "verified"]
    result = dict(fields=rows, verified_secop=len(verified))
    if summary:
        result["matrix"] = {
            **{
                k: finding[k]
                for k in ("treasury_review", "project_review", "dossier_review", "archive_review")
                if finding.get(k)
            },
            **({"sap_review": finding["sap_review"]} if finding.get("sap_review") else {}),
            **(
                {"financial_review": finding["financial_review"]}
                if finding.get("financial_review")
                else {}
            ),
            "period_rows": summary["totals"]["count"],
            "all_rows": summary["all_rows"]["count"],
            "earlier": summary["earlier"],
            "undated": summary["undated"],
            "secop_matches": cross.get("matched", 0),
            "value_conflicts": len(cross.get("value_conflicts", [])),
            "date_conflicts": len(cross.get("date_conflicts", [])),
        }
    return result


def finalize_fields(request, finding):
    fields = field_review(request, finding)
    if not fields:
        return finding
    result = {**finding, "field_review": fields}
    if _payment_gap(request, finding):
        gap = dict(
            kind="document",
            basis="unavailable_document",
            stage="evidence",
            reason_code="document_search",
            description="Verificar el giro con el comprobante de tesorería vinculado al contrato. "
            "La factura, la orden y el valor contratado no acreditan el desembolso.",
        )
        result["status"] = "needs_evidence"
        result["missing"] = [*finding.get("missing", []), gap]
        fields["fields"]["paid"]["state"] = "verificar_giros"
    return result


def field_followup(request, finding, feedback, anchors):
    """Una sola ampliación local. Nunca construir un ID a partir de una fila de ejemplo."""
    if not feedback or finding.get("status") == "error":
        return None
    fields = feedback["fields"]
    matrix = feedback.get("matrix")
    payment = fields.get("paid")
    if anchors and payment and _payment_gap(request, finding):
        wanted = ["paid"]
    elif matrix and payment and payment.get("reported_rows", 0) < payment.get("rows", 0):
        # Pedir soportes del mismo universo, sin tomar el ID de la primera fila como filtro.
        if not anchors:
            text = flat(" ".join(str(request.get(k) or "") for k in ("description", "title")))
            subject = "convenios interadministrativos" if "convenio" in text else "contratos"
            years = list(dict.fromkeys(re.findall(r"\b20\d{2}\b", text)))[:2]
            anchors = [subject, *years]
        wanted = ["paid"]
        if "executed" in fields:
            wanted.append("executed")
    else:
        if (
            not anchors
            or len(anchors) > 3
            or not (
                finding.get("status") in {"needs_evidence", "no_matches"} or finding.get("missing")
            )
        ):
            return None
        evidence = [
            item
            for item in finding.get("missing", [])
            if item.get("stage", "evidence") == "evidence"
            and item.get("reason_code")
            not in {"validity", "issued_version", "applicability", "transcription", "provenance"}
            and item.get("basis") != "metadata_only"
        ]
        if finding.get("supports") and not evidence and not matrix:
            return None
        wanted = [
            k
            for k in (
                "paid",
                "executed",
                "balance",
                "settled",
                "changes",
                "start",
                "signature",
                "guarantee",
                "duration",
                "supervisor",
                "amount",
                "process",
                "published",
            )
            if k in fields and fields[k]["state"] not in {"cita_candidata", "dato_reportado"}
        ]
    if not wanted:
        return None
    return " ".join([*anchors[:3], *(BY_NAME[k].hint for k in wanted[:2])])[:300]


def filter_transactions(candidates, eligible_ids):
    from .secop_preparation import contract_ids

    allowed = []
    for row in candidates:
        if row.get("category") in {
            "historical_petition",
            "historical_response",
            "previous_response",
        }:
            continue
        quote = row.get("quote", "")
        ids = contract_ids(quote)
        if len(ids) == 1 and ids[0] in eligible_ids and BY_NAME["paid"].pattern.search(flat(quote)):
            allowed.append(row)
    return allowed


_GIRO = re.compile(
    r"\b(?:valor (?:efectivamente )?(?:pagado|girado|desembolsado)|"
    r"cuanto (?:se )?(?:pago|giro|desembolso)|pagos? (?:efectivos?|realizados?)|"
    r"giros? (?:efectivos?|realizados?)|(?:efectivamente|realmente) (?:pagado|girado)|"
    r"comprobantes? de (?:egreso|pago|giro))\b"
)
_RECEIPT = re.compile(
    r"\b(?:comprobante de (?:egreso|pago|giro)|transferencia (?:realizada|exitosa)|"
    r"tesoreria (?:pago|giro|desembolso))\b"
)


def _payment_gap(request, finding):
    from .retrieval_local import _identifiers

    plan = requested(request)
    if "paid" not in plan.fields or not plan.contract or finding.get("tabular_result"):
        return False
    raw = " ".join(str(request.get(k) or "") for k in ("title", "description"))
    if not _GIRO.search(flat(raw)) or finding.get("status") != "references_found":
        return False
    asked = _identifiers(raw)
    for item in finding.get("supports", []):
        if (
            item.get("needs_review")
            or item.get("sheet_name")
            or item.get("category")
            in {
                "historical_response",
                "historical_petition",
                "previous_response",
                "normative",
                "regulation",
            }
        ):
            continue
        quote = item.get("quote", "")
        body = flat(quote)
        if not _RECEIPT.search(body) or re.search(
            r"\b(?:pendiente|sin pago|anulad\w*|reversad\w*|solicitud|no se|borrador|modelo)\b",
            body,
        ):
            continue
        if not re.search(
            r"(?:\$|\b(?:cop|pesos|valor (?:pagado|girado)|importe)\b)\s*[:$]?\s*\d", quote, re.I
        ):
            continue
        links = _identifiers(quote)
        if asked and all(links.get(k) == refs and len(refs) == 1 for k, refs in asked.items()):
            return False
    return True
