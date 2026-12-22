"""Piloto de fuentes financieras P4, aislado del corpus vigente hasta su verificación.

Sobre un snapshot nuevo ejecutar prepare, native, convert, ocr, merge y review.
El último paso retira las extracciones restringidas antes de verificar y generar
los vectores de la copia. Ni la cola ni este módulo activan una generación.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from ..config import Settings
from ..corpus_entities import normalize_sensitivity
from ..corpus_master import CorpusCatalog
from .archive import archive_record
from .classification import classify_evidence

COLLECTION = "archivo-z-general"
ROOT = "espejo_z_d"
BATCH = "wave3_financial"
_SIGNAL = re.compile(
    r"\b(?:comprobantes? (?:de )?(?:pagos?|egresos?|giros?|transferencias?)|"
    r"soportes? (?:de )?(?:pagos?|giros?|transferencias?)|egresos?|giros?|desembolsos?)\b"
)
_PRIVATE = re.compile(
    r"\b(?:cuentas? (?:de )?(?:ahorros?|corrientes?|bancarias?)|"
    r"numero de cuenta|nro de cuenta|tipo de cuenta|cuenta (?:no|nro|num|numero) \d|"
    r"(?:datos|informacion|referencia|certificado|certificacion) bancari[oa]s?|"
    r"tarjeta (?:de )?(?:credito|debito)|nominas?|desprendibles?|"
    r"honorarios personales|historia laboral|historia clinica|hojas? de vida|"
    r"cedulas?|documento de identidad|registro civil|datos personales|"
    r"numero de identificacion personal|domicilio particular|correo personal|"
    r"clave (?:personal|bancaria)|pensionados?|cuotas? alimentarias?)\b"
)


def _flat(value):
    plain = unicodedata.normalize("NFKD", value.lower()).encode("ascii", "ignore").decode()
    return re.sub("[^a-z0-9]+", " ", plain)


def signal(path):
    """Señal de selección. El nombre por sí solo no demuestra que haya un giro."""
    stem = path.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    hit = _SIGNAL.search(_flat(stem))
    return hit.group() if hit else None


def _readonly(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _stage(folder):
    config = json.loads((folder / "origen.json").read_text(encoding="utf-8"))
    if folder.resolve() in {
        Path(config["source"]).resolve(),
        Settings.load().resolved_corpus_dir.resolve(),
    }:
        raise ValueError("Trabajar en la copia del corpus, nunca en el origen o el activo.")
    return folder / "corpus_master.sqlite"


def _selected(selection, archive):
    with closing(_readonly(selection)) as db:
        db.execute("ATTACH DATABASE ? AS a", (archive.resolve().as_uri() + "?mode=ro",))
        db.execute("PRAGMA query_only=ON")
        picked = {}
        for sha, name in db.execute("""
            SELECT a.sha256,a.ruta_original FROM a.procedencias a
            JOIN evaluacion e ON a.sha256=e.sha256
            WHERE e.prioridad<=10 AND a.prioridad=4 AND a.estado='copiado'
        """):
            reason = signal(name)
            if reason:
                picked[sha] = reason
        grouped = defaultdict(list)
        for row in db.execute(
            """
            SELECT * FROM a.procedencias
            WHERE sha256 IN (SELECT value FROM json_each(?))
            ORDER BY sha256,estado,id
        """,
            (json.dumps(sorted(picked)),),
        ):
            grouped[row["sha256"]].append(row)
        for sha, rows in grouped.items():
            yield sha, picked[sha], rows


def _excluded(row):
    path = row["ruta_original"]
    return (
        row["sensible"]
        or row["prioridad"] != 4
        or _PRIVATE.search(_flat(path))
        or normalize_sensitivity(None, path) in {"case_private", "restricted_pii"}
    )


def _physical_file(root, row, sha):
    path = Path(row["ruta_destino"]).resolve()
    if not path.is_relative_to((root / "sin_prioridad").resolve()) or path.stem != sha:
        raise ValueError("Ruta de P4 fuera del espejo o con identidad ambigua.")
    with path.open("rb") as f:
        if (
            path.stat().st_size != row["bytes"]
            or hashlib.file_digest(f, "sha256").hexdigest() != sha
        ):
            raise ValueError("Original modificado. Se interrumpió la carga.")
    return path


def prepare(folder, previous):
    """Valida todas las procedencias, conserva rutas y deduplica por archivo físico."""
    import pymupdf

    master = _stage(folder)
    stats = Counter()
    reasons = Counter()
    records = []
    with closing(_readonly(master)) as m:
        root = Path(
            m.execute("SELECT base_path FROM storage_roots WHERE root_id=?", (ROOT,)).fetchone()[0]
        )
        other = {
            r[0]
            for r in m.execute(
                """
          SELECT DISTINCT d.sha256 FROM documents d JOIN document_locations l USING(doc_id)
          WHERE COALESCE(json_extract(l.source_tags_json,'$.pilot'),'')!=?
        """,
                (BATCH,),
            )
        }
    for sha, reason, rows in _selected(
        previous / "seleccion_p4.sqlite", previous / "archivo.sqlite"
    ):
        stats["candidates"] += 1
        reasons[reason] += 1
        if sha in other:
            stats["already_present"] += 1
            continue
        if any(_excluded(r) for r in rows):
            stats["restricted_by_path"] += 1
            continue
        main = rows[0]
        if main["estado"] != "copiado" or not signal(main["ruta_original"]):
            raise ValueError("Falta el original físico de P4.")
        path = _physical_file(root, main, sha)
        ext = main["extension"].lower().lstrip(".")
        stats[ext] += 1
        if ext == "pdf":
            try:
                with pymupdf.open(path) as doc:
                    stats["pdf_pages"] += len(doc)
            except (RuntimeError, ValueError, OSError):
                stats["unreadable_pdfs"] += 1
                continue
        for row in rows:
            if Path(row["ruta_destino"]).resolve() != path:
                raise ValueError("Un alias apunta a otro archivo.")
            rec = archive_record(row, root)
            # El carril tipográfico lo determina la extensión. Evitar que una carpeta
            # llamada «Acuerdos» confiera autoridad normativa a un comprobante.
            records.append(
                replace(
                    rec,
                    ext=ext,
                    doc_family_hint=None if ext in ("xls", "xlsx") else "financial_candidate",
                    source_tags={**rec.source_tags, "pilot": BATCH, "signal": reason},
                )
            )
    if not records:
        raise ValueError("No hay documentos admisibles para la carga.")
    print(json.dumps(dict(stats)), flush=True)
    with CorpusCatalog(master) as catalog:
        run = catalog.start_ingest_run(ROOT)
        try:
            result = catalog.upsert_records(
                root_id=ROOT,
                run_id=run,
                records=records,
                deactivate_missing=False,
                commit_every=len(records) + 1,
            )
            if result["errors_count"] or result["locations_deactivated"]:
                raise ValueError("Carga incompleta del piloto financiero.")
            catalog.finish_ingest_run(run, ROOT, result)
        except Exception:
            catalog.conn.rollback()
            catalog.finish_ingest_run(run, ROOT, {"errors_count": 1}, status="failed")
            raise
    return dict(summary=dict(stats), signals=dict(reasons), ingest=result)


def _rows(m):
    return m.execute(
        """
        SELECT DISTINCT d.doc_id,d.sha256,d.ext,d.title,d.lane,d.extract_status,
               r.base_path,l.storage_path
        FROM document_locations l JOIN documents d USING(doc_id)
        JOIN storage_roots r USING(root_id)
        WHERE l.is_active=1 AND l.collection_id=? AND json_extract(l.source_tags_json,'$.pilot')=?
        ORDER BY d.doc_id
        """,
        (COLLECTION, BATCH),
    ).fetchall()


def native(folder, workers):
    from ..corpus_tabular import extract_corpus_tabular
    from ..corpus_text import extract_corpus_text

    master = _stage(folder)
    with closing(_readonly(master)) as m:
        ids = {r[0] for r in _rows(m)}
        pending = {
            r[0] for r in m.execute("SELECT doc_id FROM documents WHERE extract_status='pending'")
        }
        if not ids or pending - ids:
            raise ValueError("La cola nativa debe corresponder exclusivamente al piloto.")
    text = extract_corpus_text(master, folder / "corpus_text.sqlite", workers=workers)
    print(json.dumps(text), flush=True)
    sheets = extract_corpus_tabular(master, folder / "tabular_store.sqlite", workers=workers)
    return {"text": text, "sheets": sheets}


def _convert(folder, workers, program):
    from .conversion import Job, run

    with closing(_readonly(_stage(folder))) as db:
        jobs = [
            Job(sha, ext.lstrip("."), "P4", Path(base) / rel, Path(base))
            for did, sha, ext, _, _, status, base, rel in _rows(db)
            if status == "pending_conversion" and ext in {".doc", ".xls"}
        ]
    if not jobs:
        return {"pending": 0}
    output = folder.parent / "conversion"
    run(output, program, jobs, workers=workers, retry=True)
    with closing(_readonly(output / "manifest.sqlite")) as db:
        return dict(db.execute("SELECT status,count(*) FROM conversions GROUP BY status"))


def _ocr(folder, workers):
    from .ocr import retry_ink, run, status

    with closing(_readonly(_stage(folder))) as db:
        priority = [
            row[0] for row in _rows(db) if row[2] == ".pdf" and row[5] in {"needs_ocr", "partial"}
        ]
    if not priority:
        return {"pending": 0}
    output = folder.parent / "ocr"
    options = dict(priority_only=True, corpus_dir=folder, collections=(COLLECTION,), threads=1)
    run(output, priority, workers=workers, **options)
    print(json.dumps(status(output)), flush=True)
    retry_ink(output, priority=priority, **options)
    return status(output)


def merge(folder):
    """Integra únicamente resultados locales del lote verificado."""
    from .integration import apply_conversions, apply_ocr
    from .ocr import iter_outcomes

    with closing(_readonly(_stage(folder))) as db:
        records = _rows(db)
        shas = {r[0]: r[1] for r in records}
        if not shas:
            raise ValueError("No se ha preparado el lote financiero.")
        pending = sum(r[5] == "pending_conversion" for r in records)
    results = {}
    converted = folder.parent / "conversion"
    if (converted / "manifest.sqlite").is_file():
        with closing(_readonly(converted / "manifest.sqlite")) as c:
            if {r[0] for r in c.execute("SELECT sha256 FROM conversions")} - set(shas.values()):
                raise ValueError("Existen conversiones ajenas al piloto.")
        if pending:
            conversions = apply_conversions(folder, converted)
            # El conversor común también observa documentos antiguos pendientes.
            # Limitar el recuento a las huellas propias del manifiesto financiero.
            conversions.pop("waiting", None)
            conversions["waiting"] = pending - sum(conversions.values())
            results["conversion"] = conversions
    batch = folder.parent / "ocr"
    if (batch / "results.sqlite").is_file():
        if any(shas.get(o.doc_id) != o.sha256 for o in iter_outcomes(batch)):
            raise ValueError("Existen lecturas ajenas al piloto.")
        results["ocr"] = apply_ocr(folder, batch)
    return results


# Una autorización para girar o una orden de pago no acredita la transferencia.
_REQUEST = re.compile(
    r"\b(?:solicitud(?:es)?|solicit[oa]|autorizacion|autoriz[oa]|autorizamos|"
    r"proyeccion|programacion|orden(?:es)? de pago|orden(?:es)? de giro|presupuesto|"
    r"programa de desembolsos|cuenta de cobro)\b"
)
_RECEIPT = re.compile(
    r"\b(?:comprobante (?:de )?(?:pago|egreso|transferencia|giro)|"
    r"(?:pago|giro|transferencia|transaccion) (?:realizad[oa]|exitos[oa]|efectuad[oa])|"
    r"recibo de (?:caja|pago)|fecha (?:del? )?pago (?:real|efectivo))\b"
)
_BOOK = re.compile(
    r"\b(?:egresos?|desembolsos?|girad[oa]s?|giros?|pagos?|orden de compra|"
    r"ejecucion presupuestal|cuentas? por pagar)\b"
)
_SENSITIVE_NUM = re.compile(
    r"\b(?:(?:c c|cc|celular|telefono personal|id beneficiario|identificacion beneficiario|"
    r"cuenta destino|cuenta origen|cuenta beneficiari[oa]|cuenta bancaria|num cuenta|"
    r"cuenta a abonar|cta|documento de identidad|tarjeta|nit cc|cc nit|"
    r"cuenta del proveedor|numero cuenta)(?: no| numero| nro| n)? (?:\d *){6,22}|"
    r"(?:banco|bancolombia|davivienda) (?:\w+ ){0,4}\d{7,20}|"
    r"tipo documento (?:cc|cedula)|identificacion del beneficiario)\b"
)
_MAIL = re.compile(r"[\w.+-]{1,64}@[\w.-]{1,120}\.[a-z]{2,12}\b", re.I)
_PERSONAL = re.compile(
    r"\b(?:salario[s]?|historial de aportes|descuentos de nomina|planilla de aportes|"
    r"aporte[s]? (?:a |de )?(?:pension|salud|seguridad social)|salud y pension|"
    r"liquidacion de prestaciones|datos del empleado|sueldo basico|eps|"
    r"numero de documento de identidad|pasaporte|direccion de residencia|"
    r"datos del titular|tarjeta de identidad|numero celular|nro celular|"
    r"detalle de nomina|datos del beneficiario)\b"
)
_PERSONAL_NUMBER = re.compile(
    r"\b(?:cedula|cc|c c|identificacion|nif|telefono|celular|movil|"
    r"num celular|tel|cel|tarjeta de identidad) (?:[a-z]{1,16} ){0,3}"
    r"(?:\d *){6,18}\b"
)
_BANK_NUMBER = re.compile(
    r"\b(?:banco\w*|davivienda|tarjeta|cuentas?|cta|ahorros?|corriente|"
    r"producto origen|producto destino|producto a debitar|producto a acreditar) "
    r"(?!(?:de )?(?:cobro|mayor|contable)\b)(?:[a-z]{1,16} ){0,4}(?:\d *){7,20}\b"
)
# Un escaneo puede intercalar texto de otras columnas entre la etiqueta y el número
# o separar el correo electrónico en tres partes. Ante la duda se aparta el archivo.
_OCR_PRIVATE = re.compile(
    r"\b(?:cuenta (?:no|numero|nro)|banco\w*|ahorros?|identificacion|movil|"
    r"beneficiario|destino|cedula|c c|cc|nif|celular|telefono)\b.{0,56}\d{7,22}"
)
_UNSETTLED = re.compile(
    r"\b(?:negad[oa]|rechazad[oa]|fallid[oa]|pendiente|reversad[oa]|"
    r"anulad[oa]|sin aprobar|no realizad[oa]|no pagad[oa]|sin pagar)\b"
)


def _private(value, flat):
    return bool(
        _PRIVATE.search(flat)
        or _PERSONAL.search(flat)
        or _SENSITIVE_NUM.search(flat)
        or _PERSONAL_NUMBER.search(flat)
        or _BANK_NUMBER.search(flat)
        or _OCR_PRIVATE.search(flat)
        or ("@" in value and (_MAIL.search(value) or re.search(r"\w\s*@\s*\w", value)))
    )


def inspect_financial(title, parts, *, tabular=False):
    """Analiza todas las páginas o filas. Ninguna etiqueta certifica monto o giro."""
    heading = []
    if _private(title, _flat(title)):
        return "reservado"
    receipt = ledger = request = False
    for number, value in enumerate(parts, 1):
        norm = _flat(value)
        if _private(value, norm):
            return "reservado"
        if number <= 3:
            heading.append(value[:2200])
        if not tabular and (
            (number <= 2 and _REQUEST.search(norm[:850])) or _UNSETTLED.search(norm)
        ):
            request = True
        if _RECEIPT.search(norm):
            receipt = True
        if _BOOK.search(norm):
            ledger = True
    if classify_evidence(title, "\n".join(heading)).restricted:
        return "reservado"
    if tabular:
        return "registro_financiero" if receipt or ledger else "sin_precisar"
    if request or _REQUEST.search(_flat(title)) or _UNSETTLED.search(_flat(title)):
        return "tramite"
    if receipt:
        return "posible_comprobante"
    return "registro_financiero" if ledger else "sin_precisar"


def _parts(t, x, did, lane):
    if lane == "tabular":
        for sheet_id, name, columns in x.execute(
            "SELECT sheet_id,sheet_name,columns_json FROM workbook_sheets "
            "WHERE doc_id=? ORDER BY sheet_index",
            (did,),
        ):
            yield name + " " + columns
            for (row,) in x.execute(
                "SELECT row_text FROM sheet_rows WHERE sheet_id=? ORDER BY excel_row_num",
                (sheet_id,),
            ):
                yield row
    else:
        for (value,) in t.execute(
            "SELECT literal_text FROM document_pages WHERE doc_id=? ORDER BY page_no", (did,)
        ):
            yield value


def review(folder):
    """Retira íntegramente una fuente restringida, incluidos sus alias y búsquedas."""
    from ..corpus_text import _fetch_doc_context
    from .integration import _block, _protected, _stores

    _stage(folder)
    with _stores(folder) as (m, t, x):
        records = _rows(m)
        if not records:
            raise ValueError("No hay lote financiero.")
        stats = Counter()
        ids = (json.dumps([r[0] for r in records]),)
        locations = defaultdict(list)
        for did, path in m.execute(
            "SELECT doc_id,logical_path FROM document_locations "
            "WHERE doc_id IN (SELECT value FROM json_each(?))",
            ids,
        ):
            locations[did].append(path)
        contexts = dict(
            t.execute(
                "SELECT doc_id,rowid FROM docs_fts WHERE doc_id IN "
                "(SELECT value FROM json_each(?))",
                ids,
            )
        )
        for did, sha, ext, title, lane, status, base, rel in records:
            if status not in ("ready", "partial"):
                continue
            origin = (Path(base) / rel).resolve()
            if not origin.is_relative_to(Path(base).resolve()):
                raise ValueError("El original sale del espejo.")
            with origin.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                    raise ValueError("Cambió un original después de la extracción.")
            stats["rechecked"] += 1
            if any(_private(path, _flat(path)) for path in locations[did]):
                label = "reservado"
            else:
                label = inspect_financial(title, _parts(t, x, did, lane), tabular=lane == "tabular")
            restricted = label == "reservado"
            role = "factura_pago" if label == "posible_comprobante" else "soporte"
            if restricted:
                _block(m, did)
                stats["newly_blocked"] += 1
            else:
                family = {
                    "posible_comprobante": "payment_record",
                    "registro_financiero": "financial_report",
                    "tramite": "financial_request",
                    "sin_precisar": "financial_candidate",
                }[label]
                m.execute(
                    """UPDATE documents SET needs_review=1,
                        doc_family=CASE WHEN lane='tabular' THEN doc_family ELSE ? END
                        WHERE doc_id=?""",
                    (family, did),
                )
                # Una carpeta de pagos no convierte una solicitud en un comprobante.
                # Se conserva el expediente y se rectifica el papel del documento.
                m.execute(
                    """INSERT OR IGNORE INTO document_dossiers
                       SELECT dossier_id,doc_id,? FROM document_dossiers WHERE doc_id=?""",
                    (role, did),
                )
                changed = m.execute(
                    "DELETE FROM document_dossiers WHERE doc_id=? AND role_in_dossier!=?",
                    (did, role),
                )
                if changed.rowcount and did in contexts:
                    dossier_text = _fetch_doc_context(m, did)[2]
                    t.execute(
                        "UPDATE docs_fts SET dossier_text=? WHERE rowid=?",
                        (dossier_text, contexts[did]),
                    )
            m.execute(
                "INSERT OR REPLACE INTO wave2_classification VALUES(?,?,?,?,?,?)",
                (did, label, role, "financiero_p4", True, restricted),
            )
        _protected(m, t, x)
        m.execute(
            "DELETE FROM dossiers WHERE NOT EXISTS ("
            "SELECT 1 FROM document_dossiers dd WHERE dd.dossier_id=dossiers.dossier_id)"
        )
        labels = dict(
            m.execute(
                """SELECT label,count(*) FROM wave2_classification
                                     WHERE doc_id IN (SELECT value FROM json_each(?))
                                     GROUP BY label""",
                ids,
            )
        )
        states = dict(
            m.execute(
                """SELECT extract_status,count(*) FROM documents
                                     WHERE doc_id IN (SELECT value FROM json_each(?))
                                     GROUP BY extract_status""",
                ids,
            )
        )
        links = dict(
            m.execute(
                """SELECT dossier_type,count(distinct doc_id)
                         FROM dossiers JOIN document_dossiers USING(dossier_id)
                         JOIN documents USING(doc_id) WHERE extract_status IN ('ready','partial')
                         AND doc_id IN (SELECT value FROM json_each(?)) GROUP BY dossier_type""",
                ids,
            )
        )
        stats["available_workbooks"], stats["available_rows"] = x.execute(
            "SELECT count(*),coalesce(sum(total_rows),0) FROM workbooks "
            "WHERE doc_id IN (SELECT value FROM json_each(?))",
            ids,
        ).fetchone()
        stats["available_text"], stats["available_pages"] = t.execute(
            "SELECT count(*),coalesce(sum(page_count),0) FROM document_text_meta "
            "WHERE doc_id IN (SELECT value FROM json_each(?))",
            ids,
        ).fetchone()
        if stats["available_workbooks"] + stats["available_text"] != sum(
            states.get(state, 0) for state in ("ready", "partial")
        ):
            raise ValueError("Inconsistencia entre fuentes admisibles y extracciones.")
        return dict(summary=dict(stats), labels=labels, states=states, links=links)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("prepare", "native", "convert", "ocr", "merge", "review")
    )
    parser.add_argument("folder", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--program", type=Path)
    parser.add_argument("--workers", type=int, choices=range(1, 7), default=3)
    args = parser.parse_args()
    folder = args.folder.resolve()
    if args.previous is None and (
        args.action == "prepare" or (args.action == "convert" and not args.program)
    ):
        parser.error("Indique --previous para preparar o --program para convertir.")
    if args.action == "prepare":
        result = prepare(folder, args.previous)
    elif args.action == "native":
        result = native(folder, args.workers)
    elif args.action == "convert":
        result = _convert(
            folder, args.workers, args.program or args.previous / "conversion/tools/lo/program"
        )
    elif args.action == "ocr":
        result = _ocr(folder, args.workers)
    elif args.action == "merge":
        result = merge(folder)
    else:
        result = review(folder)
    print(json.dumps(result), flush=True)
    (folder.parent / ("p4-" + args.action + ".json")).write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
