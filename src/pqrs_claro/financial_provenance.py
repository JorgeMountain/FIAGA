"""Procedencia de extractos parciales, compartida por el buscador y sus índices.

El registro vincula las dos huellas con la ubicación del original y la ingesta
que la verificó. Las etiquetas descriptivas de un documento no otorgan acceso.
"""

from __future__ import annotations

import sqlite3

COLLECTION = "archivo-z-general"

# Adaptador de solo lectura para catálogos anteriores al registro de procedencia.
# Este conjunto es histórico y cerrado. Nunca añadir aquí las nuevas ingestas.
_LEGACY = """CASE WHEN json_valid(l.source_tags_json) THEN
    json_extract(l.source_tags_json,'$.pilot') IN
    ('wave3_financial','expedientes_3b','archivo_4','archivo_5','archivo_5_tablas') END"""


def _has_registry(db: sqlite3.Connection, schema: str) -> bool:
    return bool(
        db.execute(
            f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name='financial_origins'"
        ).fetchone()
    )


def verified_pair(db: sqlite3.Connection, *, attached: bool = False) -> str:
    """Para financial_extracts f, original o y derivado d. Vincular COLLECTION al parámetro."""
    schema = "m" if attached else "main"
    # El + unario evita que SQLite recorra toda la colección por cada pareja.
    # Se necesita en ambos lados de la igualdad para buscar los alias por doc_id.
    if _has_registry(db, schema):
        # Si ya existe el registro, una ausencia o discordancia deniega el acceso.
        # Ni siquiera una etiqueta histórica permite eludir la comprobación.
        verified = f"""o.lane='excluded' AND o.extract_status='excluded_pii'
            AND d.extract_status='ready' AND dl.sensitivity_override='contractual_general'
            AND EXISTS (
                SELECT 1 FROM {schema}.financial_origins v
                JOIN {schema}.ingest_runs r ON r.run_id=v.run_id
                JOIN {schema}.ingest_runs e ON e.run_id=v.extract_run_id
                JOIN {schema}.storage_roots s ON s.root_id=r.root_id AND s.is_readonly=1
                JOIN {schema}.storage_roots t ON t.root_id=e.root_id AND t.is_readonly=1
                WHERE v.source_id=f.source_id AND v.source_sha=f.source_sha
                AND v.doc_id=f.doc_id AND v.extract_sha=f.extract_sha
                AND v.loc_id=l.loc_id AND v.run_id=l.last_seen_run_id
                AND v.extract_run_id=dl.last_seen_run_id
                AND r.root_id=l.root_id AND r.status='completed' AND r.errors_count=0
                AND e.root_id=dl.root_id AND e.status='completed' AND e.errors_count=0
            )"""
    else:
        verified = _LEGACY
    return f"""o.sha256=f.source_sha AND o.sensitivity='restricted_pii'
        AND o.is_latest=1 AND o.case_id IS NULL AND o.catalog_validity!='superseded'
        AND d.sha256=f.extract_sha AND d.needs_review=1 AND d.doc_family='financial_extract'
        AND d.is_latest=1 AND d.case_id IS NULL AND d.sensitivity='contractual_general'
        AND d.catalog_validity!='superseded'
        AND EXISTS (
            SELECT 1 FROM {schema}.document_locations l
            JOIN {schema}.document_locations dl ON dl.doc_id=d.doc_id
            WHERE l.doc_id=o.doc_id AND l.is_active=1 AND +l.collection_id=?
            AND dl.is_active=1 AND +dl.collection_id=+l.collection_id
            AND {verified}
        )"""


def record_origins(db: sqlite3.Connection, receipts: list[tuple], extract_run: str) -> None:
    """Se ejecuta solo al incorporar un lote en la copia de preparación."""
    if not _has_registry(db, "main"):
        db.execute("""
            CREATE TABLE financial_origins(
                source_id TEXT PRIMARY KEY REFERENCES documents(doc_id),
                source_sha TEXT NOT NULL,
                doc_id TEXT NOT NULL REFERENCES documents(doc_id),
                extract_sha TEXT NOT NULL,
                loc_id TEXT NOT NULL REFERENCES document_locations(loc_id),
                run_id TEXT NOT NULL REFERENCES ingest_runs(run_id),
                extract_run_id TEXT NOT NULL REFERENCES ingest_runs(run_id)
            ) WITHOUT ROWID
        """)
        # Congelar únicamente los asientos heredados autorizados antes del lote.
        # Un alias desactivado o un piloto desconocido no recibe constancia.
        db.execute(
            f"""INSERT INTO financial_origins
                SELECT f.source_id,f.source_sha,f.doc_id,f.extract_sha,min(l.loc_id),
                       l.last_seen_run_id,dl.last_seen_run_id
                FROM financial_extracts f
                JOIN documents o ON o.doc_id=f.source_id AND o.sha256=f.source_sha
                JOIN documents d ON d.doc_id=f.doc_id AND d.sha256=f.extract_sha
                JOIN document_locations l ON l.doc_id=o.doc_id
                JOIN document_locations dl ON dl.doc_id=d.doc_id
                WHERE o.sensitivity='restricted_pii' AND o.case_id IS NULL
                AND o.is_latest=1 AND o.catalog_validity!='superseded'
                AND d.doc_family='financial_extract' AND d.needs_review=1
                AND l.is_active=1 AND +l.collection_id=? AND l.last_seen_run_id IS NOT NULL
                AND dl.is_active=1 AND +dl.collection_id=+l.collection_id
                AND dl.last_seen_run_id IS NOT NULL
                AND {_LEGACY}
                GROUP BY f.source_id""",
            (COLLECTION,),
        )
    db.executemany(
        "INSERT OR REPLACE INTO financial_origins VALUES(?,?,?,?,?,?,?)",
        ((*receipt, extract_run) for receipt in receipts),
    )
