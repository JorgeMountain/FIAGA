"""Proyecciones de libros del Archivo general, con coordenadas y datos estáticos."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from lxml import etree

from pqrs_claro.corpus_master import doc_id_from_sha256
from pqrs_claro.corpus_tabular import _resolve_workbook_sheets, extract_xlsx_file
from pqrs_claro.financial_recovery import _check_book
from pqrs_claro.financial_sheets import (
    _CORPORATE,
    _PAYROLL,
    _kind,
    _sensitive_digits,
    _skip_cells,
    _value,
    _write,
)
from pqrs_claro.tabular_engine import parse_date
from pqrs_claro.wave2_convert import converted_path
from pqrs_claro.wave3_financial import _flat, _private
from scripts.wave4_recover import _TOPIC_EXTRA, _hints, _publish, _transfer_fields
from scripts.wave5_sheets import _TOPIC, _hash

_ACCOUNT = re.compile(
    r"\b(?:acreedor|ident fis|deudor|nit|id|identificacion|documento identidad|"
    r"cc|celular|tel|cuenta bancaria|identidad|cedula|telefono|cuenta ahorro)\b"
)
_TRANSFER = "codigo del proyecto pagador"
_CODE = re.compile(
    r"(?:ASCON|EDNOF|BUPPE|ALF|PI)[ _-]?\d{2,4}[-_/]\d{2,6}|"
    r"CV\d{7,9}|(?:21\d{6}-)?\d{2}(?:[A-Z]\d{4}|\d{4})-PS-\d{3,6}(?:-20\d{2})?|"
    r"(?:45|46|80)\d{8}(?: de 20\d{2})?|(?:[a-z]{1,5}-)?\d{1,7}(?:-|/| de )20\d{2}",
    re.I,
)
_RUBRO = re.compile(
    r"(?:total(?: de)?(?: egresos| ingresos| gastos)?|materiales(?: y suministros)?|"
    r"gastos generales|equipos|imprevistos|gastos operativos|transporte|"
    r"administracion|gastos administrativos|inversion|costos indirectos|"
    r"costos directos|gastos de operacion|gastos de viaje|servicios tecnicos|"
    r"suministros|servicios publicos|compra de equipos|ingresos|egresos)"
)
_STRICT_NAMES = {
    "fecha terminacion": "date",
    "fecha de terminacion": "date",
    "fecha inicio": "date",
    "fecha de inicio": "date",
    "fecha de suscripcion del contrato": "date",
    "duracion del contrato meses": "duration",
    "duracion total dias": "duration",
    "numero de convenio o contrato siuu reune buppe": "contract",
    "n contrato": "contract",
    "nombre de la entidad contratante": "party",
    "nombre del contratante o aliado": "party",
    "valor del contrato": "amount",
    "valor del anticipo": "amount",
    "total iva incluido": "amount",
    "valor comprometido": "amount",
    "disponibilidad": "amount",
    "presupuesto inicial": "amount",
    "rubro de egresos": "budget",
    "rubro de ingresos": "budget",
    "n cdp": "cdp",
    "codigo del proyecto": "project",
    "elemento pep": "project",
    "comprobante de ingreso": "doc",
    "texto tipo de valor": "movement",
    "tipo de movimiento": "movement",
    "documento referencia sap": "doc",
    "n documento de pago": "doc",
    "referencia sap": "doc",
    "numero de soporte": "doc",
    "tipo de soporte": "movement",
    "tipo de contrato": "category",
}
_MOVE = {
    "pagos",
    "pago",
    "ingreso",
    "egreso",
    "factura",
    "comprobante de pago",
    "reintegro",
    "comprobante de egreso",
    "contrato",
    "compromiso",
    "orden de pago",
    "orden de compra",
    "comprobante de ingreso",
    "gastos",
    "anulado",
    "obligacion",
    "registro",
    "devolucion",
    "reversa",
    "anticipo",
    "nota credito",
    "nota debito",
    "documento de pago",
}
_CATEGORY = {
    "contrato interadministrativo",
    "contrato de prestacion de servicios",
    "convenio",
    "orden de compra",
    "contrato de compraventa",
    "contrato de obra",
}
_IGNORE = re.compile(
    r"\b(?:estudiante|historia clinica|cuota alimentaria|nomina|salario|"
    r"vacaciones|incapacidad|libranza|salud y pension|extracto bancario|"
    r"vinculacion laboral|liquidacion laboral|pago de viaticos|reintegro viatico)\b"
)


@lru_cache(maxsize=4096)
def _role(label):
    k = _flat(label).strip()
    if len(label) > 110 or _private(label, k):
        return ""
    return _STRICT_NAMES.get(k) or _kind(label)


def _allowed(kind, value):
    if not value or len(value) > 155 or value[0] in "=+@":
        return False
    if kind == "party":
        return _value(kind, value) and _CORPORATE.search(_flat(value))
    if kind == "date":
        return bool(
            re.fullmatch(
                r"(?:\d{4}-\d\d-\d\d|\d{1,2}[./-]\d{1,2}[./-]\d{4}|"
                r"\d{1,2} de [a-zA-Z]{3,10} de 20\d{2})",
                value,
            )
            and parse_date(value)
        )
    if kind == "contract":
        return bool(
            _CODE.fullmatch(value)
            or re.fullmatch(r"CO1\.(?:PCCNTR|REQ)\.\d{4,14}", value, re.I)
            or re.fullmatch(r"\d{3,8}", value)
        )
    if kind == "project":
        return bool(_CODE.fullmatch(value) or _value(kind, value))
    if kind == "cdp":
        return re.fullmatch(
            r"(?:CDP[- ]*)?\d{5,10}(?:\s*[/,;]\s*(?:CDP[- ]*)?\d{5,10})?", value, re.I
        )
    if kind == "duration":
        return re.fullmatch(r"[1-9]\d{0,3}(?:[.,]\d{1,3})?", value)
    if kind == "movement":
        return _flat(value).strip() in _MOVE
    if kind == "budget":
        return _RUBRO.fullmatch(_flat(value).strip())
    if kind == "category":
        return _flat(value).strip() in _CATEGORY
    return _value(kind, value)


def _choose(data, roles, ids, blocked):
    if _PAYROLL.search(_flat(" ".join(data.values()))):
        return {}
    secret = _sensitive_digits(data, ids)
    cells = {}
    for label, (index, kind) in roles.items():
        value = data.get(label)
        if index in blocked or not _allowed(kind, value):
            continue
        if secret and re.sub(r"\D", "", value) in secret:
            continue
        cells[index] = value
    kinds = {kind for idx, kind in roles.values() if idx in cells}
    if not (
        kinds & {"contract", "doc", "project", "cdp", "budget"}
        and kinds & {"amount", "date", "duration"}
        and len(kinds) >= 2
    ):
        return {}
    if "budget" in kinds and "amount" not in kinds:
        return {}
    if "amount" in kinds and not (kinds & {"contract", "doc", "project", "cdp", "budget"}):
        return {}
    return cells


def _sheet(sheet, archive, member):
    labels = sheet.columns
    headings = [_flat(h).strip() for h in labels]
    if _IGNORE.search(" ".join([_flat(sheet.sheet_name), *headings])):
        return {}
    transfer = _TRANSFER in headings and "valor de la transferencia" in headings
    roles = {h: (i, _role(h)) for i, h in enumerate(labels) if _role(h)}
    kinds = {k for _, k in roles.values()}
    if not transfer and (
        not kinds & {"contract", "doc", "project", "cdp", "budget"}
        or not kinds & {"amount", "date", "duration"}
    ):
        return {}
    hidden, skip = _skip_cells(archive, member)
    head = sheet.header_row_num
    if skip.get(head, ()) is None:
        return {}
    blocked = hidden | set(skip.get(head, ()))
    ids = {h for h in labels if h not in roles and _ACCOUNT.search(_flat(h))}
    rows = {}
    for number, data, _ in sheet.rows:
        if skip.get(number, ()) is None or number <= head:
            continue
        omitted = blocked | set(skip.get(number, ()))
        if transfer:
            cells = {}
            tags = set()
            for i, h in enumerate(labels):
                if i in omitted or not data.get(h):
                    continue
                for kind, value in _transfer_fields(headings[i], data[h].strip()):
                    if kind == "proyecto_receptor" or i in cells or _private(value, _flat(value)):
                        continue
                    cells[i] = value
                    tags.add(kind)
            if (
                not {"proyecto_pagador", "concepto_solicitud", "valor_solicitado", "solicitud"}
                <= tags
            ):
                continue
        else:
            cells = _choose(data, roles, ids, omitted)
        if cells:
            rows[number] = cells
    if not rows:
        return {}
    used = {i for row in rows.values() for i in row}
    return {head: {i: labels[i] for i in sorted(used)}, **rows}


def _project(path, book):
    selected = {}
    with ZipFile(path) as z:
        info = etree.fromstring(
            z.read("xl/workbook.xml"), etree.XMLParser(resolve_entities=False, no_network=True)
        )
        hidden = {
            s.get("name")
            for s in info.findall(".//{*}sheet")
            if s.get("state", "visible") != "visible"
        }
        prefs = info.find("{*}workbookPr")
        if prefs is not None and prefs.get("date1904") in {"true", "1"}:
            return {}
        members = _resolve_workbook_sheets(z)
        for sheet in book.sheets:
            if sheet.sheet_name in hidden or sheet.truncated:
                continue
            index = sheet.sheet_index
            name, member = members[index - 1]
            if name != sheet.sheet_name:
                raise ValueError("Índice de hoja inconsistente.")
            rows = _sheet(sheet, z, member)
            if rows:
                selected[index] = rows
    return selected


def _validate(path, book):
    _check_book(path)
    data = extract_xlsx_file(path, "project", "", "book.xlsx", ".xlsx")
    if data.status != "ready" or len(data.sheets) != len(book):
        return False
    for s in data.sheets:
        rows = book.get(s.sheet_index, {})
        if not rows or len(s.rows) != len(rows) - 1 or min(rows) != s.header_row_num:
            return False
        header = rows[s.header_row_num]
        if any(i >= len(s.columns) or s.columns[i] != h for i, h in header.items()):
            return False
        for n, data, text in s.rows:
            if n not in rows or data != {header[i]: v for i, v in rows[n].items()}:
                return False
            if _private(text, _flat(text)):
                return False
    return True


def _derive(job, projected=None, view=None):
    work, sha, ext, path, paths = job
    did = doc_id_from_sha256(sha)
    hints = set(_hints(paths))
    for name in paths:
        hints.update(_TOPIC_EXTRA.findall(_flat(name)))
    src = dict(
        source_id=did,
        source_sha=sha,
        ext="." + ext,
        derived_sha=None,
        method="tabular" if ext == "xlsx" else "converted",
    )
    if _hash(path) != sha:
        raise ValueError("La huella de origen no coincide.")
    if ext == "xls":
        path = converted_path(work / "conversion", sha, ext)
        if path:
            src["derived_sha"] = _hash(path)
    if path:
        data = projected or extract_xlsx_file(path, did, sha, "book.xlsx", ".xlsx")
        src["input_rows"] = sum(len(s.rows) for s in data.sheets)
        src["input_sheets"] = len(data.sheets)
        src["truncated_sheets"] = sum(s.truncated for s in data.sheets)
        for s in data.sheets:
            hints.update(_TOPIC.findall(_flat(" ".join(s.columns))))
        if data.status == "ready":
            try:
                book = _project(view or path, data)
            except (ValueError, RuntimeError, BadZipFile, KeyError, OSError, etree.XMLSyntaxError):
                book = {}
                src["review"] = "projection_error"
            if book:
                output = work / f"FIAGA-Matriz-{sha[:16]}.xlsx"
                staging = work / "cache" / f"{sha}.xlsx"
                if staging.exists():
                    staging.unlink()
                _write(staging, book)
                # Diferenciar dos extractos con los mismos datos y orígenes distintos.
                with ZipFile(staging, "a") as archive:
                    archive.comment = sha.encode("ascii")
                if _validate(staging, book):
                    digest = _hash(staging)
                    if output.exists() and _hash(output) != digest:
                        raise ValueError("El extracto publicado no es reproducible.")
                    staging.replace(output)
                    return dict(
                        src,
                        tipo="evidencia",
                        filename=output.name,
                        sha256=digest,
                        rows=sum(len(s) - 1 for s in book.values()),
                        sheets=len(book),
                    )
                src["review"] = "invalid_projection"
    return _publish(work, src, [], sorted(hints))


def aliases(archive, hashes):
    with closing(sqlite3.connect(archive.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = list(
            db.execute(
                """SELECT sha256,ruta_destino,ruta_original,extension
                    FROM procedencias WHERE sha256 IN (SELECT value FROM json_each(?))
                    ORDER BY sha256,estado,id""",
                (json.dumps(list(hashes)),),
            )
        )
    paths = defaultdict(list)
    files = {}
    for sha, path, name, ext in rows:
        paths[sha].append(name)
        files.setdefault(sha, (ext, Path(path)))
    if set(files) != set(hashes):
        raise ValueError("No se encontró el lote completo.")
    return paths, files
