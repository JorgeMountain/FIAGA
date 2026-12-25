"""Reconstruye la Ola 6 desde la Ola 5 en una copia independiente, sin activarla."""

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from pqrs_claro.config import ROOT, Settings
from pqrs_claro.corpus_vectors import DB_NAMES, _stamp


@dataclass(frozen=True)
class Step:
    name: str
    outputs: tuple[str, ...]
    command: tuple[str, ...]


def plan(args):
    work = args.work
    corpus = work / "corpus"

    def step(name, outputs, module, *params):
        cmd = (sys.executable, "-m", module, *map(str, params))
        return Step(name, tuple(outputs.split()), cmd)

    install = "scripts.wave6_install"
    return [
        step(
            "snapshot",
            "corpus/origen.json",
            "scripts.wave2",
            "snapshot",
            corpus,
            "--source",
            args.source,
        ),
        step(
            "inventory",
            "pending.jsonl pending-stats.json",
            "scripts.wave6_inventory",
            args.source,
            work,
        ),
        step("ocr", "ocr-stats.json", "scripts.wave6_ocr", work, "--workers", args.ocr_workers),
        step(
            "review",
            "review-stats.json",
            "scripts.wave6_review",
            work,
            "--workers",
            args.review_workers,
        ),
        *(
            step(
                f"rescue-{part}",
                f"rescue-{part}-2.json",
                "scripts.wave6_rescue",
                work,
                "--part",
                part,
                "--total",
                2,
            )
            for part in range(2)
        ),
        step("prepare", "seal.json", install, "prepare", work, "--workers", args.seal_workers),
        step("apply", "projection.json complete/manifest.json", install, "apply", work),
        step(
            "install", "install-6.json", install, "install", work, "--workers", args.install_workers
        ),
        step("norm", "norm-stats.json", "scripts.wave2", "norm", corpus),
        step("dossiers", "", "scripts.wave3_dossiers", corpus),
        step("sap", "corpus/sap_links.sqlite", "pqrs_claro.sap_index", corpus),
        step("hints", "corpus/archive_hints.sqlite", "scripts.wave4_hints", corpus, args.names),
        step(
            "books",
            "large-5.json corpus/large_book_refs.sqlite",
            "scripts.wave5_large",
            corpus,
            args.large_books,
        ),
        step("verify", "verify-stats.json", "scripts.wave2", "verify", corpus),
        step("vectors", "vectors-stats.json", "scripts.wave2", "vectors", corpus),
        step(
            "derived",
            "derived-6.json",
            "scripts.wave4_verify",
            corpus,
            "--output",
            work / "derived-6.json",
        ),
        step(
            "audit",
            "coverage.json audit_post/summary.json",
            "scripts.wave6_verify",
            work,
            args.inventory,
        ),
    ]


def protect(args):
    work = args.work
    active = Settings.load().resolved_corpus_dir.resolve()
    if work.is_relative_to(ROOT):
        raise ValueError("El directorio de trabajo debe quedar fuera del repositorio.")
    for path in (active, args.source, args.inventory, args.names, args.large_books):
        if work.is_relative_to(path) or path.is_relative_to(work):
            raise ValueError("El trabajo se solapa con el corpus activo o una entrada.")
    if work.resolve() != work or (work / "corpus").resolve() != work / "corpus":
        raise ValueError("La copia se ha redirigido fuera del destino.")
    for name in DB_NAMES:
        db = work / "corpus" / f"{name}.sqlite"
        if db.is_file() and (db.resolve() != db or db.stat().st_nlink > 1):
            raise ValueError(f"La copia contiene una base enlazada en {db}.")


def inputs(args):
    previous = args.source.parent
    files = [
        *(args.source / f"{name}.sqlite" for name in DB_NAMES),
        previous / "coverage.json",
        previous / "audit_post" / "summary.json",
        previous / "audit_post" / "archivo.sqlite",
        *(args.inventory / name for name in ("origen.sqlite", "fisico.sqlite", "archivo.sqlite")),
        args.names,
        args.large_books,
    ]
    versions = {}
    for path in files:
        if not path.is_file():
            raise FileNotFoundError(f"Falta la entrada {path}")
        stat = path.stat()
        versions[str(path)] = [stat.st_size, stat.st_mtime_ns]
    return dict(files=versions, stamp=_stamp(args.source))


def check_outputs(args, step, stamp):
    # STOP-ocr, STOP-review, STOP-rescue y STOP-seal pueden devolver código cero.
    for rel in step.outputs:
        path = args.work / rel
        if not path.is_file() or path.resolve() != path or not path.stat().st_size:
            raise ValueError(f"Etapa {step.name} incompleta. Falta una salida válida en {path}")
        if path.suffix == ".json":
            report = json.loads(path.read_text(encoding="utf-8"))
            if step.name == "snapshot" and (
                not isinstance(report, dict)
                or report.get("stamp") != stamp
                or report.get("source") != str(args.source)
            ):
                raise ValueError("El origen de la copia cambió.")
    if step.name == "snapshot" and any(
        not (args.work / "corpus" / f"{name}.sqlite").is_file() for name in DB_NAMES
    ):
        raise ValueError("Faltan bases en la copia.")


def save(journal, state):
    tmp = journal.with_suffix(".tmp")
    with tmp.open("x", encoding="utf-8") as out:
        json.dump(state, out, indent=2, ensure_ascii=False)
    # En Windows un lector puede impedir momentáneamente el reemplazo atómico.
    # Conservar el registro anterior si el bloqueo persiste.
    for attempt in range(6):
        try:
            tmp.replace(journal)
            return
        except PermissionError:
            if attempt == 5:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.025 * 2**attempt)


def pending(args, steps, journal, signature):
    if not journal.exists():
        if args.work.exists() and any(args.work.iterdir()):
            raise ValueError("Indique una carpeta nueva o un trabajo de este comando.")
        return 0
    state = json.loads(journal.read_text(encoding="utf-8"))
    if not isinstance(state, dict) or state.get("plan") != signature:
        raise ValueError("El plan o sus entradas cambiaron. Use una carpeta nueva.")
    done = state.get("completed")
    if not isinstance(done, list) or done != [s.name for s in steps[: len(done)]]:
        raise ValueError("El registro de etapas está incompleto.")
    for step in steps[: len(done)]:
        check_outputs(args, step, signature["inputs"]["stamp"])
    # Solo estos procesos pueden reutilizar resultados parciales por huella.
    if state.get("running") not in {None, "ocr", "review", "rescue-0", "rescue-1", "prepare"}:
        raise ValueError("Se interrumpió una etapa no reanudable. Use una carpeta nueva.")
    return len(done)


def run(args):
    protect(args)
    steps = plan(args)
    keys = [s.name for s in steps]
    if args.until not in keys:
        raise ValueError("Elija una etapa entre " + ", ".join(keys))
    stop = keys.index(args.until) + 1
    if not args.execute and not args.check:
        for step in steps[:stop]:
            print(step.name, subprocess.list2cmdline(step.command))
        return
    journal = args.work / "rebuild.json"
    signature = dict(inputs=inputs(args), commands=[list(s.command) for s in steps])
    start = pending(args, steps, journal, signature)
    print(f"Entradas localizadas. Etapas terminadas {start}/{len(steps)}.", flush=True)
    if args.check or start >= stop:
        return
    args.work.mkdir(parents=True, exist_ok=True)
    lock = args.work / ".rebuild.lock"
    lock.touch(exist_ok=False)
    try:
        if journal.exists():
            # Otro proceso pudo terminar entre la inspección y el bloqueo.
            start = pending(args, steps, journal, signature)
            if start >= stop:
                return
        state = dict(plan=signature, completed=keys[:start])
        for step in steps[start:stop]:
            protect(args)
            if inputs(args) != signature["inputs"]:
                raise ValueError("Cambió una entrada durante la reconstrucción.")
            print(step.name, subprocess.list2cmdline(step.command), flush=True)
            save(journal, dict(state, running=step.name))
            subprocess.run(step.command, cwd=ROOT, check=True)
            check_outputs(args, step, signature["inputs"]["stamp"])
            state["completed"].append(step.name)
            save(journal, state)
    finally:
        lock.unlink()
    print(f"Última etapa completada {keys[stop - 1]}. El corpus activo sigue intacto.")


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", required=True, type=Path, help="Carpeta corpus de la Ola 5")
    cli.add_argument("--work", required=True, type=Path, help="Directorio de trabajo independiente")
    cli.add_argument("--inventory", required=True, type=Path, help="Auditoría física de la Ola 3B")
    cli.add_argument("--names", required=True, type=Path, help="Localizadores nominales SQLite")
    cli.add_argument("--large-books", required=True, type=Path, help="Filas adicionales SQLite")
    workers = {"ocr": 11, "review": 3, "seal": 2, "install": 5}
    for stage, default in workers.items():
        cli.add_argument(f"--{stage}-workers", type=int, default=default)
    cli.add_argument("--until", default="audit", help="Última etapa incluida, por defecto audit")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="Comprobar entradas y avances sin escribir"
    )
    mode.add_argument("--execute", action="store_true", help="Ejecutar las etapas pendientes")
    args = cli.parse_args(argv)
    for stage in workers:
        if getattr(args, f"{stage}_workers") < 1:
            cli.error(f"--{stage}-workers debe ser positivo")
    try:
        for key, value in vars(args).items():
            if isinstance(value, Path):
                setattr(args, key, value.resolve())
        run(args)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
