"""Lectura local por fragmento de originales restringidos de las olas 3B y 4.

La ruta se usa únicamente como localizador. Un campo no permite inferir otro
ni autoriza afirmar que un giro se realizó. Nunca se escribe en el catálogo.

Para reconstruir las salidas en un área de trabajo nueva, usar el módulo
scripts.wave4_recover con los siguientes argumentos, antes de instalar el lote.

    ola3b ola4/recovery
    ola4 ola4/extra --batch
    ola4 ola4/upgrades --upgrades
    ola4 ola4/pilot_extra --pilot-extra

El lote y sus mejoras emplean los slice-*.json originales. El piloto consume
follow.json y el manifiesto combinado de batch, tras la conversión de Office.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

import pymupdf
from lxml import etree

from pqrs_claro.corpus_entities import fold_ascii
from pqrs_claro.corpus_tabular import _resolve_workbook_sheets, extract_xlsx_file
from pqrs_claro.corpus_text import extract_document_file
from pqrs_claro.financial_pages import _DIGITAL, _PAYROLL, _SENSITIVE
from pqrs_claro.financial_sheets import _letters, _skip_cells
from pqrs_claro.tabular_engine import parse_date
from pqrs_claro.wave2_convert import converted_path
from pqrs_claro.wave2_integrate import _transcript_hash
from pqrs_claro.wave2_ocr import iter_outcomes
from pqrs_claro.wave3_financial import _flat, _private

# En especial, nunca recortar la primera parte de un código de pasantía que
# contenga a continuación el número de identificación de la persona.
_END = r"(?![\w/]|[.-]\w|\s*[-_/]\s*\d)"
_NO = r"[ \t]*(?:(?:n(?:[°º]|umero|um|ro|o)?\.?|#)[ \t]*)?[:=-]?[ \t]*"
_KEY = (
    r"(?:(?:45|46|80)\d{8}(?:\s+de\s+20\d{2})?|21\d{6}-\d{3,6}(?:-20\d{2})?"
    r"|(?:[a-z]{1,5}-)?\d{1,7}(?:[-/]| de )20\d{2}|20\d{2}-\d{2,7})"
)
_DATE = (
    r"(?:[0-3]?\d[./-]\d{1,2}[./-]20\d{2}|20\d{2}[-/]\d{1,2}[-/]\d{1,2}|"
    r"\d{1,2} de [a-z]{3,10} de 20\d{2})"
)
_CURRENCY = r"(?:(?:COP|COL)\s*)?\$?\s*\d{1,3}(?:[., ]\d{3})+(?:[.,]\d{1,2})?"
_ENTITY = (
    r"(?:universidad de antioquia|facultad de ingenieria|gobernacion de antioquia|"
    r"(?:municipio|alcaldia|distrito) de (?:medellin|bello|envigado|itagui|rionegro)|"
    r"departamento de antioquia|area metropolitana del valle de aburra|"
    r"empresas publicas de medellin|ministerio de educacion nacional|"
    r"agencia de renovacion del territorio|universidad nacional de colombia)"
)
_TYPES = (
    r"(?:convenio de (?:pasantia|practica|cooperacion|asociacion)|"
    r"(?:contrato|convenio) interadministrativo|contrato de (?:obra|suministro|"
    r"compraventa|prestacion de servicios)|pedido / contrato|"
    r"seguro de cumplimiento(?: a favor de entidades estatales)?|"
    r"acta de (?:liquidacion|inicio|suspension|reinicio|terminacion)|"
    r"informe (?:financiero|de ejecucion|de supervision)|"
    r"(?:solicitud|comprobante|orden) de (?:pago|giro|ingreso|egreso|transferencia)|"
    r"ejecucion (?:financiera|presupuestal)|otrosi|prorroga|interventoria)"
)
_THEMES = re.compile(
    r"\b(?:contratos?|convenios?|proyectos?|polizas?|otrosi|prorroga|adicion|"
    r"modificacion|ejecucion|liquidacion|informes?|tesoreria|anticipo|"
    r"comprobantes?|gastos de servicio|legalizacion|presupuesto|factura|solicitud de pago|"
    r"financiero|seguros?|desembolso|reembolso|actas?|giro|pedido|"
    r"certificacion|suministro|licitacion|contratacion|extension|"
    r"resolucion|honorarios|pagos?|costos|egresos?|orden de compra)\b"
)
_CODES = re.compile(
    r"(?<![A-Z0-9])(?:CO1\.(?:PCCNTR|REQ|NTC)\.\d{4,14}|"
    r"(?:ASCON|EDNOF|BUPPE|PI)[ _-]*\d{2,4}[-_]\d{3,6}|"
    r"CV\d{7,9})(?![A-Z0-9])",
    re.I,
)
_FIELDS = {
    "contrato": r"(?:contrato|convenio|pedido|orden de (?:compra|servicios?))"
    r"(?: interadministrativo| de servicios| sap)?" + _NO + _KEY,
    "orden": r"(?:pedido\s*/\s*contrato|pedido sap)" + _NO + r"(?:45|80)\d{8}",
    "fecha": r"fecha (?:de(?:l| la)? )?(?:inicio|fin|terminacion|liquidacion|vencimiento|"
    r"ejecucion|suscripcion|entrega|firma|revision|desembolso|prorroga)" + _NO + _DATE,
    "plazo": r"(?:plazo(?: de ejecucion)?|duracion(?: del (?:contrato|convenio))?|prorroga)"
    r"(?: es de| sera de| por)?[ :]{1,5}(?:[a-z]{3,12} )?\(?\d{1,3}\)? "
    r"(?:mes(?:es)?|dias?(?: calendario| habiles)?|anos?)",
    "modificacion": r"(?:otrosi|adicion|prorroga|modificacion|suspension|acta de (?:inicio|"
    r"liquidacion|suspension|reinicio|prorroga))" + _NO + r"\d{1,3}(?: de 20\d{2})?",
    "valor": r"(?:valor (?:total|del (?:contrato|convenio|pedido)|inicial|adicionado|"
    r"ejecutado|del giro|a pagar|asegurado)|total (?:desembolsado|ejecutado|"
    r"legalizado|girado)|presupuesto (?:inicial|oficial))\s*[:=]?\s*" + _CURRENCY,
    "financiero": r"(?:documento (?:de pago|sap)|comprobante de (?:ingreso|egreso|"
    r"tesoreria)|certificado de (?:registro|disponibilidad) presupuestal|"
    r"(?:CDP|CRP)(?: SAP)?)" + _NO + r"(?:\d{5,7}|(?:10|76|90|19|51)\d{7,8})",
    "institucion": _ENTITY,
    "clase": _TYPES,
}
_RX = {k: re.compile(r"(?<![\w@])" + v + _END, re.I) for k, v in _FIELDS.items()}
_DANGER = re.compile(
    r"\b(?:firma|contacto|nit|identific\w*|cc|cedula|movil|telefono|"
    r"titular|solicitante|tarjeta|cuenta|banco|proveedor|estudiante|"
    r"trabajador|empleado|nacido|documento de identidad|datos personales|"
    r"beneficiari\w*|personal|pasante|direccion|domicilio|correo|"
    r"representante|contratista|nombre|identidad|doctor|senor|senora|"
    r"paciente|pagare|firmante|certifico|matricula|aprendiz)\b"
)
_NEGATIVE = re.compile(
    r"\b(?:no se|sin|anulad\w*|rechazad\w*|negad\w*|revers\w*|"
    r"cancelad\w*|proyectad\w*|pendiente|simulacion|borrador|ejemplo)\b"
)
_ALLOW_OBJECT = re.compile(
    r"\b(?:contrato interadministrativo|prestacion de servicios|"
    r"desarrollar|prestar|realizar|ejecutar|apoyar|fortalecer|aunar esfuerzos|objeto del "
    r"(?:contrato|convenio)|adquisicion|compra de|suministro|implementacion|asesoria|"
    r"ampliacion|construccion|interventoria|arrendamiento|cooperacion|acompanamiento)\b"
)


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _clean(value):
    flat = _flat(value)
    return bool(value.strip()) and not (
        _DIGITAL.search(value)
        or _PAYROLL.search(flat)
        or _SENSITIVE.search(flat)
        or _private(value, flat)
        or _DANGER.search(flat)
    )


def _object(value):
    flat = _flat(value)
    return (
        25 <= len(value) <= 550
        and _ALLOW_OBJECT.search(flat)
        and _clean(value)
        and not re.search(
            r"\d{5}|[|<>@]|\b(?:de la persona|a favor de|a cargo de|"
            r"pasantia|practica academica|viaticos|docente|pago de|suscrito|suscrita|"
            r"segun|quien|profesor|asesor|usuario|se identifica|persona natural)\b",
            flat,
        )
    )


def _hints(paths):
    result = set()
    for path in paths:
        result.update(m[0] for m in _CODES.finditer(path) if _clean(m[0]))
        flat = _flat(path)
        result.update(_THEMES.findall(flat))
        for m in re.finditer(r"(?<!\d)(?:45|46|80)\d{8}(?!\d)", path):
            if re.search(r"\b(?:contrato|pedido|convenio|sap|poliza)\b", flat):
                result.add(m[0])
    return sorted(result)


def _lines(page, *, word=False):
    """Cada cita se localiza por línea física del flujo de texto, sin recomponer frases."""
    lines = page.splitlines()
    flat = _flat(page)
    payroll = bool(_PAYROLL.search(flat))
    form = "pedido contrato" in flat and "universidad de antioquia" in flat
    income = "recibimos de" in flat and "descripcion del pago" in flat and "tesoreria" in flat
    seen = set()
    for i, line in enumerate(lines):
        if not line.strip() or len(line) > 6000:
            continue
        value = fold_ascii(line)
        norm = _flat(value).strip()
        blocked = bool(_DANGER.search(norm) or _PAYROLL.search(norm) or _NEGATIVE.search(norm))
        for m in _CODES.finditer(value):
            literal = line[m.start() : m.end()]
            if _clean(literal):
                yield i + 1, i + 1, "codigo", literal
        for key, rx in _RX.items():
            if (blocked or payroll) and key in {"valor", "financiero", "fecha"}:
                continue
            for m in rx.finditer(value):
                literal = line[m.start() : m.end()]
                if not _clean(literal) or (key, literal) in seen:
                    continue
                if key == "valor" and re.search(r"[.,]\d", value[m.end() : m.end() + 2]):
                    continue
                seen.add((key, literal))
                yield i + 1, i + 1, key, literal
        if word and not blocked and not payroll:
            obj = re.search(
                r"\bobjeto(?: del contrato| del convenio)?\s*[:.]\s*(.{25,450})", value, re.I
            )
            if obj and _object(line[obj.start() : obj.end()]) and obj.end() == len(line):
                yield i + 1, i + 1, "objeto", line[obj.start() : obj.end()]
        if i + 1 >= len(lines) or blocked or not (form or income):
            continue
        nxt = lines[i + 1].strip()
        key = ""
        if form and norm == "detalle" and _flat(nxt).strip() == "compra de" and i + 2 < len(lines):
            detail = lines[i + 2].strip()
            if (
                3 <= len(detail) <= 145
                and re.search(
                    r"\b(?:mm|ml|kg|gr|cm|litros?|"
                    r"unidades|frasco|paquete|caja|materiales|repuestos|equipos|insumos|"
                    r"laboratorio|herramientas|papel|cables?|acero|vidrio|reactivos|tubos?)\b",
                    _flat(detail),
                )
                and not re.search(
                    r"\d{5}|\b(?:para|segun|por|senor|ingeniero|"
                    r"factura|referencia|responsable|doctor|docente|destino)\b",
                    _flat(detail),
                )
                and _clean(detail)
            ):
                yield i + 1, i + 3, "objeto", "\n".join(lines[i : i + 3])
        if form and norm == "nro pedido contrato" and re.fullmatch(r"(?:45|80)\d{8}", nxt):
            key = "orden"
        elif form and norm in {"fecha inicio", "fecha fin", "fecha"} and parse_date(nxt):
            key = "fecha"
        elif norm in {"valor total", "total"} and re.fullmatch(_CURRENCY, nxt):
            key = "valor"
        elif form and norm == "objeto" and _object(nxt):
            key = "objeto"
        if key and _clean(nxt):
            yield i + 1, i + 2, key, line + "\n" + lines[i + 1]
    if (
        income
        and len(lines) >= 10
        and _flat(lines[4]).strip() == "numero"
        and lines[8].strip() == "DZ"
    ):
        if re.fullmatch(r"10\d{8}", lines[9].strip()) and parse_date(lines[7]):
            # El número y la fecha son campos del recibo de ingreso, nunca un egreso.
            yield 10, 10, "numero_ingreso_DZ", lines[9].strip()
            yield 8, 8, "fecha_ingreso_DZ", lines[7].strip()


def _cell(header, value):
    k = _flat(header).strip()
    if k == "n contrato" and re.fullmatch(_KEY, value, re.I):
        return "contrato"
    if k == "nombre de la entidad contratante" and re.match(
        r"(?i)^(?:municipio de (?:medellin|bello|envigado|itagui)|"
        r"(?:gobernacion|departamento) de antioquia|area metropolitana del valle de aburra)"
        r"(?:\s*[-(]\s*secretaria [a-z ]{2,100}\)?)?$",
        fold_ascii(value),
    ):
        return "institucion"
    if k in {"fecha inicio", "fecha terminacion", "fecha de suscripcion del contrato"} and (
        re.fullmatch(_DATE, fold_ascii(value), re.I) and parse_date(value)
    ):
        return "fecha"
    if k == "objeto del contrato" and _object(value):
        return "objeto"
    if k in {
        "valor del contrato",
        "valor del anticipo",
        "presupuesto inicial",
        "valor comprometido",
        "disponibilidad",
    } and re.fullmatch(r"\$?\s*\d{1,14}(?:[.,]\d{1,2})?", value):
        return "valor"
    if k == "contrato convenio o acuerdo" and re.fullmatch(_TYPES, fold_ascii(value), re.I):
        return "clase"
    return ""


def _excel(path, did, digest):
    result = extract_xlsx_file(path, did, digest, "book.xlsx", "xlsx")
    if result.status != "ready":
        raise ValueError("Libro sin extracción verificable.")
    with ZipFile(path) as archive:
        members = _resolve_workbook_sheets(archive)
        xml = etree.fromstring(
            archive.read("xl/workbook.xml"),
            etree.XMLParser(resolve_entities=False, no_network=True),
        )
        invisible = {
            s.get("name")
            for s in xml.findall(".//{*}sheet")
            if s.get("state", "visible") != "visible"
        }
        prefs = xml.find("{*}workbookPr")
        if prefs is not None and prefs.get("date1904") in {"1", "true"}:
            return
        for sheet in result.sheets:
            if sheet.truncated or sheet.sheet_name in invisible:
                continue
            idx = sheet.sheet_index
            name, member = members[idx - 1]
            if name != sheet.sheet_name:
                raise ValueError("La hoja cambió.")
            hidden, skip = _skip_cells(archive, member)
            h = sheet.header_row_num
            headers = sheet.columns
            if skip.get(h, ()) is None:
                continue
            if any("estudiante" in _flat(k) for k in headers):
                for j, label in enumerate(headers):
                    if (
                        j not in hidden
                        and j not in skip.get(h, ())
                        and _flat(label).strip() == "comprobante de ingreso"
                    ):
                        yield dict(
                            sheet=idx,
                            row=h,
                            header_row=h,
                            column=_letters(j),
                            kind="clase",
                            literal=label,
                        )
                continue
            budget = "Rubro de Egresos" in headers
            for row, data, _ in sheet.rows:
                if skip.get(row, ()) is None:
                    continue
                if budget and not re.fullmatch(
                    r"(?i)(?:total(?: egresos)?|gastos generales|materiales(?: y suministros)?|"
                    r"equipos|gastos de viaje|servicios tecnicos|imprevistos|gastos operativos)",
                    _flat(data.get("Rubro de Egresos", "")).strip(),
                ):
                    continue
                cells = []
                for j, label in enumerate(headers):
                    if j in hidden or j in skip.get(h, ()) or j in skip.get(row, ()):
                        continue
                    value = data.get(label, "").strip()
                    k = _cell(label, value) if value else ""
                    if budget and label == "Rubro de Egresos":
                        k = "rubro"
                    if k and _clean(value):
                        col = _letters(j)
                        cells.append(
                            dict(
                                sheet=idx,
                                row=row,
                                header_row=h,
                                column=col,
                                kind=k,
                                literal=f"{label} | {value}",
                            )
                        )
                if any(d["kind"] == "contrato" for d in cells) or (
                    budget
                    and any(d["kind"] == "rubro" for d in cells)
                    and any(d["kind"] == "valor" for d in cells)
                ):
                    yield from cells


def _pages(path, did, digest, ocr):
    if ocr:
        for p in ocr.pages:
            if p.literal_text.strip():
                yield p.page_no, p.method, p.literal_text
    elif path.suffix.lower() == ".pdf":
        with pymupdf.open(path, filetype="pdf") as pdf:
            if pdf.needs_pass:
                raise ValueError("PDF cifrado.")
            for page in pdf:
                yield page.number + 1, "pdf", page.get_text("text", sort=False)
    else:
        outcome = extract_document_file(doc_id=did, sha256=digest, ext=".docx", file_path=path)
        if not outcome.pages:
            raise ValueError("Documento sin lectura verificable.")
        for p in outcome.pages:
            yield p.page_no, "word", p.literal_text


def _citations(path, did, digest, ocr):
    if path.suffix.lower() == ".xlsx":
        yield from _excel(path, did, digest)
        return
    for n, method, text in _pages(path, did, digest, ocr):
        textsha = _hash(text.encode())
        for a, b, k, v in _lines(text, word=method == "word"):
            if v not in "\n".join(text.splitlines()[a - 1 : b]):
                raise ValueError("No se pudo verificar el pasaje literal.")
            yield dict(
                page=n, line=a, last_line=b, method=method, page_sha256=textsha, kind=k, literal=v
            )


def _where(cite):
    if "sheet" in cite:
        j = cite["column"]
        return f"Hoja {cite['sheet']}, encabezado {j}{cite['header_row']}, celda {j}{cite['row']}"
    page = "Página virtual de Word" if cite["method"] == "word" else "Página"
    pos = f"{page} {cite['page']}, línea {cite['line']}"
    if cite["last_line"] != cite["line"]:
        pos += " a " + str(cite["last_line"])
    return pos


def _publish(output, source, cites, hints, *, prefix="FIAGA-Ola4"):
    sha = source["source_sha"]
    clear = any(
        c["kind"] not in {"clase", "institucion"} and c.get("method") != "ocr" for c in cites
    )
    kind = "evidencia" if clear else "localizador" if cites or hints else "sin_datos"
    item = dict(source, tipo=kind, sha256=None, filename=None, locations=[], hints=hints)
    if kind == "sin_datos":
        return item
    lines = [
        f"SHA-256 original {sha}",
        "Extractos independientes para cotejo. Verificar con el original."
        if clear
        else "Solo localización. No utilizar como evidencia de hechos, valores ni pagos.",
        "Las referencias corresponden a campos de la fuente. No acreditan giros.",
    ]
    if source.get("transfer_request"):
        lines.append(
            "Solicitud de transferencia interna entre proyectos. "
            "El importe corresponde a la solicitud y no acredita un giro ejecutado."
        )
    repeated = set()
    for cite in cites:
        literal = cite["literal"]
        if "sheet" not in cite:
            key = cite["kind"], _flat(literal).strip(), cite["method"]
            if key in repeated and cite["kind"] in {"clase", "institucion", "orden", "codigo"}:
                continue
            repeated.add(key)
        loc = _where(cite)
        if cite.get("method") == "ocr":
            loc += ". OCR pendiente de cotejo"
        if "sheet" in cite:
            loc += ". Valores de celdas, fechas normalizadas por Excel"
        lines.extend(("", loc + f" [{cite['kind']}]", literal))
        item["locations"].append(
            {
                **{k: v for k, v in cite.items() if k != "literal"},
                "literal_sha256": _hash(literal.encode()),
            }
        )
    if hints and not clear:
        lines.extend(("", "Pistas temáticas de la ruta, no son citas.", " · ".join(hints)))
    if prefix not in {"FIAGA-Ola4", "FIAGA-Ola5", "FIAGA-Ola6"}:
        raise ValueError("Nombre de lote inválido.")
    filename = f"{prefix}-{sha[:20]}.txt"
    data = ("\n".join(lines) + "\n").encode()
    path = output / filename
    if path.exists():
        if path.is_symlink() or path.read_bytes() != data:
            raise ValueError("La salida ya contiene otra versión.")
    else:
        with path.open("xb") as dest:
            dest.write(data)
    digest = _hash(data)
    if _digest(path) != digest or sha == digest:
        raise ValueError("El derivado no se pudo comprobar.")
    item.update(filename=filename, sha256=digest)
    return item


def _targets(base):
    raw = json.loads((base / "partials/manifest.json").read_text(encoding="utf8"))
    todo = {r["source_id"]: r["source_sha"] for r in raw if r["sha256"] is None}
    if len(todo) != sum(r["sha256"] is None for r in raw) or len(set(todo.values())) != len(todo):
        raise ValueError("Revisar duplicados en el manifiesto.")
    path = base / "corpus/corpus_master.sqlite"
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            """SELECT d.doc_id,d.sha256,d.ext,d.text_origin,l.storage_path,
        l.logical_path,r.base_path,w.derived_sha
        FROM documents d JOIN document_locations l USING(doc_id)
        JOIN storage_roots r USING(root_id)
        LEFT JOIN wave2_derivatives w ON w.doc_id=d.doc_id AND w.source_sha=d.sha256
        AND w.kind=CASE d.text_origin WHEN 'ocr' THEN 'ocr' ELSE 'conversion' END
        WHERE d.doc_id IN (SELECT value FROM json_each(?))
        AND d.lane='excluded' AND d.extract_status='excluded_pii'
        AND l.is_active=1 ORDER BY d.doc_id,l.loc_id""",
            (json.dumps(list(todo)),),
        )
        files = {}
        aliases = defaultdict(list)
        for did, sha, ext, method, storage, logical, root, derived in rows:
            home = Path(root).resolve()
            origin = (home / storage).resolve()
            if sha != todo[did] or not origin.is_relative_to(home):
                raise ValueError("Ruta o SHA de origen incoherentes.")
            entry = (sha, ext, method, origin, derived)
            if files.setdefault(did, entry) != entry:
                raise ValueError("Alias físicos inconsistentes.")
            aliases[did].append(logical)
    if len(files) != len(todo):
        raise ValueError("Faltan originales restringidos en este catálogo.")
    return files, aliases


def run(base, output):
    if output.resolve().is_relative_to(base.resolve()):
        raise ValueError("Elija una salida independiente del archivo.")
    files, aliases = _targets(base)
    for _, _, _, origin, _ in files.values():
        if output.resolve() in origin.parents:
            raise ValueError("No escribir sobre las fuentes.")
    ocr = {
        o.doc_id: o
        for sub in ("ocr", "ocr_treasury")
        for o in iter_outcomes(base / sub)
        if o.doc_id in files
    }
    output.mkdir(parents=True, exist_ok=True)
    manifest = []
    stats = Counter()
    for did, (sha, ext, method, origin, derived) in files.items():
        if _digest(origin) != sha:
            raise ValueError(f"Huella de origen diferente para {did}.")
        path = origin
        transcript = None
        if method == "converted":
            path = converted_path(base / "conversion", sha, ext)
            if not path or _digest(path) != derived:
                raise ValueError(f"Conversión sin cotejar para {did}.")
        if method == "ocr":
            transcript = ocr.get(did)
            if (
                not transcript
                or transcript.sha256 != sha
                or _transcript_hash(transcript) != derived
            ):
                raise ValueError(f"OCR sin cotejar para {did}.")
        source = dict(source_id=did, source_sha=sha, method=method, ext=ext, derived_sha=derived)
        cites = list(_citations(path, did, derived if method == "converted" else sha, transcript))
        item = _publish(output, source, cites, _hints(aliases[did]))
        manifest.append(item)
        stats[item["tipo"]] += 1
        stats["locations"] += len(item["locations"])
        if len(manifest) % 200 == 0:
            print(len(manifest), dict(stats), flush=True)
    with (output / "manifest.json").open("x", encoding="utf8") as stream:
        json.dump(manifest, stream, ensure_ascii=False)
    return stats


# Segunda pasada de los PDF y DOCX de la Ola 4. Son números de los formatos
# institucionales PS, no números sueltos de diez dígitos ni identificaciones.
def _service_contract(segment):
    return re.compile(
        r"(?<!\w)(?:(?:adicion y prorroga|prorroga|adicion) al )?"
        r"contrato de prestacion de servicios\s*"
        + _NO
        + r"(?:\d{8}-\s*)?"
        + segment
        + r"-PS-\s*\d{3,6}(?:-\s*20\d{2})?"
        + _END,
        re.I,
    )


_PS = _service_contract(r"\d{2}[A-Z0-9]\d{3}")
_PS_EXTENDED = _service_contract(r"\d{2}(?:[A-Z]\d{4}|\d{4})")
_RES = re.compile(
    r"(?<!\w)resolucion de (?:decanato|decanatura|rectoria)\s*"
    + _NO
    + r"\d{3,6}(?:(?:\s+del?|\s+) "
    + _DATE
    + r")?"
    + _END,
    re.I,
)
_CHANGE = re.compile(
    r"\b(?:se (?:prorroga|amplia|adiciona)|prorrogar|ampliar|adicionar)"
    r" (?:el )?(?:plazo|termino|valor)(?: de ejecucion)?(?: del (?:contrato|convenio))?"
    r" (?:en |por |hasta el )(?:" + _DATE + r"|(?:[a-z]{3,12} )?\(?\d{1,3}\)? "
    r"(?:mes(?:es)?|dias?(?: calendario| habiles)?|anos?)|" + _CURRENCY + r")" + _END,
    re.I,
)
_TOPIC_EXTRA = re.compile(
    r"\b(?:seguimiento|contrataciones|contratacion|archivos de gestion|"
    r"correspondencia|ordenes|servicios?|documentos|actas?|solicitudes?|"
    r"comprobantes?|licitaciones|cotizaciones?|prorrogas?|adiciones?|"
    r"suscripcion|expedientes?|administrativo|costos?|asesoria|"
    r"juridica|juridico|consultoria|presupuestos?|reintegros?|formularios?|"
    r"evaluacion|convocatoria|anticipos?|compras?|cuentas de cobro)\b"
)


def _extra_fields(text, *, upgrade=False):
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not line.strip() or len(line) > 6000:
            continue
        current = "\n".join(lines[i : i + 3])
        norm = fold_ascii(current)
        pattern = _PS_EXTENDED if upgrade else _PS
        for key, rx in (("contrato", pattern), ("resolucion", _RES), ("modificacion", _CHANGE)):
            for m in rx.finditer(norm):
                if m.start() >= len(line):
                    break
                literal = current[m.start() : m.end()]
                if _clean(literal) and not _NEGATIVE.search(_flat(line)):
                    yield i + 1, i + 1 + literal.count("\n"), key, literal


def _improves(cites):
    """Un código adicional o una institución por sí solos siguen siendo pistas."""
    return any(
        c["kind"]
        in {
            "valor",
            "fecha",
            "plazo",
            "modificacion",
            "objeto",
            "fecha_ingreso_DZ",
            "numero_ingreso_DZ",
        }
        for c in cites
    )


def _extra_job(task, *, upgrade=False):
    did, sha, ext, origin, paths, output = task
    if _digest(origin) != sha:
        raise ValueError(f"La huella cambió para {did}.")
    hints = set(_hints(paths))
    for path in paths:
        hints.update(_TOPIC_EXTRA.findall(_flat(path)))
    source = dict(source_id=did, source_sha=sha, method="native", ext=ext, derived_sha=None)
    cites = []
    try:
        for n, method, text in _pages(origin, did, sha, None):
            digest = _hash(text.encode())
            lines = text.splitlines()
            items = [*_lines(text, word=False), *_extra_fields(text, upgrade=upgrade)]
            if upgrade:
                # Mantener los identificadores del lote, releyendo el original.
                from scripts.wave4_batch import _CODE

                for index, line in enumerate(lines, 1):
                    for match in _CODE.finditer(line):
                        if _clean(match[0]):
                            items.append((index, index, "codigo", match[0]))
            for a, b, k, v in items:
                if v not in "\n".join(lines[a - 1 : b]):
                    raise AssertionError("Cambio en la lectura literal.")
                cites.append(
                    dict(
                        page=n,
                        line=a,
                        last_line=b,
                        method=method,
                        page_sha256=digest,
                        kind=k,
                        literal=v,
                    )
                )
    except (RuntimeError, ValueError, OSError):
        # Algunos PDF cifrados o escaneados no tienen texto extraíble.
        # Sí se admite un localizador temático que no revele la ruta.
        cites.clear()
        source["method"] = "unreadable"
    if upgrade and not _improves(cites):
        return None
    return _publish(output, source, cites, sorted(hints))


def _upgrade_job(task):
    return _extra_job(task, upgrade=True)


def _batch_jobs(base, output, targets, extensions=(".pdf", ".docx")):
    path = base / "corpus/corpus_master.sqlite"
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        result = db.execute(
            """SELECT d.doc_id,d.sha256,d.ext,l.storage_path,l.logical_path,r.base_path
            FROM documents d JOIN document_locations l USING(doc_id)
            JOIN storage_roots r USING(root_id)
            WHERE d.doc_id IN (SELECT value FROM json_each(?))
            AND d.lane='excluded' AND d.extract_status='excluded_pii'
            AND d.sensitivity='restricted_pii' AND d.case_id IS NULL AND d.is_latest=1
            AND json_extract(l.source_tags_json,'$.pilot')='archivo_4'
            AND l.is_active=1 ORDER BY d.doc_id,l.loc_id""",
            (json.dumps(list(targets)),),
        )
        files = {}
        aliases = defaultdict(list)
        for did, sha, ext, storage, logical, root in result:
            home = Path(root).resolve()
            origin = (home / storage).resolve()
            if (
                sha != targets[did]
                or not origin.is_relative_to(home)
                or ext not in extensions
                or output.resolve().is_relative_to(home)
            ):
                raise ValueError("Origen no autorizado por la selección.")
            obj = (did, sha, ext, origin)
            if files.setdefault(did, obj) != obj:
                raise ValueError("Dos rutas de origen para la misma referencia.")
            aliases[did].append(logical)
    if files.keys() != targets.keys():
        raise ValueError("Faltan originales restringidos del lote.")
    return [(*v, aliases[k], output) for k, v in files.items()]


def _selected(raw):
    chosen = {}
    for row in raw:
        if row["tipo"] != "sin_datos":
            continue
        if row["sha256"] or row["filename"] or row["source_id"] in chosen:
            raise ValueError("El documento ya tiene derivado o aparece repetido.")
        chosen[row["source_id"]] = row["source_sha"]
    return chosen


def _slices(base):
    for path in sorted((base / "batch").glob("slice-*.json")):
        yield from json.loads(path.read_text(encoding="utf8"))


def upgrades(base, output, *, workers=3):
    from concurrent.futures import ProcessPoolExecutor

    if output.resolve() != base.resolve() / "upgrades" or (output / "manifest.json").exists():
        raise ValueError("Utilice un directorio upgrades sin manifiesto previo.")
    targets = {}
    for row in _slices(base):
        if row["tipo"] != "localizador":
            continue
        path = (base / "batch" / row["filename"]).resolve()
        if (
            path.parent != (base / "batch").resolve()
            or _digest(path) != row["sha256"]
            or row["source_id"] in targets
        ):
            raise ValueError("El localizador previo cambió o aparece repetido.")
        targets[row["source_id"]] = row["source_sha"]
    jobs = _batch_jobs(base, output, targets)
    output.mkdir(exist_ok=True)
    promoted = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for item in pool.map(_upgrade_job, jobs, chunksize=5):
            if item is not None:
                if item["tipo"] != "evidencia":
                    raise ValueError("No se verificó el nuevo campo.")
                promoted.append(item)
    with (output / "manifest.json").open("x", encoding="utf8") as stream:
        json.dump(promoted, stream, ensure_ascii=False)
    return dict(revisados=len(jobs), evidencia=len(promoted))


def run_batch(base, output, *, workers=3, wait=0):
    import time
    from concurrent.futures import ProcessPoolExecutor

    if output.resolve() != base.resolve() / "extra" or (output / "manifest.json").exists():
        raise ValueError("Utilice un directorio extra sin manifiesto previo.")
    output.mkdir(exist_ok=True)
    done = set()
    manifest = []
    stop = time.monotonic() + wait
    with ProcessPoolExecutor(max_workers=workers) as pool:
        while True:
            ready = (base / "extract-4.json").is_file()
            parts = sorted(set((base / "batch").glob("slice-*.json")) - done)
            targets = {}
            for part in parts:
                try:
                    rows = json.loads(part.read_text(encoding="utf8"))
                except (OSError, json.JSONDecodeError):
                    if ready:
                        raise
                    continue
                targets.update(_selected(rows))
                done.add(part)
            if targets:
                jobs = _batch_jobs(base, output, targets)
                for item in pool.map(_extra_job, jobs, chunksize=5):
                    manifest.append(item)
                    if len(manifest) % 200 == 0:
                        print(len(manifest), dict(Counter(r["tipo"] for r in manifest)), flush=True)
            if ready:
                break
            if time.monotonic() >= stop:
                raise ValueError("Aún no termina la extracción principal.")
            time.sleep(3)
    expected = _selected(_slices(base))
    if len(expected) != len(manifest) or expected != {
        r["source_id"]: r["source_sha"] for r in manifest
    }:
        raise ValueError("La segunda pasada no coincide con los pendientes.")
    with (output / "manifest.json").open("x", encoding="utf8") as stream:
        json.dump(sorted(manifest, key=lambda r: r["source_id"]), stream, ensure_ascii=False)
    return Counter(r["tipo"] for r in manifest)


_TRANSFER_CONCEPT = re.compile(
    r"(?:reconocimiento|reclasificacion) por pago de (?:servicios de )?"
    r"(?:transporte|impresion|alimentacion) pedido 45\d{8} factura "
    r"(?:TAXI \d{3,6}(?: TA \d{2,6})?|MOL \d{2,6}(?: Y \d{2,6})?|"
    r"CC_\d{2,5}|FEVD\s*-\s*\d{1,5})",
    re.I,
)
_PROJECT_NAME = re.compile(
    r"(?:DEPTO|DPTO|LAB)\d{2}-\d{2}[ _-]+(?:contratos padrinos(?: 20\d{2})?|"
    r"fondo facultad \(CV\d{8}\)|CV\d{8} laboratorio de estudios ambientales - LEA|"
    r"vicedecanatura)",
    re.I,
)


def _transfer_fields(key, value):
    """Lista positiva de campos de solicitudes entre proyectos de la Universidad."""
    if key == "codigo del proyecto pagador":
        for code in dict.fromkeys(m[0] for m in _CODES.finditer(value)):
            yield "proyecto_pagador", code
        for m in re.finditer(r"\bConv\. S-CI-\d{2,5}-20\d{2}\b", value, re.I):
            yield "convenio", m[0]
    elif key == "codigo del proyecto beneficiario" and _PROJECT_NAME.fullmatch(fold_ascii(value)):
        yield "proyecto_receptor", value
    elif key == "elemento pep2" and re.fullmatch(r"CV\d{8}", value):
        yield "pep_pagador", value
    elif key == "concepto" and _TRANSFER_CONCEPT.fullmatch(fold_ascii(value)):
        yield "concepto_solicitud", value
    elif key == "valor de la transferencia" and re.fullmatch(
        r"(?:\d{1,12}(?:\.\d{1,15})?|\$\s*\d{1,3}(?:\.\d{3})+)", value
    ):
        yield "valor_solicitado", value
    elif key == "elija la gestion que se solicita para la transferencia" and (
        _flat(value).strip() == "gestion del proceso completo"
    ):
        yield "solicitud", value


def _transfer_rows(path, did, sha):
    result = extract_xlsx_file(path, did, sha, "book.xlsx", "xlsx")
    if result.status != "ready":
        raise ValueError("Libro no verificable.")
    with ZipFile(path) as archive:
        members = _resolve_workbook_sheets(archive)
        xml = etree.fromstring(
            archive.read("xl/workbook.xml"),
            etree.XMLParser(resolve_entities=False, no_network=True),
        )
        invisible = {
            s.get("name")
            for s in xml.findall(".//{*}sheet")
            if s.get("state", "visible") != "visible"
        }
        for sheet in result.sheets:
            if sheet.sheet_name in invisible or sheet.truncated:
                continue
            name, member = members[sheet.sheet_index - 1]
            if name != sheet.sheet_name:
                raise ValueError("La hoja cambió.")
            hidden, skip = _skip_cells(archive, member)
            h = sheet.header_row_num
            if skip.get(h, ()) is None:
                continue
            for row, data, _ in sheet.rows:
                if skip.get(row, ()) is None:
                    continue
                cells = []
                for j, label in enumerate(sheet.columns):
                    if j in hidden or j in skip.get(h, ()) or j in skip.get(row, ()):
                        continue
                    value = data.get(label, "").strip()
                    for k, literal in _transfer_fields(_flat(label).strip(), value):
                        if literal not in value or _private(literal, _flat(literal)):
                            continue
                        # La coordenada remite al encabezado. Citar solo el
                        # código institucional del proyecto receptor evita
                        # confundirlo con la identificación de una persona.
                        field = literal if k == "proyecto_receptor" else f"{label} | {literal}"
                        cells.append(
                            dict(
                                sheet=sheet.sheet_index,
                                row=row,
                                header_row=h,
                                column=_letters(j),
                                kind=k,
                                literal=field,
                            )
                        )
                kinds = Counter(c["kind"] for c in cells)
                if all(
                    kinds[k] == 1 for k in ("concepto_solicitud", "valor_solicitado", "solicitud")
                ) and (kinds["proyecto_pagador"] >= 1):
                    yield from cells


def pilot_extra(base, output):
    if output.resolve() != base.resolve() / "pilot_extra" or (output / "manifest.json").exists():
        raise ValueError("Utilice un directorio pilot_extra sin manifiesto previo.")
    requested = set(json.loads((base / "follow.json").read_text(encoding="utf8")))
    entries = json.loads((base / "batch/manifest.json").read_text(encoding="utf8"))
    targets = _selected(r for r in entries if r["source_sha"] in requested)
    jobs = _batch_jobs(base, output, targets, extensions={".xlsx", ".doc"})
    output.mkdir(exist_ok=True)
    manifest = []
    for did, sha, ext, path, paths, _ in jobs:
        if _digest(path) != sha:
            raise ValueError("No se verificó el original.")
        derived = None
        if ext == ".doc":
            converted = converted_path(base / "conversion", sha, ext)
            if not converted:
                continue
            derived = _digest(converted)
            cites = list(_citations(converted, did, derived, None))
        else:
            cites = list(_transfer_rows(path, did, sha))
        source = dict(
            source_id=did,
            source_sha=sha,
            ext=ext,
            derived_sha=derived,
            method="converted" if derived else "tabular",
            transfer_request=ext == ".xlsx" and bool(cites),
        )
        result = _publish(output, source, cites, _hints(paths))
        if result["filename"]:
            manifest.append(result)
    with (output / "manifest.json").open("x", encoding="utf8") as stream:
        json.dump(manifest, stream, ensure_ascii=False)
    return Counter(r["tipo"] for r in manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("output", type=Path)
    task = parser.add_mutually_exclusive_group()
    task.add_argument("--batch", action="store_true")
    task.add_argument("--upgrades", action="store_true")
    task.add_argument("--pilot-extra", action="store_true")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--wait", type=int, default=0)
    args = parser.parse_args()
    if args.batch:
        result = run_batch(args.base, args.output, workers=args.workers, wait=args.wait)
    elif args.upgrades:
        result = upgrades(args.base, args.output, workers=args.workers)
    elif args.pilot_extra:
        result = pilot_extra(args.base, args.output)
    else:
        result = run(args.base, args.output)
    print(json.dumps(result))
