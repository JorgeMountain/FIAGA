"""Reconstrucción local de filas financieras con trazabilidad al Excel retenido.

Solo se copian valores literales con un tipo y contexto admitidos. Se conservan
las coordenadas, sin sumar filas ni acreditar pagos. El original nunca se sirve.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape

from lxml import etree

from .corpus_tabular import (
    MAX_COLS_PER_SHEET,
    _col_letters_to_index,
    _resolve_workbook_sheets,
    extract_xlsx_file,
)
from .ingestion.financial import _flat, _private, _readonly, _rows

# No se permite texto libre ni el campo genérico «referencia» de SAP.
_FIELDS = {
    "amount": (
        r"(?:valor|valor total|monto|importe)(?: de(?:l)?| del)?(?: (?:contrato|pedido|giro|"
        r"pago|factura|convenio|gastos|egreso|desembolso|pagado|girado|ejecutado|"
        r"consignado|facturado|contratado|unitario|neto|inicial|final))?(?: cop)?|"
        r"contra presupuesto p importe verific en|contra presup comprometido p importe ver|"
        r"pagos?|egresos?|giros?|desembolsos?|saldo(?: final| inicial)?|"
        r"presupuesto(?: inicial| definitivo| ejecutado)?|ingresos|abonos?|debitos?"
    ),
    "date": (
        r"fecha(?: de(?:l)? (?:factura|pago|giro|contrato|firma|suscripcion|egreso|"
        r"desembolso|inicio|fin|registro|documento|actualizacion del control presu)|"
        r" documento ledger presup| referencia| pago)?"
    ),
    "contract": (
        r"(?:(?:n|no|nro|numero|codigo|id|referencia)(?: de(?:l)?)? )?"
        r"(?:contrato|convenio|pedido|orden de compra|contrato secop ii|secop ii|secop)"
    ),
    "doc": (
        r"(?:(?:n|no|nro|numero)(?: de(?:l)?)? )?(?:factura|documento de pago|"
        r"comprobante(?: de (?:egreso|pago|giro))?|doc finanzas)|factura o cuenta de cobro n"
    ),
    "project": (
        r"centro (?:gestor|de costos?|de coste)|pos(?:icion)? presupuestari[ao]|"
        r"posicion presupuestal|(?:codigo (?:de )?)?proyecto|fondo|rubro"
    ),
    "currency": r"moneda(?: transaccion| entidad cp)?",
    "party": r"(?:nombre (?:de(?:l| la)? )?)?(?:contratista(?: o proveedor)?|"
    r"entidad(?: contratante| contratista| contraparte)?|contraparte|proveedor)",
}
_FIELDS = {k: re.compile(v) for k, v in _FIELDS.items()}
_PAYROLL = re.compile(
    r"\b(?:nominas?|salarios?|sueldo\w*|prestaciones sociales|prima de servicios|"
    r"pension\w*|liquidacion laboral|pagos laborales|parafiscales|salud|incapacidad\w*|"
    r"eps|arl|afp|medic\w*|diagnostico\w*|historias? clinic\w*|pacientes?|"
    r"seguridad social|cesantias?|embargos?|cuota alimentaria|vacaciones|"
    r"empleados?|trabajadores?|horas extra\w*|libranzas?|honorarios personales)\b"
)
_ID_LABEL = re.compile(
    r"\b(?:documento(?: de identidad)?|identificacion|cc|c c|nif|nit|cedula|"
    r"telefono|tel|cel|movil|celular|cuenta\w*|cta|tarjeta\w*|ahorros?|"
    r"banco\w*|beneficiario|direccion|contacto|pasaporte|correo|clave)\b"
)
_ID_NUMBER = re.compile(r"\d(?:[ .-]?\d){5,21}")
_CEL = re.compile(r"(?:57)?3[0-9]{9}")
_SECOP = re.compile(r"CO1\.(?:PCCNTR|REQ|NTC|BDOS)\.[0-9]{3,15}", re.I)
_MONEY = re.compile(
    r"(?:COP ?|\$ ?)?-?(?:[0-9]{1,16}(?:[,.][0-9]{1,6})?|"
    r"[0-9]{1,3}(?:\.[0-9]{3}){1,5}(?:,[0-9]{1,2})?|"
    r"[0-9]{1,3}(?:,[0-9]{3}){1,5}(?:\.[0-9]{1,2})?)(?: COP)?"
)
_CODE = re.compile(r"(?=.{1,32}$)(?:[A-Za-z]{1,7}[-./ ]?)?[0-9]{1,12}(?:[./-][0-9]{1,8}){0,2}")
_PARTY = re.compile(r"[^\W\d_](?:[^\W\d_]|[ .&'\u2019-]){1,149}")
_CORPORATE = re.compile(
    r"\b(?:universidad|alcaldia|municipio|gobernacion|secretaria|ministerio|"
    r"instituto|departamento|corporacion|empresa|fundacion|asociacion|"
    r"s a s|sas|s a|ltda|epm|sena|udea)\b"
)
_CURRENCY = frozenset(("COP", "USD", "EUR", "GBP", "CAD", "BRL", "MXN"))


@lru_cache(maxsize=1024)
def _kind(header):
    if not re.fullmatch(r"[^\W\d_][\w .º°#%$/\(\)áéíóú-]{0,95}", header):
        return ""
    key = _flat(header).strip()
    if _private(header, key):
        return ""
    return next((kind for kind, pattern in _FIELDS.items() if pattern.fullmatch(key)), "")


def _value(kind, val):
    if not val or len(val) > 150 or val.startswith(("=", "+", "@")) or _CEL.fullmatch(val):
        return False
    if kind == "amount":
        return bool(_MONEY.fullmatch(val))
    if kind == "date":
        if not re.fullmatch(r"\d{1,4}[-/]\d{1,2}[-/]\d{1,4}", val):
            return False
        fmt = "%Y-%m-%d" if re.match(r"\d{4}", val) else "%d-%m-%Y"
        try:
            date = datetime.strptime(val.replace("/", "-"), fmt)
        except ValueError:
            return False
        return 1950 <= date.year <= 2100
    if kind == "currency":
        return val in _CURRENCY
    if kind == "party":
        key = _flat(val)
        return bool(
            _PARTY.fullmatch(val)
            and not _private(val, key)
            and not _ID_LABEL.search(key)
            and not _PAYROLL.search(key)
        )
    if kind == "contract" and _SECOP.fullmatch(val):
        return True
    if kind in {"contract", "doc", "project"}:
        return bool(
            _CODE.fullmatch(val)
            and not _ID_LABEL.search(_flat(val))
            and not re.match(r"^(?:CC|NIT|TEL|CEL|CTA|NIF|DNI|ID)[0-9 ./-]", val, re.I)
            and not _CEL.fullmatch(re.sub(r"\D", "", val))
            and not re.fullmatch(r"0+", val)
        )
    return False


def _sensitive_digits(data, keys):
    # Una identificación también puede estar copiada en una columna financiera.
    values = set()
    for h, v in data.items():
        if h in keys or _ID_LABEL.search(_flat(v)):
            for token in _ID_NUMBER.findall(v):
                values.add(re.sub(r"\D", "", token))
    return values


def _select(data, fields, sensitive, skipped):
    if _PAYROLL.search(_flat(" ".join(data.values()))):
        return {}
    private = _sensitive_digits(data, sensitive)
    picked = {}
    for h, kind in fields.items():
        value = data.get(h)
        if h in skipped or not _value(kind, value):
            continue
        if private and re.sub(r"\D", "", value) in private:
            continue
        picked[h] = value
    kinds = {fields[h] for h in picked}
    # Sin ancla documental se requiere importe más fecha y contexto contable.
    if not (
        kinds & {"doc", "contract", "amount"} and kinds & {"project", "date", "doc", "contract"}
    ):
        return {}
    if "amount" not in kinds and "contract" not in kinds:
        return {}
    for h, v in list(picked.items()):
        if fields[h] == "party" and "contract" not in kinds and not _CORPORATE.search(_flat(v)):
            del picked[h]
    if len({fields[h] for h in picked} - {"currency"}) < 2:
        return {}
    text = " | ".join(f"{h}: {v}" for h, v in picked.items())
    return {} if _private(text, _flat(text)) else picked


def _letters(index):
    s = ""
    while index >= 0:
        index, r = divmod(index, 26)
        s = chr(65 + r) + s
        index -= 1
    return s


def _skip_cells(archive, member):
    """No publicar filas/columnas ocultas ni valores de fórmulas en caché."""
    hidden = set()
    blocked = {}
    with archive.open(member) as fh:
        for _, node in etree.iterparse(
            fh, events=("end",), resolve_entities=False, no_network=True
        ):
            name = node.tag.rsplit("}", 1)[-1] if isinstance(node.tag, str) else ""
            if name == "col" and node.get("hidden") in {"true", "1"}:
                hidden.update(
                    range(int(node.get("min")) - 1, min(MAX_COLS_PER_SHEET, int(node.get("max"))))
                )
            if name != "row":
                continue
            n = int(node.get("r", "0"))
            if node.get("hidden") in {"true", "1"}:
                blocked[n] = None
            else:
                for cell in node:
                    if cell.find("{*}f") is not None:
                        ref = re.match(r"[A-Z]+", cell.get("r", ""))
                        if ref:
                            blocked.setdefault(n, set()).add(_col_letters_to_index(ref[0]))
                        else:
                            blocked[n] = None
                            break
            node.clear()
    return hidden, blocked


def _project(sheet, archive, member, stats):
    hidden, skip = _skip_cells(archive, member)
    header = sheet.header_row_num
    if skip.get(header, ()) is None:
        return {}
    headings = {h: i for i, h in enumerate(sheet.columns)}
    if len(headings) != len(sheet.columns) or sheet.truncated:
        return {}
    fields = {
        h: _kind(h)
        for h, i in headings.items()
        if i not in hidden and i not in skip.get(header, ()) and _kind(h)
    }
    if len(fields) < 2:
        return {}
    sensitive = {h for h in headings if h not in fields and _ID_LABEL.search(_flat(h))}
    rows = {}
    for n, data, _ in sheet.rows:
        omitted = skip.get(n, ())
        if omitted is None:
            continue
        picked = _select(
            data, fields, sensitive, {sheet.columns[i] for i in omitted if i < len(sheet.columns)}
        )
        if not picked:
            continue
        if not header < n <= 1048576 or n in rows:
            raise ValueError("La fila original no tiene una coordenada verificable.")
        rows[n] = {headings[h]: v for h, v in picked.items()}
    if not rows:
        return {}
    used = {i for row in rows.values() for i in row}
    stats["rows"] += len(rows)
    stats["cells"] += sum(map(len, rows.values()))
    stats["sheets"] += 1
    return {header: {i: sheet.columns[i] for i in sorted(used)}, **rows}


def project(path, original_title):
    outcome = extract_xlsx_file(path, "source", "", "source.xlsx", ".xlsx")
    if outcome.status != "ready":
        raise ValueError("No se pudo contrastar la extracción original.")
    stats = Counter(
        input_rows=sum(len(s.rows) for s in outcome.sheets),
        input_sheets=len(outcome.sheets),
        rows=0,
        cells=0,
        sheets=0,
    )
    result = {}
    with zipfile.ZipFile(path) as archive:
        members = _resolve_workbook_sheets(archive)
        root = etree.fromstring(
            archive.read("xl/workbook.xml"), etree.XMLParser(resolve_entities=False)
        )
        hidden = {
            node.get("name")
            for node in root.findall(".//{*}sheet")
            if node.get("state", "visible") != "visible"
        }
        system = root.find("{*}workbookPr")
        if system is not None and system.get("date1904") in {"1", "true"}:
            stats["other_calendar"] = 1
            return result, dict(stats)
        for s in outcome.sheets:
            if s.sheet_name in hidden:
                stats["hidden"] += 1
                continue
            context = " ".join((original_title, s.sheet_name, *s.columns))
            if _PAYROLL.search(_flat(context)):
                stats["private_context"] += 1
                continue
            data = _project(s, archive, members[s.sheet_index - 1][1], stats)
            if data:
                result[s.sheet_index] = data
    return result, dict(stats)


_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PK = "http://schemas.openxmlformats.org/package/2006/relationships"
_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml."


def _put(archive, key, raw):
    archive.writestr(zipfile.ZipInfo(key), raw.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)


def _write(path, book):
    # Crear desde cero. No se heredan nombres de hojas, rutas, macros, vínculos ni metadatos.
    n = max(book)
    with zipfile.ZipFile(path, "x") as z:
        _put(
            z,
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{_MIME}sheet.main+xml"/>'
            + "".join(
                f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
                f'ContentType="{_MIME}worksheet+xml"/>'
                for i in range(1, n + 1)
            )
            + "</Types>",
        )
        _put(
            z,
            "_rels/.rels",
            f'<Relationships xmlns="{_PK}"><Relationship Id="rId1" '
            f'Type="{_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        )
        _put(
            z,
            "xl/workbook.xml",
            f'<workbook xmlns="{_MAIN}" xmlns:r="{_REL}"><sheets>'
            + "".join(
                f'<sheet name="Hoja {i}" sheetId="{i}" r:id="rId{i}"/>' for i in range(1, n + 1)
            )
            + "</sheets></workbook>",
        )
        _put(
            z,
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{_PK}">'
            + "".join(
                f'<Relationship Id="rId{i}" Type="{_REL}/worksheet" '
                f'Target="worksheets/sheet{i}.xml"/>'
                for i in range(1, n + 1)
            )
            + "</Relationships>",
        )
        for i in range(1, n + 1):
            rows = [f'<worksheet xmlns="{_MAIN}"><sheetData>']
            for num, data in book.get(i, {}).items():
                cells = "".join(
                    f'<c r="{_letters(col)}{num}" t="inlineStr"><is><t>{escape(v)}</t></is></c>'
                    for col, v in sorted(data.items())
                )
                rows.append(f'<row r="{num}">{cells}</row>')
            rows.append("</sheetData></worksheet>")
            _put(z, f"xl/worksheets/sheet{i}.xml", "".join(rows))


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _validate(path, book):
    outcome = extract_xlsx_file(path, "derived", "", path.name, ".xlsx")
    if outcome.status != "ready" or len(outcome.sheets) != len(book):
        raise ValueError("La matriz no se pudo releer.")
    for sheet in outcome.sheets:
        src = book[sheet.sheet_index]
        hdr = src[sheet.header_row_num]
        if (
            sheet.sheet_name != f"Hoja {sheet.sheet_index}"
            or len(sheet.rows) != len(src) - 1
            or sheet.header_row_num != min(src)
            or any(sheet.columns[i] != name or not _kind(name) for i, name in hdr.items())
        ):
            raise ValueError("La cabecera o posición de la hoja ha cambiado.")
        for n, row, text in sheet.rows:
            if row != {hdr[i]: value for i, value in src[n].items()} or _private(text, _flat(text)):
                raise ValueError("El control literal o de contenido no pasó.")


def _item(job):
    record, work, target, converted, audit = job
    did, sha, ext, title, _, _, base, rel = record
    origin = (Path(base) / rel).resolve()
    if not origin.is_relative_to(Path(base).resolve()) or _digest(origin) != sha:
        raise ValueError("Original fuera de alcance o modificado.")
    path = origin
    if ext == ".xls":
        path = work / "conversion" / (sha + ".xlsx")
        if _digest(path) != converted:
            raise ValueError("La conversión cambió.")
    book, stats = project(path, title)
    if _digest(path) != (converted if ext == ".xls" else sha):
        raise ValueError("El archivo cambió durante la lectura.")
    entry = dict(source_id=did, source_sha=sha, filename="", sha256="", stats=stats)
    if book:
        name = f"FIAGA-Matriz-{sha[:16]}.xlsx"
        dest = target / name
        if not audit:
            _write(dest, book)
        _validate(dest, book)
        entry.update(filename=name, sha256=_digest(dest))
    return entry


def run(work, target, *, workers=3, audit=False):
    work, target = Path(work).resolve(), Path(target).resolve()
    if target.is_relative_to(work) or target.name != "sheets":
        raise ValueError("La salida requiere una carpeta sheets separada de las entradas.")
    with closing(_readonly(work / "corpus/corpus_master.sqlite")) as db:
        rows = [tuple(r) for r in _rows(db) if r[5] == "excluded_pii" and r[2] in {".xls", ".xlsx"}]
    if not rows or len({r[1][:16] for r in rows}) != len(rows):
        raise ValueError("Verificar selección y unicidad de las huellas.")
    with closing(_readonly(work / "conversion/manifest.sqlite")) as db:
        converted = dict(
            db.execute("SELECT sha256,output_sha256 FROM conversions WHERE status='ready'")
        )
    manifest = target / "manifest.json"
    if not audit:
        target.mkdir(exist_ok=False)
    jobs = [(r, work, target, converted.get(r[1]), audit) for r in rows]
    entries = []
    counts = Counter()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for entry in pool.map(_item, jobs):
            entries.append(entry)
            counts.update(entry["stats"])
            if len(entries) % 25 == 0:
                print("Revisados", len(entries), flush=True)
    if audit:
        if entries != json.loads(manifest.read_text(encoding="utf-8")):
            raise ValueError("El manifiesto no coincide con las proyecciones originales.")
    else:
        with manifest.open("x", encoding="utf-8") as stream:
            json.dump(entries, stream, indent=2)
    print(
        json.dumps(
            dict(
                counts,
                books=len(entries),
                recovered=sum(bool(e["filename"]) for e in entries),
                unique=len({e["sha256"] for e in entries if e["filename"]}),
            )
        ),
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--audit", action="store_true")
    parser.add_argument("--workers", type=int, choices=range(1, 7), default=3)
    args = parser.parse_args()
    run(args.work, args.target, workers=args.workers, audit=args.audit)
