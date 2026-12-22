"""Integridad de los tres lotes de derivados y del índice auxiliar por nombre."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from pqrs_claro.archive_hints import NAME
from pqrs_claro.corpus_vectors import _stamp
from pqrs_claro.financial_access import in_scope
from pqrs_claro.financial_recovery import _digest
from pqrs_claro.wave3_financial import _readonly


def check_file(item):
    directory, name, sha = item
    path = (directory / name).resolve()
    if path.parent != directory or _digest(path) != sha:
        raise ValueError("Cambió un extracto o su ruta.")


def check(folder):
    current = _stamp(folder)
    source = Path(json.loads((folder / "origen.json").read_text())["source"])
    with closing(_readonly(source / "corpus_master.sqlite")) as old:
        roots = {
            k: Path(v).resolve()
            for k, v in old.execute(
                "SELECT root_id,base_path FROM storage_roots WHERE root_id LIKE '%extractos%'"
            )
        }
        prev = {
            sid: (sha, did, h)
            for sid, sha, did, h in old.execute(
                "SELECT * FROM financial_extracts WHERE doc_id IS NOT NULL"
            )
        }
    wave5 = "archivo_4_extractos" in roots
    wave6 = "archivo_5_extractos" in roots
    if wave6:
        root, subfolders = "archivo_6_extractos", ("complete",)
    elif wave5:
        root, subfolders = "archivo_5_extractos", ("batch", "hojas")
    else:
        root, subfolders = "archivo_4_extractos", ("recovery",)
    roots[root] = (folder.parent / "extractos").resolve()
    checks = set()
    with closing(_readonly(folder / "corpus_master.sqlite")) as db:
        ledger = {
            sid: (sha, did, h)
            for sid, sha, did, h in db.execute(
                "SELECT * FROM financial_extracts WHERE doc_id IS NOT NULL"
            )
        }
        if any(ledger.get(sid) != val for sid, val in prev.items()):
            raise ValueError("Una procedencia previa se ha perdido.")
        expected = {}
        for subfolder in subfolders:
            manifest = folder.parent / subfolder / "manifest.json"
            for item in json.loads(manifest.read_text(encoding="utf-8-sig")):
                sid = item["source_id"]
                if wave5 and not item["sha256"]:
                    if sid in ledger or item["tipo"] != "sin_datos":
                        raise ValueError("Un pendiente se contabilizó como evidencia.")
                    continue
                if sid in expected or sid in prev:
                    raise ValueError("Se repite un documento previamente representado.")
                expected[sid] = item
        if wave5 and set(ledger) != set(prev) | set(expected):
            raise ValueError("El registro no corresponde a los dos lotes y al índice previo.")
        for sid, v in expected.items():
            if sid not in ledger or (ledger[sid][0], ledger[sid][2]) != (
                v["source_sha"],
                v["sha256"],
            ):
                raise ValueError("Falta un derivado en el registro de procedencias.")
        seen = set()
        locations = set()
        for row in db.execute("""SELECT d.doc_id,d.sha256,d.doc_family,d.needs_review,
             l.collection_id,l.storage_path,f.source_sha,f.source_id,l.root_id,r.base_path
             FROM documents d JOIN document_locations l USING(doc_id)
             JOIN financial_extracts f USING(doc_id) JOIN storage_roots r USING(root_id)
             WHERE d.doc_family='financial_extract' AND l.is_active=1"""):
            if not in_scope(db, row) or in_scope(db, row, row["source_sha"]):
                raise ValueError("El alcance no discrimina la petición de entrada.")
            base = roots[row["root_id"]]
            location = (row["root_id"], row["base_path"])
            if location not in locations and Path(row["base_path"]).resolve() != base:
                raise ValueError("Carpeta no autorizada para extractos.")
            locations.add(location)
            seen.add(row["source_id"])
            checks.add((base, row["storage_path"], row["sha256"]))
        if seen != set(ledger):
            raise ValueError("Faltan ubicaciones para corroborar los extractos.")
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(check_file, checks))
    with closing(_readonly(folder / NAME)) as hints:
        if hints.execute("SELECT stamp FROM meta").fetchone()[0] != current:
            raise ValueError("El índice de referencias no está actualizado.")
        if hints.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Comprobar la integridad del índice auxiliar.")
        hints.execute(
            "ATTACH DATABASE ? AS m", ((folder / "corpus_master.sqlite").as_uri() + "?mode=ro",)
        )
        if hints.execute("""SELECT 1 FROM locators l JOIN m.documents d ON d.sha256=l.sha256
                    WHERE origin='name' LIMIT 1""").fetchone():
            raise ValueError("El índice por nombre incluye documentos ya catalogados.")
        refs = dict(
            hints.execute("SELECT origin,count(distinct sha256) FROM locators GROUP BY origin")
        )
        if wave6:
            hints.execute("ATTACH DATABASE ? AS prev", (
                (source / NAME).resolve().as_uri() + "?mode=ro",
            ))
            if hints.execute("""
                SELECT kind,value,sha256,derivative,origin FROM prev.locators
                EXCEPT SELECT kind,value,sha256,derivative,origin FROM main.locators LIMIT 1
            """).fetchone():
                raise ValueError("Se perdió una pista o se modificó su clasificación previa.")
    if current != _stamp(folder):
        raise ValueError("El corpus cambió durante la auditoría.")
    return dict(
        stamp=current,
        prior=len(prev),
        represented=len(ledger),
        files=len(checks),
        checked_pending=len(expected),
        references=refs,
        index_sha=_digest(folder / NAME),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    result = check(args.folder.resolve())
    args.output.write_text(json.dumps(result), encoding="utf-8")
    print(json.dumps(result))
