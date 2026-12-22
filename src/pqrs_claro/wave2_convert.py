"""Conversión local de documentos binarios para la ola 2, fuera del corpus.

El supervisor valida las huellas y registra cada resultado en el manifiesto. Cada
proceso UNO usa una tubería privada, un perfil desechable y nombres de trabajo
fijos. El Python de LibreOffice ejecuta este mismo módulo sin importar FIAGA.

Requiere Windows, pywin32 y una distribución local verificada de LibreOffice
con Python UNO en el directorio indicado por --program. La primera ejecución
procesa los pendientes. Las siguientes verifican los derivados publicados y
recuperan trabajos incompletos. --only-failed reintenta solo los errores.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

_FORMATS = {
    "doc": ("docx", "word/document.xml", "text.TextDocument", "Office Open XML Text"),
    "xls": ("xlsx", "xl/workbook.xml", "sheet.SpreadsheetDocument", "Calc MS Excel 2007 XML"),
    "ppt": (
        "pptx",
        "ppt/presentation.xml",
        "presentation.PresentationDocument",
        "Impress MS PowerPoint 2007 XML",
    ),
}
_SHA = re.compile(r"[a-f0-9]{64}")
_OLE = bytes.fromhex("d0cf11e0a1b11ae1")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversions (
    sha256 TEXT PRIMARY KEY, ext TEXT NOT NULL, batch TEXT NOT NULL,
    output TEXT, output_sha256 TEXT, status TEXT NOT NULL, error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
)
"""


@dataclass(frozen=True)
class Job:
    sha256: str
    ext: str
    batch: str
    source: Path | None
    root: Path | None
    excluded: bool = False

    @property
    def filename(self) -> str:
        return f"{self.sha256}.{_FORMATS[self.ext][0]}"


def _digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _read_db(path: Path, *, immutable: bool = False) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"
    if immutable:
        wal = Path(str(path) + "-wal")
        if wal.exists() and wal.stat().st_size:
            raise RuntimeError("El catálogo necesita una instantánea coherente de solo lectura")
        uri += "&immutable=1"
    return sqlite3.connect(uri, uri=True)


def _intact(path: Path, digest: str) -> bool:
    try:
        return not path.is_symlink() and path.is_file() and _digest(path) == digest
    except OSError:
        return False


def converted_path(directory: Path, sha256: str, ext: str) -> Path | None:
    """Solo entrega un derivado publicado e íntegro, para el SHA y extensión originales."""
    ext = ext.lower().lstrip(".")
    sha256 = sha256.lower()
    if ext not in _FORMATS or not _SHA.fullmatch(sha256):
        return None
    name = f"{sha256}.{_FORMATS[ext][0]}"
    path = directory / name
    try:
        db = _read_db(directory / "manifest.sqlite")
        try:
            row = db.execute(
                "SELECT output_sha256 FROM conversions WHERE sha256=? AND ext=? "
                "AND output=? AND status='ready'",
                (sha256, ext, name),
            ).fetchone()
        finally:
            db.close()
        if row and _intact(path, row[0]):
            return path
    except (OSError, sqlite3.Error):
        pass
    return None


def inventory(master: Path, archive: Path, root: Path) -> list[Job]:
    """Un trabajo por huella. Toda procedencia sensible excluye el documento completo."""
    active = _read_db(master, immutable=True)
    try:
        blocked = {
            row[0].lower()
            for row in active.execute("""
                SELECT DISTINCT d.sha256 FROM documents d
                LEFT JOIN document_locations l USING(doc_id)
                LEFT JOIN collections c USING(collection_id)
                WHERE d.sensitivity IN ('restricted_pii','case_private')
                   OR l.sensitivity_override IN ('restricted_pii','case_private')
                   OR c.default_sensitivity IN ('restricted_pii','case_private')
                   OR l.collection_id='restringido-pii'
            """)
            if row[0]
        }
        previous = active.execute("""
            SELECT d.sha256,d.ext,r.base_path,l.storage_path FROM documents d
            JOIN document_locations l USING(doc_id) JOIN storage_roots r USING(root_id)
            WHERE d.extract_status='pending_conversion' AND d.is_latest=1
              AND d.catalog_validity!='superseded' AND l.is_active=1 AND l.storage_path IS NOT NULL
            ORDER BY d.sha256, l.loc_id
        """).fetchall()
    finally:
        active.close()
    db = _read_db(archive, immutable=True)
    try:
        blocked.update(
            row[0].lower()
            for row in db.execute("SELECT DISTINCT sha256 FROM procedencias WHERE sensible=1")
            if row[0]
        )
        rows = db.execute("""
            SELECT sha256,extension,prioridad,ruta_destino FROM procedencias
            WHERE prioridad IN (2,3) AND estado='copiado'
              AND (candidato=1 OR sensible=1)
              AND lower(ltrim(extension,'.')) IN ('doc','xls','ppt')
            ORDER BY prioridad, sha256
        """).fetchall()
    finally:
        db.close()
    jobs = {}

    def add(sha: str, ext: str, batch: str, base: Path, path: Path) -> None:
        sha, ext = sha.lower(), ext.lower().lstrip(".")
        if not _SHA.fullmatch(sha) or ext not in _FORMATS or sha in jobs:
            return
        jobs[sha] = (
            Job(sha, ext, batch, None, None, True)
            if sha in blocked
            else Job(sha, ext, batch, path, base)
        )

    for sha, ext, priority, destination in rows:
        add(sha, ext, f"P{priority}", root / f"P{priority}", Path(destination))
    for sha, ext, base, relative in previous:
        add(sha, ext, "catalog", Path(base), Path(base) / relative)
    order = {"P2": 0, "catalog": 1, "P3": 2}
    return sorted(jobs.values(), key=lambda job: order[job.batch])


def _profile(work: Path) -> Path:
    profile = work / "profile"
    user = profile / "user"
    user.mkdir(parents=True)
    settings = {
        "/org.openoffice.Office.Common/Security/Scripting": {
            "MacroSecurityLevel": "3",
            "DisableMacrosExecution": "true",
            "DisableActiveContent": "true",
            "BlockUntrustedRefererLinks": "true",
        },
        "/org.openoffice.Inet/Settings": {
            "ooInetProxyType": "2",
            "ooInetHTTPProxyName": "127.0.0.1",
            "ooInetHTTPProxyPort": "1",
            "ooInetHTTPSProxyName": "127.0.0.1",
            "ooInetHTTPSProxyPort": "1",
        },
    }
    xml = ['<oor:items xmlns:oor="http://openoffice.org/2001/registry">']
    for node, values in settings.items():
        xml.append(f'<item oor:path="{node}">')
        for key, value in values.items():
            xml.append(f'<prop oor:name="{key}" oor:op="fuse"><value>{value}</value></prop>')
        xml.append("</item>")
    (user / "registrymodifications.xcu").write_text("".join(xml) + "</oor:items>", encoding="utf-8")
    return profile


def _uno_worker(program: Path, work: Path) -> None:
    """Mantiene una sesión UNO únicamente en la tubería privada de este trabajador."""
    if sys.stdin.readline().strip() != "start":
        return
    import uno

    def properties(**options):
        result = []
        for key, value in options.items():
            prop = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
            prop.Name, prop.Value = key, value
            result.append(prop)
        return tuple(result)

    endpoint = f"pipe,name=fiaga{uuid.uuid4().hex};urp;StarOffice.ComponentContext"
    office = subprocess.Popen(
        [
            str(program / "soffice.com"),
            "-env:UserInstallation=" + _profile(work).as_uri(),
            "--headless",
            "--nologo",
            "--nodefault",
            "--nofirststartwizard",
            "--norestore",
            "--accept=" + endpoint,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    ctx = uno.getComponentContext()
    resolver = ctx.ServiceManager.createInstanceWithContext(
        "com.sun.star.bridge.UnoUrlResolver", ctx
    )
    while office.poll() is None:
        try:
            remote = resolver.resolve("uno:" + endpoint)
            break
        except Exception:
            time.sleep(0.15)
    else:
        return
    services = remote.ServiceManager
    provider = services.createInstanceWithContext(
        "com.sun.star.configuration.ConfigurationProvider", remote
    )
    config = provider.createInstanceWithArguments(
        "com.sun.star.configuration.ConfigurationAccess",
        properties(nodepath="/org.openoffice.Office.Common/Security/Scripting"),
    )
    if (
        not config.DisableMacrosExecution
        or not config.DisableActiveContent
        or not config.BlockUntrustedRefererLinks
    ):
        return
    desktop = services.createInstanceWithContext("com.sun.star.frame.Desktop", remote)
    options = properties(
        ReadOnly=True,
        Hidden=True,
        Silent=True,
        AsTemplate=False,
        MacroExecutionMode=uno.getConstantByName(
            "com.sun.star.document.MacroExecMode.NEVER_EXECUTE"
        ),
        UpdateDocMode=uno.getConstantByName("com.sun.star.document.UpdateDocMode.NO_UPDATE"),
    )
    print("ready", flush=True)
    for line in sys.stdin:
        ext = line.strip()
        if ext not in _FORMATS:
            break
        suffix, _, service, export_filter = _FORMATS[ext]
        document = None
        status = "load_failed"
        try:
            source = (work / f"input.{ext}").as_uri()
            target = (work / f"result.{suffix}").as_uri()
            document = desktop.loadComponentFromURL(source, "_blank", 0, options)
            if document:
                status = "type_mismatch"
                if document.supportsService("com.sun.star." + service):
                    status = "export_failed"
                    document.storeToURL(
                        target, properties(Overwrite=True, FilterName=export_filter)
                    )
                    status = "ok"
        except Exception:
            pass  # Las excepciones UNO pueden contener fragmentos de los documentos.
        if document:
            try:
                document.dispose()
            except Exception:
                # Si el proceso de Office ya terminó, conserva el estado de la
                # operación y descarta la sesión antes del siguiente documento.
                print("retire:" + status, flush=True)
                return
        print(status, flush=True)
    desktop.terminate()


class _Session:
    """Un proceso Python/UNO y sus hijos en un Job Object privado y acotado."""

    def __init__(self, program: Path, directory: Path, timeout: int):
        import win32job

        self.timeout = timeout
        self.retire = False
        self.replies = queue.Queue()
        self.handle = win32job.CreateJobObject(None, "")
        self.work = Path(tempfile.mkdtemp(dir=directory, prefix="session-"))
        self.process = None
        try:
            kind = win32job.JobObjectExtendedLimitInformation
            info = win32job.QueryInformationJobObject(self.handle, kind)
            info["BasicLimitInformation"]["LimitFlags"] |= (
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            win32job.SetInformationJobObject(self.handle, kind, info)
            keep = {
                "SYSTEMROOT",
                "WINDIR",
                "SYSTEMDRIVE",
                "USERPROFILE",
                "APPDATA",
                "LOCALAPPDATA",
                "PATH",
                "PROGRAMFILES",
                "PROGRAMFILES(X86)",
                "PROGRAMDATA",
                "COMSPEC",
                "NUMBER_OF_PROCESSORS",
            }
            env = {k: v for k, v in os.environ.items() if k.upper() in keep}
            env.update(
                TEMP=str(self.work),
                TMP=str(self.work),
                PYTHONUTF8="1",
                SAL_DISABLE_OPENCL="1",
                SAL_DISABLESKIA="1",
            )
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY"):
                env[key] = "http://127.0.0.1:1"
            self.process = subprocess.Popen(
                [
                    str(program / "python.exe"),
                    "-u",
                    str(Path(__file__).resolve()),
                    "--uno-worker",
                    str(program),
                    str(self.work),
                ],
                cwd=program,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            win32job.AssignProcessToJobObject(self.handle, int(self.process._handle))
            threading.Thread(target=self._read, daemon=True).start()
            if self.request("start") != "ready":
                raise RuntimeError("UNO no pudo iniciar con la seguridad requerida")
        except BaseException:
            self.close()
            raise

    def _read(self) -> None:
        try:
            for line in self.process.stdout:
                self.replies.put(line.strip())
        finally:
            self.replies.put("stopped")

    def request(self, value: str) -> str:
        self.process.stdin.write(value + "\n")
        self.process.stdin.flush()
        try:
            answer = self.replies.get(timeout=self.timeout)
        except queue.Empty:
            raise TimeoutError from None
        if answer.startswith("retire:"):
            self.retire = True
            answer = answer.removeprefix("retire:")
        if answer not in {"ready", "ok", "load_failed", "type_mismatch", "export_failed"}:
            raise RuntimeError("Sesión interrumpida")
        return answer

    def close(self) -> None:
        self.handle.Close()
        if self.process:
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
            self.process.stdin.close()
            self.process.stdout.close()
        for _ in range(5):
            shutil.rmtree(self.work, ignore_errors=True)
            if not self.work.exists():
                break
            # Windows puede conservar bloqueos hasta que se hayan cerrado todos los hijos.
            time.sleep(0.2)


def _validate(path: Path, ext: str) -> bool:
    with zipfile.ZipFile(path) as package:
        names = package.namelist()
        if _FORMATS[ext][1] not in names or "[Content_Types].xml" not in names:
            return False
        if any("vbaproject" in name.lower() or "/macrosheets/" in name.lower() for name in names):
            return False
        return package.testzip() is None


def _local_source(source: Path, root: Path) -> bool:
    if source.drive.startswith("\\") or root.drive.startswith("\\"):
        return False
    if ".." in source.parts or not source.is_relative_to(root):
        return False
    for part in (*reversed(source.parents), source):
        if part.is_symlink() or part.is_junction():
            return False
    return source.is_file() and source.resolve(strict=True).is_relative_to(
        root.resolve(strict=True)
    )


def _convert(job: Job, session: _Session, directory: Path) -> tuple[str, str]:
    if job.excluded or not job.source or not job.root:
        return "restricted", ""
    if not _local_source(job.source, job.root):
        return "invalid_path", ""
    staged = session.work / f"input.{job.ext}"
    output = session.work / f"result.{_FORMATS[job.ext][0]}"
    output.unlink(missing_ok=True)
    try:
        shutil.copyfile(job.source, staged)
        if _digest(staged) != job.sha256:
            return "source_hash", ""
        with staged.open("rb") as file:
            if not file.read(8).startswith((_OLE, b"PK\x03\x04", b"{\\rtf")):
                return "unsupported_format", ""
        result = session.request(job.ext)
        if result != "ok":
            return result, ""
        if not _validate(output, job.ext):
            return "invalid_output", ""
        sha = _digest(output)
        os.replace(output, directory / job.filename)
        return "", sha
    finally:
        for path in (staged, output):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def _plan(db: sqlite3.Connection, directory: Path, jobs: list[Job], retry: bool) -> list[Job]:
    db.execute("PRAGMA journal_mode=WAL")
    db.execute(_SCHEMA)
    pending = []
    with db:
        for job in jobs:
            row = db.execute(
                "SELECT status,ext,output,output_sha256 FROM conversions WHERE sha256=?",
                (job.sha256,),
            ).fetchone()
            if not job.excluded and row and row[1] == job.ext:
                if (
                    row[0] == "ready"
                    and row[2] == job.filename
                    and _intact(directory / job.filename, row[3])
                ):
                    continue
                if row[0] == "failed" and not retry:
                    continue
            db.execute(
                """
                INSERT INTO conversions(sha256,ext,batch,status,error) VALUES(?,?,?,?,?)
                ON CONFLICT(sha256) DO UPDATE SET ext=excluded.ext,batch=excluded.batch,
                status=excluded.status,error=excluded.error,output=NULL,output_sha256=NULL,
                updated_at=CURRENT_TIMESTAMP
            """,
                (
                    job.sha256,
                    job.ext,
                    job.batch,
                    "excluded" if job.excluded else "pending",
                    "restricted" if job.excluded else None,
                ),
            )
            if not job.excluded:
                pending.append(job)
    return pending


def run(
    directory: Path,
    program: Path,
    jobs: list[Job],
    *,
    workers=3,
    timeout=90,
    retry=False,
    limit=0,
    only_failed=False,
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(directory / "manifest.sqlite")
    sessions = threading.local()
    opened = []

    def task(job: Job) -> tuple[str, str]:
        if not getattr(sessions, "current", None):
            sessions.current = _Session(program, directory, timeout)
            opened.append(sessions.current)
        try:
            return _convert(job, sessions.current, directory)
        except Exception as exc:
            sessions.current.retire = True
            return type(exc).__name__, ""
        finally:
            if getattr(sessions.current, "retire", False):
                sessions.current.close()
                opened.remove(sessions.current)
                sessions.current = None

    try:
        if only_failed:
            db.execute(_SCHEMA)
            failed = {
                row[0] for row in db.execute("SELECT sha256 FROM conversions WHERE status='failed'")
            }
            jobs = [job for job in jobs if job.sha256 in failed]
        pending = _plan(db, directory, jobs, retry or only_failed)
        if limit:
            pending = pending[:limit]
        print(
            json.dumps(
                {
                    "pending": dict(Counter(job.batch for job in pending)),
                    "excluded": sum(job.excluded for job in jobs),
                }
            ),
            flush=True,
        )
        results = Counter()
        start = time.monotonic()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(task, job): job for job in pending}
            try:
                for i, future in enumerate(as_completed(futures), 1):
                    job = futures[future]
                    error, digest = future.result()
                    status = "failed" if error else "ready"
                    with db:
                        db.execute(
                            """
                            UPDATE conversions SET status=?,output=?,output_sha256=?,error=?,
                            attempts=attempts+1,updated_at=CURRENT_TIMESTAMP WHERE sha256=?
                        """,
                            (
                                status,
                                job.filename if digest else None,
                                digest or None,
                                error or None,
                                job.sha256,
                            ),
                        )
                    results[error or status] += 1
                    if i == 1 or i % 25 == 0 or i == len(pending):
                        print(
                            json.dumps(
                                {
                                    "done": i,
                                    "batch": job.batch,
                                    "seconds": round(time.monotonic() - start),
                                    "results": dict(results),
                                }
                            ),
                            flush=True,
                        )
            finally:
                for future in futures:
                    future.cancel()
    finally:
        for session in opened:
            session.close()
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path("D:/fiaga_ola2/conversion"))
    parser.add_argument(
        "--program", type=Path, help="Directorio program de LibreOffice con python.exe"
    )
    parser.add_argument("--master", type=Path, default=Path("D:/fiaga_corpus/corpus_master.sqlite"))
    parser.add_argument("--archive", type=Path, default=Path("D:/fiaga_ola2/archivo.sqlite"))
    parser.add_argument("--root", type=Path, default=Path("D:/fiaga_archivo"))
    parser.add_argument("--workers", type=int, choices=range(1, 7), default=3)
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument(
        "--only-failed",
        action="store_true",
        help="Solo reintenta errores ya registrados, sin tocar la cola pendiente",
    )
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    directory = args.directory.resolve()
    program = (args.program or directory / "tools/lo/program").resolve()
    jobs = inventory(args.master, args.archive, args.root)
    run(
        directory,
        program,
        jobs,
        workers=args.workers,
        timeout=args.timeout,
        retry=args.retry_failed,
        only_failed=args.only_failed,
        limit=args.limit,
    )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--uno-worker"]:
        _uno_worker(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        main()
