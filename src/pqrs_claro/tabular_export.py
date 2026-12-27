"""Anexo de la matriz institucional. Las filas de SECOP II tienen su propio inventario."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import PureWindowsPath

from .annex_formats import _deterministic, _public
from .models import DomainError
from .secop_export import _CONTACT, _PERSON, _text, _workbook
from .tabular_engine import parse_amount, parse_date
from .tabular_report import reference_counts

_REVIEW = "Dato para revisión"
_ROLE = re.compile(r"\b(?:nombre|cargo|firm[óo]|firmante|supervisor\w*|representante)\b", re.I)
_IDENTITY = re.compile(
    r"\b(?:c[eé]dula|identificaci[oó]n|documento de identidad|correo|tel[eé]fono|"
    r"contacto|celular|direcci[oó]n|cuenta bancaria|nit|pasaporte)\b",
    re.I,
)
_OFFICIAL = re.compile(r"CO1\.(?:PCCNTR|REQ|NTC|BDOS)\.\d{1,14}", re.I)
_COMPARISON = re.compile(
    r"conciliar (?:valor con SECOP \(-?\d+(?:\.\d+)?\)|"
    r"fecha de firma con SECOP \(\d{4}-\d{2}-\d{2}\))",
    re.I,
)
_AMOUNT = re.compile(
    r"^(?:valor (?:total|ejecutado|pendiente|girado)|aporte en (?:dinero|especie))\b", re.I
)
_SUMMARY = (
    ("Año de suscripción", 21),
    ("Filas incluidas", 17),
    ("Filas con valor", 17),
    ("Subtotal del valor reportado", 27),
    ("Filas con giro", 17),
    ("Subtotal de giros reportados", 27),
)


def _clean(value, *, reference=False, match=False, protected=()):
    """Conservar las referencias institucionales sin publicar datos de contacto."""
    if value is None or not str(value).strip():
        return ""
    text = _public(str(value), protected)
    if not text or _IDENTITY.search(text) or _PERSON.search(text):
        return _REVIEW
    if reference and re.fullmatch(r"[\w./-]+", text):
        return text
    checked = _OFFICIAL.sub("", text)
    if match:
        # Fechas y cuantías del cotejo generado por tabular_report._reconcile.
        checked = _COMPARISON.sub("", checked)
    return _REVIEW if _CONTACT.search(checked) else text


def _role_names(data):
    """Evitar que un nombre reservado reaparezca en el objeto o en la contraparte."""
    names = set()
    for field, raw in data.items():
        if not _ROLE.search(field):
            continue
        name = re.split(r"[,;:\n(/|]|\s+-\s+|\bC\.?C\.?\s", str(raw or ""), 1)[0]
        name = _text(name).casefold()
        if len(name) >= 4 and not name.startswith(("no ", "sin ", "n/a")):
            names.add(name)
    return names


def _detail_value(field, raw, columns, protected):
    if raw is None or not str(raw).strip():
        return None
    if _ROLE.search(field) or _IDENTITY.search(field):
        return _REVIEW
    if field == columns["date"] or field.casefold().startswith("fecha "):
        parsed = parse_date(raw)
        if parsed:
            return parsed
    if field in (columns["value"], columns.get("paid")) or _AMOUNT.search(field):
        amount = parse_amount(raw)
        if amount is not None:
            return amount
    return _clean(
        raw, reference=field in (columns["id"], columns.get("process")), protected=protected
    )


def _width(field):
    if field.casefold() == "objeto":
        return 68
    if field.casefold().startswith("fecha "):
        return 19
    return max(25, min(48, len(field) // 2 + 15))


def _details(report, items, fields, pending):
    columns = (("Fila fuente", 14),)
    if pending:
        columns += (("Motivo de revisión", 45),)
    columns += tuple((field, _width(field)) for field in fields)
    # En la hoja de pendientes, compartir celda deja sitio para las 23 columnas originales.
    columns += (
        (("ID y contraste con SECOP II", 58),)
        if pending
        else (("ID oficial SECOP II", 27), ("Contraste con SECOP II", 48))
    )
    rows = []
    for item in items:
        row = [item["excel_row_num"]]
        protected = _role_names(item["data"])
        if pending:
            row.append(_clean(item["reason"]))
        row.extend(
            _detail_value(field, item["data"].get(field), report["columns"], protected)
            for field in fields
        )
        code = _text(item.get("official_id"))
        code = code if _OFFICIAL.fullmatch(code) else ""
        match = _clean(item.get("match"), match=True)
        if pending:
            row.append(" · ".join(filter(None, (code, match))))
        else:
            row.extend([code, match])
        rows.append(row)
    return columns, rows


def _subtotal(group, *, reserved_parties=None, total=False):
    row = ["Total del período" if total else str(group["year"])]
    if reserved_parties is not None:
        party = group.get("party")
        row.append(
            _REVIEW if party in reserved_parties else _clean(party) or "Sin contraparte informada"
        )
    row.append(group["count"])
    for key in ("value", "paid"):
        count = group.get(key + "_count", 0)
        amount = group.get(key)
        row.extend([count, Decimal(str(amount)) if count and amount is not None else None])
    return row


def _notes(report, period, pending):
    columns = report["columns"]
    filename = PureWindowsPath(report["filename"]).name
    notes = [
        [
            "Origen",
            _clean(filename),
            "Hoja "
            + _clean(report["sheet_name"])
            + ". La columna Fila fuente corresponde al número de fila del archivo original.",
        ],
        [
            "Período de suscripción",
            period,
            "Se filtra por la columna "
            + columns["date"]
            + ". El cruce de fechas por sí solo no acredita ejecución durante el período.",
        ],
        [
            "Cobertura parcial",
            _clean(report.get("unit")) or "Según la hoja consultada",
            "Los recuentos corresponden a filas de la matriz. Falta verificar duplicados, "
            "alcance institucional y contratos anteriores que seguían en ejecución.",
        ],
        [
            "Pendientes",
            f"{pending} filas fuera de los subtotales",
            "Revisar el motivo y cotejar las fechas de cada fila con el expediente contractual.",
        ],
        [
            "Valor y giros",
            "Importes en las unidades de la fuente",
            "Los subtotales incluyen solo importes numéricos inequívocos. Una celda vacía "
            "no equivale a cero. Verificar los giros al corte con los soportes de tesorería.",
        ],
        [
            "Contraste con SECOP II",
            "Identificadores informativos",
            "No sumar esta matriz al inventario de SECOP II. Las coberturas pueden superponerse. "
            "Las diferencias de fecha y valor requieren cotejo con el original.",
        ],
        [
            "Números y firmantes",
            "Verificar ambas partes",
            "Falta verificar el número de convenio, el nombre y el cargo de quien firmó por "
            "cada parte cuando la fuente no los distingue. El supervisor no acredita la firma.",
        ],
        [
            "Datos personales",
            _REVIEW,
            "Se reservan los nombres y datos de supervisión para revisión. Las celdas "
            "sin información se dejan vacías.",
        ],
    ]
    if re.fullmatch(r"[a-fA-F0-9]{64}", report.get("sha256", "")):
        notes.append(["Huella del original", "SHA-256", report["sha256"]])
    for warning in report.get("warnings", ()):
        notes.append(["Advertencia de la matriz", "Revisar alcance", _clean(warning)])
    return notes


def _scoped_workbook(report, period, disputed):
    """Matriz depurada. Las exclusiones se documentan sin entregar filas ajenas."""
    records = report["mode"] == "records"
    key = "inicio" if records else "suscripción"
    scope = f"{period} · {report['unit']} · Cobertura parcial"
    fields = report["fields"]
    rows = []
    review = (("Cotejo pendiente", 54),) if disputed else ()
    for item in report["rows"]:
        data = item["data"]
        protected = _role_names(data)
        values = [_detail_value(f, data.get(f), report["columns"], protected) for f in fields]
        if disputed:
            values.append("Discrepancia entre fuentes. Verificar antes de certificar."
                          if item["excel_row_num"] in disputed else None)
        rows.append([item["excel_row_num"], *values])
    sheets = {}
    if not records:
        groups = []
        for group in report["groups"]:
            groups.append([
                group["year"], _clean(group["party"]), group["count"], group["value_count"],
                Decimal(group["value"]) if group["value_count"] else None,
            ])
        sheets["Por contraparte"] = (
            "Subtotales por año y contraparte", scope,
            (_SUMMARY[0], ("Entidad contraparte", 50), *_SUMMARY[1:4]), groups,
        )
    sheets["En período"] = (
        f"Registros con fecha de {key} verificada", scope,
        (("Fila fuente", 14), *((field, _width(field)) for field in fields), *review), rows,
    )
    labels = {
        "outside_scope": "Otra dependencia o contraparte",
        "outside_unit": "Fuera de la dependencia",
        "undated": f"Sin fecha de {key} verificable",
        "earlier": "Fecha anterior",
        "later": "Fecha posterior",
        "unidentified": "Sin referencia o contraparte",
        "duplicate": "Posible duplicado",
        "conflict": "Identificadores contradictorios",
    }
    notes = [
        ["Origen", _clean(PureWindowsPath(report["filename"]).name),
         "Hoja " + _clean(report["sheet_name"]) + ". Fila fuente indica la fila original."],
        ["Huella del original", "SHA-256", report["sha256"]],
        ["Criterio temporal", report["columns"]["date"],
         "La fecha de inicio no acredita la ejecución de todos los contratos del periodo."
         if records else "Las celdas sin cuantía verificable se excluyen del subtotal."],
        ["Cobertura parcial", len(rows), "Filas incluidas tras aplicar los filtros."],
        *[["Exclusiones", count, labels[reason]]
          for reason, count in sorted(report["exclusions"].items()) if count],
    ]
    sheets["Alcance y origen"] = (
        "Criterios y exclusiones", scope,
        (("Tema", 30), ("Referencia", 42), ("Alcance y verificaciones", 78)), notes,
    )
    return _deterministic(_workbook(sheets))


def export_report(report: dict, *, disputed=()) -> bytes:
    """Construir un solo libro para los recuentos y el listado, sin volver a consultar."""
    included = [r for r in report["rows"] if not r.get("reason")]
    if disputed and (report.get("mode") != "records" or
                     not set(disputed) <= {r["excel_row_num"] for r in included}):
        raise DomainError("Las filas en discrepancia no corresponden a la consulta.")
    pending = [r for r in report["rows"] if r.get("reason")]
    fields = list(dict.fromkeys(report["fields"]))
    if not fields or report["totals"]["count"] != len(included):
        raise DomainError("El recuento de la matriz no corresponde al detalle de filas.")
    reserved_parties = set()
    for item in included:
        party = str(item["data"].get(report["columns"]["party"]) or "").strip()
        if _clean(party, protected=_role_names(item["data"])) == _REVIEW:
            reserved_parties.add(party)
    cut = "Corte provisional" if report.get("provisional") else "Período"
    period = f"{cut} del {report['start']} al {report['end']}"
    if report.get("mode"):
        if pending:
            raise DomainError("El anexo acotado contiene filas excluidas.")
        return _scoped_workbook(report, period, disputed)
    subtitle = f"{period}  ·  Cobertura parcial  ·  No sumar al inventario de SECOP II"
    _, by_party = reference_counts(report)
    sheets = {
        "Resumen anual": (
            "Matriz institucional   |   Suscripciones por año",
            subtitle,
            _SUMMARY,
            [*(_subtotal(g) for g in report["years"]), _subtotal(report["totals"], total=True)],
        ),
        "Por contraparte": (
            "Matriz institucional   |   Año de suscripción y contraparte",
            subtitle,
            (
                _SUMMARY[0],
                ("Entidad contraparte", 44),
                *_SUMMARY[1:],
                ("Referencias distintas en origen", 31),
                ("Filas sin referencia", 22),
            ),
            [
                [*_subtotal(g, reserved_parties=reserved_parties), *by_party[g["year"], g["party"]]]
                for g in report["groups"]
            ],
        ),
    }
    for name, items, review in (("En período", included, False), ("Pendientes", pending, True)):
        header = "Filas para revisar fuera de los subtotales" if review else "Filas incluidas"
        for offset in range(0, len(fields), 23):
            key = name if offset == 0 else f"{name} {1 + offset // 23}"
            sheets[key] = (
                f"{header}   |   {len(items)} filas de la matriz",
                subtitle,
                *_details(report, items, fields[offset : offset + 23], review),
            )
    sheets["Alcance y origen"] = (
        "Matriz institucional   |   Criterios de revisión",
        subtitle,
        (("Tema", 30), ("Referencia", 42), ("Alcance y verificaciones", 78)),
        _notes(report, period, len(pending)),
    )
    return _deterministic(_workbook(sheets))
