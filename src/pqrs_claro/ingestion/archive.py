"""Manifiesto privado del espejo Z. Lee solo metadatos, sin abrir los binarios.

Ejecutar con python -m pqrs_claro.ingestion.archive en el equipo del archivo.
Mantener la salida local, pues las rutas originales pueden incluir información personal.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import unicodedata
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path, PureWindowsPath

from ..corpus_connectors import DEFAULT_MIRROR_ROOT, _espejo_priority_mapping, _load_localpg_module
from ..corpus_entities import normalize_sensitivity
from ..corpus_master import SourceRecord

ARCHIVE = DEFAULT_MIRROR_ROOT
PG_DIR = Path.home() / "Inventario_Z_20261214/fase2"

SCHEMA = """
CREATE TABLE procedencias(
    id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL CHECK(length(sha256)=64),
    ruta_original TEXT NOT NULL, prioridad INTEGER NOT NULL CHECK(prioridad IN (2,3,4)),
    extension TEXT NOT NULL, bytes INTEGER NOT NULL CHECK(bytes > 0),
    dependencia_en_ruta TEXT, coleccion_en_ruta TEXT, anios_en_ruta TEXT NOT NULL,
    estado TEXT NOT NULL CHECK(estado IN ('copiado','duplicado')),
    ruta_destino TEXT NOT NULL, categoria TEXT NOT NULL,
    sensible INTEGER NOT NULL, candidato INTEGER NOT NULL, motivos TEXT NOT NULL
);
"""

SELECT = """
SELECT id,sha256,ruta_original,prioridad,extension,bytes,
       dependencia_en_ruta,coleccion_en_ruta,estado,ruta_destino
FROM procedencias
WHERE prioridad IN (2,3,4) AND estado IN ('copiado','duplicado') AND sha256 IS NOT NULL
ORDER BY id
"""


def _identity(pg, db):
    path, addr, port, epoch = db.execute(
        "SELECT current_setting('data_directory'),current_setting('listen_addresses'),"
        "inet_server_port(),pg_postmaster_start_time()"
    ).fetchone()
    if Path(path).resolve() != pg.DATA.resolve() or addr != "127.0.0.1" or port != pg.PORT:
        raise RuntimeError("No se pudo verificar la instancia del archivo.")
    return epoch


@contextmanager
def _snapshot(pg):
    """No instalar, reiniciar ni apagar ninguna instancia ya en ejecución."""
    pg.destino()
    pid_file = pg.DATA / "postmaster.pid"
    if not (pg.DATA / "PG_VERSION").is_file():
        raise RuntimeError("Falta la instalación local del archivo.")
    started = False
    epoch = None
    try:
        if not pid_file.exists():
            # start(instalar=False) reutiliza cualquier instancia que aparezca en
            # paralelo. pg_ctl permite atribuir el arranque solo a este proceso.
            pg.pgcmd(
                "pg_ctl", ["-D", pg.DATA, "-l", pg.G / "servidor.log", "-w", "-t", "90", "start"]
            )
            started = True
        with pg.connect(True, True) as admin:
            epoch = _identity(pg, admin)
        with pg.connect(False, False) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            if db.execute(
                "SELECT current_database(),current_setting('transaction_read_only')"
            ).fetchone() != (pg.DB, "on"):
                raise RuntimeError("Se esperaba la base local en modo de lectura.")
            yield db
    finally:
        if started and epoch is not None:
            with pg.connect(True, True) as admin:
                same = _identity(pg, admin) == epoch
                others = admin.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE "
                    "backend_type='client backend' AND pid <> pg_backend_pid()"
                ).fetchone()[0]
            if same and not others:
                pg.pgcmd("pg_ctl", ["-D", pg.DATA, "-m", "smart", "-w", "stop"])
                print("Instancia temporal detenida.", flush=True)
            else:
                print("Instancia en uso o cambiada. Se deja en ejecución.", flush=True)


def _rows(db):
    with db.cursor(name="fiaga_manifest", binary=True) as cursor:
        cursor.itersize = 5000
        cursor.execute(SELECT)
        yield from cursor


_YEAR = re.compile(r"(?<![0-9])(?:19|20)[0-9]{2}(?![0-9])")


def _capture(dst, rows):
    dst.executescript(SCHEMA)
    batch = []
    total = 0
    for row in rows:
        years = json.dumps(sorted(set(_YEAR.findall(row[2]))))
        batch.append((*row[:8], years, *row[8:], "pendiente", 0, 0, "[]"))
        if len(batch) >= 5000:
            dst.executemany("INSERT INTO procedencias VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
            total += len(batch)
            batch.clear()
            if total % 100000 == 0:
                print(f"Procedencias leídas {total}", flush=True)
    if batch:
        dst.executemany("INSERT INTO procedencias VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
        total += len(batch)
    dst.commit()
    print(f"Procedencias capturadas {total}", flush=True)
    return total


def _private_file(path):
    """Aplicar la ACL únicamente al archivo nuevo y vacío, antes de escribir las rutas."""
    path.touch(mode=0o600, exist_ok=False)
    if os.name == "nt":
        import ntsecuritycon
        import win32api
        import win32security as sec

        token = sec.OpenProcessToken(win32api.GetCurrentProcess(), sec.TOKEN_QUERY)
        user = sec.GetTokenInformation(token, sec.TokenUser)[0]
        acl = sec.ACL()
        for sid in (
            user,
            sec.ConvertStringSidToSid("S-1-5-18"),
            sec.ConvertStringSidToSid("S-1-5-32-544"),
        ):
            acl.AddAccessAllowedAce(sec.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, sid)
        sec.SetNamedSecurityInfo(
            str(path),
            sec.SE_FILE_OBJECT,
            sec.DACL_SECURITY_INFORMATION | sec.PROTECTED_DACL_SECURITY_INFORMATION,
            None,
            None,
            acl,
            None,
        )


def capture(output, pg_dir=PG_DIR, *, mirror_root=ARCHIVE):
    output = output.resolve()
    if output.is_relative_to(mirror_root.resolve()):
        raise ValueError("El destino debe estar fuera del archivo.")
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError("El manifiesto ya existe.")
    staged = output.with_suffix(".building")
    _private_file(staged)
    with closing(sqlite3.connect(staged)) as dst:
        pg = _load_localpg_module(Path(pg_dir))
        with _snapshot(pg) as source:
            expected = source.execute(
                "SELECT count(*) FROM rutas_origen WHERE aprobado AND prioridad IN (2,3,4)"
                " AND estado IN ('copiado','duplicado')"
            ).fetchone()[0]
            if _capture(dst, _rows(source)) != expected or not expected:
                raise ValueError("El manifiesto está incompleto.")
    return staged


# Las reglas solo priorizan revisión. No acreditan el régimen jurídico, la
# aplicabilidad al expediente o el carácter público de los documentos.
_PATTERNS = {
    "sensible": (
        r"restringido pii|hojas? (?:de )?vida|historias? (?:clinicas?|medicas?|"
        r"ocupacionales?|laborales?)|examen(?:es)? medic[oa]s?|(?:pre)?nominas?|"
        r"desprendibles?|cuentas? de cobro|seguridad social|datos personales|"
        r"cedulas?|documentos? de identidad|incapacidades?|diagnosticos?|"
        r"afiliaciones?|certificacion(?:es)? bancarias?|embargos?|"
        r"evaluacion(?:es)? de desempeno|procesos? disciplinarios?|reservad[oa]s?|"
        r"confidencial(?:es)?|historias? academicas?|calificaciones?|"
        r"liquidacion(?:es)? de (?:prestaciones|cesantias)|datos sensibles"
    ),
    "pqrs": (
        r"pqr[a-z]{0,5}\d*|peticion(?:es)?|quejas?|reclamos?|sugerencias?|"
        r"otrs|derechos? de peticion|acceso a (?:la )?informacion|tutelas?"
    ),
    "normativa": (
        r"normativ[ao]s?|normatividad|ley(?:es)?|decretos?|resolucion(?:es)?|"
        r"circulares?|circular|reglamentos?|manual(?:es)?|estatutos?|acuerdos?|"
        r"conceptos? juridicos?|lineamientos?|directrices|procedimientos?"
    ),
    "contractual": (
        r"contratos?|contractual(?:es)?|contratacion(?:es)?|convenios?|otros? si|"
        r"otrosi(?:es|s)?|interadministrativ[oa]s?|interventorias?|licitacion(?:es)?|"
        r"secop|ascon\d*|buppe\d*|pliegos?|orden(?:es)? (?:de )?(?:compra|servicio)s?|"
        r"estudios? previos?|adjudicacion(?:es)?|contratistas?|prorrogas?|"
        r"informes? de (?:ejecucion|supervision)|actas? de (?:inicio|liquidacion|suspension)|"
        r"(?:45|80)\d{8}"
    ),
    "actas": r"actas?",
    "oficios": r"oficios?|comunicaciones? oficiales?|correspondencia",
    "financiero": (
        r"presupuest[oa]s?|presupuestal(?:es)?|ejecucion financiera|cdp|crp|"
        r"facturas?|facturacion|cuentas? de cobro|comprobantes?|pagos?|egresos?|"
        r"reintegros?|desembolsos?|cotizacion(?:es)?|solicitudes? de compra"
    ),
    "soporte": r"solicitud(?:es)?|informes?|certificacion(?:es)?|certificados?|anexos?|soportes?",
}
_SIGNALS = re.compile(r"\b(?:" + "|".join(f"(?P<{k}>{v})" for k, v in _PATTERNS.items()) + r")\b")
_PRIORITY = ("pqrs", "contractual", "normativa", "actas", "oficios")
_NONWORD = re.compile("[^a-z0-9]+")


def _signals(raw):
    flat = unicodedata.normalize("NFKD", raw.lower()).encode("ascii", "ignore").decode()
    return {match.lastgroup for match in _SIGNALS.finditer(_NONWORD.sub(" ", flat))}


def classify(path: str, priority: int, folders: dict | None = None):
    parent, _, filename = path.replace("\\", "/").rpartition("/")
    if folders is not None and parent in folders:
        context = folders[parent]
    else:
        context = _signals(parent)
        if folders is not None:
            folders[parent] = context
    direct = _signals(filename.rpartition(".")[0] or filename)
    tags = direct | context
    if "sensible" not in tags and normalize_sensitivity(None, path) == "restricted_pii":
        tags.add("sensible")
        direct.add("sensible")
    category = next((k for k in _PATTERNS if k in tags), "otros")
    candidate = "sensible" not in tags and (
        priority in (2, 3) or bool(tags.intersection(_PRIORITY))
    )
    reasons = [f"nombre:{k}" for k in sorted(direct)] + [f"carpeta:{k}" for k in sorted(context)]
    return category, int("sensible" in tags), int(candidate), json.dumps(reasons)


def _classify_all(db):
    folders = {}
    last = 0
    while True:
        rows = db.execute(
            "SELECT id,ruta_original,prioridad FROM procedencias WHERE id>? ORDER BY id LIMIT 8000",
            (last,),
        ).fetchall()
        if not rows:
            break
        db.executemany(
            "UPDATE procedencias SET categoria=?,sensible=?,candidato=?,motivos=? WHERE id=?",
            ((*classify(path, priority, folders), rid) for rid, path, priority in rows),
        )
        last = rows[-1][0]
    db.commit()
    db.executescript("""
        CREATE INDEX archivo_sha ON procedencias(sha256);
        CREATE INDEX archivo_prioridad ON procedencias(prioridad,id);
        UPDATE procedencias SET categoria='sensible', sensible=1, candidato=0,
            motivos=json_insert(motivos,'$[#]','duplicado:sensible')
        WHERE sensible=0 AND sha256 IN (SELECT sha256 FROM procedencias WHERE sensible=1);
        CREATE VIEW candidatos AS
            SELECT * FROM procedencias WHERE prioridad=4 AND candidato=1 AND sensible=0;
    """)


def finish(staged: Path, output: Path):
    if output.exists():
        raise FileExistsError("El manifiesto ya existe.")
    with closing(sqlite3.connect(staged)) as db:
        # Archivo provisional regenerable. Evitar que un diario lateral herede
        # permisos de lectura más amplios que los del manifiesto.
        db.execute("PRAGMA journal_mode=MEMORY")
        db.execute("PRAGMA cache_size=-131072")
        _classify_all(db)
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Fallo de integridad en el manifiesto.")
    staged.rename(output)


def archive_record(row: sqlite3.Row, mirror_root: Path = ARCHIVE) -> SourceRecord:
    """Convierte una fila privada sin abrir su binario ni publicar la ruta."""
    priority = row["prioridad"]
    collection, lane, sensitivity = _espejo_priority_mapping(priority)
    sha = row["sha256"]
    try:
        relative = PureWindowsPath(row["ruta_destino"]).relative_to(PureWindowsPath(mirror_root))
    except ValueError:
        raise ValueError("El destino sale del archivo autorizado.") from None
    if (
        ".." in relative.parts
        or relative.stem.lower() != sha
        or not re.fullmatch("[0-9a-f]{64}", sha)
    ):
        raise ValueError("Destino de archivo inválido o inconsistente con la huella.")
    if row["sensible"]:
        collection, lane, sensitivity = "restringido-pii", "excluded", "restricted_pii"
    logical = row["ruta_original"].replace("\\", "/").strip()
    years = [int(s) for s in json.loads(row["anios_en_ruta"]) if str(s).isdigit()]
    return SourceRecord(
        sha256=sha,
        bytes=row["bytes"],
        ext=row["extension"],
        logical_path=logical,
        storage_path=relative.as_posix(),
        original_filename=logical.rsplit("/", 1)[-1],
        collection_id=collection,
        sensitivity=sensitivity,
        lane_hint=lane,
        unit_or_issuer=row["dependencia_en_ruta"] or None,
        year=max(years, default=None),
        external_id=f"z_pg:{row['id']}",
        source_tags={
            "prioridad": priority,
            "estado_espejo": row["estado"],
            "coleccion_en_ruta": row["coleccion_en_ruta"] or "",
            "categoria": row["categoria"],
            "motivos": json.loads(row["motivos"]),
            "sensible": bool(row["sensible"]),
            "candidato": bool(row["candidato"]),
        },
    )


def iter_archive_records(
    path: Path,
    priorities=(2, 3),
    *,
    candidates_only: bool = False,
    mirror_root: Path = ARCHIVE,
) -> Iterator[SourceRecord]:
    """Conserva las procedencias distintas de un mismo SHA incluidas las restringidas."""
    priorities = tuple(priorities)
    if not priorities or not set(priorities).issubset({2, 3, 4}):
        raise ValueError("Solo puede consultar prioridades 2, 3 y 4.")
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        params = ",".join("?" for _ in priorities)
        query = f"SELECT * FROM procedencias WHERE prioridad IN ({params})"
        if candidates_only:
            query += " AND candidato=1 AND sensible=0"
        for row in db.execute(query + " ORDER BY prioridad,id", priorities):
            yield archive_record(row, mirror_root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=ARCHIVE)
    parser.add_argument("--pg-dir", type=Path, default=PG_DIR)
    args = parser.parse_args()
    staged = capture(args.output, args.pg_dir, mirror_root=args.root)
    finish(staged, args.output)
    print("Manifiesto privado finalizado.")


if __name__ == "__main__":
    main()
