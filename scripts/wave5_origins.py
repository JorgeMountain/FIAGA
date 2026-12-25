"""Verificación física anticipada del lote institucional mientras se prepara el corpus."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from pqrs_claro.financial_recovery import _digest
from pqrs_claro.wave3_financial import _readonly, _stage


def original(directory, name):
    root = Path(directory).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise ValueError("Una ruta de procedencia sale del espejo.")
    return path


def signature(path):
    st = path.stat()
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def inspect(row):
    sha, directory, name = row
    path = original(directory, name)
    before = signature(path)
    if path.stem != sha or _digest(path) != sha or before != signature(path):
        raise ValueError("Se modificó el original durante la comprobación.")
    return sha, before


def checkpoint(folder, workers=5):
    with closing(_readonly(_stage(folder))) as db:
        rows = db.execute("""SELECT DISTINCT d.sha256,r.base_path,l.storage_path
             FROM documents d JOIN document_locations l USING(doc_id)
             JOIN storage_roots r USING(root_id)
             WHERE l.is_active=1 AND l.collection_id='archivo-z-general'
             AND json_extract(l.source_tags_json,'$.pilot')='archivo_5'
             ORDER BY d.sha256""").fetchall()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        proofs = {}
        for sha, stats in pool.map(inspect, rows):
            proofs[sha] = stats
            if len(proofs) % 3000 == 0:
                print("Originales verificados", len(proofs), flush=True)
    if len(rows) != len(proofs) or not proofs:
        raise ValueError("Faltan procedencias o hay copias ambiguas.")
    return proofs


def check_origin(proofs, row):
    sha, directory, name = row
    path = original(directory, name)
    if path.stem != sha or not proofs.get(sha) or signature(path) != proofs[sha]:
        raise ValueError("El original cambió tras verificarlo.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    opt = cli.parse_args()
    folder = opt.folder.resolve()
    results = checkpoint(folder)
    (folder.parent / "origins-5.json").write_text(json.dumps(results), encoding="utf-8")
    print("Total", len(results))
