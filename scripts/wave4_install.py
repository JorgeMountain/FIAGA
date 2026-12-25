"""Publicar extractos de la Ola 4 únicamente en la copia verificada."""

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from pqrs_claro.corpus_master import doc_id_from_sha256
from pqrs_claro.financial_recovery import _check_book, _digest, _index, _register
from pqrs_claro.wave3_financial import _readonly, _stage

ROOT = "archivo_4_extractos"


def load_items(folder, source, expected, *, proofs=None):
    base = (folder.parent / source).resolve()
    if base.parent != folder.parent:
        raise ValueError("Directorio de revisión inválido.")
    stats = Counter()
    locators = set()
    items = []
    records = json.loads((base / "manifest.json").read_text(encoding="utf-8-sig"))
    extra = folder.parent / "extra"
    replacements = {}
    if source == "batch" and (extra / "manifest.json").is_file():
        if extra.resolve().parent != folder.parent:
            raise ValueError("Directorio adicional fuera de alcance.")
        for v in json.loads((extra / "manifest.json").read_text(encoding="utf-8-sig")):
            if v["source_id"] in replacements:
                raise ValueError("Referencia adicional repetida.")
            replacements[v["source_id"]] = v

    upgrades = folder.parent / "upgrades"
    improved = {}
    if source == "batch" and (upgrades / "manifest.json").is_file():
        if upgrades.resolve().parent != folder.parent:
            raise ValueError("Carpeta de revisión inválida.")
        for v in json.loads((upgrades / "manifest.json").read_text(encoding="utf-8-sig")):
            if v["tipo"] != "evidencia" or v["source_id"] in improved:
                raise ValueError("Mejora inválida o repetida.")
            improved[v["source_id"]] = v

    pilot = folder.parent / "pilot_extra"
    support = {}
    if source == "batch" and (pilot / "manifest.json").is_file():
        if pilot.resolve().parent != folder.parent:
            raise ValueError("Carpeta de cotejo inválida.")
        for v in json.loads((pilot / "manifest.json").read_text(encoding="utf-8-sig")):
            if v["source_id"] in support or v["source_id"] in replacements:
                raise ValueError("Extracto de cotejo repetido.")
            support[v["source_id"]] = v

    def check_origin(info):
        if proofs is not None:
            from scripts.wave5_origins import check_origin as check_verified

            return check_verified(proofs, info)
        sha, directory, name = info
        original = (Path(directory) / name).resolve()
        if not original.is_relative_to(Path(directory).resolve()) or _digest(original) != sha:
            raise ValueError("El original ha cambiado.")

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(check_origin, expected.values()))
    extra, upgrades, pilot = extra.resolve(), upgrades.resolve(), pilot.resolve()
    for row in records:
        location = base
        if row["tipo"] == "sin_datos" and row["source_id"] in support:
            row = support.pop(row["source_id"])
            location = pilot
        if row["tipo"] == "sin_datos" and row["source_id"] in replacements:
            row = replacements.pop(row["source_id"])
            location = extra
        if row["tipo"] == "localizador" and row["source_id"] in improved:
            row = improved.pop(row["source_id"])
            location = upgrades
        did, sha, kind = row["source_id"], row["source_sha"], row["tipo"]
        info = expected.pop(did, None)
        if not info or info[0] != sha or did != doc_id_from_sha256(sha):
            raise ValueError("Falta identificar el original o hay una repetición.")
        stats[kind] += 1
        name, digest = row.get("filename"), row.get("sha256")
        if not name and not digest and kind == "sin_datos":
            items.append((did, sha, None, None, None))
            continue
        if kind not in {"localizador", "evidencia"} or not name:
            raise ValueError("Revisar tipo de extracto.")
        path = (location / name).resolve()
        if (
            path.parent != location
            or path.suffix not in {".txt", ".xlsx"}
            or path.name != name
            or _digest(path) != digest
            or digest == sha
            or (path.suffix == ".txt" and sha not in path.read_text(encoding="utf-8-sig"))
        ):
            raise ValueError(f"El archivo no corresponde al manifiesto en {location.name}, {did}.")
        if path.suffix == ".xlsx":
            if name != f"FIAGA-Matriz-{sha[:16]}.xlsx":
                raise ValueError("Matriz no identificada.")
            _check_book(path)
        derived = doc_id_from_sha256(digest)
        if kind == "localizador":
            locators.add(derived)
        items.append((did, sha, derived, digest, path))
    if expected or replacements or improved or support:
        raise ValueError("La revisión no cubrió el lote completo.")
    return items, locators, dict(stats)


def origins(db, pilot):
    return {
        did: (sha, root, path)
        for did, sha, root, path in db.execute(
            """SELECT DISTINCT d.doc_id,d.sha256,r.base_path,l.storage_path FROM documents d
        JOIN document_locations l USING(doc_id) JOIN storage_roots r USING(root_id)
        LEFT JOIN financial_extracts f ON f.source_id=d.doc_id
        WHERE l.is_active=1 AND l.collection_id='archivo-z-general'
        AND json_extract(l.source_tags_json,'$.pilot')=? AND d.lane='excluded'
        AND d.sensitivity='restricted_pii' AND d.extract_status='excluded_pii'
        AND d.case_id IS NULL AND f.doc_id IS NULL AND d.is_latest=1""",
            (pilot,),
        )
    }


def install(folder):
    master = _stage(folder)
    stats = {}
    items = []
    locators = set()
    with closing(_readonly(master)) as db:
        prior = Path(json.loads((folder / "origen.json").read_text(encoding="utf8"))["source"])
        original_pending = {
            r["source_id"]: r["source_sha"]
            for r in json.loads(
                (prior.parent / "partials/manifest.json").read_text(encoding="utf8")
            )
            if not r["sha256"]
        }
        for name, pilot in (("recovery", "expedientes_3b"), ("batch", "archivo_4")):
            expected = origins(db, pilot)
            if name == "recovery" and {k: v[0] for k, v in expected.items()} != original_pending:
                raise ValueError("La lista de pendientes ha cambiado.")
            print("Validando", name, len(expected), flush=True)
            entries, markers, counts = load_items(folder, name, expected)
            items.extend(entries)
            locators.update(markers)
            stats[name] = counts
    _register(folder, items, root=ROOT, locators=locators)
    stats["indexed"] = _index(folder, items)
    stats["locator_docs"] = len(locators)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args().folder.resolve()
    result = install(folder)
    print(json.dumps(result))
    (folder.parent / "install-4.json").write_text(json.dumps(result), encoding="utf8")
