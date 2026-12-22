"""Presencia de datos en las filas admitidas del informe contractual."""

from __future__ import annotations

import re

from .field_review import _present
from .tabular_engine import parse_amount, parse_date
from .tabular_report import norm

# Una columna sin parte expresa no acredita el dato de ninguno de los dos lados.
_HEADERS = {
    "supervisor_entity": r"supervisor (?:(?:por|de) )?(?:la )?entidad",
    "supervisor_counterparty": r"supervisor (?:(?:por|de) )?(?:la )?contraparte",
    "duration_initial": r"plazo inicial",
    "duration_final": r"plazo final",
    "guarantee": r"fecha de aprobacion de (?:las )?garantias",
    "start": r"fecha del acta de inicio",
    "executed": r"valor ejecutado",
    "balance": r"(?:valor|saldo) pendiente por ejecutar",
    "fee": r"porcentaje o valor reconocido a (?:la )?contraparte por administracion(?: .*)?",
    "status": r"estado",
    "object": r"objeto(?: del (?:convenio|contrato))?",
}
for _kind, _label in (("cash", "dinero"), ("kind", "especie")):
    for _side, _who in (("entity", "entidad"), ("counterparty", "contraparte")):
        _HEADERS[f"{_kind}_{_side}"] = rf"aporte en {_label} (?:de )?(?:la )?{_who}(?: valorado)?"
_AMOUNTS = {
    "executed",
    "balance",
    "cash_entity",
    "cash_counterparty",
    "kind_entity",
    "kind_counterparty",
}
_GROUPS = {
    "supervisor_both": ("supervisor_entity", "supervisor_counterparty"),
    "duration_both": ("duration_initial", "duration_final"),
    "contribution_all": ("cash_entity", "cash_counterparty", "kind_entity", "kind_counterparty"),
}


def _columns(headers):
    # El importador desambigua títulos repetidos mediante sufijos como "_2".
    fields = [(name, norm(re.sub(r"_\d+$", "", name))) for name in headers]
    for key, pattern in _HEADERS.items():
        matches = [name for name, title in fields if re.fullmatch(pattern, title)]
        if len(matches) == 1:
            yield key, matches[0]


def coverage(report) -> dict:
    """Contar cada columna por separado. Una clave ausente indica esquema no resuelto."""
    columns = dict(_columns(report["fields"]))
    groups = {k: set(names) for k, names in _GROUPS.items() if set(names) <= columns.keys()}
    counts = dict.fromkeys(["period_rows", *columns, *groups], 0)
    counts.update({k + "_zero": 0 for k in columns if k in _AMOUNTS})
    for row in report["rows"]:
        if row["reason"]:
            continue
        counts["period_rows"] += 1
        found = set()
        for key, name in columns.items():
            value = row["data"].get(name)
            if key in _AMOUNTS:
                amount = parse_amount(value)
                counts[key + "_zero"] += int(amount == 0)
                present = amount is not None
            elif key in ("guarantee", "start"):
                present = parse_date(value) is not None
            else:
                present = _present(value, key)
            if present:
                counts[key] += 1
                found.add(key)
        for key, names in groups.items():
            counts[key] += int(names <= found)
    return counts


def _rows(n):
    return "1 fila" if n == 1 else f"{n} filas"


def paragraphs_from_coverage(counts) -> list[str]:
    """Redactar solo recuentos del periodo, sin atribuir identidades ni desembolsos."""
    n = counts.get("period_rows") if isinstance(counts, dict) else None
    if (
        type(n) is not int
        or n < 1
        or any(type(v) is not int or not 0 <= v <= n for v in counts.values())
    ):
        return []
    for k in _AMOUNTS:
        if counts.get(k + "_zero", 0) > counts.get(k, 0):
            return []
    for k, names in _GROUPS.items():
        if k in counts:
            sides = [counts.get(name, -1) for name in names]
            if not sum(sides) - n * (len(names) - 1) <= counts[k] <= min(sides):
                return []
    scope = []
    finance = []

    def pair(output, first, second, title, other):
        if first in counts and second in counts:
            output.append(f"{title} en {_rows(counts[first])} y {other} en {counts[second]}.")

    pair(
        scope,
        "supervisor_entity",
        "supervisor_counterparty",
        "Hay datos de supervisión de la entidad",
        "de la contraparte",
    )
    if "supervisor_both" in counts:
        scope.append(f"En {_rows(counts['supervisor_both'])} figuran ambos datos.")
    pair(scope, "duration_initial", "duration_final", "El plazo inicial figura", "el final")
    pair(
        scope,
        "guarantee",
        "start",
        "La fecha de aprobación de garantías consta",
        "la del acta de inicio",
    )
    pair(
        finance,
        "executed",
        "balance",
        "La matriz informa el valor ejecutado",
        "el saldo pendiente por ejecutar",
    )
    if finance and counts.get("balance_zero"):
        zeros = counts["balance_zero"]
        finance.append(
            f"De ellas, {_rows(zeros)} {'indica' if zeros == 1 else 'indican'} saldo cero."
        )
    for key, kind in (("cash", "dinero"), ("kind", "especie")):
        pair(
            finance,
            key + "_entity",
            key + "_counterparty",
            f"Los aportes en {kind} de la entidad figuran con importe",
            "los de la contraparte",
        )
    if "fee" in counts:
        finance.append(f"La columna de administración contiene datos en {_rows(counts['fee'])}.")
    if finance:
        finance.append("Los campos sin dato no se computan como cero.")
    result = [" ".join(lines) for lines in (scope, finance) if lines]
    if result:
        result[0] = (
            f"Se revisaron {n} filas del periodo. " + result[0]
            if n > 1
            else ("Se revisó una fila del periodo. " + result[0])
        )
    return result


def paragraphs(report) -> list[str]:
    return paragraphs_from_coverage(coverage(report))


def additional_breakdown(trace):
    """Cruces reproducibles a partir de la misma hoja y el mismo intervalo del informe."""
    summary = trace.get("summary", {})
    period = summary.get("totals", {})
    n = period.get("count")
    if type(n) is not int or n < 1:
        return ""
    if trace.get("purpose") == "detail":
        c = trace.get("coverage_3b", {})
        if c.get("period_rows") != n or not paragraphs_from_coverage(c):
            return ""
        if not {"contribution_all", "duration_both", "status"} <= c.keys():
            return ""
        return (
            f"De las {n} filas del periodo, en {c['contribution_all']} se consignan los "
            "cuatro importes de aportes en dinero y en especie de ambas partes. "
            f"En {c['duration_both']} constan tanto el plazo inicial como el final y en "
            f"{c['status']} se informa el estado del instrumento. "
            "Los aportes consignados requieren cotejo independiente con los pagos."
        )
    if trace.get("purpose") != "summary" or not period.get("paid_count"):
        return ""
    groups = summary.get("years", [])
    if not 1 <= len(groups) <= 10:
        return ""
    total = paid = 0
    years = set()
    parts = []
    for group in groups:
        year, count, filled = group.get("year"), group.get("count"), group.get("paid_count")
        if (
            not isinstance(year, str)
            or not re.fullmatch(r"[12]\d{3}", year)
            or year in years
            or type(count) is not int
            or type(filled) is not int
            or not 0 <= filled <= count
            or not count
        ):
            return ""
        total += count
        paid += filled
        years.add(year)
        parts.append(f"{filled} de {count} en {year}")
    if total != n or paid != period["paid_count"] or paid == n:
        return ""
    remainder = "la fila restante" if n - paid == 1 else f"las {n - paid} filas restantes"
    counts = ", ".join(parts[:-1]) + " y " + parts[-1] if len(parts) > 1 else parts[0]
    return (
        f"Por año de firma, las filas con importe de giro informado son {counts}. "
        f"En {remainder} falta el importe. "
        "La ausencia del dato impide determinar el total girado por año y contraparte."
    )
