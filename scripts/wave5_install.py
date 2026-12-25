"""Incorporación por lote, conservando las huellas y restricciones de la Ola 4."""

import argparse
import json
from contextlib import closing
from pathlib import Path

from pqrs_claro.financial_recovery import _index, _register
from pqrs_claro.wave3_financial import _readonly, _stage
from scripts.wave4_follow import apply_scan
from scripts.wave4_install import load_items, origins

SOURCES = {
    "batch": ("archivo_5", "04_documental.json", 38958),
    "hojas": ("archivo_5_tablas", "05_tablas.json", 4831),
}
ROOT = "archivo_5_extractos"


def validate(folder, source):
    pilot, name, count = SOURCES[source]
    previous = Path(json.loads((folder / "origen.json").read_text())["source"])
    selected = json.loads((previous.parent / "inventory/lots" / name).read_text())
    with closing(_readonly(_stage(folder))) as db:
        current = db.execute(
            """SELECT DISTINCT d.sha256,d.extract_status FROM documents d
            JOIN document_locations l USING(doc_id)
            WHERE json_extract(l.source_tags_json,'$.pilot')=? AND l.is_active=1
            AND l.collection_id='archivo-z-general'""",
            (pilot,),
        ).fetchall()
        if (
            len(current) != count
            or len(selected) != count
            or {row[0] for row in current} != set(selected)
            or any(status == "pending" for _, status in current)
        ):
            raise ValueError("El inventario no coincide con el lote procesado.")
        expected = origins(db, pilot)
    return expected, set(selected)


def install(folder, source, workers):
    expected, selected = validate(folder, source)
    proofs = None
    if source == "batch":
        proofs = json.loads((folder.parent / "origins-5.json").read_text())
        if set(proofs) != selected:
            raise ValueError("No se verificó el lote completo.")
    print("Cotejando procedencias", source, len(expected), flush=True)
    items, locators, stats = load_items(folder, source, expected, proofs=proofs)
    print("Registro de derivados", stats, flush=True)
    _register(folder, items, root=ROOT, locators=locators)
    print("Construyendo índices", flush=True)
    indexed = _index(folder, items, workers=workers)
    return dict(counts=stats, indexed=indexed, locator_docs=len(locators))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage", choices=["scan", *SOURCES])
    cli.add_argument("folder", type=Path)
    cli.add_argument("--workers", type=int, default=5)
    args = cli.parse_args()
    folder = args.folder.resolve()
    _stage(folder)
    if args.stage == "scan":
        result = apply_scan(folder, pilot="archivo_5")
    else:
        result = install(folder, args.stage, args.workers)
    print(json.dumps(result))
    (folder.parent / f"{args.stage}-5.json").write_text(json.dumps(result), encoding="utf-8")
