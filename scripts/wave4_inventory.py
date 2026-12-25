"""Selección local de documentos y referencias. El nombre es un indicio, no una prueba.

Ejecutar con PYTHONPATH=src. Usa el inventario 3B en lectura y no modifica ningún corpus.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from pqrs_claro.wave2_archive import _private_file
from pqrs_claro.wave3_financial import _PRIVATE, _excluded, _flat, _readonly

ROOT = Path("D:/fiaga_ola4")
SOURCE = Path("D:/fiaga_ola3b/audit_post/archivo.sqlite")
EXTENSIONS = {"pdf", "docx"}


def save(path, value):
    staged = path.with_suffix(".building")
    if path.exists():
        raise FileExistsError("Indique un directorio vacío.")
    _private_file(staged)
    staged.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    staged.rename(path)


def terms(expr):
    return re.compile(r"\b(?:" + expr + r")\b")


PERSONAL = terms(
    r"antecedentes|rut|ruts|hojas? de vida|certibanc\w*|certificacion bancaria|"
    r"cedulas?|inhabilidades|disciplinari\w*|desprendibles?|seguridad social|"
    r"consultas? de inhabilidades|nomina|pension|declaracion de renta|afiliaciones?|"
    r"alumn[oa]s?|estudiantes?|incapacidades?|historia laboral|documento de identidad|"
    r"contactos personales|eps|certificados? de salud|descuentos personales|"
    r"solicitud de vacaciones|cuentas? de cobro|documentos personales|pqrs\w*"
)
OTHER = terms(
    r"fotos?|imagenes|multimedia|pruebas? de impresion|contrase\w+|fotografias?|"
    r"horarios de clase|diplomas?|listados? de asistencia|asistencia a clase|"
    r"examen\w*|boletin de responsables|datos de contacto|titulos academicos"
)
DIRECT = (
    (
        "convenio",
        100,
        r"convenios?|interadministrativ\w*|pccntr|contrato marco|interinstitucional\w*",
    ),
    (
        "modificacion",
        98,
        r"prorrogas?|adiciones?|adicion|otros ?(?:si|ies)|"
        r"modificacion(?:es)? (?:al |del? )?(?:contrat\w*|convenio)|suspension|reinicio",
    ),
    (
        "ejecucion",
        96,
        r"liquidacion|acta (?:de )?(?:cierre|inicio|terminacion|recibo|compromiso)|"
        r"supervision|interventoria|ejecucion|"
        r"informe (?:final|financiero|de avance|de gestion)|alf \d+",
    ),
    (
        "normativa",
        94,
        r"acuerdos?|reglament\w*|estatutos?|circulares?|manuales?|lineamientos?|"
        r"concepto juridico|procedimientos?|normativ\w*|politicas?|instructivos?|directrices",
    ),
    (
        "acta",
        93,
        r"actas?|consejo de facultad|comite (?:de )?(?:contratacion|extension|investigacion)",
    ),
    ("resolucion", 83, r"resoluciones?|resolucion|resol \d+|res \d+"),
    (
        "contrato",
        80,
        r"contratos?|contractual\w*|minutas?|pliegos?|licitacion|adjudicacion|"
        r"secop|estudios? previos?|proceso de contratacion|orden de (?:compra|servicio)",
    ),
    (
        "dependencia",
        76,
        r"facultad|decanatura|vicedecanatura|informe de (?:actividades|extension)|"
        r"proyecto de extension|secretaria (?:general|academica)|comite|rectoria|ascon\w*|buppe\w*",
    ),
    (
        "presupuesto",
        69,
        r"cdp\w*|crp\w*|presupuest\w*|disponibilidad|registro presupuestal|"
        r"valor contratado|balance|costos|desembolsos?|ingresos|egresos|financier\w*",
    ),
    (
        "soporte",
        56,
        r"polizas?|garantia\w*|compras?|ordenes?|prorroga\w*|facturas?|"
        r"certificado de cumplimiento|cotizacion|propuestas?|pagos?|reintegros?|pedidos?",
    ),
    (
        "operativo",
        30,
        r"solicitud\w*|oficios?|actividades|informes?|anexos?|formatos?|certificad\w*",
    ),
)
MATCH = terms("|".join(f"(?P<{k}>{r})" for k, w, r in DIRECT))
WEIGHT = {k: w for k, w, r in DIRECT}
CONTEXT = terms(
    r"convenios?|contratos?|contratacion|secretaria|administraci\w+|"
    r"gesti[oó]n|decana\w+|consejo|proyectos?|asesoria|facultad|extension"
)
YEARS = terms(r"20(?:1[0-9]|2[0-6])")
PROJECT = terms(r"(?:ascon|ednof) ?\d{2} ?\d{3,4}")
NUMBERS = re.compile(r"(?<!\d)\d{9,10}(?!\d)")
SAP = terms(r"sap|(?:45|80)\d{8}|(?:pedido|contrato|documento) \d{9,10}")
PAY = terms(r"pago|pagos|comprobante|recibo|giro|sap|egreso|tesoreria")
SECOP = terms(r"co1 pccntr \d{6,9}")


@dataclass(slots=True)
class Item:
    ext: str
    size: int
    risk: str = ""
    aliases: int = 0
    copies: int = 0
    family: str = "sin_indicio"
    score: int = 0
    pilot: str = ""


def targets(raw):
    return {
        key: {_flat(str(x)).strip().replace(" ", "") for x in raw.get(key, ())}
        for key in ("payment", "receipt", "sap", "contract", "secop", "project")
    }


def match_target(name, t):
    if "co1" in name and any(x.replace(" ", "") in t["secop"] for x in SECOP.findall(name)):
        return "secop"
    for code in NUMBERS.findall(name):
        if code in t["sap"]:
            return "sap"
        if code in t["payment"] and PAY.search(name):
            return "payment"
        if code in t["contract"] and (code.startswith("46") or "contrato" in name):
            return "contract"
    if PAY.search(name) and any(x in t["receipt"] for x in terms(r"\d{6}").findall(name)):
        return "receipt"
    if any(x.replace(" ", "") in t["project"] for x in PROJECT.findall(name)):
        return "project"
    return ""


def classify_alias(item, path, targets):
    parent, _, raw = path.replace("\\", "/").rpartition("/")
    name = _flat(raw.rsplit(".", 1)[0]).strip()
    full = _flat(parent) + " " + name
    if _PRIVATE.search(full) or PERSONAL.search(full) or "@" in path:
        item.risk = "reserva"
        return
    if OTHER.search(name) or raw.startswith("~$"):
        item.risk = item.risk or "ajeno"
        return
    if item.risk:
        return
    direct = match_target(name, targets)
    family = max((m.lastgroup for m in MATCH.finditer(name)), key=WEIGHT.get, default=None)
    if not family:
        if SAP.search(name):
            family = "referencia_sap"
        elif CONTEXT.search(full):
            family = "contexto"
        else:
            family = "sin_indicio"
    score = WEIGHT.get(family, {"referencia_sap": 42, "contexto": 12}.get(family, 0))
    if direct:
        score += 220 if direct != "project" else 190
    elif "ascon" in full or "ednof" in full:
        if any(x.replace(" ", "") in targets["project"] for x in PROJECT.findall(full)):
            score += 45
    year = max(YEARS.findall(full), default="2000")
    score += min(10, max(0, int(year) - 2016))
    if score > item.score:
        item.score, item.family, item.pilot = score, family, direct


ROWS = """select sha256,ruta_original,prioridad,extension,bytes,estado,sensible,
        aprobado,marcas,ruta_destino from procedencias not indexed where sha256 is not null"""


def scan(db, t):
    items = {}
    for row in db.execute("""select sha256,extension,bytes,sensible,prioridad,presente,
         coincide_tamano,coincide_nombre,sha_releida,doc_id from binarios
         where motivo='sin_catalogar'"""):
        sha, ext, size, private, p, present, sz, nm, h, did = row
        if not re.fullmatch("[0-9a-f]{64}", sha) or did:
            raise ValueError("Identidad inconsistente en la auditoría.")
        reason = "reserva" if private else ""
        if p != 4 or not present or not sz or not nm or h not in (None, 1) or size <= 0:
            reason = "origen"
        items[sha] = Item(ext, size, reason)
    for n, row in enumerate(db.execute(ROWS), 1):
        sha, path, p, ext, size, state, private, accepted, flags, dest = row
        item = items.get(sha)
        if item is None:
            continue
        item.aliases += 1
        item.copies += state == "copiado"
        if (
            not path
            or not dest
            or not accepted
            or flags
            or p != 4
            or item.size != size
            or state not in ("copiado", "duplicado")
            or item.ext != ext
        ):
            item.risk = "origen"
        elif private:
            item.risk = "reserva"
        elif not item.risk:
            classify_alias(item, path, t)
        if n % 100000 == 0:
            print("Procedencias", n, flush=True)
    for item in items.values():
        if item.copies != 1:
            item.risk = "origen"
    return items


def rank(item):
    return (
        item.score
        + (10 if item.ext == "docx" else 0)
        + (9 if item.size < 120000 else 4 if item.size < 400000 else 0)
    )


def select(items, limit):
    pool = [
        s
        for s, i in items.items()
        if not i.risk
        and i.ext in EXTENSIONS
        and i.size <= 2_000_000
        and (i.pilot or i.family not in ("sin_indicio", "contexto", "operativo"))
    ]
    pool.sort(key=lambda s: (-rank(items[s]), s))
    return pool[:limit]


def check_aliases(db, selected):
    wanted = set(selected)
    seen = set()
    for row in db.execute(ROWS):
        sha = row["sha256"]
        if sha in wanted:
            if _excluded(row):
                raise ValueError("Alias incompatible con la lectura del documento.")
            seen.add(sha)
    if wanted != seen:
        raise ValueError("Faltan procedencias.")


def select_batch(db, output, items, limit):
    batch = select(items, limit)
    check_aliases(db, batch)
    save(output / "batch_categories.json", {s: items[s].family for s in batch})
    save(output / "batch.json", batch)
    stats = {
        "sha": len(items),
        "batch": len(batch),
        "bytes": sum(items[s].size for s in batch),
        "ext": Counter(items[s].ext for s in batch),
        "family": Counter(items[s].family for s in batch),
        "pilot": Counter(items[s].pilot or "otros" for s in batch),
        "risk": Counter(i.risk or "sin_alerta" for i in items.values()),
    }
    print(json.dumps(stats), flush=True)
    save(output / "batch_stats.json", stats)
    return batch


SHIELD = terms(
    r"cc|c c|nit|telefono|celular|cedula|identificacion|cuenta|banco|tarjeta|"
    r"beneficiario|pasaporte|cel|pension|curaduria|aporte personal|eps|sarlaft"
)
ORDER_CODE = terms(r"450[01]\d{6}|800[01]\d{6}")
ORDER_WORD = terms(
    r"contratos?|pedido|sap|orden|servicios?|minuta|secop|convenio|"
    r"cdp|crp|prorroga|acta|liquidacion|contratacion|contratista|poliza"
)
EXPLICIT_PAYMENT = terms(
    r"(?:documento (?:de pago |sap )|sap |comprobante sap )"
    r"(?:(?:nro|no|numero) )?(\d{9,10})(?: (20[012]\d))?"
)
EXPLICIT_RECEIPT = terms(
    r"(?:recibo|comprobante) (?:de (?:pago|egreso) )?"
    r"(?:(?:nro|no|numero) )?([7][123]\d{4})"
)
AUX_PROJECT = terms(r"(ascon|ednof) ?(\d\d) ?(\d{3,4})")
OFFICIAL = terms(r"co1 (pccntr|req|b dos|b dos1|bdos) (\d{6,10})")
OFFICIAL_CONTRACT = terms(r"(2134000\d) (\d{4}) (20[012]\d)")
CONTRACT_CODE = terms(
    r"(?:contrato|convenio) (?:nro |no |numero )?(4600\d{6}|\d{3,6} (?:de )?20[012]\d)"
)


def references(path):
    """Un nombre solo sirve para localizar. Nunca se deduce un pago por ubicación."""
    folder, _, raw = path.replace("\\", "/").rpartition("/")
    name = _flat(raw.rsplit(".", 1)[0]).strip()
    if SHIELD.search(name):
        return None
    pairs = set()
    for typ, digits in OFFICIAL.findall(name):
        typ = typ.replace(" ", "").upper()
        pairs.add(("secop_id" if typ == "PCCNTR" else "process", "CO1." + typ + "." + digits))
    for prefix, year, number in AUX_PROJECT.findall(name):
        if prefix == "ascon" and len(number) == 3:
            pairs.add(("ascon", f"ASCON-{year}-{number}"))
        elif prefix == "ednof" and len(number) == 4:
            pairs.add(("project", f"EDNOF{year}-{number}"))
    for code in ORDER_CODE.findall(name):
        # Un número suelto puede ser una identificación personal. Exigir marca
        # contractual directa o la misma referencia en su carpeta contractual.
        if ORDER_WORD.search(name) or (code in folder and ORDER_WORD.search(_flat(folder))):
            pairs.add(("order_no", code))
    for code in CONTRACT_CODE.findall(name):
        pairs.add(("contract_no", code.replace(" de ", "-").replace(" ", "-")))
    pairs.update(("contract_no", "-".join(parts)) for parts in OFFICIAL_CONTRACT.findall(name))
    for code, year in EXPLICIT_PAYMENT.findall(name):
        if not code.startswith(("45", "80", "46")):
            pairs.add(("sap_doc", code + "-" + year if year else code))
    pairs.update(("receipt", code) for code in EXPLICIT_RECEIPT.findall(name))
    return pairs


def build_locators(db, output, items, selected):
    chosen = set(selected)
    links = {}
    forbidden = set()
    for row in db.execute(ROWS):
        sha = row["sha256"]
        item = items.get(sha)
        if (
            not item
            or item.risk
            or sha in chosen
            or sha in forbidden
            or item.ext not in ("pdf", "docx", "doc", "xlsx", "xls")
        ):
            continue
        pairs = references(row["ruta_original"])
        if pairs is None:
            forbidden.add(sha)
        elif pairs:
            links.setdefault(sha, set()).update(pairs)
    for sha, pairs in links.items():
        if len({k for k, v in pairs}) != len(pairs):
            forbidden.add(sha)
    for s in forbidden:
        links.pop(s, None)
    # Comprobar de nuevo todos los alias, también los que no aportan un código.
    check_aliases(db, links)
    frequencies = Counter(pair for refs in links.values() for pair in refs)
    safe = {s: {r for r in refs if frequencies[r] <= 100} for s, refs in links.items()}
    safe = {s: v for s, v in safe.items() if v}
    dest = output / "locators.sqlite"
    if dest.exists():
        raise FileExistsError("Ya hay un localizador.")
    staged = dest.with_suffix(".building")
    _private_file(staged)
    with closing(sqlite3.connect(staged)) as wr:
        wr.executescript("""
           PRAGMA journal_mode=MEMORY;
           PRAGMA temp_store=MEMORY;
           CREATE TABLE locators(kind TEXT NOT NULL,value TEXT NOT NULL,sha256 TEXT NOT NULL,
             PRIMARY KEY(kind,value,sha256)) WITHOUT ROWID;
        """)
        wr.executemany(
            "insert into locators values(?,?,?)",
            ((k, v, s) for s, refs in safe.items() for k, v in sorted(refs)),
        )
        wr.commit()
        counts = {
            r[0]: dict(rows=r[1], keys=r[2])
            for r in wr.execute(
                "select kind,count(*),count(distinct value) from locators group by 1"
            )
        }
        if wr.execute("pragma quick_check").fetchall() != [("ok",)]:
            raise ValueError("Integridad del localizador")
    staged.rename(dest)
    stats = dict(
        shas=len(safe),
        rows=sum(map(len, safe.values())),
        counts=counts,
        keys_above_cap=sum(n > 100 for n in frequencies.values()),
    )
    save(output / "locator_stats.json", stats)
    print(json.dumps(stats), flush=True)
    return set(safe)


def document_map(db, selected):
    return dict(
        db.execute(
            """select sha256,ruta_destino from binarios
      where motivo='sin_catalogar' and sensible=0
      and sha256 in (select value from json_each(?))""",
            (json.dumps(sorted(selected)),),
        )
    )


def read_bytes(path, sha):
    import hashlib

    from pqrs_claro.wave2_archive import ARCHIVE

    file = Path(path).resolve(strict=True)
    if not file.is_relative_to((ARCHIVE / "sin_prioridad").resolve()) or file.stem != sha:
        raise ValueError("Archivo fuera de origen")
    if file.stat().st_size > 2_000_000:
        raise ValueError("Se excede el tamaño del lote")
    data = file.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError("Origen modificado")
    return data


def plan_pdf(data):
    import pymupdf

    from pqrs_claro.corpus_text import _alnum_count

    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if doc.is_encrypted or not doc.is_pdf or not doc.page_count:
            raise ValueError("PDF no verificable")
        needed = []
        counts = []
        for page in doc:
            count = _alnum_count(page.get_text("text", sort=True) or "")
            counts.append(count)
            if count < 20 and page.get_images(full=False):
                needed.append(page.number + 1)
        if not needed and sum(counts) < 40:
            needed = [n + 1 for n, c in enumerate(counts) if c < 20]
        return dict(
            total_pages=doc.page_count,
            required_pages=needed,
            good_pages=sum(c >= 20 for c in counts),
            error=False,
        )


def plan_ocr(db, output, items, batch):
    """Leer cabeceras, páginas y huella. El OCR se limita al subconjunto del piloto."""
    import pymupdf

    from pqrs_claro.corpus_master import doc_id_from_sha256
    from pqrs_claro.corpus_text import extract_docx_file

    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    pilot = {s for s in batch if items[s].pilot in ("sap", "project")}
    pdf = {s for s in pilot if items[s].ext == "pdf"}
    sample = set()
    for ext in ("pdf", "docx"):
        sample.update(sorted(s for s in batch if items[s].ext == ext)[:100])
    paths = document_map(db, pdf | sample)
    if set(paths) != (pdf | sample):
        raise ValueError("El lote ya no coincide")
    queue = {}
    stats = Counter(pilot=len(pilot), pilot_pdf=len(pdf))
    for sha in sorted(paths):
        ext = items[sha].ext
        data = read_bytes(paths[sha], sha)
        if ext == "docx":
            result = extract_docx_file(Path(paths[sha]), doc_id_from_sha256(sha), sha)
            stats["sample_docx_" + result.status] += 1
            continue
        try:
            rec = plan_pdf(data)
        except (ValueError, OSError, RuntimeError):
            rec = dict(total_pages=0, required_pages=[], good_pages=0, error=True)
        for tag, include in (("sample", sha in sample), ("pilot", sha in pilot)):
            if include:
                stats[tag + "_pdf_total_pages"] += rec["total_pages"]
                stats[tag + "_pdf_to_ocr"] += len(rec["required_pages"])
                stats[tag + "_pdf_short"] += 0 < rec["total_pages"] <= 5
                stats[tag + "_pdf_native"] += rec["good_pages"] > 0
                stats[tag + "_pdf_error"] += rec["error"]
                stats[tag + "_pdf_jobs"] += bool(rec["required_pages"])
        if sha in pdf:
            queue[sha] = rec
    output.mkdir(exist_ok=True, parents=True)
    save(output / "queue.json", queue)
    save(output / "sample.json", stats)
    print(json.dumps(stats), flush=True)
    return queue


def run_ocr(db, output, queue, workers=3):
    import threading
    import time
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    import pymupdf

    from pqrs_claro.wave2_ocr import _reader, _recognize, _render

    if workers not in (1, 2, 3):
        raise ValueError("Se admiten entre uno y tres lectores")
    started = time.monotonic()
    jobs = {s: v for s, v in queue.items() if v["required_pages"] and not v["error"]}
    paths = document_map(db, jobs)
    if set(paths) != set(jobs):
        raise ValueError("Faltan documentos")
    results = {
        s: dict(sha256=s, **q, pages=[], failed_pages=[], blank_pages=[]) for s, q in jobs.items()
    }
    stats = Counter(documents=len(jobs), source_errors=sum(q["error"] for q in queue.values()))
    with ExitStack() as stack:
        readers = deque(
            stack.enter_context(_reader("indra", 2)) for _ in range(min(workers, len(jobs)))
        )
        worker = threading.local()

        def assign():
            worker.read = readers.popleft()

        def text(png):
            try:
                return _recognize(worker.read, png)[:2]
            except Exception:
                return "failed", ""

        pool = stack.enter_context(ThreadPoolExecutor(max_workers=workers, initializer=assign))
        pending = deque()

        def consume():
            result, n, future = pending.popleft()
            status, literal = future.result() if future else ("blank", "")
            stats[status] += 1
            if status == "ocr":
                result["pages"].append(
                    dict(page_no=n, method="ocr", needs_review=True, literal_text=literal)
                )
            elif status == "blank":
                result["blank_pages"].append(n)
            else:
                result["failed_pages"].append(n)

        for s, q in jobs.items():
            data = read_bytes(paths[s], s)
            if plan_pdf(data) != q:
                raise ValueError("El plan de páginas ha cambiado.")
            with pymupdf.open(stream=data, filetype="pdf") as doc:
                for n in q["required_pages"]:
                    try:
                        png = _render(doc, n, 160, "")
                    except (ValueError, RuntimeError, OSError):
                        stats["failed"] += 1
                        results[s]["failed_pages"].append(n)
                        continue
                    pending.append((results[s], n, pool.submit(text, png) if png else None))
                    if len(pending) >= workers * 2:
                        consume()
        while pending:
            consume()
    for s, value in results.items():
        done = [x["page_no"] for x in value["pages"]] + value["blank_pages"] + value["failed_pages"]
        if sorted(done) != value["required_pages"]:
            raise ValueError("Resultado OCR incompleto")
        save(output / (s + ".json"), value)
    stats["seconds"] = round(time.monotonic() - started, 2)
    save(output / "stats.json", stats)
    print(json.dumps(stats), flush=True)
    return stats


def verified_body(data):
    """Leer únicamente un miembro OOXML local completo aun si el directorio central se dañó."""
    import struct
    import zlib

    from lxml import etree

    key = b"word/document.xml"
    positions = [
        m.start() - 30
        for m in re.finditer(re.escape(key), data)
        if m.start() >= 30 and data[m.start() - 30 : m.start() - 26] == b"PK\x03\x04"
    ]
    if len(positions) != 1:
        raise ValueError("El miembro de texto falta o es ambiguo.")
    pos = positions[0]
    _, _, flags, codec, _, _, checksum, compressed, size, name, extra = struct.unpack_from(
        "<4s5H3I2H", data, pos
    )
    start = pos + 30 + name + extra
    if (
        flags & ~0x806
        or codec != 8
        or name != len(key)
        or not 0 < size <= 16 * 1024 * 1024
        or not compressed
        or start + compressed > len(data)
    ):
        raise ValueError("Cabecera de texto no admitida.")
    reader = zlib.decompressobj(-15)
    raw = reader.decompress(data[start : start + compressed], size + 1)
    if (
        not reader.eof
        or reader.unused_data
        or reader.unconsumed_tail
        or len(raw) != size
        or zlib.crc32(raw) != checksum
    ):
        raise ValueError("Texto incompleto o alterado.")
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True, recover=False)
    root = etree.fromstring(raw, parser)
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    if (
        root.getroottree().docinfo.doctype
        or root.tag != ns + "document"
        or len(root.findall(ns + "body")) != 1
    ):
        raise ValueError("Estructura OOXML no válida.")
    return root, ns


def recovered_pages(data):
    """Respetar los mismos límites, tablas y orden de párrafos del lector nativo."""
    from dataclasses import asdict

    from pqrs_claro.corpus_text import (
        MAX_VIRTUAL_TEXT_CHARS,
        _extract_w_paragraph_text,
        _extract_w_table_rows,
        _split_text_to_virtual_pages,
    )

    root, ns = verified_body(data)
    parts = []

    def paragraph(node, skip=True):
        value = _extract_w_paragraph_text(node, ns, skip_txbx=skip)
        if value:
            parts.append(value)

    for child in root.find(ns + "body"):
        if child.tag == ns + "p":
            paragraph(child)
        elif child.tag == ns + "tbl":
            parts.extend(_extract_w_table_rows(child, ns))
        elif child.tag == ns + "sdt":
            for node in child.iter(ns + "p"):
                paragraph(node)
    for box in root.iter(ns + "txbxContent"):
        for node in box.iter(ns + "p"):
            paragraph(node, False)
    text = "\n".join(parts).strip()
    if not text or len(text) > MAX_VIRTUAL_TEXT_CHARS:
        raise ValueError("Sin texto o excede el límite de extracción.")
    return [
        asdict(page)
        for page in _split_text_to_virtual_pages(text, method="recovered", needs_review=True)
    ]


def rescue_docx(db, folder):
    import zlib

    from lxml import etree

    out = folder / "docx"
    out.mkdir(parents=True, exist_ok=True)
    with closing(_readonly(folder / "corpus" / "corpus_master.sqlite")) as m:
        wanted = {
            s
            for (s,) in m.execute("""select distinct d.sha256 from documents d
           join document_locations l using(doc_id) join collections c using(collection_id)
           where json_extract(l.source_tags_json,'$.pilot')='archivo_4'
            and d.extract_status='error' and d.error_code='docx_corrupt' and d.ext='.docx'
            and l.is_active and c.enabled_by_default
            and d.sensitivity not in ('case_private','restricted_pii')
            and l.sensitivity_override not in ('case_private','restricted_pii')""")
        }
    batch = set(json.loads((folder / "inventory" / "batch.json").read_text()))
    paths = document_map(db, wanted & batch)
    if set(paths) != wanted:
        raise ValueError("Se detectaron documentos fuera de lote.")
    stats = Counter(total=len(wanted))
    for sha, path in paths.items():
        data = read_bytes(path, sha)
        try:
            pages = recovered_pages(data)
        except (ValueError, etree.XMLSyntaxError, zlib.error):
            stats["unverified"] += 1
            continue
        payload = dict(sha256=sha, method="recovered", needs_review=True, pages=pages)
        dest = out / (sha + ".json")
        if dest.exists():
            if json.loads(dest.read_text(encoding="utf-8")) != payload:
                raise ValueError("La extracción anterior no coincide con el original.")
            stats["previous"] += 1
        else:
            save(dest, payload)
        stats["verified"] += 1
        stats["pages"] += len(pages)
    print(json.dumps(stats), flush=True)
    return stats


def extend_ocr(db, folder, items, limit=200, seconds=180, suffix="extra"):
    """Ampliación cerrada, con el OCR previo intacto y límite de tiempo."""
    import threading
    import time
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    import pymupdf

    from pqrs_claro.wave2_ocr import _reader, _recognize, _render

    start = time.monotonic()
    out = folder / "ocr"
    old = set(json.loads((out / "queue.json").read_text(encoding="utf8")))
    with closing(_readonly(folder / "corpus" / "corpus_master.sqlite")) as m:
        wanted = {
            s
            for (s,) in m.execute("""select distinct d.sha256 from documents d
           join document_locations l using(doc_id) join collections c using(collection_id)
           where json_extract(l.source_tags_json,'$.pilot')='archivo_4'
            and d.extract_status='needs_ocr' and d.ext='.pdf' and l.is_active
            and c.enabled_by_default
            and d.sensitivity not in ('case_private','restricted_pii')
            and l.sensitivity_override not in ('case_private','restricted_pii')""")
        }
    batch = set(json.loads((folder / "inventory" / "batch.json").read_text()))
    order = sorted(((wanted - old) & batch), key=lambda s: (-rank(items[s]), items[s].size, s))
    paths = document_map(db, order)
    stats = Counter(found=len(order))
    queue = {}
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
    with ExitStack() as stack:
        readers = deque(stack.enter_context(_reader("indra", 2)) for _ in range(3))
        worker = threading.local()

        def assign():
            worker.read = readers.popleft()
            worker.read.timeout = 12

        def invoke(png):
            if png is None:
                return "blank", ""
            try:
                return _recognize(worker.read, png)[:2]
            except Exception:
                return "failed", ""

        pool = stack.enter_context(ThreadPoolExecutor(max_workers=3, initializer=assign))
        pend = deque()

        def consume():
            sha, q, tasks = pend.popleft()
            result = dict(sha256=sha, **q, pages=[], blank_pages=[], failed_pages=[])
            for n, f in tasks.items():
                status, literal = f.result()
                stats[status] += 1
                if status == "ocr":
                    result["pages"].append(
                        dict(page_no=n, method="ocr", needs_review=True, literal_text=literal)
                    )
                else:
                    result[status + "_pages"].append(n)
            save(out / (sha + ".json"), result)
            stats["completed"] += 1
            if stats["completed"] % 25 == 0:
                print(json.dumps(stats), round(time.monotonic() - start, 1), flush=True)

        for s in order:
            if (
                len(queue) >= limit
                or stats["pages"] >= 600
                or time.monotonic() - start > seconds - 12
            ):
                break
            if (out / (s + ".json")).exists():
                continue
            data = read_bytes(paths[s], s)
            try:
                with pymupdf.open(stream=data, filetype="pdf") as doc:
                    if doc.page_count > 2 or doc.is_encrypted:
                        continue
                    q = plan_pdf(data)
                    if not q["required_pages"] or len(q["required_pages"]) + stats["pages"] > 600:
                        continue
                    imgs = {n: _render(doc, n, 160, "") for n in q["required_pages"]}
            except (OSError, ValueError, RuntimeError):
                stats["source_error"] += 1
                continue
            queue[s] = q
            pend.append((s, q, {n: pool.submit(invoke, png) for n, png in imgs.items()}))
            stats["pages"] += len(imgs)
            if len(pend) >= 4:
                consume()
        while pend:
            consume()
    stats["seconds"] = round(time.monotonic() - start, 2)
    save(out / ("queue_" + suffix + ".json"), queue)
    save(out / ("stats_" + suffix + ".json"), stats)
    print(json.dumps(stats), flush=True)
    return stats


HIGH = {
    "convenio",
    "modificacion",
    "ejecucion",
    "normativa",
    "acta",
    "resolucion",
    "contrato",
    "dependencia",
}
LOTS = {
    "01_textos": "Lectura de documentos por prioridad",
    "02_proyectos": "Referencias del piloto en libros o documentos para convertir",
    "03_localizadores": "Solo localización por códigos exactos",
    "04_documental": "Siguiente revisión institucional de PDF y DOCX",
    "05_tablas": "Tablas con señal temática",
    "06_conversion": "Documentos institucionales con conversión pendiente",
    "07_soporte": "Soportes auxiliares para contrastar",
    "08_referencia": "Referencia sin suficiente contexto de identificación",
    "09_contexto": "Contexto general o administrativo",
    "10_sin_indicio": "Sin indicio directo suficiente",
    "11_reserva": "Revisión separada por alertas personales o de acceso",
    "12_ajeno": "Señales de contenido fuera de alcance",
    "13_origen": "Metadatos de procedencia incompatibles",
}


def utility(sha, item, batch, extra, linked):
    if item.risk:
        return {"origen": "13_origen", "reserva": "11_reserva", "ajeno": "12_ajeno"}[item.risk]
    if sha in batch:
        return "01_textos"
    if sha in extra:
        return "02_proyectos"
    if sha in linked:
        return "03_localizadores"
    if item.family in ("operativo", "contexto"):
        return "09_contexto"
    if item.family == "sin_indicio":
        return "10_sin_indicio"
    if item.family == "referencia_sap":
        return "08_referencia"
    if item.ext in ("xls", "xlsx"):
        return "05_tablas"
    if item.family in HIGH:
        return "04_documental" if item.ext in EXTENSIONS else "06_conversion"
    return "07_soporte"


def split_lots(output, items, batch, linked):
    batch = set(batch)
    extra = {
        s
        for s, item in items.items()
        if s not in batch
        and not item.risk
        and item.pilot in ("sap", "project")
        and item.ext in ("doc", "xls", "xlsx")
    }
    linked = set(linked) - extra
    if linked & batch:
        raise ValueError("Una fuente ya seleccionada aparece en los localizadores")
    lots = {lot: [] for lot in LOTS}
    for sha, item in items.items():
        lots[utility(sha, item, batch, extra, linked)].append(sha)
    root = output / "lots"
    root.mkdir(exist_ok=False)
    stats = {}
    for lot, rows in lots.items():
        rows.sort(key=lambda s: (-rank(items[s]), s))
        save(root / (lot + ".json"), rows)
        stats[lot] = dict(
            n=len(rows),
            size=sum(items[s].size for s in rows),
            extensions=Counter(items[s].ext for s in rows),
            labels=Counter(items[s].family for s in rows if not items[s].risk),
        )
    if sum(row["n"] for row in stats.values()) != len(items):
        raise ValueError("Faltan originales")
    total = dict(
        unique=len(items),
        routes=sum(i.aliases for i in items.values()),
        with_duplicates=sum(i.aliases > 1 for i in items.values()),
        size=sum(i.size for i in items.values()),
        lots=stats,
    )
    save(output / "lots.json", total)
    save(output / "profile_columns.json", list(Item.__dataclass_fields__))
    return total


def main():
    from dataclasses import astuple

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action", choices=("select", "ocr", "extend", "recover"), default="select", nargs="?"
    )
    p.add_argument("--source", type=Path, default=SOURCE)
    p.add_argument("--folder", type=Path, default=ROOT)
    p.add_argument("--limit", type=int, default=10000)
    p.add_argument("--label", choices=("extra", "second"), default="extra")
    args = p.parse_args()
    folder = args.folder.resolve()
    output = folder / "inventory"
    if args.limit < 1:
        p.error("Indique un límite positivo.")
    with closing(_readonly(args.source)) as db:
        if args.action == "select":
            if output.exists() and any(output.iterdir()):
                p.error("Se requiere un directorio de inventario vacío.")
            output.mkdir(parents=True, exist_ok=True)
            raw = json.loads((folder / "targets.json").read_text(encoding="utf-8"))
            items = scan(db, targets(raw))
            batch = select_batch(db, output, items, args.limit)
            save(output / "profile.json", {s: astuple(i) for s, i in items.items()})
            linked = build_locators(db, output, items, batch)
            save(output / "locator_batch.json", sorted(linked))
            split_lots(output, items, batch, linked)
        elif args.action == "recover":
            rescue_docx(db, folder)
        else:
            loaded = json.loads((output / "profile.json").read_text(encoding="utf-8"))
            items = {s: Item(*terms) for s, terms in loaded.items()}
            if args.action == "ocr":
                batch = json.loads((output / "batch.json").read_text(encoding="utf-8"))
                queue = plan_ocr(db, folder / "ocr", items, batch)
                run_ocr(db, folder / "ocr", queue)
            else:
                limit = 200 if args.label == "extra" else 600
                extend_ocr(db, folder, items, limit, 180, args.label)


if __name__ == "__main__":
    main()
