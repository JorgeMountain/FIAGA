"""Reincorporación de extractos financieros. Los originales nunca cambian de alcance."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

from .corpus_master import CorpusCatalog, SourceRecord, doc_id_from_sha256
from .corpus_tabular import _save_tabular_outcome, extract_tabular_file
from .corpus_text import _save_extraction_outcome, extract_plain_file
from .financial_access import COLLECTION, FAMILY, ROOT
from .financial_provenance import record_origins, verified_pair
from .ingestion.financial import _readonly, _rows, _stage
from .ingestion.integration import _stores

DDL = """
CREATE TABLE IF NOT EXISTS financial_extracts(
    source_id TEXT PRIMARY KEY REFERENCES documents(doc_id),
    source_sha TEXT NOT NULL,
    doc_id TEXT REFERENCES documents(doc_id),
    extract_sha TEXT,
    CHECK ((doc_id IS NULL) = (extract_sha IS NULL))
);
CREATE INDEX IF NOT EXISTS extract_origin ON financial_extracts(doc_id);
"""
_FORMULA = re.compile(rb"<(?:\w+:)?(?:f|hyperlink|oleObject)(?:[ />])")


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _check_book(path):
    # El buscador solo necesita valores estáticos. Evitar también vínculos externos
    # y archivos incrustados invisibles en la vista por filas.
    with ZipFile(path) as z:
        for member in z.namelist():
            if member.lower().endswith((".bin", ".vml")) or member.lower().startswith(
                ("xl/externallinks/", "xl/media/", "xl/embeddings/", "xl/comments")
            ):
                raise ValueError("El libro contiene objetos ajenos al extracto.")
            if member.endswith(".rels") and b"External" in z.read(member):
                raise ValueError("Relación externa en un libro depurado.")
            if member.startswith("xl/worksheets/") and _FORMULA.search(z.read(member)):
                raise ValueError("Se detectó una fórmula o un enlace en el extracto.")


def _origin(row):
    did, sha, ext, _, _, _, base, rel = row
    path = (Path(base) / rel).resolve()
    if not path.is_relative_to(Path(base).resolve()) or _digest(path) != sha:
        raise ValueError("El original cambió o salió de su repositorio.")
    return did, sha, ext


def _items(folder, sources, pages="pages"):
    """Un asiento por original aun cuando no haya quedado texto utilizable."""
    entries = {}
    for kind in ("pages", "sheets"):
        parent = (folder.parent / (pages if kind == "pages" else kind)).resolve()
        if parent.parent != folder.parent:
            raise ValueError("Carpeta de extractos inválida.")
        data = json.loads((parent / "manifest.json").read_text(encoding="utf-8-sig"))
        for item in data:
            sid = item["source_id"]
            if sid not in sources or sid in entries:
                raise ValueError("Origen no autorizado o repetido.")
            _, sha, ext = _origin(sources[sid])
            book = ext in {".xlsx", ".xls"}
            if (kind == "sheets") != book or sha != item["source_sha"]:
                raise ValueError("Procedencia o tipo de archivo incoherente.")
            name, result = item["filename"], item["sha256"]
            if not name and not result:
                entries[sid] = (sid, sha, None, None, None)
                continue
            expected = f"FIAGA-Matriz-{sha[:16]}.xlsx" if book else f"FIAGA-Soporte-{sha[:16]}.txt"
            if name != expected:
                raise ValueError("Nombre no asociado al original.")
            path = (parent / name).resolve()
            if path.parent != parent or _digest(path) != result or result == sha:
                raise ValueError("El extracto no corresponde al manifiesto.")
            if book:
                _check_book(path)
            entries[sid] = (sid, sha, doc_id_from_sha256(result), result, path)
    if set(entries) != set(sources):
        raise ValueError("Quedaron fuentes sin reprocesar.")
    return list(entries.values())


def _verified_origins(db, items):
    """Comprobar el archivo de la ubicación exacta que se autorizará para cada par."""
    pending = {sid: (sha, did, digest) for sid, sha, did, digest, _ in items}
    if len(pending) != len(items):
        raise ValueError("El lote contiene originales repetidos.")
    rows = db.execute(
        """SELECT o.doc_id,o.sha256,l.loc_id,l.last_seen_run_id,r.base_path,l.storage_path
           FROM documents o JOIN document_locations l USING(doc_id)
           JOIN storage_roots r USING(root_id)
           JOIN ingest_runs i ON i.run_id=l.last_seen_run_id AND i.root_id=l.root_id
           WHERE o.doc_id IN (SELECT value FROM json_each(?))
           AND o.sensitivity='restricted_pii' AND o.lane='excluded'
           AND o.extract_status='excluded_pii' AND o.is_latest=1
           AND o.catalog_validity!='superseded' AND o.case_id IS NULL
           AND l.is_active=1 AND +l.collection_id=? AND l.storage_path IS NOT NULL
           AND r.is_readonly=1 AND i.status='completed' AND i.errors_count=0
           ORDER BY o.doc_id,l.loc_id""",
        (json.dumps(list(pending)), COLLECTION),
    )
    origins = {}
    for row in rows:
        origins.setdefault(row[0], tuple(row))
    if origins.keys() != pending.keys():
        raise ValueError("Falta una ubicación de origen activa y autorizada.")

    def verify(row):
        sid, recorded, loc, run, base, rel = row
        sha, did, digest = pending[sid]
        root = Path(base).resolve()
        original = (root / rel).resolve()
        if (
            recorded != sha
            or sid != doc_id_from_sha256(sha)
            or not original.is_relative_to(root)
            or _digest(original) != sha
        ):
            raise ValueError("El original cambió o salió de su repositorio.")
        if did is None and digest is None:
            return None
        if not digest or digest == sha or did != doc_id_from_sha256(digest):
            raise ValueError("Identidad de extracto inválida.")
        return sid, sha, did, digest, loc, run

    with ThreadPoolExecutor(max_workers=6) as pool:
        return [receipt for receipt in pool.map(verify, origins.values()) if receipt]


def _register(folder, items, *, root=ROOT, locators=frozenset()):
    master = _stage(folder)
    destination = folder.parent / "extractos"
    destination.mkdir(exist_ok=True)
    if destination.resolve().parent != folder.parent:
        raise ValueError("Directorio del catálogo fuera de la copia.")

    def record(item):
        _, source_sha, did, sha, path = item
        # Registro de solo lectura con archivos estáticos, aislado de los manifiestos.
        rel = path.name
        target = destination / rel
        if not target.exists():
            with target.open("xb") as copy:
                copy.write(path.read_bytes())
        if target.resolve().parent != destination or _digest(target) != sha:
            raise ValueError("Cambió la copia del extracto.")
        book = path.suffix == ".xlsx"
        if book:
            if rel != f"FIAGA-Matriz-{source_sha[:16]}.xlsx":
                raise ValueError("La matriz no identifica al original.")
            _check_book(target)
        elif path.suffix != ".txt":
            raise ValueError("Tipo de extracto no reconocido.")
        elif (
            rel != f"FIAGA-Soporte-{source_sha[:16]}.txt"
            and source_sha.encode("ascii") not in target.read_bytes()
        ):
            raise ValueError("El extracto no identifica al original.")
        label = "Matriz financiera" if book else "Soporte financiero"
        title = f"{label} · Extracto parcial para revisión · {sha[:10]}"
        if did in locators:
            title = f"Localizador financiero · Sin datos de pago · {sha[:10]}"
            if root == "archivo_6_extractos":
                title = f"Localizador OCR · Pendiente de cotejo con el original · {sha[:10]}"
        return SourceRecord(
            sha256=sha,
            bytes=path.stat().st_size,
            ext=path.suffix,
            original_filename=path.name,
            logical_path=rel,
            storage_path=rel,
            title=title,
            collection_id=COLLECTION,
            sensitivity="contractual_general",
            doc_family_hint=FAMILY,
            lane_hint="tabular" if book else "documental",
            source_tags={"pilot": root, "review_only": True},
        )

    files = [row for row in items if row[2]]
    if len({row[4].name.lower() for row in files}) != len(files):
        raise ValueError("Hay nombres de extracto repetidos.")
    with CorpusCatalog(master) as catalog:
        db = catalog.conn
        db.executescript(DDL)
        prior = db.execute(
            "SELECT base_path,connector_type,is_readonly FROM storage_roots WHERE root_id=?",
            (root,),
        ).fetchone()
        if not root.strip() or (
            prior
            and (
                Path(prior[0]).resolve() != destination
                or prior[1] != "local_folder"
                or not prior[2]
            )
        ):
            raise ValueError("La raíz no pertenece al repositorio de extractos.")
        existing = {
            row[0]
            for row in db.execute(
                """SELECT DISTINCT d.doc_id FROM documents d
            JOIN document_locations l USING(doc_id) WHERE l.root_id!=?""",
                (root,),
            )
        }
        if any(r[2] in existing for r in items):
            raise ValueError("El extracto coincide con otra fuente del corpus.")
        dbitems = {r[0]: tuple(r) for r in db.execute("SELECT * FROM financial_extracts")}
        if root == "archivo_4_extractos":
            # Únicamente se completan asientos vacíos. Nunca sustituir material ya citado.
            for sid, sha, *_ in items:
                if sid in dbitems and dbitems[sid] != (sid, sha, None, None):
                    raise ValueError("El origen no corresponde a un pendiente sin extracto.")
        elif root == "expedientes_3b_extractos":
            if any(r[0] in dbitems for r in items):
                raise ValueError("Lote incremental inválido.")
        elif root == ROOT:
            if dbitems and dbitems != {r[0]: r[:4] for r in items}:
                raise ValueError("Usar una copia nueva para otra versión de los extractos.")
        else:
            # Los lotes nuevos son incrementales. Solo admiten reintentos idénticos.
            if root == "archivo_6_extractos" and any(
                did and (did not in locators or path.suffix != ".txt")
                for _, _, did, _, path in items
            ):
                raise ValueError("Los extractos OCR solo pueden registrarse como pistas.")
            if any(
                sid in dbitems and dbitems[sid] != (sid, sha, did, digest)
                for sid, sha, did, digest, _ in items
            ):
                raise ValueError("El lote sustituiría un extracto ya registrado.")
        receipts = _verified_origins(db, items)
        with ThreadPoolExecutor(max_workers=6) as pool:
            records = list(pool.map(record, files))
        catalog.register_root(
            root_id=root,
            label="Finanzas · Extractos para revisión",
            connector_type="local_folder",
            base_path=str(destination),
            is_readonly=True,
        )
        run = catalog.start_ingest_run(root)
        result = catalog.upsert_records(
            root_id=root,
            run_id=run,
            records=records,
            commit_every=len(records) + 1,
            deactivate_missing=False,
        )
        if result["errors_count"] or result["pii_excluded"] or result["locations_deactivated"]:
            raise ValueError("No se pudo registrar el lote completo.")
        catalog.finish_ingest_run(run, root, result)
        db.execute("BEGIN IMMEDIATE")
        record_origins(db, receipts, run)
        db.executemany(
            "INSERT OR REPLACE INTO financial_extracts VALUES(?,?,?,?)", [r[:4] for r in items]
        )
        # La extracción nativa normalmente pone needs_review a cero. Las copias parciales
        # solo son pistas, incluso si se vuelven a indexar en una generación posterior.
        db.execute("""
        CREATE TRIGGER IF NOT EXISTS financial_extract_review AFTER UPDATE OF needs_review
        ON documents WHEN NEW.doc_family='financial_extract' AND NEW.needs_review=0
        BEGIN
            UPDATE documents SET needs_review=1 WHERE doc_id=NEW.doc_id;
        END;
        """)
        db.execute("UPDATE documents SET needs_review=1,year=NULL WHERE doc_family=?", (FAMILY,))
        db.commit()


def _read_derivative(item):
    did, (sha, path) = item
    if path.suffix == ".xlsx":
        return extract_tabular_file(
            doc_id=did, sha256=sha, ext=path.suffix, file_path=path, filename=path.name
        )
    if path.suffix != ".txt":
        raise ValueError("Tipo de extracto no reconocido.")
    return extract_plain_file(path, path.suffix, did, sha, verify_digest=True)


def _read_derivatives(pending, workers):
    if workers <= 1:
        yield from map(_read_derivative, pending)
        return
    # Acotar los libros residentes. Solo el coordinador escribe las tres bases.
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(pending), workers * 3):
            yield from pool.map(_read_derivative, pending[start : start + workers * 3])


def _index(folder, items, *, workers=1):
    unique = {did: (sha, path) for _, _, did, sha, path in items if did}
    counts = Counter()
    with _stores(folder) as (m, t, x):
        ready = {
            r[0]
            for r in m.execute(
                "SELECT doc_id FROM documents WHERE doc_family=? AND extract_status='ready'",
                (FAMILY,),
            )
        }
        pending = [row for row in unique.items() if row[0] not in ready]
        for n, data in enumerate(_read_derivatives(pending, workers), 1):
            did = data.doc_id
            sha, path = unique[did]
            if data.sha256 != sha:
                raise ValueError("El contenido no corresponde al manifiesto.")
            if path.suffix == ".xlsx":
                if (
                    data.status != "ready"
                    or not data.sheets
                    or any(s.truncated for s in data.sheets)
                ):
                    raise ValueError(f"Extracción tabular incompleta, {did}.")
                _save_tabular_outcome(m, x, data)
            else:
                if data.status != "ready" or not data.pages:
                    raise ValueError(f"No se pudo leer el extracto {did}.")
                _save_extraction_outcome(m, t, data)
            if n % 25 == 0:
                print("Extractos", n, len(unique), flush=True)
        counts["sheets"], counts["rows"] = x.execute(
            "SELECT coalesce(sum(sheet_count),0), coalesce(sum(total_rows),0) FROM workbooks "
            "WHERE doc_id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(unique)),),
        ).fetchone()
        counts["blocks"] = t.execute(
            "SELECT count(*) FROM document_blocks WHERE doc_id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(unique)),),
        ).fetchone()[0]
        invalid = m.execute(
            f"""SELECT 1 FROM financial_extracts f LEFT JOIN documents o ON f.source_id=o.doc_id
            LEFT JOIN documents d ON f.doc_id=d.doc_id
            WHERE o.doc_id IS NULL OR o.sensitivity!='restricted_pii'
            OR o.sha256!=f.source_sha OR o.lane!='excluded'
            OR (f.doc_id IS NOT NULL AND NOT coalesce(({verified_pair(m)}),0))
            LIMIT 1""",
            (COLLECTION,),
        ).fetchone()
        if invalid:
            raise ValueError("Inconsistencia de identidad, revisión o permisos.")
    counts.update(
        {
            "documents": len(unique),
            "origins": len(items),
            "with_extract": sum(bool(r[2]) for r in items),
        }
    )
    return dict(counts)


def mark_locators(folder, pages="pages"):
    """Distingue pistas de localización y extractos con datos antes de vectorizar."""
    _stage(folder)
    entries = json.loads((folder.parent / pages / "manifest.json").read_text(encoding="utf-8-sig"))
    locators = {
        item["source_id"]: item["sha256"]
        for item in entries
        if item.get("stats", {}).get("locator_only") and item["sha256"]
    }
    with _stores(folder) as (m, t, _):
        ledger = {
            r[0]: (r[1], r[2])
            for r in m.execute("SELECT source_id,doc_id,extract_sha FROM financial_extracts")
        }
        if any(key not in ledger or ledger[key][1] != sha for key, sha in locators.items()):
            raise ValueError("El índice no corresponde al manifiesto de localizadores.")
        titles = {
            ledger[key][0]: f"Localizador financiero · Sin datos de pago · {sha[:10]}"
            for key, sha in locators.items()
        }
        rows = list(
            t.execute(
                "SELECT rowid,doc_id FROM docs_fts WHERE doc_id IN "
                "(SELECT value FROM json_each(?))",
                (json.dumps(list(titles)),),
            )
        )
        if len(rows) != len(titles):
            raise ValueError("Faltan localizadores en el índice textual.")
        m.executemany(
            "UPDATE documents SET title=? WHERE doc_id=?",
            [(label, did) for did, label in titles.items()],
        )
        t.executemany(
            "UPDATE docs_fts SET title=? WHERE rowid=?",
            [(titles[did], rowid) for rowid, did in rows],
        )
    return len(titles)


def recover(folder, *, pages="pages"):
    master = _stage(folder)
    with closing(_readonly(master)) as db:
        sources = {r[0]: tuple(r) for r in _rows(db) if r[5] == "excluded_pii"}
        if not sources:
            raise ValueError("No hay un lote financiero que recuperar.")
    items = _items(folder, sources, pages)
    _register(folder, items)
    result = _index(folder, items)
    result["locator_only"] = mark_locators(folder, pages)
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("--pages", default="pages")
    args = cli.parse_args()
    target = args.folder.resolve()
    summary = recover(target, pages=args.pages)
    print(json.dumps(summary), flush=True)
    (target.parent / "recovery-stats.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
