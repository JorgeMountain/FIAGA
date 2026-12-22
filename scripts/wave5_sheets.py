"""Procesa libros desde el inventario local, sin abrir el catálogo activo para escritura."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import zlib
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

from pqrs_claro.financial_sheets import _PAYROLL
from pqrs_claro.wave2_convert import Job
from pqrs_claro.wave2_convert import run as convert_all
from pqrs_claro.wave3_financial import _excluded, _flat, _private


def _hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(selection, archive, root):
    requested = json.loads(selection.read_text(encoding="utf-8-sig"))
    if not requested or len(set(requested)) != len(requested):
        raise ValueError("Inventario inválido.")
    groups = defaultdict(list)
    root = root.resolve()
    with closing(sqlite3.connect(archive.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute(
            """SELECT * FROM procedencias WHERE sha256 IN (
            SELECT value FROM json_each(?)) ORDER BY sha256,estado,id""",
            (json.dumps(requested),),
        ):
            groups[row["sha256"]].append(row)
    if set(groups) != set(requested):
        raise ValueError("Faltan huellas en el inventario.")
    for sha, rows in groups.items():
        first = rows[0]
        if first["estado"] != "copiado" or first["extension"] not in {"xls", "xlsx"}:
            raise ValueError("Extensión o estado inválido.")
        path = Path(first["ruta_destino"]).resolve()
        if not path.is_relative_to(root) or any(
            Path(r["ruta_destino"]).resolve() != path for r in rows
        ):
            raise ValueError("Alias incorrecto en el espejo.")
        yield sha, first["extension"], path, any(_excluded(r) for r in rows)


def convert(args):
    jobs = [
        Job(sha, ext, "P4", path, args.root.resolve())
        for sha, ext, path, reserved in inventory(args.selection, args.archive, args.root)
        if ext == "xls" and not reserved
    ]
    convert_all(
        args.work / "conversion",
        args.program.resolve(),
        jobs,
        workers=args.workers,
        timeout=args.timeout,
        retry=True,
        only_failed=args.only_failed,
    )
    return {"selected": len(jobs)}


# Los nombres en columnas de intercambio, nómina o identificaciones no se
# incorporan íntegros aunque el libro también contenga importes públicos.
_PERSON = re.compile(
    r"\b(?:cedula|cedulas|identificacion|identidad|identificaci[o0]n|"
    r"numero documento|nro documento|nit|cc|n i t|apellidos?|nombres?|"
    r"celular|telefono|direccion|correo|email|e mail|pasaporte|"
    r"beneficiario|cuenta bancaria|cuenta de ahorros|bancolombia|"
    r"matricula|estudiantes?|pension|eps|afp|nacimientos?|cotizante|"
    r"docente|empleado|trabajador|solicitante|destinatario|"
    r"direccion residencia|proveedor|cliente|viajero|participante|"
    r"contratista|responsable|numero de cuenta)\b"
)
_TOPIC = re.compile(
    r"\b(?:ingreso|egreso|gasto|gastos|presupuesto|financiero|"
    r"transferencias?|desembolsos?|contrato|convenio|prorroga|legalizacion|"
    r"ejecucion|tesoreria|costos|reembolso|anticipo|comprobantes?|poliza|"
    r"solicitud|factura|seguimiento|proyectos?|reintegr[o0]|acta|orden|"
    r"adicion|modificacion|pedido|compras?|servicios?|recursos|informe|"
    r"contabilidad|pagos?|flujo de caja|balance|liquidacion|oferta|rubro)\b"
)
_SHEET_REF = re.compile(
    r"(?<![A-Z0-9])(?:CO1\.(?:PCCNTR|REQ)\.\d{4,14}|"
    r"(?:ASCON|EDNOF|BUPPE|PI)[ _-]*\d{2,4}[-_]\d{3,6}|CV\d{7,9})(?![A-Z0-9])",
    re.I,
)


def _risk(value):
    flat = _flat(value)
    return _private(value, flat) or _PAYROLL.search(flat) or _PERSON.search(flat)


def _classify(book, path, title):
    if book.status != "ready" or not book.sheets:
        return "unreadable"
    if _risk(title):
        return "title"
    for sheet in book.sheets:
        if sheet.truncated:
            return "truncated"
        if _risk(" ".join((sheet.sheet_name, *sheet.columns))):
            return "columns"
        for _, data, text in sheet.rows:
            if _risk(text) or (len(text) >= 3900 and _risk(" ".join(data.values()))):
                return "row"
    # Leer también el texto común fuera de la tabla y las hojas ocultas:
    # una fila filtrada no convierte el original en un archivo público.
    with ZipFile(path) as z:
        if any(
            p.startswith(("xl/embeddings/", "xl/externalLinks/", "xl/vba", "xl/comments"))
            for p in z.namelist()
        ):
            return "extra"
        if re.search(
            rb'state="(?:hidden|veryHidden)"|date1904="(?:true|1)"', z.read("xl/workbook.xml")
        ):
            return "hidden"
        if "xl/sharedStrings.xml" in z.namelist():
            raw = z.read("xl/sharedStrings.xml")
            for value in re.findall(rb"<(?:\w+:)?t(?: [^>]*)?>([^<]*)<", raw):
                if _risk(value.decode("utf8", errors="ignore")):
                    return "strings"
    return "ready"


def _packet(sha, book, output):
    payload = json.dumps(
        [[s.sheet_index, s.sheet_name, s.header_row_num, s.columns, s.rows] for s in book.sheets],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    data = zlib.compress(payload, 1)
    (output / (sha + ".z")).write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("convert",))
    p.add_argument("work", type=Path)
    p.add_argument(
        "--selection", type=Path, default=Path("D:/fiaga_ola4/inventory/lots/05_tablas.json")
    )
    p.add_argument("--archive", type=Path, default=Path("D:/fiaga_ola2/archivo.sqlite"))
    p.add_argument("--root", type=Path, default=Path("D:/fiaga_archivo"))
    p.add_argument(
        "--program", type=Path, default=Path("D:/fiaga_ola2/conversion/tools/lo/program")
    )
    p.add_argument("--workers", type=int, choices=range(1, 5), default=2)
    p.add_argument("--timeout", type=int, default=90)
    p.add_argument("--only-failed", action="store_true")
    args = p.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    result = convert(args)
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
