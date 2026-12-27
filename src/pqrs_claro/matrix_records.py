"""Relaciones parciales por dependencia y contraparte sobre fechas de inicio explícitas."""

from __future__ import annotations

import re

from .corpus_entities import fold_ascii
from .secop_partial import _date_label, pesos
from .tabular_engine import parse_amount, parse_date
from .tabular_report import norm

# Solo un listado con los filtros representables por la matriz. Un modificador
# adicional (estado, monto, semestre, etc.) impide publicar un conjunto más amplio.
_LIST = re.compile(
    r"(?:(?:solicito|se solicita|por favor) )?"
    r"(?:relacionar|relacione|listar|liste|informar|indicar|enumerar|detallar|"
    r"(?:remitir |entregar )?(?:el |un )?(?:listado|relacion|detalle) de) (?:los )?"
    r"(?:contratos|convenios)(?: (?:y|o) (?:contratos|convenios))? interadministrativos "
    r"(?:ejecutados|iniciados) por (?:la |el )?"
    r"(?P<unit>(?:facultad|instituto|escuela|centro|direccion|departamento|unidad) [^,;]+?) "
    r"con (?P<parties>.+?) (?:en|durante|entre) (?:los anos |las vigencias |el ano )?"
    r"(?P<first>20\d{2})(?: (?P<link>y|a|al) (?P<last>20\d{2}))?"
    r"(?:,? (?:indicando|con|incluyendo|detallando|que incluya) (?P<fields>.+?))?\.?"
)
_LIST_FIELDS = {
    "numero", "identificador", "referencia", "objeto", "valor", "valor total",
    "valor contractual", "estado", "estado reportado", "contraparte", "fecha de inicio",
}
_COLUMNS = {
    "start": {"fecha del acta de inicio", "fecha de inicio", "fecha de inicio de ejecucion"},
    "object": {"objeto", "objeto del contrato", "objeto contractual", "objeto del convenio"},
    "status": {"estado", "estado del contrato", "estado del convenio", "estado reportado"},
}


def _plan(value):
    text = " ".join(fold_ascii(value).lower().split())
    match = _LIST.fullmatch(text)
    if not match:
        return None
    if match["fields"]:
        for label in re.split(r", | y | e ", match["fields"]):
            if norm(re.sub(r"^(?:su|el|la) ", "", label)) not in _LIST_FIELDS:
                return None
    first = int(match["first"])
    last = int(match["last"] or first)
    if last < first or (match["link"] == "y" and last > first + 1):
        return None  # dos años discontinuos no describen el periodo intermedio
    names = re.split(r"(?:, | y (?=(?:el|la|los|las) ))", match["parties"])
    parties = [norm(re.sub(r"^(?:el|la|los|las) ", "", name)) for name in names]
    if not all(parties) or len(set(parties)) != len(parties):
        return None
    return dict(start=f"{first}-01-01", end=f"{last}-12-31", provisional=False,
                unit=norm(match["unit"]), parties=sorted(parties))


def records_plan(request):
    """Preferir el mandato literal y descartar discrepancias con la identificación."""
    description = _plan(request.get("description") or "")
    refs = request.get("source_refs") or []
    if len(refs) == 1:
        quote = refs[0].get("quote") or ""
        # Una referencia puede comenzar con el número de punto y un epígrafe.
        body = re.sub(r"^\s*\d+[.)]\s*", "", quote).strip()
        original = _plan(body)
        if not original and ":" in body:
            original = _plan(body.split(":", 1)[1])
        if original:
            return original if description in (None, original) else None
        if re.search(r"\b(?:ejecutados|iniciados) por\b", body, re.I):
            return None  # el extracto original puede contener otro filtro
    return description


def select_records(plan, rows, cols):
    """Filtrar antes del cálculo y de la exportación, sin usar coincidencias parciales."""
    if not cols.get("unit") or not plan.get("unit") or not plan.get("parties"):
        raise ValueError("La matriz no permite delimitar la dependencia y las contrapartes.")
    headers = {key for row in rows for key in row["data"]}
    selected = {}
    for field, labels in _COLUMNS.items():
        choices = [key for key in headers if norm(key) in labels]
        if len(choices) != 1:
            raise ValueError("La matriz no identifica sin ambigüedad el inicio, objeto y estado.")
        selected[field] = choices[0]
    start = selected.pop("start")
    cols.update(selected)
    filtered = [
        row for row in rows
        if norm(row["data"].get(cols["unit"])) == plan["unit"]
        and norm(row["data"].get(cols["party"])) in plan["parties"]
    ]
    return filtered, start, {"outside_scope": len(rows) - len(filtered)}


def records_paragraphs(s, cid, *, disputed=()):
    """Atribuir lo consignado en cada fila sin certificar ejecución ni pagos."""
    from .tabular_export import _clean

    rows, cols = s["records"], s["columns"]
    if not rows:
        return []
    intro = (
        f"La matriz de la dependencia {s['unit']} registra {len(rows)} instrumentos "
        "con fecha de inicio entre el "
        f"{_date_label(s['start'])} y el {_date_label(s['end'])}. "
        "Esta relación parcial no acredita todos los contratos ejecutados en ese periodo. "
        "Falta cotejar los que pudieron iniciarse antes o carecen de fecha comprobable."
    )
    lines = [intro]
    if len(rows) > 20:
        lines.append("El desglose por instrumento y contraparte figura en el anexo de la matriz.")
    for row in (rows if len(rows) <= 20 else []):
        data = row["data"]
        started = parse_date(data.get(cols["date"]))
        if not started or not s["start"] <= started.isoformat() <= s["end"]:
            return []
        amount = parse_amount(data.get(cols["value"]))
        party, ref, obj, status = (
            _clean(data.get(cols[k]), reference=k == "id")
            for k in ("party", "id", "object", "status")
        )
        if not party or not ref:
            return []
        if row["excel_row_num"] in disputed:
            lines.append(
                f"{party}, instrumento {ref} (fila {row['excel_row_num']}). "
                "Los datos de esta fila quedan pendientes de cotejo por una discrepancia "
                "entre las fuentes."
            )
            continue
        value = (f"El valor reportado es de {pesos(amount)}." if amount is not None
                 else "La cuantía está por verificar.")
        lines.append(
            f"{party}, instrumento {ref} (fila {row['excel_row_num']}). "
            f"La matriz registra el inicio el {_date_label(started.isoformat())}. "
            f"{value} Objeto registrado – {obj.rstrip('.') or 'sin dato'}. "
            f"Estado informado – {status.rstrip('.') or 'sin dato'}."
        )
    excluded = s["exclusions"]
    undated = excluded.get("undated", 0)
    outside = excluded.get("earlier", 0) + excluded.get("later", 0)
    other = sum(excluded.get(k, 0) for k in ("unidentified", "conflict", "duplicate"))
    if undated or outside or other:
        lines.append(
            "De las filas de las contrapartes consultadas, se excluyeron las que no "
            f"tienen inicio verificable ({undated}), las que están fuera del periodo "
            f"({outside}) y las que presentan problemas de identificación o duplicidad ({other})."
        )
    return [dict(text=text, cited_chunk_ids=[cid]) for text in lines]
