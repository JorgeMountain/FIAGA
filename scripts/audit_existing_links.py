"""Auditoría agregada de enlaces. Solo lectura de una generación quiescente.

python -m scripts.audit_existing_links --corpus <directorio>
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from itertools import groupby
from pathlib import Path

from pqrs_claro import document_links, sap_index
from pqrs_claro.corpus_vectors import _stamp
from pqrs_claro.dossier_links import LINK_TABLE

LIMIT = 32  # document_links._read_links pide 33 filas para detectar este límite.
KINDS = {"act", "contract", "code", "course", "secop", "message"}


def _snapshot(files):
    stats = []
    for path in files:
        for suffix in ("-wal", "-journal"):
            journal = path.with_name(path.name + suffix)
            if journal.exists() and journal.stat().st_size:
                raise ValueError("Hay cambios pendientes. Use una copia quiescente del corpus.")
        info = path.stat()
        stats.append((info.st_ino, info.st_size, info.st_mtime_ns))
    return stats


def _totals(db, query, *names):
    return dict(zip(names, db.execute(query).fetchone(), strict=True))


def _topology(db):
    result = {
        "dossiers": _totals(db, """
            SELECT count(*), count(*) FILTER (WHERE n >= 2) FROM (
                SELECT dossier_id, count(DISTINCT doc_id) AS n
                FROM dossiers LEFT JOIN document_dossiers USING(dossier_id) GROUP BY dossier_id)
            """, "total", "multiple_documents"),
        "sap": _totals(db, """
            SELECT (SELECT count(*) FROM sap.links), count(*), count(DISTINCT doc),
                   count(*) FILTER (WHERE lane='tabular'),
                   count(*) FILTER (WHERE lane='documental'),
                   count(*) FILTER (WHERE review=1),
                   (SELECT count(*) FROM sap.links l LEFT JOIN sap.evidence e ON l.evidence=e.id
                    WHERE e.id IS NULL)
            FROM sap.evidence
            """, "links", "evidence", "documents", "tabular", "documental", "review", "orphans"),
    }
    for table, doc in ((LINK_TABLE, "doc_id"), ("literal.links", "doc")):
        result[table] = _totals(db, f"""
            SELECT coalesce(sum(n),0), count(*), count(*) FILTER (WHERE n >= 2),
                   count(*) FILTER (WHERE kinds >= 2)
            FROM (SELECT count(*) n, count(DISTINCT kind) kinds FROM {table} GROUP BY {doc})
            """, "rows", "documents", "multiple_references", "multiple_kinds")
    return result


def _roles(db):
    # Atribución solo a nivel de documento. No se infiere una equivalencia de identificadores.
    rows = db.execute(f"""
        SELECT doc_id,role_in_dossier FROM document_dossiers
        UNION ALL
        SELECT w.doc_id,w.role FROM {LINK_TABLE} w JOIN documents d USING(doc_id)
        WHERE w.sha256=d.sha256 AND w.trusted=1
    """)
    roles = defaultdict(set)
    for doc, role in rows:
        if role and role != "soporte":
            roles[doc].add(role)
    return {doc: next(iter(r)) for doc, r in roles.items() if len(r) == 1}


def _partition(counter, field, values):
    """Simular una consulta por cada valor conocido conservando todos los desconocidos."""
    cohorts = Counter(values)
    missing = cohorts.pop(None, 0)
    fits = sum(1 <= n + missing <= LIMIT for n in cohorts.values())
    counter[field + "_present"] += len(values) - missing
    counter[field + "_groups"] += len(cohorts)
    counter[field + "_groups_within_limit"] += fits
    counter[field + "_hubs_with_any_group_within_limit"] += bool(fits)


def _hubs(db):
    roles = _roles(db)
    stats = defaultdict(Counter)
    by_kind = {}
    for kind, rows, refs in db.execute("""
        SELECT kind,count(*),count(DISTINCT ref) FROM literal.links GROUP BY kind
    """):
        if kind not in KINDS:
            raise ValueError("Tipo de referencia no previsto en la auditoría.")
        by_kind[kind] = {"rows": rows, "references": refs}
    rows = db.execute("""
        WITH hubs AS (
            SELECT kind,ref FROM literal.links GROUP BY kind,ref HAVING count(*) > ?
        )
        SELECT l.kind,l.ref,l.doc,d.year,d.doc_date,
               d.sha256=l.sha AND d.is_latest=1 AND d.catalog_validity!='superseded'
               AND d.case_id IS NULL AND d.lane='documental' AS current_doc
        FROM hubs h JOIN literal.links l USING(kind,ref)
        LEFT JOIN documents d ON l.doc=d.doc_id ORDER BY l.kind,l.ref
    """, (LIMIT,))
    for (kind, _), group in groupby(rows, lambda r: r[:2]):
        items = list(group)
        active = [r for r in items if r[5]]
        counter = stats[kind]
        counter.update(hubs=1, rows=len(items), inactive=len(items) - len(active),
                       dated=sum(bool(r[4]) for r in active))
        _partition(counter, "year", [r[3] for r in active])
        _partition(counter, "role", [roles.get(r[2]) for r in active])
    totals = Counter()
    for counts in stats.values():
        totals.update(counts)
    return {"limit": LIMIT, "references": by_kind, "hubs": dict(stats), "totals": totals}


def audit(folder: Path) -> dict:
    """No crear bases auxiliares, WAL, archivos de salida ni identificadores en el informe."""
    folder = folder.resolve(strict=True)
    files = [folder / name for name in (
        "corpus_master.sqlite", document_links.FILENAME, sap_index.FILENAME,
    )]
    before = _snapshot(files)
    stamp = _stamp(folder)
    # immutable no lee un WAL y presupone datos inmóviles. Se comprueba antes y después.
    master, links, sap = [path.as_uri() + "?mode=ro&immutable=1" for path in files]
    with closing(sqlite3.connect(master, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("ATTACH DATABASE ? AS literal", (links,))
        db.execute("ATTACH DATABASE ? AS sap", (sap,))
        if (db.execute("SELECT version, stamp FROM literal.meta").fetchall()
                != [(document_links.VERSION, stamp)]
                or db.execute("SELECT version, generation FROM sap.meta").fetchall()
                != [(sap_index.VERSION, stamp)]):
            raise ValueError("Índices incompatibles con la generación del corpus.")
        result = _topology(db)
        result["document_links"] = result.pop("literal.links") | _hubs(db)
    if before != _snapshot(files) or stamp != _stamp(folder):
        raise ValueError("Cambió la generación durante la auditoría.")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(audit(args.corpus), indent=2, sort_keys=True))
    except (sqlite3.Error, OSError, ValueError) as exc:
        parser.error(str(exc) if isinstance(exc, ValueError)
                     else "No se pudieron leer los índices requeridos.")


if __name__ == "__main__":
    main()
