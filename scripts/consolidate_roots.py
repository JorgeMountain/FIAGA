"""Inventariar o preparar una generación privada de FIAGA sin publicar ni retirar datos."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import stat
from collections import Counter
from contextlib import closing
from itertools import zip_longest
from pathlib import Path, PureWindowsPath

from pqrs_claro.corpus_vectors import DB_NAMES, _stamp
from pqrs_claro.financial_provenance import COLLECTION, verified_pair

# Corte cerrado. Una raíz o una ubicación inesperada obliga a revisar el plan.
NORM_ROOT = "norma-publica-aa04239c218912111efeac1c"
ROOTS = {
    "finanzas_p4_extractos_v1": ("fiaga_ola3_recovery/extractos", "finanzas/extractos", 572),
    "expedientes_3b_extractos": ("fiaga_ola3b/extractos", "expedientes/extractos", 644),
    "archivo_4_extractos": ("fiaga_ola4/extractos", "archivo/extractos", 8837),
    "archivo_5_extractos": ("fiaga_ola5/extractos", "tablas/extractos", 28181),
    "archivo_6_extractos": ("fiaga_ola6/extractos", "recuperados/extractos", 10540),
    "archivo_7d_actos": ("fiaga_ola7d/institucional", "actos/institucional", 98),
    "archivo_8_posesiones": ("fiaga_ola8/institucional", "posesiones/institucional", 1),
    NORM_ROOT: ("fiaga_ola7d/normas", "normativa/normas", 1),
}
KEEP = {
    "espejo_z_d": ("fiaga_archivo", "espejo_z_pg", 116686),
    "piloto_d": ("fiaga_piloto_fuentes", "piloto_sqlite", 20315),
}
EXPECTED = dict(documents=154207, derived_documents=48861, derived_bytes=52518631,
                verified_pairs=48774, without_extract=608)
MANIFEST_ROOTS = {
    "archivo_7d_actos": {"appointment": 1, "locator": 97},
    "archivo_8_posesiones": {"possession": 1},
}
MASTER = "corpus_master.sqlite"
ORIGIN = "fiaga_ola8/custodia/corpus"


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _relative(name):
    # Aplicar también en Unix las restricciones de nombres de Windows.
    parts = re.split(r"[/\\]", name or "")
    for part in parts:
        _require(part and not part.endswith((" ", ".")) and not PureWindowsPath(part).is_reserved()
                 and not re.search(r'[\x00-\x1f<>:"|?*]', part), "Ruta relativa no admisible.")
    return Path(*parts)


def _safe(path):
    """Rechazar redirecciones en cualquier componente, incluidos destinos aún inexistentes."""
    _require(path.is_absolute() and ".." not in path.parts, "Se requiere una ruta absoluta.")
    for node in (*reversed(path.parents), path):
        try:
            info = node.lstat()
        except FileNotFoundError:
            break
        _require(not stat.S_ISLNK(info.st_mode)
                 and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                 "Ruta redirigida.")
        if not stat.S_ISDIR(info.st_mode):
            _require(node == path and stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                     "Archivo especial o enlazado.")
    return path


def _stable(folder):
    for name in DB_NAMES:
        path = _safe(folder / f"{name}.sqlite")
        _require(path.is_file(), "Falta una base del corpus.")
        for extension in ("-wal", "-journal"):
            side = _safe(Path(str(path) + extension))
            _require(not side.exists() or side.stat().st_size == 0,
                     "Hay un diario SQLite pendiente. Congelar el origen antes de continuar.")
    return _stamp(folder)


def _read(path):
    # Solo para bases en reposo. immutable evita crear o modificar -shm y -wal.
    db = sqlite3.connect(_safe(path).as_uri() + "?mode=ro&immutable=1", uri=True)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA temp_store=MEMORY")
    return closing(db)


def _encode(obj):
    return (json.dumps(obj, sort_keys=True, ensure_ascii=False) + "\n").encode()


def _digest(path):
    with _safe(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _write(path, data):
    with _safe(path).open("xb") as f:
        f.write(data)


def _financial(db):
    """Incluir también denegaciones, manteniendo el predicado real del catálogo."""
    pairs = db.execute(f"""
        SELECT f.source_id, f.source_sha, f.doc_id, f.extract_sha,
               CASE WHEN {verified_pair(db)} THEN 1 ELSE 0 END
        FROM financial_extracts f
        LEFT JOIN documents o ON o.doc_id=f.source_id
        LEFT JOIN documents d ON d.doc_id=f.doc_id
        ORDER BY f.source_id
    """, (COLLECTION,))
    h = hashlib.sha256()
    valid = empty = 0
    for row in pairs:
        h.update(_encode(row))
        valid += row[-1]
        empty += row[2:4] == (None, None)
        _require(row[-1] or row[2:4] == (None, None), "Derivado sin procedencia verificada.")
    return dict(verified_pairs=valid, without_extract=empty, financial_sha256=h.hexdigest())


def _check_family(key, family, scope):
    if key == NORM_ROOT:
        expected = "norm"
    elif key in MANIFEST_ROOTS:
        _require(scope in MANIFEST_ROOTS[key], "Ámbito institucional incompatible con la raíz.")
        expected = "institutional_locator" if scope == "locator" else "institutional_act"
    else:
        expected = "financial_extract"
    _require(family == expected, "Familia documental incompatible con la raíz y su ámbito.")


def _inventory(db, base, generation):
    roots = {r: (path, connector, ro) for r, path, connector, ro in db.execute(
        "SELECT root_id,base_path,connector_type,is_readonly FROM storage_roots"
    )}
    _require(roots.keys() == ROOTS.keys() | KEEP.keys(), "Cambió el conjunto de raíces.")
    counts = dict(db.execute("""
        SELECT root_id, count(*) FROM document_locations GROUP BY root_id
    """))
    inactive = "SELECT 1 FROM document_locations WHERE is_active IS NOT 1 LIMIT 1"
    _require(not db.execute(inactive).fetchone(), "Hay ubicaciones inactivas en este corte.")
    for key, (folder, _, n) in {**ROOTS, **KEEP}.items():
        old, connector, ro = roots[key]
        _require(Path(old) == base / folder and ro == 1 and counts.get(key) == n
                 and connector == (KEEP[key][1] if key in KEEP else "local_folder"),
                 f"Raíz distinta del plan autorizado: {key}.")
        _require(_safe(Path(old)).is_dir(), f"Raíz ausente: {key}.")

    rows = db.execute("""
        SELECT root_id,loc_id,storage_path,d.doc_id,d.bytes,d.sha256,d.doc_family,
               CASE WHEN l.root_id IN (SELECT value FROM json_each(?))
                    THEN json_extract(l.source_tags_json, '$.scope') END
        FROM document_locations l JOIN documents d ON d.doc_id=l.doc_id
        WHERE l.root_id IN (SELECT value FROM json_each(?)) ORDER BY root_id,loc_id
    """, (json.dumps(list(MANIFEST_ROOTS)), json.dumps(list(ROOTS))))
    files = []
    seen = set()
    manifests = {}
    for key, loc, storage, doc, size, sha, family, scope in rows:
        _check_family(key, family, scope)
        rel = _relative(storage)
        normalized = (key, rel.as_posix().casefold())
        _require(normalized not in seen, "Colisión de nombres de ubicación.")
        seen.add(normalized)
        _require(re.fullmatch("[a-f0-9]{64}", sha) and size >= 0, "Ficha de archivo inválida.")
        files.append(dict(root_id=key, loc_id=loc, path=storage, doc_id=doc,
                          bytes=size, sha256=sha))
        if key in MANIFEST_ROOTS:
            manifests.setdefault(key, {})[storage] = (sha, scope)
    _require(Counter(f["root_id"] for f in files) == {k: v[2] for k, v in ROOTS.items()},
             "Hay ubicaciones sin documento.")
    for key, entries in manifests.items():
        path = _safe(Path(roots[key][0]).with_suffix(".jsonl"))
        data = path.read_bytes()
        records = [json.loads(line) for line in data.decode("utf-8-sig").splitlines() if line]
        _require(len(entries) == len(records)
                 and Counter(r["scope"] for r in records) == MANIFEST_ROOTS[key]
                 and {r["filename"]: (r["sha256"], r["scope"]) for r in records} == entries,
                 "Manifiesto institucional incompleto o ambiguo.")
        manifests[key] = dict(bytes=len(data), rows=len(records),
                              sha256=hashlib.sha256(data).hexdigest())
    summary = dict(documents=db.execute("SELECT count(*) FROM documents").fetchone()[0],
                   derived_documents=len({r["doc_id"] for r in files}),
                   derived_bytes=sum(r["bytes"] for r in files), **_financial(db))
    _require(all(summary[k] == n for k, n in EXPECTED.items()), "Cambió el corte del catálogo.")
    moves = {key: (roots[key][0], str(generation / "raices" / target))
             for key, (_, target, _) in ROOTS.items()}
    return files, moves, dict(**summary, manifests=manifests, locations=counts,
                              derived_locations=len(files))


def _checked_file(path, row):
    _require(_safe(path).stat().st_size == row["bytes"] and _digest(path) == row["sha256"],
             "Tamaño o SHA-256 incompatible con el inventario.")


def _transfer(files, moves, manifests, *, copy):
    """En verificación se releen ambas ubicaciones de cada archivo y manifiesto."""
    for row in files + [dict(root_id=k, **v) for k, v in manifests.items()]:
        src, dst = (Path(p) for p in moves[row["root_id"]])
        if "loc_id" in row:
            rel = _relative(row["path"])
            src, dst = src / rel, dst / rel
        else:
            src, dst = src.with_suffix(".jsonl"), dst.with_suffix(".jsonl")
        _checked_file(src, row)
        if copy:
            _safe(dst.parent).mkdir(parents=True, exist_ok=True)
            with src.open("rb") as inp, _safe(dst).open("xb") as out:
                shutil.copyfileobj(inp, out)
        _checked_file(dst, row)
        if "loc_id" not in row:
            _require(src.read_bytes() == dst.read_bytes(), "Cambió un manifiesto.")


def _extra(files, moves):
    known = {(r["root_id"], _relative(r["path"])) for r in files}
    for key, (source, _) in moves.items():
        root = _safe(Path(source))
        # Fallar ante errores de lectura en lugar de ocultar archivos no inventariados.
        for folder, dirs, names in root.walk(on_error=_fail_walk):
            for name in dirs:
                _safe(folder / name)
            for name in names:
                rel = _safe(folder / name).relative_to(root)
                if (key, rel) not in known:
                    yield dict(root_id=key, path=str(rel))


def _fail_walk(error):
    raise error


def _check_layout(root, files, moves, *, sealed):
    """La generación sin índices solo admite archivos y carpetas previstos en el plan."""
    expected = {"control/ubicaciones.jsonl", "control/sin_asiento.jsonl", "corpus/origen.json"}
    if sealed:
        expected.add("control/resumen.json")
    expected.update(f"corpus/{name}.sqlite" for name in DB_NAMES)
    targets = {key: Path(dest).relative_to(root) for key, (_, dest) in moves.items()}
    expected.update(targets[key].with_suffix(".jsonl").as_posix() for key in MANIFEST_ROOTS)
    for row in files:
        expected.add((targets[row["root_id"]] / _relative(row["path"])).as_posix())
    folders = {p.as_posix() for name in expected for p in Path(name).parents}
    for folder, dirs, names in root.walk(on_error=_fail_walk):
        for name in dirs:
            rel = _safe(folder / name).relative_to(root).as_posix()
            _require(rel in folders, "Carpeta ajena en la generación.")
        for name in names:
            rel = _safe(folder / name).relative_to(root).as_posix()
            _require(rel in expected, "Archivo ajeno en la generación.")
            expected.remove(rel)
    _require(not expected, "Faltan archivos en la generación.")


def _snapshot(source, target, stamp):
    """Usar backup como en wave2.snapshot, sin abrir diarios en el origen."""
    target.mkdir(mode=0o700)
    for name in DB_NAMES:
        dst = target / f"{name}.sqlite"
        _write(dst, b"")
        with _read(source / dst.name) as old, closing(sqlite3.connect(dst)) as new:
            old.backup(new, pages=2048)
    _require(_stable(source) == stamp, "Cambió el origen durante la copia.")
    _write(target / "origen.json", _encode(dict(stamp=stamp, source=str(source))))


def _compare(old, new, moves):
    """La copia por páginas conserva el orden físico de cada tabla."""
    schema = "SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name"
    _require(old.execute(schema).fetchall() == new.execute(schema).fetchall(),
             "Cambió el esquema de la copia.")
    for name, in old.execute("SELECT name FROM sqlite_schema WHERE type='table'"):
        query = 'SELECT * FROM "' + name.replace('"', '""') + '" NOT INDEXED'
        for a, b in zip_longest(old.execute(query), new.execute(query)):
            if name == "storage_roots" and moves and a and a[0] in moves:
                a = (*a[:3], moves[a[0]][1], *a[4:])
            _require(a == b, "Cambió contenido del corpus fuera de las raíces autorizadas.")


def _rebase(source, target, moves):
    path = _safe(target / MASTER)
    _require(path.parent == target and not path.samefile(source / MASTER),
             "La copia debe ser independiente.")
    with _read(source / MASTER) as old, closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            for key, (before, after) in moves.items():
                change = db.execute("""
                    UPDATE storage_roots SET base_path=? WHERE root_id=? AND base_path=?
                    AND connector_type='local_folder' AND is_readonly=1
                """, (after, key, before))
                _require(change.rowcount == 1, "Se esperaba exactamente una raíz.")
            _require(db.total_changes == len(moves), "Se modificaron filas adicionales.")
            _compare(old, db, moves)


def _institutional(db):
    """Revalidar el origen de actos y normas sin crear cachés de citas en la biblioteca."""
    import pymupdf

    from pqrs_claro.automatic_provenance import _matches_projection, _pdf_origin, _projection
    from pqrs_claro.automatic_provenance import _read as read_binary

    cursor = db.execute("""
        SELECT d.*, l.root_id, l.storage_path, l.source_tags_json,
               r.base_path, r.config_json, r.connector_type
        FROM documents d JOIN document_locations l USING(doc_id) JOIN storage_roots r USING(root_id)
        WHERE l.root_id IN (SELECT value FROM json_each(?))
    """, (json.dumps([*MANIFEST_ROOTS, NORM_ROOT]),))
    cursor.row_factory = sqlite3.Row
    for rec in cursor:
        root = Path(rec["base_path"])
        path = _safe(root / _relative(rec["storage_path"]))
        tags = json.loads(rec["source_tags_json"])
        _check_family(rec["root_id"], rec["doc_family"], tags.get("scope"))
        if rec["doc_family"] == "institutional_locator":
            continue
        if rec["root_id"] == NORM_ROOT:
            config = json.loads(rec["config_json"])
            _require(_pdf_origin(rec, tags, config, root, path) == "institutional_edition",
                     "Edición institucional sin comprobar.")
        else:
            original = _projection(db, rec, root, tags)
            _require(original, "No se acredita el original institucional.")
            raw = read_binary(path, rec["bytes"], rec["sha256"])
            with pymupdf.open(stream=original, filetype="pdf") as pdf:
                _require(not pdf.needs_pass and _matches_projection(raw.decode("utf-8-sig"),
                                                                    tags, pdf),
                         "El PDF original no acredita el extracto.")


def _validate(source, target, moves, summary):
    stamp = _stable(target)
    for name in DB_NAMES:
        filename = name + ".sqlite"
        with _read(source / filename) as old, _read(target / filename) as new:
            _require(new.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                     and not new.execute("PRAGMA foreign_key_check").fetchone(),
                     f"Integridad inválida en {name}.")
            _compare(old, new, moves if filename == MASTER else {})
            if filename == MASTER:
                _require(_financial(new)["financial_sha256"] == summary["financial_sha256"],
                         "Cambió la autorización de derivados financieros.")
                _institutional(new)
    _require(_stable(target) == stamp, "Cambió el catálogo candidato.")


def consolidate(base, generation, mode, expected_stamp=None):
    _require(mode in ("dry-run", "prepare", "verify"), "Modo desconocido.")
    _require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", generation),
             "Identificador de generación no admisible.")
    source = _safe(base / ORIGIN)
    root = _safe(base / "FIAGA/datos/generaciones" / _relative(generation))
    seal = _safe(root.parent / (generation + ".json"))
    target = root / "corpus"
    stamp = _stable(source)
    if mode != "verify":
        _require(not root.exists() and not seal.exists(), "Generación o resumen ya existente.")
    if mode == "prepare":
        _require(stamp == expected_stamp, "El origen no coincide con el diagnóstico.")
    with _read(source / MASTER) as db:
        files, moves, summary = _inventory(db, base, root)
    summary.update(source_stamp=stamp, generation=generation, planned_roots=len(moves))
    _require(stamp == _stable(source), "Cambió el origen durante la lectura.")
    db_bytes = sum((source / (name + ".sqlite")).stat().st_size for name in DB_NAMES)
    minimum = db_bytes + summary["derived_bytes"] + sum(
        m["bytes"] for m in summary["manifests"].values()
    )
    if mode == "dry-run":
        return dict(**summary, mode=mode, physical_check=False, published=False,
                    minimum_bytes=minimum, free_bytes=shutil.disk_usage(base).free)

    inventory = b"".join(_encode(row) for row in files)
    extra = sorted(_extra(files, moves), key=lambda r: (r["root_id"], r["path"]))
    untracked = b"".join(_encode(row) for row in extra)
    summary.update(inventory_sha256=hashlib.sha256(inventory).hexdigest(),
                   untracked_count=len(extra),
                   untracked_sha256=hashlib.sha256(untracked).hexdigest())
    control = root / "control"
    if mode == "prepare":
        _require(shutil.disk_usage(base).free > minimum + len(inventory) + len(untracked),
                 "Espacio insuficiente para la copia.")
        root.mkdir(mode=0o700, parents=True, exist_ok=False)
        control.mkdir(mode=0o700)
        _write(control / "ubicaciones.jsonl", inventory)
        _write(control / "sin_asiento.jsonl", untracked)
        _snapshot(source, target, stamp)
        _transfer(files, moves, summary["manifests"], copy=True)
        _rebase(source, target, moves)
    _validate(source, target, moves, summary)
    _transfer(files, moves, summary["manifests"], copy=False)
    _check_layout(root, files, moves, sealed=mode == "verify")
    _require(_safe(control / "ubicaciones.jsonl").read_bytes() == inventory
             and _safe(control / "sin_asiento.jsonl").read_bytes() == untracked
             and _safe(target / "origen.json").read_bytes()
             == _encode(dict(stamp=stamp, source=str(source))), "Cambió un registro de control.")
    _require(stamp == _stable(source), "El origen cambió durante el cotejo.")
    if mode == "prepare":
        _write(control / "resumen.json", _encode(summary))
        _write(seal, _encode(summary))
    _require(_safe(control / "resumen.json").read_bytes() == seal.read_bytes() == _encode(summary),
             "No coinciden los resúmenes de control.")
    return dict(**summary, mode=mode, physical_check=True, published=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group(required=True)
    for mode in ("dry-run", "prepare", "verify"):
        modes.add_argument("--" + mode, dest="mode", action="store_const", const=mode)
    parser.add_argument("--base", type=Path, default=Path("D:/"))
    parser.add_argument("--generation", help="Nombre nuevo de la generación bajo FIAGA/datos.")
    parser.add_argument("--expected-stamp")
    args = parser.parse_args(argv)
    if args.generation is None:
        if args.mode != "dry-run":
            parser.error("--generation es obligatorio para preparar o comprobar una copia.")
        args.generation = "simulacion"
    try:
        print(json.dumps(consolidate(**vars(args)), indent=2))
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        message = str(exc) if type(exc) is ValueError else type(exc).__name__
        parser.error("Consolidación detenida. " + message)


if __name__ == "__main__":
    main()
