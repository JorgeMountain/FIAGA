"""Catálogo maestro extensible del corpus unificado de FIAGA (Fase 1).

Almacena inventario multi-origen deduplicado por SHA-256 en SQLite (WAL),
separando identidad de contenido (`documents`) de procedencias/permisos
(`document_locations`), expedientes (`dossiers`), entidades (`document_entities`)
y registros externos (`external_records`), con bloqueo estricto fail-closed de PII
y soporte nativo para fuentes futuras (carpetas locales, bibliotecas y API OTRS).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from .corpus_entities import (
    ExtractedDossier,
    ExtractedEntity,
    classify_document,
    extract_entities_and_dossiers,
    infer_unit,
    infer_year,
    most_restrictive_sensitivity,
    normalize_ext,
    normalize_sensitivity,
)

SCHEMA_VERSION = "1.0.0"
CATALOG_BUILDER_VERSION = "corpus_master_v1.0"

ALLOWED_CONNECTOR_TYPES = frozenset(
    {
        "espejo_z_pg",
        "piloto_sqlite",
        "local_folder",
        "biblioteca_sqlite",
        "onbase_export",
        "secop_export",
        "otrs_api",
    }
)

_RE_SHA256 = re.compile(r"^[0-9a-f]{64}$")

DEFAULT_COLLECTIONS: dict[str, tuple[str, str, str, str]] = {
    "normativa-z-p1": (
        "Normativa institucional y legal (Espejo Z: P1)",
        "normative",
        "public_norm",
        "Bloque P1 de normativa del espejo de la Unidad Z.",
    ),
    "oficios-pqrs-z-p2": (
        "Oficios y PQRS (Espejo Z: P2)",
        "documental",
        "institutional_general",
        "Bloque P2 de oficios, respuestas y comunicaciones en Z.",
    ),
    "actas-z-p3": (
        "Actas y archivo institucional (Espejo Z: P3)",
        "documental",
        "institutional_general",
        "Bloque P3 de actas y archivo en Z.",
    ),
    "archivo-z-general": (
        "Archivo administrativo general (Espejo Z)",
        "documental",
        "contractual_general",
        "Subconjuntos seleccionados de Z fuera de P1-P3.",
    ),
    "onbase-ingenieria": (
        "OnBase · Gestión contractual Ingeniería",
        "documental",
        "contractual_general",
        "Documentos y soportes de pedidos extraídos de OnBase.",
    ),
    "secop-ingenieria": (
        "SECOP · Contratación pública",
        "documental",
        "contractual_general",
        "Documentos, anexos y metadatos de SECOP.",
    ),
    "dependencias-ascon": (
        "Dependencias · ASCON 2023-2026",
        "documental",
        "contractual_general",
        "Proyectos y contratos de Asesoría y Consultoría (ASCON).",
    ),
    "dependencias-ceset-asesoria": (
        "Dependencias · CESET Asesoría y Consultoría",
        "documental",
        "contractual_general",
        "SharePoint CESET186 Asesoría y Consultoría.",
    ),
    "dependencias-ceset-ec": (
        "Dependencias · CESET Educación Continua",
        "documental",
        "contractual_general",
        "SharePoint CESET186 Educación Continua.",
    ),
    "dependencias-gestion-ealv": (
        "Dependencias · Gestión EALV",
        "documental",
        "contractual_general",
        "SharePoint GESTION EALV.",
    ),
    "dependencias-buppe": (
        "Dependencias · BUPPE",
        "documental",
        "contractual_general",
        "Convocatorias y proyectos BUPPE.",
    ),
    "dependencias-viaticos": (
        "Dependencias · Viáticos y legalizaciones",
        "documental",
        "contractual_general",
        "Soportes y controles de viáticos y legalizaciones.",
    ),
    "dependencias-apoyo-varios": (
        "Dependencias · Apoyo y otros soportes",
        "documental",
        "contractual_general",
        "Soportes de Apoyo Bienes y Servicios, CEDER y PQRS varios.",
    ),
    "z-faltantes-contractual": (
        "Z: faltantes contractuales",
        "documental",
        "contractual_general",
        "Archivos contractuales de Z no presentes en el espejo inicial.",
    ),
    "matrices-y-controles": (
        "Matrices, controles y guías PQRS",
        "tabular",
        "control_matrix",
        "Matrices consolidadas, controles internos y guías de revisión.",
    ),
    "restringido-pii": (
        "Aislado · Datos personales y PII",
        "excluded",
        "restricted_pii",
        "Documentos con datos personales o financieros excluidos del índice abierto.",
    ),
    "otrs-pqrs": (
        "OTRS · Historial y tickets PQRS",
        "documental",
        "case_private",
        "Tickets, artículos y adjuntos sincronizados desde la API de OTRS.",
    ),
}

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS corpus_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS storage_roots (
    root_id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    connector_type TEXT NOT NULL,
    base_path TEXT NOT NULL,
    is_readonly INTEGER NOT NULL DEFAULT 1,
    last_scan_at TEXT,
    sync_cursor TEXT,
    config_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS ingest_runs (
    run_id TEXT PRIMARY KEY,
    root_id TEXT NOT NULL REFERENCES storage_roots(root_id),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    files_seen INTEGER NOT NULL DEFAULT 0,
    docs_new INTEGER NOT NULL DEFAULT 0,
    docs_dedup INTEGER NOT NULL DEFAULT 0,
    locations_upserted INTEGER NOT NULL DEFAULT 0,
    locations_deactivated INTEGER NOT NULL DEFAULT 0,
    pii_excluded INTEGER NOT NULL DEFAULT 0,
    pii_promoted INTEGER NOT NULL DEFAULT 0,
    errors_count INTEGER NOT NULL DEFAULT 0,
    sync_cursor_before TEXT,
    sync_cursor_after TEXT,
    summary_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS collections (
    collection_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    domain_lane TEXT NOT NULL,
    default_sensitivity TEXT NOT NULL,
    enabled_by_default INTEGER NOT NULL DEFAULT 1,
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS documents (
    doc_id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    bytes INTEGER NOT NULL CHECK(bytes >= 0),
    ext TEXT NOT NULL,
    page_count INTEGER,
    doc_family TEXT NOT NULL,
    lane TEXT NOT NULL,
    title TEXT NOT NULL,
    unit_or_issuer TEXT,
    doc_date TEXT,
    year INTEGER,
    sensitivity TEXT NOT NULL,
    catalog_validity TEXT NOT NULL DEFAULT 'unknown',
    is_latest INTEGER NOT NULL DEFAULT 1,
    case_id TEXT,
    extract_status TEXT NOT NULL,
    text_origin TEXT,
    ocr_quality_tier TEXT,
    needs_review INTEGER NOT NULL DEFAULT 0,
    extractor_version TEXT,
    extracted_at TEXT,
    error_code TEXT,
    inline_text TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_locations (
    loc_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    root_id TEXT NOT NULL REFERENCES storage_roots(root_id),
    collection_id TEXT NOT NULL REFERENCES collections(collection_id),
    logical_path TEXT NOT NULL,
    storage_path TEXT,
    original_filename TEXT NOT NULL,
    external_id TEXT,
    source_tags_json TEXT NOT NULL DEFAULT '{}',
    sensitivity_override TEXT NOT NULL,
    source_updated_at TEXT,
    first_seen_run_id TEXT REFERENCES ingest_runs(run_id),
    last_seen_run_id TEXT REFERENCES ingest_runs(run_id),
    is_active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(root_id, logical_path)
);

CREATE TABLE IF NOT EXISTS dossiers (
    dossier_id TEXT PRIMARY KEY,
    dossier_type TEXT NOT NULL,
    dossier_key TEXT NOT NULL,
    title TEXT NOT NULL,
    year INTEGER,
    unit TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(dossier_type, dossier_key)
);

CREATE TABLE IF NOT EXISTS document_dossiers (
    dossier_id TEXT NOT NULL REFERENCES dossiers(dossier_id),
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    role_in_dossier TEXT NOT NULL DEFAULT 'soporte',
    PRIMARY KEY (dossier_id, doc_id, role_in_dossier)
);

CREATE TABLE IF NOT EXISTS document_entities (
    doc_id TEXT NOT NULL REFERENCES documents(doc_id),
    entity_type TEXT NOT NULL,
    entity_value_norm TEXT NOT NULL,
    raw_value TEXT NOT NULL,
    evidence_source TEXT NOT NULL DEFAULT 'path',
    PRIMARY KEY (doc_id, entity_type, entity_value_norm)
);

CREATE TABLE IF NOT EXISTS external_records (
    record_id TEXT PRIMARY KEY,
    source_system TEXT NOT NULL,
    external_key TEXT NOT NULL,
    sha256 TEXT,
    linked_doc_id TEXT REFERENCES documents(doc_id),
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(source_system, external_key)
);

CREATE INDEX IF NOT EXISTS idx_documents_lane_status ON documents(lane, extract_status);
CREATE INDEX IF NOT EXISTS idx_documents_sensitivity ON documents(sensitivity);
CREATE INDEX IF NOT EXISTS idx_documents_family_year ON documents(doc_family, year);
CREATE INDEX IF NOT EXISTS idx_documents_ext ON documents(ext);
CREATE INDEX IF NOT EXISTS idx_locations_doc_id ON document_locations(doc_id);
CREATE INDEX IF NOT EXISTS idx_locations_collection ON document_locations(collection_id, is_active);
CREATE INDEX IF NOT EXISTS idx_locations_root_active ON document_locations(root_id, is_active);
CREATE INDEX IF NOT EXISTS idx_locations_external ON document_locations(external_id);
CREATE INDEX IF NOT EXISTS idx_entities_lookup ON document_entities(entity_type, entity_value_norm);
CREATE INDEX IF NOT EXISTS idx_doc_dossiers_doc ON document_dossiers(doc_id);
CREATE INDEX IF NOT EXISTS idx_dossiers_type_key ON dossiers(dossier_type, dossier_key);
CREATE INDEX IF NOT EXISTS idx_external_sha ON external_records(sha256);
CREATE INDEX IF NOT EXISTS idx_external_doc ON external_records(linked_doc_id);
"""


class CorpusVerificationError(RuntimeError):
    """Error al auditar invariantes de integridad o privacidad en corpus_master."""


@dataclass(frozen=True)
class SourceRecord:
    """Contrato uniforme producido por cualquier conector hacia corpus_master."""

    sha256: str
    bytes: int
    ext: str
    logical_path: str
    original_filename: str
    collection_id: str
    storage_path: str | None = None
    title: str | None = None
    sensitivity: str | None = None
    lane_hint: str | None = None
    doc_family_hint: str | None = None
    unit_or_issuer: str | None = None
    doc_date: str | None = None
    year: int | None = None
    catalog_validity: str = "unknown"
    is_latest: bool = True
    case_id: str | None = None
    external_id: str | None = None
    reference: str | None = None
    role_hint: str | None = None
    source_tags: dict = field(default_factory=dict)
    source_updated_at: str | None = None
    inline_text: str | None = None
    extra_entities: tuple[ExtractedEntity, ...] = ()
    extra_dossiers: tuple[ExtractedDossier, ...] = ()


@dataclass(frozen=True)
class ExternalRecord:
    """Registro de metadatos externos (OnBase, SECOP, OTRS) vinculable por SHA-256."""

    source_system: str
    external_key: str
    payload: dict
    sha256: str | None = None
    extra_entities: tuple[ExtractedEntity, ...] = ()
    extra_dossiers: tuple[ExtractedDossier, ...] = ()


def utc_now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def stable_id(prefix: str, *parts: str) -> str:
    joined = "|".join(parts)
    digest = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:20]
    return f"{prefix}_{digest}"


def doc_id_from_sha256(sha256: str) -> str:
    return f"doc_{sha256[:24]}"


def open_corpus_master(db_path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    path = Path(db_path)
    if readonly:
        uri = f"file:{path.resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    return conn


def init_corpus_master(db_path: Path) -> sqlite3.Connection:
    conn = open_corpus_master(db_path, readonly=False)
    conn.executescript(SCHEMA_DDL)
    now = utc_now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO corpus_meta (key, value) VALUES ('schema_version', ?)",
        (SCHEMA_VERSION,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO corpus_meta (key, value) VALUES ('builder_version', ?)",
        (CATALOG_BUILDER_VERSION,),
    )
    conn.execute(
        "INSERT OR IGNORE INTO corpus_meta (key, value) VALUES ('created_at', ?)",
        (now,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO corpus_meta (key, value) VALUES ('updated_at', ?)",
        (now,),
    )
    for col_id, (title, domain_lane, default_sens, desc) in DEFAULT_COLLECTIONS.items():
        enabled = 0 if default_sens == "restricted_pii" else 1
        conn.execute(
            """
            INSERT OR IGNORE INTO collections
                (collection_id, title, domain_lane, default_sensitivity,
                 enabled_by_default, description)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (col_id, title, domain_lane, default_sens, enabled, desc),
        )
    conn.commit()
    return conn


class CorpusCatalog:
    """Operaciones transaccionales e incrementales sobre corpus_master.sqlite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.conn = init_corpus_master(self.db_path)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> CorpusCatalog:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def register_root(
        self,
        *,
        root_id: str,
        label: str,
        connector_type: str,
        base_path: str,
        is_readonly: bool = True,
        config: dict | None = None,
    ) -> None:
        if connector_type not in ALLOWED_CONNECTOR_TYPES:
            raise ValueError(f"Tipo de conector no admitido: {connector_type}")
        self.conn.execute(
            """
            INSERT INTO storage_roots
                (root_id, label, connector_type, base_path, is_readonly, config_json)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(root_id) DO UPDATE SET
                label = excluded.label,
                connector_type = excluded.connector_type,
                base_path = excluded.base_path,
                is_readonly = excluded.is_readonly,
                config_json = excluded.config_json
            """,
            (
                root_id,
                label,
                connector_type,
                base_path,
                1 if is_readonly else 0,
                json.dumps(config or {}, ensure_ascii=False, sort_keys=True),
            ),
        )
        self.conn.commit()

    def ensure_collection(
        self,
        collection_id: str,
        *,
        title: str | None = None,
        domain_lane: str = "documental",
        default_sensitivity: str = "institutional_general",
        description: str = "",
    ) -> None:
        norm_sens = normalize_sensitivity(default_sensitivity)
        enabled = 0 if norm_sens == "restricted_pii" else 1
        self.conn.execute(
            """
            INSERT OR IGNORE INTO collections
                (collection_id, title, domain_lane, default_sensitivity,
                 enabled_by_default, description)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                collection_id,
                title or collection_id,
                domain_lane,
                norm_sens,
                enabled,
                description,
            ),
        )

    def get_sync_cursor(self, root_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT sync_cursor FROM storage_roots WHERE root_id = ?",
            (root_id,),
        ).fetchone()
        return row["sync_cursor"] if row else None

    def start_ingest_run(self, root_id: str, *, sync_cursor_before: str | None = None) -> str:
        started = utc_now_iso()
        cursor_before = (
            sync_cursor_before if sync_cursor_before is not None else self.get_sync_cursor(root_id)
        )
        run_id = f"run_{uuid4().hex[:20]}"
        self.conn.execute(
            """
            INSERT INTO ingest_runs
                (run_id, root_id, started_at, status, sync_cursor_before)
            VALUES (?, ?, ?, 'running', ?)
            """,
            (run_id, root_id, started, cursor_before),
        )
        self.conn.commit()
        return run_id

    def finish_ingest_run(
        self,
        run_id: str,
        root_id: str,
        stats: dict,
        *,
        status: str = "completed",
        sync_cursor_after: str | None = None,
    ) -> None:
        finished = utc_now_iso()
        self.conn.execute(
            """
            UPDATE ingest_runs
            SET finished_at = ?,
                status = ?,
                files_seen = ?,
                docs_new = ?,
                docs_dedup = ?,
                locations_upserted = ?,
                locations_deactivated = ?,
                pii_excluded = ?,
                pii_promoted = ?,
                errors_count = ?,
                sync_cursor_after = ?,
                summary_json = ?
            WHERE run_id = ?
            """,
            (
                finished,
                status,
                int(stats.get("files_seen", 0)),
                int(stats.get("docs_new", 0)),
                int(stats.get("docs_dedup", 0)),
                int(stats.get("locations_upserted", 0)),
                int(stats.get("locations_deactivated", 0)),
                int(stats.get("pii_excluded", 0)),
                int(stats.get("pii_promoted", 0)),
                int(stats.get("errors_count", 0)),
                sync_cursor_after,
                json.dumps(stats, ensure_ascii=False, sort_keys=True),
                run_id,
            ),
        )
        if status == "completed":
            if sync_cursor_after is not None:
                self.conn.execute(
                    """
                    UPDATE storage_roots
                    SET last_scan_at = ?, sync_cursor = ?
                    WHERE root_id = ?
                    """,
                    (finished, sync_cursor_after, root_id),
                )
            else:
                self.conn.execute(
                    "UPDATE storage_roots SET last_scan_at = ? WHERE root_id = ?",
                    (finished, root_id),
                )
        self.conn.execute(
            "INSERT OR REPLACE INTO corpus_meta (key, value) VALUES ('updated_at', ?)",
            (finished,),
        )
        self.conn.commit()

    def upsert_records(
        self,
        *,
        root_id: str,
        run_id: str,
        records: Iterable[SourceRecord],
        deactivate_missing: bool = False,
        commit_every: int = 2000,
    ) -> dict:
        """Inserta o actualiza registros deduplicando por SHA-256 con PII fail-closed."""
        now = utc_now_iso()
        stats = {
            "files_seen": 0,
            "docs_new": 0,
            "docs_dedup": 0,
            "locations_upserted": 0,
            "locations_deactivated": 0,
            "pii_excluded": 0,
            "pii_promoted": 0,
            "errors_count": 0,
        }
        cur = self.conn.cursor()

        # Precarga colecciones y documentos existentes en memoria (liviano y rápido).
        known_collections = {
            row[0] for row in cur.execute("SELECT collection_id FROM collections")
        }
        existing_docs: dict[str, tuple[str, str, str, str, int]] = {
            row[0]: (row[1], row[2], row[3], row[4], int(row[5]))
            for row in cur.execute(
                "SELECT sha256, doc_id, sensitivity, lane, extract_status, is_latest FROM documents"
            )
        }
        batch_latest_by_sha: dict[str, bool] = {}
        known_dossiers: dict[tuple[str, str], str] = {
            (row[0], row[1]): row[2]
            for row in cur.execute("SELECT dossier_type, dossier_key, dossier_id FROM dossiers")
        }

        had_promoted_pii = False
        batch = 0
        for rec in records:
            stats["files_seen"] += 1
            sha = (rec.sha256 or "").strip().lower()
            if not _RE_SHA256.match(sha):
                stats["errors_count"] += 1
                continue

            col_id = (rec.collection_id or "archivo-z-general").strip()
            if col_id not in known_collections:
                self.ensure_collection(
                    col_id,
                    default_sensitivity=rec.sensitivity or "institutional_general",
                )
                known_collections.add(col_id)

            norm_ext = normalize_ext(rec.ext, rec.original_filename)
            norm_logical = rec.logical_path.replace("\\", "/").strip()
            norm_storage = (
                rec.storage_path.replace("\\", "/").strip() if rec.storage_path else None
            )

            cls = classify_document(
                ext=norm_ext,
                size_bytes=rec.bytes,
                logical_path=norm_logical,
                filename=rec.original_filename,
                sensitivity=rec.sensitivity,
                collection_id=col_id,
                lane_hint=rec.lane_hint,
                doc_family_hint=rec.doc_family_hint,
                is_inline_text=rec.inline_text is not None,
            )

            if cls.sensitivity == "restricted_pii":
                stats["pii_excluded"] += 1

            doc_id = doc_id_from_sha256(sha)
            resolved_title = (rec.title or Path(rec.original_filename).stem or norm_logical)[:400]
            resolved_unit = infer_unit(norm_logical, rec.unit_or_issuer)
            resolved_year = rec.year or infer_year(f"{norm_logical} {rec.original_filename}")

            prev = existing_docs.get(sha)
            promoted_pii = False
            rec_latest = bool(rec.is_latest)
            batch_latest_by_sha[sha] = batch_latest_by_sha.get(sha, False) or rec_latest
            effective_latest = 1 if batch_latest_by_sha[sha] else 0
            if prev is None:
                cur.execute(
                    """
                    INSERT INTO documents (
                        doc_id, sha256, bytes, ext, doc_family, lane, title,
                        unit_or_issuer, doc_date, year, sensitivity,
                        catalog_validity, is_latest, case_id, extract_status,
                        inline_text, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        sha,
                        max(0, int(rec.bytes)),
                        norm_ext,
                        cls.doc_family,
                        cls.lane,
                        resolved_title,
                        resolved_unit,
                        rec.doc_date,
                        resolved_year,
                        cls.sensitivity,
                        rec.catalog_validity or "unknown",
                        effective_latest,
                        rec.case_id,
                        cls.extract_status,
                        rec.inline_text if cls.sensitivity != "restricted_pii" else None,
                        now,
                        now,
                    ),
                )
                existing_docs[sha] = (
                    doc_id, cls.sensitivity, cls.lane, cls.extract_status, effective_latest
                )
                stats["docs_new"] += 1
            else:
                doc_id, prev_sens, prev_lane, prev_status, prev_latest = prev
                stats["docs_dedup"] += 1
                merged_sens = most_restrictive_sensitivity(prev_sens, cls.sensitivity)
                new_lane = prev_lane
                new_status = prev_status
                promoted_pii = False
                if merged_sens == "restricted_pii" and prev_sens != "restricted_pii":
                    new_lane = "excluded"
                    new_status = "excluded_pii"
                    promoted_pii = True
                    had_promoted_pii = True
                    stats["pii_promoted"] += 1
                elif merged_sens != "restricted_pii":
                    # Si el documento existía sin carril normativo y llega clasificado como norma,
                    # promueve al carril normativo sin alterar documentos excluidos.
                    if cls.lane == "normative" and prev_lane == "documental":
                        new_lane = "normative"

                if (
                    merged_sens != prev_sens
                    or new_lane != prev_lane
                    or new_status != prev_status
                    or effective_latest != prev_latest
                    or promoted_pii
                ):
                    cur.execute(
                        """
                        UPDATE documents
                        SET sensitivity = ?,
                            lane = ?,
                            extract_status = ?,
                            is_latest = ?,
                            doc_family = CASE WHEN ? = 'restricted_pii'
                                              THEN 'restricted_pii' ELSE doc_family END,
                            inline_text = CASE WHEN ? = 'restricted_pii'
                                               THEN NULL ELSE inline_text END,
                            updated_at = ?
                        WHERE doc_id = ?
                        """,
                        (
                            merged_sens,
                            new_lane,
                            new_status,
                            effective_latest,
                            merged_sens,
                            merged_sens,
                            now,
                            doc_id,
                        ),
                    )
                    existing_docs[sha] = (
                        doc_id, merged_sens, new_lane, new_status, effective_latest
                    )

            loc_id = stable_id("loc", root_id, norm_logical)
            cur.execute(
                """
                INSERT INTO document_locations (
                    loc_id, doc_id, root_id, collection_id, logical_path,
                    storage_path, original_filename, external_id, source_tags_json,
                    sensitivity_override, source_updated_at, first_seen_run_id,
                    last_seen_run_id, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(root_id, logical_path) DO UPDATE SET
                    doc_id = excluded.doc_id,
                    collection_id = excluded.collection_id,
                    storage_path = COALESCE(excluded.storage_path, document_locations.storage_path),
                    original_filename = excluded.original_filename,
                    external_id = COALESCE(excluded.external_id, document_locations.external_id),
                    source_tags_json = excluded.source_tags_json,
                    sensitivity_override = excluded.sensitivity_override,
                    source_updated_at = COALESCE(
                        excluded.source_updated_at, document_locations.source_updated_at
                    ),
                    last_seen_run_id = excluded.last_seen_run_id,
                    is_active = 1
                """,
                (
                    loc_id,
                    doc_id,
                    root_id,
                    col_id,
                    norm_logical,
                    norm_storage,
                    rec.original_filename,
                    rec.external_id,
                    json.dumps(rec.source_tags or {}, ensure_ascii=False, sort_keys=True),
                    cls.sensitivity,
                    rec.source_updated_at,
                    run_id,
                    run_id,
                ),
            )
            stats["locations_upserted"] += 1

            # Entidades y dossiers solo para documentos fuera de PII (cero fuga en índices).
            if existing_docs[sha][1] != "restricted_pii":
                entities, dossiers = extract_entities_and_dossiers(
                    logical_path=norm_logical,
                    filename=rec.original_filename,
                    title=rec.title,
                    reference=rec.reference,
                    unit=resolved_unit,
                    role_hint=rec.role_hint,
                )
                all_entities = list(entities) + list(rec.extra_entities)
                all_dossiers = list(dossiers) + list(rec.extra_dossiers)
                self._attach_entities_and_dossiers(
                    cur, doc_id, all_entities, all_dossiers, known_dossiers
                )
            elif promoted_pii:
                # Si un documento fue promovido a PII por alias, purga entidades/dossiers previos.
                cur.execute("DELETE FROM document_entities WHERE doc_id = ?", (doc_id,))
                cur.execute("DELETE FROM document_dossiers WHERE doc_id = ?", (doc_id,))

            batch += 1
            if batch >= commit_every:
                self.conn.commit()
                batch = 0

        if had_promoted_pii:
            cur.execute(
                """
                DELETE FROM dossiers
                WHERE dossier_id NOT IN (SELECT DISTINCT dossier_id FROM document_dossiers)
                """
            )

        if deactivate_missing:
            deactivated = cur.execute(
                """
                UPDATE document_locations
                SET is_active = 0
                WHERE root_id = ?
                  AND is_active = 1
                  AND (last_seen_run_id IS NULL OR last_seen_run_id != ?)
                """,
                (root_id, run_id),
            ).rowcount
            stats["locations_deactivated"] = max(0, int(deactivated))

        self.conn.commit()
        return stats

    def _attach_entities_and_dossiers(
        self,
        cur: sqlite3.Cursor,
        doc_id: str,
        entities: list[ExtractedEntity],
        dossiers: list[ExtractedDossier],
        known_dossiers: dict[tuple[str, str], str],
    ) -> None:
        for ent in entities:
            cur.execute(
                """
                INSERT OR IGNORE INTO document_entities
                    (doc_id, entity_type, entity_value_norm, raw_value, evidence_source)
                VALUES (?, ?, ?, ?, ?)
                """,
                (doc_id, ent.entity_type, ent.value_norm, ent.raw_value, ent.evidence_source),
            )
        for dos in dossiers:
            key = (dos.dossier_type, dos.dossier_key)
            dossier_id = known_dossiers.get(key)
            if dossier_id is None:
                dossier_id = stable_id("dos", dos.dossier_type, dos.dossier_key)
                cur.execute(
                    """
                    INSERT INTO dossiers
                        (dossier_id, dossier_type, dossier_key, title, year, unit)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(dossier_type, dossier_key) DO UPDATE SET
                        title = CASE WHEN length(excluded.title) > length(dossiers.title)
                                     THEN excluded.title ELSE dossiers.title END,
                        year = COALESCE(dossiers.year, excluded.year),
                        unit = COALESCE(dossiers.unit, excluded.unit)
                    """,
                    (
                        dossier_id,
                        dos.dossier_type,
                        dos.dossier_key,
                        dos.title,
                        dos.year,
                        dos.unit,
                    ),
                )
                row = cur.execute(
                    "SELECT dossier_id FROM dossiers WHERE dossier_type = ? AND dossier_key = ?",
                    (dos.dossier_type, dos.dossier_key),
                ).fetchone()
                dossier_id = row[0]
                known_dossiers[key] = dossier_id
            cur.execute(
                """
                INSERT OR IGNORE INTO document_dossiers
                    (dossier_id, doc_id, role_in_dossier)
                VALUES (?, ?, ?)
                """,
                (dossier_id, doc_id, dos.role_in_dossier),
            )

    def upsert_external_records(
        self,
        records: Iterable[ExternalRecord],
        *,
        commit_every: int = 2000,
    ) -> dict:
        """Registra metadatos externos (OnBase, SECOP, OTRS) y los enlaza por SHA-256."""
        now = utc_now_iso()
        cur = self.conn.cursor()
        sha_to_doc: dict[str, tuple[str, str]] = {
            row[0]: (row[1], row[2])
            for row in cur.execute("SELECT sha256, doc_id, sensitivity FROM documents")
        }
        known_dossiers: dict[tuple[str, str], str] = {
            (row[0], row[1]): row[2]
            for row in cur.execute("SELECT dossier_type, dossier_key, dossier_id FROM dossiers")
        }
        stats = {"external_seen": 0, "external_linked": 0, "external_unlinked": 0}
        batch = 0
        for rec in records:
            stats["external_seen"] += 1
            sha = rec.sha256.strip().lower() if rec.sha256 else None
            if sha and not _RE_SHA256.match(sha):
                sha = None
            linked_doc_id = None
            linked_sens = None
            if sha and sha in sha_to_doc:
                linked_doc_id, linked_sens = sha_to_doc[sha]
                stats["external_linked"] += 1
            else:
                stats["external_unlinked"] += 1

            record_id = stable_id("ext", rec.source_system, rec.external_key)
            cur.execute(
                """
                INSERT INTO external_records
                    (record_id, source_system, external_key, sha256,
                     linked_doc_id, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_system, external_key) DO UPDATE SET
                    sha256 = COALESCE(excluded.sha256, external_records.sha256),
                    linked_doc_id = COALESCE(
                        excluded.linked_doc_id, external_records.linked_doc_id
                    ),
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (
                    record_id,
                    rec.source_system,
                    rec.external_key,
                    sha,
                    linked_doc_id,
                    json.dumps(rec.payload, ensure_ascii=False, sort_keys=True),
                    now,
                ),
            )
            if linked_doc_id and linked_sens != "restricted_pii":
                self._attach_entities_and_dossiers(
                    cur,
                    linked_doc_id,
                    list(rec.extra_entities),
                    list(rec.extra_dossiers),
                    known_dossiers,
                )
            batch += 1
            if batch >= commit_every:
                self.conn.commit()
                batch = 0
        self.conn.commit()
        return stats


def verify_corpus_master(db_path: Path) -> dict:
    """Audita integridad SQLite, bloqueo estricto de PII y métricas completas del catálogo."""
    conn = open_corpus_master(db_path, readonly=True)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise CorpusVerificationError(f"PRAGMA integrity_check falló: {integrity}")

        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise CorpusVerificationError(f"Errores de clave foránea: {len(fk_errors)}")

        bad_sha = conn.execute(
            "SELECT COUNT(*) FROM documents WHERE length(sha256) != 64"
        ).fetchone()[0]
        if bad_sha:
            raise CorpusVerificationError(f"Documentos con SHA-256 inválido: {bad_sha}")

        pii_lane_leaks = conn.execute(
            """
            SELECT COUNT(*) FROM documents
            WHERE sensitivity = 'restricted_pii'
              AND (
                  lane != 'excluded'
                  OR extract_status != 'excluded_pii'
                  OR inline_text IS NOT NULL
              )
            """
        ).fetchone()[0]
        if pii_lane_leaks:
            raise CorpusVerificationError(
                f"Fuga crítica: {pii_lane_leaks} documentos PII fuera del carril 'excluded'."
            )

        pii_alias_leaks = conn.execute(
            """
            SELECT COUNT(*)
            FROM document_locations l
            JOIN documents d ON d.doc_id = l.doc_id
            WHERE l.is_active = 1
              AND l.sensitivity_override = 'restricted_pii'
              AND d.sensitivity != 'restricted_pii'
            """
        ).fetchone()[0]
        if pii_alias_leaks:
            raise CorpusVerificationError(
                f"Fuga crítica: {pii_alias_leaks} ubicaciones PII vinculadas a documentos no-PII."
            )

        pii_entity_leaks = conn.execute(
            """
            SELECT COUNT(*)
            FROM document_entities e
            JOIN documents d ON d.doc_id = e.doc_id
            WHERE d.sensitivity = 'restricted_pii'
            """
        ).fetchone()[0]
        if pii_entity_leaks:
            raise CorpusVerificationError(
                f"Fuga crítica: {pii_entity_leaks} entidades asociadas a documentos PII."
            )

        pii_dossier_leaks = conn.execute(
            """
            SELECT COUNT(*)
            FROM document_dossiers dd
            JOIN documents d ON d.doc_id = dd.doc_id
            WHERE d.sensitivity = 'restricted_pii'
            """
        ).fetchone()[0]
        if pii_dossier_leaks:
            raise CorpusVerificationError(
                f"Fuga crítica: {pii_dossier_leaks} vínculos de dossier asociados a documentos PII."
            )

        return summarize_corpus_master(conn)
    finally:
        conn.close()


def summarize_corpus_master(conn: sqlite3.Connection) -> dict:
    """Genera un resumen estructurado del estado actual de corpus_master.sqlite."""
    total_docs, total_bytes = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM documents"
    ).fetchone()
    total_locs, active_locs = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(is_active), 0) FROM document_locations"
    ).fetchone()
    total_dossiers = conn.execute("SELECT COUNT(*) FROM dossiers").fetchone()[0]
    total_entities = conn.execute("SELECT COUNT(*) FROM document_entities").fetchone()[0]
    total_external = conn.execute("SELECT COUNT(*) FROM external_records").fetchone()[0]

    by_lane = {
        r[0]: {"docs": r[1], "gb": round(r[2] / 1e9, 4)}
        for r in conn.execute(
            """
            SELECT lane, COUNT(*), COALESCE(SUM(bytes), 0)
            FROM documents
            GROUP BY lane
            ORDER BY 2 DESC
            """
        )
    }
    by_status = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT extract_status, COUNT(*) FROM documents GROUP BY extract_status ORDER BY 2 DESC"
        )
    }
    by_sensitivity = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT sensitivity, COUNT(*) FROM documents GROUP BY sensitivity ORDER BY 2 DESC"
        )
    }
    by_family = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT doc_family, COUNT(*) FROM documents GROUP BY doc_family ORDER BY 2 DESC"
        )
    }
    by_collection = {
        r[0]: r[1]
        for r in conn.execute(
            """
            SELECT collection_id, COUNT(DISTINCT doc_id)
            FROM document_locations
            WHERE is_active = 1
            GROUP BY collection_id
            ORDER BY 2 DESC
            """
        )
    }
    by_dossier_type = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT dossier_type, COUNT(*) FROM dossiers GROUP BY dossier_type ORDER BY 2 DESC"
        )
    }
    by_entity_type = {
        r[0]: r[1]
        for r in conn.execute(
            """
            SELECT entity_type, COUNT(*)
            FROM document_entities
            GROUP BY entity_type
            ORDER BY 2 DESC
            """
        )
    }
    by_external = {
        r[0]: {"total": r[1], "linked": r[2]}
        for r in conn.execute(
            """
            SELECT source_system, COUNT(*),
                   SUM(CASE WHEN linked_doc_id IS NOT NULL THEN 1 ELSE 0 END)
            FROM external_records
            GROUP BY source_system
            ORDER BY 2 DESC
            """
        )
    }
    roots = [
        dict(r)
        for r in conn.execute(
            "SELECT root_id, label, connector_type, base_path, last_scan_at, sync_cursor "
            "FROM storage_roots ORDER BY root_id"
        )
    ]

    return {
        "integrity": "ok",
        "schema_version": SCHEMA_VERSION,
        "pii_leaks": 0,
        "total_documents": total_docs,
        "total_gb": round(total_bytes / 1e9, 4),
        "total_locations": total_locs,
        "active_locations": active_locs,
        "total_dossiers": total_dossiers,
        "total_entities": total_entities,
        "total_external_records": total_external,
        "by_lane": by_lane,
        "by_extract_status": by_status,
        "by_sensitivity": by_sensitivity,
        "by_doc_family": by_family,
        "by_collection_active_docs": by_collection,
        "by_dossier_type": by_dossier_type,
        "by_entity_type": by_entity_type,
        "by_external_system": by_external,
        "storage_roots": roots,
    }
