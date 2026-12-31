"""Biblioteca local: originales inmutables, versiones, procedencia y fragmentos exactos."""

import hashlib
import json
import sqlite3
import textwrap
import threading
import unicodedata
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pymupdf

from . import source_snapshots
from .catalog_labels import ADMISSIONS_COLLECTION, admissions_labels, normalized_labels
from .image_ocr import IMAGE_FORMATS, has_sufficient_ocr_text, normalized_image_png
from .models import DomainError
from .periods import normalize_period_token
from .source_validity import parse_iso_date
from .storage import Conflict, now, write_original

CATEGORIES = {"national_norm", "institutional_norm", "case_evidence", "previous_response"}
MAX_SOURCE_BYTES = 20 * 1024 * 1024
MAX_SOURCE_PAGES = 300
MAX_SOURCE_TEXT = 2_000_000
_UNSET = object()


@dataclass(frozen=True)
class StagedSource:
    source: dict
    data: bytes
    pages: list
    duplicate: bool
    inventory: bytes | None = None

# The general library includes shared collections for administration. Inside a
# case, opening any version of a document requires the current collection link.
_VISIBLE_SOURCE = """
    (json_extract(s.body,'$.case_id') IS NULL OR json_extract(s.body,'$.case_id')=:case_id)
    AND (:case_id IS NULL OR COALESCE(json_extract(s.body,'$.collection_id'),'')=''
         OR json_extract(s.body,'$.collection_id') IN
            (SELECT collection_id FROM case_source_collections WHERE case_id=:case_id))
"""


class SourceScopeError(DomainError):
    """Un candidato ya no pertenece al alcance permitido de su expediente."""


def intake_default_collection_ids(conn):
    """Read the reception defaults, including libraries predating the policy schema."""
    installed = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_intake_policy'"
    ).fetchone()
    explicit = installed and conn.execute(
        "SELECT 1 FROM source_intake_policy WHERE id=1 AND explicit_defaults=1"
    ).fetchone()
    return [r[0] for r in conn.execute(
        "SELECT id FROM source_collections WHERE json_type(body,'$.default_at_intake')='true' "
        "OR (? AND json_type(body,'$.default_at_intake') IS NULL) ORDER BY id",
        (not explicit,),
    )]


def _legacy_collection_groups(conn, case_id):
    """Only the original partition is indivisible in cases that predate the split."""
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='case_source_intake'"
    ).fetchone():
        return []  # Read-only consumers may open the original catalog without migrating it.
    groups = {}
    rows = conn.execute(
        "SELECT g.parent_id,g.child_id FROM source_scope_legacy_groups g "
        "JOIN case_source_intake i ON i.case_id=? AND i.legacy_groups=1 "
        "ORDER BY g.parent_id,g.child_id", (case_id,),
    )
    for parent, child in rows:
        groups.setdefault(parent, [parent]).append(child)
    return list(groups.values())


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


EMPTY_SECTOR_LABELS_DIGEST = digest({})
_SECTOR_LABELS_CACHE_MAX = 16


def sector_labels_retrieval_signature(labels: dict | None) -> dict:
    """Canonical retrieval-relevant catalog labels (issuer and period) for RAG freshness."""
    if not labels:
        return {}
    result = {}
    for source_id in sorted(labels):
        entry = labels[source_id]
        if not isinstance(entry, dict):
            continue
        issuer = str(entry.get("issuer") or "").strip() or None
        raw_period = str(entry.get("period") or "").strip()
        period = normalize_period_token(raw_period) if raw_period else None
        if issuer or period:
            result[source_id] = {"issuer": issuer, "period": period}
    return result


def sector_labels_legacy_signature(labels: dict | None) -> dict:
    """Legacy PR #15 label signature including topics, for reading saved runs."""
    if not labels:
        return {}
    result = {}
    for source_id in sorted(labels):
        entry = labels[source_id]
        if not isinstance(entry, dict):
            continue
        topics = sorted(
            str(topic).strip() for topic in (entry.get("topics") or []) if str(topic).strip()
        )
        issuer = str(entry.get("issuer") or "").strip() or None
        raw_period = str(entry.get("period") or "").strip()
        period = normalize_period_token(raw_period) if raw_period else None
        if topics or issuer or period:
            result[source_id] = {"topics": topics, "issuer": issuer, "period": period}
    return result


def read_source(path, pdf_extractor):
    """PDF conserva páginas; DOCX, TXT e imágenes conservan secciones trazables."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in IMAGE_FORMATS:
        provider = pdf_extractor.ocr_provider
        if provider is None:
            raise DomainError("La imagen necesita un motor OCR local disponible en el equipo.")
        capabilities = provider.probe() if hasattr(provider, "probe") else {}
        png, _ = normalized_image_png(
            path.read_bytes(),
            suffix,
            max_dimension=min(3200, capabilities.get("max_dimension", 3200)),
        )
        text = provider(png)
        if not has_sufficient_ocr_text(text):
            raise DomainError("La imagen no pudo transcribirse; adjunta una copia más clara.")
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        if len(text) > MAX_SOURCE_TEXT:
            raise DomainError("La fuente supera dos millones de caracteres.")
        pages = [dict(number=1, text=text, method="ocr", needs_review=True)]
        kind = "section"
    elif suffix == ".pdf":
        try:
            with pymupdf.open(path) as doc:
                if not doc.is_pdf or doc.needs_pass or not 1 <= len(doc) <= MAX_SOURCE_PAGES:
                    raise DomainError(
                        "La fuente debe ser un PDF sin contraseña de 1 a 300 páginas."
                    )
                pages = []
                total = 0
                for page in doc:
                    value = pdf_extractor._read_page(page).model_dump()
                    total += len(value["text"])
                    if total > MAX_SOURCE_TEXT:
                        raise DomainError("La fuente supera dos millones de caracteres.")
                    pages.append(value)
        except (pymupdf.FileDataError, RuntimeError):
            raise DomainError("No se pudo leer el PDF de la fuente.") from None
        kind = "page"
    else:
        if suffix == ".docx":
            from docx import Document
            from docx.opc.exceptions import OpcError
            from lxml import etree

            try:
                with zipfile.ZipFile(path) as archive:
                    total_bytes = 0
                    limit = 80 * 1024 * 1024
                    for item in archive.infolist():
                        if item.file_size > limit:
                            raise DomainError(
                                "El DOCX descomprimido supera el límite de 80 MB."
                            )
                        with archive.open(item) as member:
                            while chunk := member.read(65536):
                                total_bytes += len(chunk)
                                if total_bytes > limit:
                                    raise DomainError(
                                        "El DOCX descomprimido supera el límite de 80 MB."
                                    )
                document = Document(BytesIO(path.read_bytes()))
                blocks = []
                # iter_inner_content preserva el orden de párrafos y tablas.
                for block in document.iter_inner_content():
                    if hasattr(block, "rows"):
                        blocks.extend(
                            " | ".join(cell.text for cell in row.cells) for row in block.rows
                        )
                    else:
                        blocks.append(block.text)
                # No silenciar texto presente en zonas que este lector no interpreta.
                if any(document.part.element.xpath(".//w:txbxContent")):
                    raise DomainError(
                        "El DOCX contiene cuadros de texto. Conviértelo a PDF para conservarlos."
                    )
                text = "\n".join(blocks)
            except (
                zipfile.BadZipFile,
                KeyError,
                ValueError,
                etree.XMLSyntaxError,
                OpcError,
            ) as exc:
                if isinstance(exc, DomainError):
                    raise
                raise DomainError("El archivo DOCX está dañado o no puede leerse.") from None
        else:
            try:
                text = path.read_text(encoding="utf-8-sig")
            except UnicodeDecodeError:
                raise DomainError(
                    "Guarda el TXT con codificación UTF-8 e inténtalo otra vez."
                ) from None
            if "\x00" in text:
                raise DomainError("El archivo no contiene texto UTF-8 válido.")
        if len(text) > MAX_SOURCE_TEXT:
            raise DomainError("La fuente supera dos millones de caracteres.")
        # El texto normalizado es visible junto al original; líneas estables para citar.
        lines = []
        for line in text.replace("\r\n", "\n").replace("\r", "\n").splitlines():
            lines.extend(
                textwrap.wrap(line, width=180, replace_whitespace=False, drop_whitespace=False)
                or [""]
            )
        pages = [
            dict(
                number=i // 40 + 1,
                text="\n".join(lines[i : i + 40]),
                method="native",
                needs_review=False,
            )
            for i in range(0, len(lines), 40)
        ]
        kind = "section"
    if not any(page["text"].strip() for page in pages):
        raise DomainError("La fuente no contiene texto legible.")
    if any(len(line) > 8000 for page in pages for line in page["text"].splitlines()):
        raise DomainError("La fuente contiene líneas demasiado largas. Revisa su formato de texto.")
    return pages, kind


def make_chunks(source, pages):
    # Las rutas originales y los alias sirven al catálogo, no a la evaluación con IA.
    source = {
        key: value
        for key, value in source.items()
        if key not in {"aliases", "historical_groups", "import_notes", "excerpt"}
    }
    chunks = []
    for page in pages:
        lines = page["text"].splitlines()
        start = 0
        while start < len(lines):
            end, size = start, 0
            while end < len(lines) and (size < 1800 or end == start):
                size += len(lines[end]) + 1
                end += 1
            quote = "\n".join(lines[start:end])
            if quote.strip():
                chunks.append(
                    {
                        **source,
                        "source_id": source["id"],
                        "chunk_id": f"{source['id']}:{page['number']}:{start + 1}:{end}",
                        "page": page["number"],
                        "line_start": start + 1,
                        "line_end": end,
                        "quote": quote,
                        "method": page["method"],
                        "needs_review": page["needs_review"],
                    }
                )
            start = max(start + 1, end - 2) if end < len(lines) else end
    return chunks


class _SearchRows(list):
    """Las revisiones se mantienen fuera de los pasajes que recibe el lector."""

    def __init__(self):
        super().__init__()
        self.versions = {}


class SourceLibrary:
    def __init__(self, data_dir, pdf_extractor, *, corpus=None):
        self.root = Path(data_dir) / "library"
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = Path(data_dir) / "biblioteca.sqlite"
        self.pdf_extractor = pdf_extractor
        self.corpus = corpus
        self.lock = threading.RLock()
        self._labels_cache_lock = threading.RLock()
        self._labels_cache_rev = None
        self._shared_labels_cache = {}
        self._case_labels_digest_cache = {}
        with self.connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY, document_id TEXT,
                    version INTEGER, body TEXT, pages TEXT, UNIQUE(document_id,version));
                CREATE TABLE IF NOT EXISTS source_reviews(id TEXT, created_at TEXT, body TEXT);
                CREATE TABLE IF NOT EXISTS source_provenance_cache(receipt TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS source_runs(
                    id TEXT PRIMARY KEY, case_id TEXT, body TEXT);
                CREATE TABLE IF NOT EXISTS source_run_progress(
                    run_id TEXT PRIMARY KEY, body TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS source_runs_delete_progress
                    AFTER DELETE ON source_runs BEGIN
                        DELETE FROM source_run_progress WHERE run_id=OLD.id;
                    END;
                CREATE TABLE IF NOT EXISTS source_collections(id TEXT PRIMARY KEY, body TEXT);
                CREATE TABLE IF NOT EXISTS source_sector_labels(
                    source_id TEXT PRIMARY KEY, topics TEXT NOT NULL, issuer TEXT, period TEXT,
                    revision INTEGER NOT NULL, basis TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS sector_labels_removed AFTER DELETE ON sources BEGIN
                    DELETE FROM source_sector_labels WHERE source_id=OLD.id;
                END;
                CREATE TRIGGER IF NOT EXISTS sector_labels_reimported AFTER INSERT ON sources BEGIN
                    DELETE FROM source_sector_labels WHERE source_id=NEW.id;
                END;
                CREATE TABLE IF NOT EXISTS case_source_collections(
                    case_id TEXT, collection_id TEXT, PRIMARY KEY(case_id,collection_id));
                CREATE TABLE IF NOT EXISTS source_intake_policy(
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    explicit_defaults INTEGER NOT NULL CHECK(explicit_defaults IN (0,1)));
                CREATE TABLE IF NOT EXISTS case_source_intake(
                    case_id TEXT PRIMARY KEY, legacy_groups INTEGER NOT NULL DEFAULT 0
                    CHECK(legacy_groups IN (0,1)));
                CREATE TABLE IF NOT EXISTS source_scope_legacy_groups(
                    child_id TEXT PRIMARY KEY, parent_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS source_archive_origins(
                    source_id TEXT PRIMARY KEY, original_collection_id TEXT NOT NULL,
                    archive_collection_id TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS sources_import_sha256
                    ON sources(json_extract(body,'$.sha256'));
                CREATE INDEX IF NOT EXISTS collection_link_owners
                    ON case_source_collections(collection_id,case_id);
                CREATE TABLE IF NOT EXISTS source_relationships(
                    source_id TEXT, target_id TEXT, kind TEXT, body TEXT,
                    PRIMARY KEY(source_id,target_id,kind));
                CREATE INDEX IF NOT EXISTS sources_collection_scope
                    ON sources(COALESCE(json_extract(body,'$.collection_id'),''));
                CREATE INDEX IF NOT EXISTS sources_case_scope
                    ON sources(json_extract(body,'$.case_id'));
                CREATE INDEX IF NOT EXISTS sources_scope_id
                    ON sources(json_extract(body,'$.case_id'),
                               COALESCE(json_extract(body,'$.collection_id'),''),
                               id);
                CREATE INDEX IF NOT EXISTS source_reviews_id ON source_reviews(id);
                CREATE INDEX IF NOT EXISTS source_runs_case ON source_runs(case_id);
                CREATE TABLE IF NOT EXISTS source_sector_labels_revision(
                    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL);
                INSERT OR IGNORE INTO source_sector_labels_revision VALUES(1,0);
                CREATE TRIGGER IF NOT EXISTS sector_labels_rev_added
                AFTER INSERT ON source_sector_labels BEGIN
                    UPDATE source_sector_labels_revision SET revision=revision+1 WHERE id=1;
                END;
                CREATE TRIGGER IF NOT EXISTS sector_labels_rev_changed
                AFTER UPDATE ON source_sector_labels BEGIN
                    UPDATE source_sector_labels_revision SET revision=revision+1 WHERE id=1;
                END;
                CREATE TRIGGER IF NOT EXISTS sector_labels_rev_removed
                AFTER DELETE ON source_sector_labels BEGIN
                    UPDATE source_sector_labels_revision SET revision=revision+1 WHERE id=1;
                END;
                CREATE TABLE IF NOT EXISTS source_catalog_revision(
                    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL);
                -- The per-source OCR/index revision restarts on delete/re-import.
                -- Preserve that distinction even when an importer reuses its ID.
                CREATE TABLE IF NOT EXISTS source_generations(
                    generation INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL UNIQUE);
                CREATE TRIGGER IF NOT EXISTS source_generation_added AFTER INSERT ON sources BEGIN
                    INSERT OR REPLACE INTO source_generations(source_id) VALUES (NEW.id);
                END;
                CREATE TRIGGER IF NOT EXISTS source_generation_removed AFTER DELETE ON sources BEGIN
                    DELETE FROM source_generations WHERE source_id=OLD.id;
                END;
                INSERT OR IGNORE INTO source_generations(source_id)
                    SELECT id FROM sources s WHERE NOT EXISTS
                    (SELECT 1 FROM source_generations g WHERE g.source_id=s.id);
                INSERT OR IGNORE INTO source_catalog_revision VALUES(1,0);
                CREATE TRIGGER IF NOT EXISTS catalog_source_added AFTER INSERT ON sources BEGIN
                    UPDATE source_catalog_revision SET revision=revision+1 WHERE id=1;
                END;
                CREATE TRIGGER IF NOT EXISTS catalog_source_changed AFTER UPDATE ON sources BEGIN
                    UPDATE source_catalog_revision SET revision=revision+1 WHERE id=1;
                END;
                CREATE TRIGGER IF NOT EXISTS catalog_source_removed AFTER DELETE ON sources BEGIN
                    UPDATE source_catalog_revision SET revision=revision+1 WHERE id=1;
                END;
                CREATE TRIGGER IF NOT EXISTS catalog_scope_added
                AFTER INSERT ON case_source_collections BEGIN
                    UPDATE source_catalog_revision SET revision=revision+1 WHERE id=1;
                END;
                CREATE TRIGGER IF NOT EXISTS catalog_scope_changed
                AFTER UPDATE ON case_source_collections BEGIN
                    UPDATE source_catalog_revision SET revision=revision+1 WHERE id=1;
                END;
                CREATE TRIGGER IF NOT EXISTS catalog_scope_removed
                AFTER DELETE ON case_source_collections BEGIN
                    UPDATE source_catalog_revision SET revision=revision+1 WHERE id=1;
                END;
            """)
            source_snapshots.install(conn)
            from .source_preparation import install
            install(conn)
            from . import retrieval_generation
            retrieval_generation.install(conn)
            from .redaction_notice import install_source_notices
            install_source_notices(conn)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.db, timeout=15)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            with conn:
                yield conn
        finally:
            conn.close()

    def catalog_revision(self):
        """Content/scope changes invalidate validation, including external OCR/imports.

        Progress writes and index preparation do not change the source catalog.
        This is a committed revision, not a time-based freshness assumption.
        """
        with self.connect() as conn:
            return conn.execute(
                "SELECT revision FROM source_catalog_revision WHERE id=1"
            ).fetchone()[0]

    def list(self, case_id=None):
        return self._versions(case_id)

    def case_originals(self, case_id, *, evidence_only=True):
        """Originales propios vigentes para identificar una copia por su encabezado."""
        if not case_id:
            return []
        with self.connect() as conn:
            ids = {row[0] for row in conn.execute(
                "SELECT s.id FROM sources s WHERE json_extract(s.body,'$.case_id')=? "
                "AND json_extract(s.body,'$.category')='case_evidence'", (case_id,)
            )}
        return self._scoped_sources(case_id, evidence_only=evidence_only, source_ids=ids)

    def _versions(self, case_id, *, document_id=None, filename=None):
        filters = []
        values = {"case_id": case_id}
        if document_id:
            filters.append("s.document_id=:document_id")
            values["document_id"] = document_id
        if filename:
            filters.extend(("json_extract(s.body,'$.filename')=:filename",
                            "json_extract(s.body,'$.case_id')=:case_id"))
            values["filename"] = filename
        clause = "".join(" AND " + term for term in filters)
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT s.body,s.version=(SELECT max(other.version) FROM sources other "
                "WHERE other.document_id=s.document_id) FROM sources s "
                f"WHERE {_VISIBLE_SOURCE} {clause} ORDER BY s.rowid DESC", values,
            ).fetchall()
        return [{**json.loads(body), "is_latest": bool(latest)} for body, latest in rows]

    @staticmethod
    def _canonical_period(value):
        if value is None:
            return None
        collapsed = " ".join(unicodedata.normalize("NFC", str(value)).split())
        return normalize_period_token(collapsed) if collapsed else None

    def sector_labels_revision(self):
        """Dedicated revision for catalog label changes, including external SQLite edits."""
        with self.connect() as conn:
            return conn.execute(
                "SELECT revision FROM source_sector_labels_revision WHERE id=1"
            ).fetchone()[0]

    def _ensure_labels_cache(self):
        if not hasattr(self, "_labels_cache_lock"):
            self._labels_cache_lock = threading.RLock()
            self._labels_cache_rev = None
            self._shared_labels_cache = {}
            self._case_labels_digest_cache = {}

    @classmethod
    def _decode_sector_label_rows(cls, rows):
        return {
            sid: {
                "topics": json.loads(topics),
                "issuer": issuer,
                "period": cls._canonical_period(period),
            }
            for sid, topics, issuer, period in rows
        }

    @staticmethod
    def _copy_sector_labels(shared_labels, own_labels=None):
        copied = {
            sid: {
                "topics": list(entry["topics"]),
                "issuer": entry["issuer"],
                "period": entry["period"],
            }
            for sid, entry in shared_labels.items()
        }
        if own_labels:
            for sid, entry in own_labels.items():
                copied[sid] = {
                    "topics": list(entry["topics"]),
                    "issuer": entry["issuer"],
                    "period": entry["period"],
                }
        return copied

    @staticmethod
    def _retrieval_digest_from_map(labels):
        ret_sig = sector_labels_retrieval_signature(labels)
        return (
            digest(ret_sig) if ret_sig else EMPTY_SECTOR_LABELS_DIGEST,
            bool(ret_sig),
        )

    @staticmethod
    def _legacy_digest_from_map(labels):
        leg_sig = sector_labels_legacy_signature(labels)
        return digest(leg_sig) if leg_sig else EMPTY_SECTOR_LABELS_DIGEST

    def _load_sector_labels_bundle(self, case_id):
        """Load visible sector labels using the covering scope index and a revision-keyed
        shared-collection cache. Case-own documents (case_id != NULL) are queried separately
        and never written into the shared cache entry.

        All SQLite reads execute inside a single explicit WAL read transaction (BEGIN) so
        revision counters, linked collections, own-case labels, and shared labels always
        come from one consistent snapshot.
        """
        self._ensure_labels_cache()
        with self.connect() as conn:
            started_tx = not conn.in_transaction
            if started_tx:
                conn.execute("BEGIN")
            try:
                try:
                    catalog_rev, labels_rev = conn.execute(
                        "SELECT "
                        "(SELECT revision FROM source_catalog_revision WHERE id=1), "
                        "(SELECT revision FROM source_sector_labels_revision WHERE id=1)"
                    ).fetchone()
                except sqlite3.OperationalError:
                    rows = conn.execute(
                        "SELECT t.source_id,t.topics,t.issuer,t.period FROM source_sector_labels t "
                        "CROSS JOIN sources s ON s.id=t.source_id "
                        f"WHERE {_VISIBLE_SOURCE}",
                        {"case_id": case_id},
                    ).fetchall()
                    labels = self._decode_sector_label_rows(rows)
                    return None, None, {"labels": labels, "retrieval": None, "legacy": None}, None

                if case_id is None:
                    scope_key = None
                    own_rows = ()
                else:
                    collections = tuple(
                        row[0]
                        for row in conn.execute(
                            "SELECT collection_id FROM case_source_collections "
                            "WHERE case_id=? ORDER BY collection_id",
                            (case_id,),
                        ).fetchall()
                    )
                    scope_key = collections
                    allowed = ("", *collections)
                    placeholders = ",".join("?" for _ in allowed)
                    own_rows = conn.execute(
                        "SELECT t.source_id,t.topics,t.issuer,t.period "
                        "FROM sources s CROSS JOIN source_sector_labels t ON t.source_id=s.id "
                        "WHERE json_extract(s.body,'$.case_id')=? "
                        f"AND COALESCE(json_extract(s.body,'$.collection_id'),'') "
                        f"IN ({placeholders})",
                        (case_id, *allowed),
                    ).fetchall()

                rev_pair = (catalog_rev, labels_rev)
                with self._labels_cache_lock:
                    if self._labels_cache_rev is None or rev_pair > self._labels_cache_rev:
                        self._shared_labels_cache.clear()
                        self._case_labels_digest_cache.clear()
                        self._labels_cache_rev = rev_pair
                    shared_entry = (
                        self._shared_labels_cache.get(scope_key)
                        if self._labels_cache_rev == rev_pair
                        else None
                    )

                if shared_entry is None:
                    if scope_key is None:
                        shared_rows = conn.execute(
                            "SELECT t.source_id,t.topics,t.issuer,t.period "
                            "FROM sources s CROSS JOIN source_sector_labels t ON t.source_id=s.id "
                            "WHERE json_extract(s.body,'$.case_id') IS NULL"
                        ).fetchall()
                    else:
                        allowed = ("", *scope_key)
                        placeholders = ",".join("?" for _ in allowed)
                        shared_rows = conn.execute(
                            "SELECT t.source_id,t.topics,t.issuer,t.period "
                            "FROM sources s CROSS JOIN source_sector_labels t ON t.source_id=s.id "
                            "WHERE json_extract(s.body,'$.case_id') IS NULL "
                            "AND COALESCE(json_extract(s.body,'$.collection_id'),'') "
                            f"IN ({placeholders})",
                            allowed,
                        ).fetchall()
                    shared_labels = self._decode_sector_label_rows(shared_rows)
                    shared_entry = {"labels": shared_labels, "retrieval": None, "legacy": None}
                    with self._labels_cache_lock:
                        if self._labels_cache_rev == rev_pair:
                            if (
                                len(self._shared_labels_cache) >= _SECTOR_LABELS_CACHE_MAX
                                and scope_key not in self._shared_labels_cache
                            ):
                                self._shared_labels_cache.pop(
                                    next(iter(self._shared_labels_cache))
                                )
                            self._shared_labels_cache[scope_key] = shared_entry
            finally:
                if started_tx and conn.in_transaction:
                    conn.rollback()

        own_labels = self._decode_sector_label_rows(own_rows) if own_rows else None
        return rev_pair, scope_key, shared_entry, own_labels

    def _cached_bundle_digest(self, case_id, bundle, kind):
        rev_pair, scope_key, shared_entry, own_labels = bundle
        compute = (
            self._retrieval_digest_from_map
            if kind == "retrieval"
            else self._legacy_digest_from_map
        )
        if not own_labels:
            cached = shared_entry[kind]
            if cached is not None:
                return cached
            value = compute(shared_entry["labels"])
            with self._labels_cache_lock:
                shared_entry[kind] = value
            return value

        case_key = (scope_key, case_id)
        if rev_pair is not None:
            with self._labels_cache_lock:
                if self._labels_cache_rev == rev_pair:
                    entry = self._case_labels_digest_cache.get(case_key)
                    if entry and entry.get(kind) is not None:
                        return entry[kind]
        merged = {**shared_entry["labels"], **own_labels}
        value = compute(merged)
        if rev_pair is not None:
            with self._labels_cache_lock:
                if self._labels_cache_rev == rev_pair:
                    if (
                        len(self._case_labels_digest_cache) >= _SECTOR_LABELS_CACHE_MAX
                        and case_key not in self._case_labels_digest_cache
                    ):
                        self._case_labels_digest_cache.pop(
                            next(iter(self._case_labels_digest_cache))
                        )
                    entry = self._case_labels_digest_cache.setdefault(case_key, {})
                    entry[kind] = value
        return value

    def sector_labels(self, case_id):
        """Only version IDs and labels the case can currently read; no pages or chunks."""
        _, _, shared_entry, own_labels = self._load_sector_labels_bundle(case_id)
        return self._copy_sector_labels(shared_entry["labels"], own_labels)

    def sector_labels_retrieval_digest(self, case_id):
        """Return (retrieval_digest, has_retrieval_labels) for issuer/period labels only."""
        bundle = self._load_sector_labels_bundle(case_id)
        return self._cached_bundle_digest(case_id, bundle, "retrieval")

    def sector_labels_legacy_digest(self, case_id):
        """Return the legacy PR #15 digest (including topics), computed lazily on demand."""
        bundle = self._load_sector_labels_bundle(case_id)
        return self._cached_bundle_digest(case_id, bundle, "legacy")

    def sector_labels_snapshot(self, case_id):
        """Return (labels_copy, (retrieval_digest, has_retrieval_labels)) from one snapshot."""
        bundle = self._load_sector_labels_bundle(case_id)
        _, _, shared_entry, own_labels = bundle
        ret_info = self._cached_bundle_digest(case_id, bundle, "retrieval")
        return self._copy_sector_labels(shared_entry["labels"], own_labels), ret_info

    def catalog_sources(self, case_id=None, *, topic=None, issuer=None, period=None):
        """An empty filter value selects documents whose corresponding field is unknown."""
        filters = []
        params = {"case_id": case_id, "topic": topic, "issuer": issuer}
        if topic is not None:
            filters.append("EXISTS(SELECT 1 FROM json_each(t.topics) WHERE value=:topic)"
                           if topic else "COALESCE(json_array_length(t.topics),0)=0")
        if issuer is not None:
            filters.append("COALESCE(t.issuer,'')=:issuer")
        wanted_period = None
        if period is not None:
            wanted_period = self._canonical_period(period)
            if wanted_period is None:
                filters.append("COALESCE(TRIM(t.period),'')=''")
            else:
                filters.append("COALESCE(TRIM(t.period),'')!=''")
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT s.body,s.version=(SELECT max(v.version) FROM sources v "
                "WHERE v.document_id=s.document_id),t.topics,t.issuer,t.period FROM sources s "
                "LEFT JOIN source_sector_labels t ON t.source_id=s.id "
                f"WHERE {_VISIBLE_SOURCE}" + "".join(f" AND ({expr})" for expr in filters)
                + " ORDER BY s.rowid DESC", params,
            ).fetchall()
        results = []
        for body, latest, topics, unit, term in rows:
            canonical_term = self._canonical_period(term)
            if wanted_period is not None and canonical_term != wanted_period:
                continue
            results.append({
                **json.loads(body),
                "is_latest": bool(latest),
                "sector": {
                    "topics": json.loads(topics or "[]"),
                    "issuer": unit,
                    "period": canonical_term,
                },
            })
        return results

    @classmethod
    def _sector_record(cls, conn, source_id, case_id):
        row = conn.execute(
            "SELECT t.topics,t.issuer,t.period,t.revision,t.basis FROM sources s "
            "LEFT JOIN source_sector_labels t ON t.source_id=s.id "
            f"WHERE s.id=:sid AND {_VISIBLE_SOURCE}", {"sid": source_id, "case_id": case_id},
        ).fetchone()
        if row is None:
            raise KeyError("Fuente no encontrada en este expediente.")
        return {
            "topics": json.loads(row[0] or "[]"),
            "issuer": row[1],
            "period": cls._canonical_period(row[2]),
            "revision": row[3] or 0,
            "basis": row[4] or "",
        }

    def sector_record(self, source_id, case_id=None):
        with self.connect() as conn:
            return self._sector_record(conn, source_id, case_id)

    def update_sector_labels(self, source_id, *, topics, issuer, period, expected_revision,
                             case_id=None):
        labels = normalized_labels(topics, issuer, period)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = self._sector_record(conn, source_id, case_id)
            if all(current[k] == v for k, v in labels.items()) and current["revision"]:
                return current
            if expected_revision != current["revision"]:
                raise Conflict("Las etiquetas se editaron en otra sesión. Vuelve a abrir la ficha.")
            revision = current["revision"] + 1
            basis = "Etiquetas registradas desde la Biblioteca."
            conn.execute(
                "INSERT INTO source_sector_labels(source_id,topics,issuer,period,revision,basis) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
                "topics=excluded.topics,issuer=excluded.issuer,period=excluded.period,"
                "revision=excluded.revision,basis=excluded.basis",
                (source_id, json.dumps(labels["topics"], ensure_ascii=False), labels["issuer"],
                 labels["period"], revision, basis),
            )
        return {**labels, "revision": revision, "basis": basis}

    def seed_admissions_2027_1(self):
        """An explicit, repeatable catalog migration; do not overwrite a reviewed label."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT s.id,s.body,json_extract(s.pages,'$[0].text'),"
                "json_extract(s.pages,'$[1].text') FROM sources s "
                "LEFT JOIN source_sector_labels t ON t.source_id=s.id WHERE t.source_id IS NULL "
                "AND COALESCE(json_extract(s.body,'$.collection_id'),'')=? "
                "AND json_extract(s.body,'$.case_id') IS NULL", (ADMISSIONS_COLLECTION,),
            ).fetchall()
            for source_id, body, first_page, second_page in rows:
                labels, basis = admissions_labels(
                    json.loads(body), first_page or "", second_page or "",
                )
                conn.execute(
                    "INSERT INTO source_sector_labels"
                    "(source_id,topics,issuer,period,revision,basis) VALUES (?,?,?,?,1,?)",
                    (source_id, json.dumps(labels["topics"], ensure_ascii=False),
                     labels["issuer"], labels["period"], basis),
                )
        return len(rows)

    def get(self, source_id, case_id=None):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT s.body,s.pages,(SELECT max(other.version) FROM sources other "
                "WHERE other.document_id=s.document_id) FROM sources s WHERE s.id=:source_id "
                f"AND {_VISIBLE_SOURCE}", {"source_id": source_id, "case_id": case_id},
            ).fetchone()
        if not row:
            if self.corpus is not None and self.corpus.has_source(source_id):
                allowed = self.linked_collections(case_id) if case_id is not None else None
                return self.corpus.get(source_id, case_id=case_id, allowed_collections=allowed)
            raise KeyError("Fuente no encontrada en este expediente.")
        source, pages = json.loads(row[0]), json.loads(row[1])
        source["is_latest"] = source["version"] == row[2]
        return {"source": source, "pages": pages}

    def visible_source_ids(self, case_id, source_ids):
        """Check access to selected versions, including superseded but authorized originals."""
        if not source_ids:
            return set()
        with self.connect() as conn:
            found = {row[0] for row in conn.execute(
                "SELECT s.id FROM sources s WHERE s.id IN (SELECT value FROM json_each(:ids)) "
                f"AND {_VISIBLE_SOURCE}", {"case_id": case_id, "ids": json.dumps(list(source_ids))},
            )}
        missing = set(source_ids) - found
        if missing and self.corpus is not None:
            allowed = self.linked_collections(case_id) if case_id is not None else None
            found.update(self.corpus.visible_source_ids(missing, case_id, allowed))
        return found

    def scoped(self, case_id, *, evidence_only=False):
        """Filter in SQLite before decoding metadata; preserve catalog order and scope."""
        return self._scoped_sources(case_id, evidence_only=evidence_only)

    def _scoped_sources(self, case_id, *, evidence_only, source_ids=None):
        # The scope and latest-version predicates must be identical for both
        # paths. Restrict only the outer rows, never the version lookup.
        if source_ids is None:
            relation = "sources s INDEXED BY sources_collection_scope"
            parameters = (case_id, case_id)
        elif not source_ids:
            return []
        else:
            # Drive lookups from the small selection, not the whole collection.
            relation = "json_each(?) chosen CROSS JOIN sources s ON s.id=chosen.value"
            parameters = (json.dumps(list(source_ids)), case_id, case_id)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT s.body FROM {relation} WHERE "
                "COALESCE(json_extract(s.body,'$.collection_id'),'') IN "
                "(SELECT '' UNION SELECT collection_id FROM case_source_collections "
                "WHERE case_id=?) "
                "AND (json_extract(s.body,'$.case_id') IS NULL "
                "OR json_extract(s.body,'$.case_id')=?) "
                "AND s.version=(SELECT max(other.version) FROM sources other "
                "WHERE other.document_id=s.document_id) "
                "AND COALESCE(json_extract(s.body,'$.validity'),'')!='superseded' "
                "AND COALESCE(json_extract(s.body,'$.category'),'')!='previous_response' "
                + (
                    "AND COALESCE(json_extract(s.body,'$.category'),'')!='archive_only' "
                    "AND (json_type(s.body,'$.extraction_status') IS NULL OR "
                    "json_extract(s.body,'$.extraction_status') IN ('ready','partial')) "
                    if evidence_only else ""
                )
                + "ORDER BY s.rowid DESC",
                parameters,
            ).fetchall()
        return [{**json.loads(row[0]), "is_latest": True} for row in rows]

    def verify_selection(self, case_id, source_ids):
        """Verificar el conjunto en cada paso de redacción, sin cachear el permiso ni el SHA."""
        wanted = set(source_ids)
        if not wanted:
            return

        def current():
            selected = self._scoped_sources(case_id, evidence_only=True, source_ids=wanted)
            local_ids = {s["id"] for s in selected}
            missing = wanted - local_ids
            corpus_sources = []
            if missing and self.corpus is not None:
                try:
                    corpus_sources, _ = self.corpus.resolve_selected(
                        missing,
                        case_id,
                        self.linked_collections(case_id),
                        chunk_ids=(),
                        verify_sha=True,
                    )
                except (PermissionError, KeyError) as exc:
                    raise SourceScopeError(
                        "Una fuente seleccionada ya no pertenece al expediente."
                    ) from exc
            if (local_ids | {s["id"] for s in corpus_sources}) != wanted:
                raise SourceScopeError("Una fuente seleccionada ya no pertenece al expediente.")
            return selected, corpus_sources

        sources, corpus_sources = current()
        self.verify_originals(sources)
        if current() != (sources, corpus_sources):
            raise SourceScopeError("Las fuentes cambiaron durante la comprobación.")

    def authorize_original(self, candidate, case_id):
        """Renueva permisos y edición aun si el cotejo va a reutilizarse de caché."""
        self._candidate_original(candidate, case_id, verify_sha=False)

    def original_for_candidate(self, candidate, case_id):
        """Abre la edición solicitada como evidencia, sin permisos de visor histórico."""
        return self._candidate_original(candidate, case_id, verify_sha=True)

    def _candidate_original(self, candidate, case_id, *, verify_sha):
        sid = candidate.get("source_id")
        if not isinstance(sid, str) or not sid or not case_id:
            raise SourceScopeError("Faltan la fuente o el expediente del cotejo.")
        if self.corpus is not None and sid.startswith("doc_"):
            allowed = self.linked_collections(case_id)
            if candidate.get("collection_id") not in allowed:
                raise SourceScopeError("La colección del cotejo ya no está autorizada.")
            return self.corpus.original(
                sid, case_id=case_id, allowed_collections=[candidate["collection_id"]],
                verify_sha=verify_sha, candidate=candidate,
            )

        sources = self._scoped_sources(case_id, evidence_only=True, source_ids=[sid])
        if not sources:
            raise SourceScopeError("La fuente del cotejo ya no pertenece al expediente.")
        source = sources[0]
        if (
            source["id"] != sid
            or source.get("review_status") == "rejected"
            or source.get("validity") == "repealed"
            or any(candidate.get(k) != source.get(k) for k in (
                "document_id", "version", "sha256", "collection_id", "case_id"
            ))
        ):
            raise SourceScopeError("El cotejo no corresponde a esta versión de la fuente.")
        path = (self.root / sid / ("original" + Path(source["filename"]).suffix.lower())).resolve()
        if not path.is_relative_to(self.root.resolve()) or not path.is_file():
            raise DomainError("No se encontró el original autorizado para el cotejo.")
        if verify_sha:
            self.verify_originals(sources)
        return path

    def original(self, source_id, case_id=None):
        # Verifying the original only needs its authorized filename and digest.
        # Source pages can be large and are read separately by the document viewer.
        with self.connect() as conn:
            row = conn.execute(
                "SELECT json_extract(s.body,'$.filename'),json_extract(s.body,'$.sha256') "
                f"FROM sources s WHERE s.id=:source_id AND {_VISIBLE_SOURCE}",
                {"source_id": source_id, "case_id": case_id},
            ).fetchone()
        if not row:
            if self.corpus is not None and self.corpus.has_source(source_id):
                allowed = self.linked_collections(case_id) if case_id is not None else None
                return self.corpus.original(source_id, case_id=case_id, allowed_collections=allowed)
            raise KeyError("Fuente no encontrada en este expediente.")
        filename, expected_hash = row
        path = self.root / source_id / ("original" + Path(filename).suffix.lower())
        if not path.is_file():
            raise DomainError(
                "Falta el original de esta fuente. Restaura su copia antes de buscar."
            )
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_hash:
            raise DomainError("El original cambió fuera de la biblioteca. Carga una nueva versión.")
        return path

    def add(
        self,
        filename,
        data,
        *,
        title,
        category,
        origin,
        case_id=None,
        document_id=None,
        retain_unreadable=False,
        collection_id=None,
        _stage_only=False,
    ):
        filename = Path(filename.replace("\\", "/")).name[:180]
        extension = Path(filename).suffix.lower()
        if extension not in {".pdf", ".docx", ".txt", *IMAGE_FORMATS}:
            raise DomainError("Selecciona una fuente PDF, DOCX, TXT, PNG o JPG.")
        if not data or len(data) > MAX_SOURCE_BYTES:
            raise DomainError("Selecciona una fuente de hasta 20 MB.")
        historical = category in {"historical_response", "historical_attachment"}
        if (
            (category not in CATEGORIES and not historical)
            or not title.strip()
            or not origin.strip()
        ):
            raise DomainError("Indica título, tipo y procedencia de la fuente.")
        if historical and not collection_id:
            raise DomainError("Los antecedentes necesitan una colección de procedencia.")
        if category == "case_evidence" and not case_id:
            raise DomainError("Un soporte del caso debe asociarse a un expediente.")
        sha = hashlib.sha256(data).hexdigest()

        def _validate_target():
            if collection_id:
                with self.connect() as conn:
                    local_cols = {r[0] for r in conn.execute("SELECT id FROM source_collections")}
                if collection_id not in local_cols:
                    if self.corpus is not None and collection_id in self.corpus.collection_ids():
                        raise DomainError(
                            "Las colecciones del corpus unificado son de solo lectura."
                        )
                    raise KeyError("Colección no encontrada.")
            previous = (
                self._versions(case_id, document_id=document_id)
                if document_id
                else []
            )
            if document_id and not previous:
                raise KeyError("Documento no encontrado.")
            if previous:
                last = max(previous, key=lambda s: s["version"])
                if (
                    last["case_id"] != case_id
                    or last["category"] != category
                    or last.get("collection_id") != collection_id
                ):
                    raise DomainError(
                        "La nueva versión debe conservar el tipo y expediente del documento."
                    )
                if last["sha256"] == sha:
                    return previous, last, last
                return previous, last, None
            return previous, None, None

        with self.lock:
            _, _, existing = _validate_target()
            if existing is not None and not _stage_only:
                return existing

        # Run potentially slow PDF/image OCR outside self.lock so reads and
        # unrelated library mutations are never blocked during extraction.
        extraction_error = None
        extraction_engine = None
        with TemporaryDirectory() as staging:
            staged = Path(staging) / ("original" + extension)
            write_original(staged, data)
            try:
                pages, kind = read_source(staged, self.pdf_extractor)
                if any(page["method"] == "ocr" for page in pages):
                    provider = getattr(self.pdf_extractor, "ocr_provider", None)
                    extraction_engine = provider.probe() if hasattr(provider, "probe") else {}
            except DomainError as exc:
                if not retain_unreadable:
                    raise
                pages, kind = [], "page" if extension == ".pdf" else "section"
                extraction_error = str(exc)

        with self.lock:
            previous, last, existing = _validate_target()
            if existing is not None:
                if _stage_only:
                    self.verify_originals([existing])
                    return StagedSource(existing, data, pages, True)
                return existing
            source_id = uuid4().hex
            source = dict(
                id=source_id,
                document_id=document_id or uuid4().hex,
                version=last["version"] + 1 if previous else 1,
                filename=filename,
                title=title.strip()[:300],
                category=category,
                case_id=case_id,
                origin=origin.strip()[:2000],
                sha256=sha,
                created_at=now(),
                review_status="pending",
                validity="unknown",
                reviewed_by=None,
                review_note=None,
                reviewed_at=None,
                page_count=len(pages),
                location_kind=kind,
            )
            if collection_id:
                source.update(
                    collection_id=collection_id,
                    document_status="unknown",
                    verification_status="pending",
                )
            if extraction_error:
                source.update(
                    extraction_status="error",
                    extraction_error=extraction_error,
                    extraction_note=extraction_error,
                )
            if extraction_engine is not None:
                note = (
                    "Imagen leída con OCR en la sección 1."
                    if extension in IMAGE_FORMATS
                    else "PDF con páginas leídas por OCR."
                )
                source.update(
                    extraction_status="ready",
                    extraction_revision=1,
                    extracted_at=now(),
                    extraction_engine=extraction_engine,
                    extraction_note=(
                        f"{note} La transcripción requiere "
                        "cotejo con el original, especialmente nombres, cifras y tablas."
                    ),
                )
            item = StagedSource({**source, "is_latest": True}, data, pages, False)
            if _stage_only:
                return item
            self.store_batch([item])
            return item.source

    def store_batch(self, items):
        """Publica originales preparados juntos, sin exponer un catálogo intermedio."""
        pending = [item for item in items if not item.duplicate]
        if not pending:
            return
        created = []
        with self.lock:
            try:
                with self.connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    for item in pending:
                        source = dict(item.source)
                        source.pop("is_latest", None)
                        folder = self.root / source["id"]
                        folder.mkdir()
                        path = folder / ("original" + Path(source["filename"]).suffix.lower())
                        created.append(path)
                        write_original(path, item.data)
                        if item.inventory is not None:
                            attachment = folder / "secop-inventory.json"
                            created.append(attachment)
                            write_original(attachment, item.inventory)
                        conn.execute(
                            "INSERT INTO sources VALUES (?,?,?,?,?)",
                            (source["id"], source["document_id"], source["version"],
                             json.dumps(source), json.dumps(item.pages)),
                        )
            except Exception:
                for path in created:
                    path.unlink(missing_ok=True)
                for folder in {path.parent for path in created}:
                    folder.rmdir()
                raise

    def review(
        self,
        source_id,
        *,
        case_id=None,
        reviewed_by,
        review_note,
        validity,
        validity_from=_UNSET,
        validity_until=_UNSET,
    ):
        if not reviewed_by.strip() or not review_note.strip():
            raise DomainError(
                "Indica quién revisó la fuente y cómo comprobó su contenido y procedencia."
            )
        if validity not in {"unknown", "current", "superseded", "not_applicable"}:
            raise DomainError("Selecciona un estado de vigencia válido.")
        has_from = validity_from is not _UNSET
        has_until = validity_until is not _UNSET
        parsed_from = (
            parse_iso_date(validity_from, label="la fecha inicial de vigencia")
            if has_from
            else None
        )
        parsed_until = (
            parse_iso_date(validity_until, label="la fecha de corte de vigencia")
            if has_until
            else None
        )
        if (parsed_from or parsed_until) and validity != "current":
            raise DomainError(
                "El período de vigencia comprobada solo aplica cuando la norma está vigente."
            )
        if parsed_from and parsed_until and parsed_from > parsed_until:
            raise DomainError(
                "La fecha inicial de vigencia no puede ser posterior a la fecha de corte."
            )
        with self.lock:
            with self.connect() as conn:
                exists_local = conn.execute(
                    "SELECT 1 FROM sources WHERE id=?", (source_id,)
                ).fetchone()
            if not exists_local:
                if self.corpus is not None and self.corpus.has_source(source_id):
                    raise DomainError(
                        "Las fuentes del corpus unificado son de solo lectura y no admiten "
                        "cambios de vigencia desde esta vista."
                    )
                raise KeyError("Fuente no encontrada en este expediente.")
            source = self.get(source_id, case_id)["source"]
            if (
                source["category"] in {"national_norm", "institutional_norm"}
                and validity == "not_applicable"
            ):
                raise DomainError("Una norma requiere comprobar vigencia o dejarla pendiente.")
            if validity == "current":
                v_from = parsed_from if has_from else source.get("validity_from")
                v_until = parsed_until if has_until else source.get("validity_until")
            else:
                v_from, v_until = None, None
            if (v_from or v_until) and source["category"] not in {
                "national_norm",
                "institutional_norm",
            }:
                raise DomainError(
                    "El período de vigencia comprobada solo aplica a normas nacionales "
                    "o institucionales."
                )
            if v_from and v_until and v_from > v_until:
                raise DomainError(
                    "La fecha inicial de vigencia no puede ser posterior a la fecha de corte."
                )
            source.update(
                reviewed_by=reviewed_by.strip()[:200],
                review_note=review_note.strip()[:3000],
                validity=validity,
                review_status="reviewed",
                reviewed_at=now(),
            )
            if v_from is not None:
                source["validity_from"] = v_from
            else:
                source.pop("validity_from", None)
            if v_until is not None:
                source["validity_until"] = v_until
            else:
                source.pop("validity_until", None)
            if source.get("collection_id"):
                source["verification_status"] = "documented"
                source["verification_note"] = review_note.strip()[:3000]
            with self.connect() as conn:
                conn.execute(
                    "INSERT INTO source_reviews VALUES (?,?,?)",
                    (source_id, now(), json.dumps(source)),
                )
                conn.execute(
                    "UPDATE sources SET body=? WHERE id=?", (json.dumps(source), source_id)
                )
        return source

    def retrieval_generation(self, case_id, *, verify_model=False):
        from .retrieval_generation import generation

        return generation(self, case_id, verify_model=verify_model)

    def retrieval_cache_revision(self):
        from .retrieval_generation import cache_revision

        return cache_revision(self)

    def verify_originals(self, sources):
        """Comprueba la misma huella al construir o reutilizar un índice."""
        def verify(source):
            path = self.root / source["id"] / ("original" + Path(source["filename"]).suffix.lower())
            try:
                with path.open("rb") as stream:
                    checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            except OSError as exc:
                raise DomainError(
                    "Un original cambió o falta en la biblioteca. Restaura su copia."
                ) from exc
            if checksum != source["sha256"]:
                raise DomainError("Un original cambió o falta en la biblioteca. Restaura su copia.")

        if len(sources) < 64:
            for source in sources:
                verify(source)
            return
        # El hash sigue siendo obligatorio aunque no cambien tamaño o fecha.
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="ra-sha") as workers:
            for offset in range(0, len(sources), 256):
                list(workers.map(verify, sources[offset:offset + 256]))

    def provenance_receipt(self, case_id, source):
        """Comprobar la procedencia de un pasaje sin registrar una revisión humana."""
        from .automatic_provenance import verify

        if not case_id or self.corpus is None or not source.get("collection_id"):
            return None
        if source["collection_id"] not in self.linked_collections(case_id):
            return None
        return verify(self, case_id, source)

    def snapshot(
        self, case_id, *, source_ids=None, chunk_ids=None, for_search=False, previous=None
    ):
        if for_search and source_ids is None:
            return self._search_snapshot(case_id, previous)
        with self.lock:
            corpus_sources, corpus_chunks = [], []
            if source_ids is None:
                sources = self.eligible(case_id)
            else:
                wanted = set(source_ids)
                sources = self._scoped_sources(case_id, evidence_only=True, source_ids=wanted)
                missing = wanted.difference(source["id"] for source in sources)
                if missing and self.corpus is not None:
                    try:
                        corpus_sources, corpus_chunks = self.corpus.resolve_selected(
                            missing,
                            case_id,
                            self.linked_collections(case_id),
                            chunk_ids=chunk_ids,
                            verify_sha=True,
                        )
                    except (PermissionError, KeyError) as exc:
                        raise SourceScopeError(
                            "Una fuente seleccionada ya no pertenece al expediente."
                        ) from exc
                    missing = missing.difference(source["id"] for source in corpus_sources)
                if missing:
                    raise SourceScopeError("Una fuente seleccionada ya no pertenece al expediente.")
            local_source_ids = [s["id"] for s in sources]
            pages = {}
            with self.connect() as conn:
                # Bound the parameters and memory even when a case links a large collection.
                for offset in range(0, len(local_source_ids), 400):
                    batch = local_source_ids[offset:offset + 400]
                    rows = conn.execute(
                        "SELECT id,pages FROM sources WHERE id IN ("
                        + ",".join("?" for _ in batch) + ")", batch,
                    )
                    pages.update((row[0], json.loads(row[1])) for row in rows)
            self.verify_originals(sources)
            chunks = []
            for source in sources:
                chunks.extend(make_chunks(source, pages[source["id"]]))
            return sources + corpus_sources, chunks + corpus_chunks

    def _search_snapshot(self, case_id, previous):
        """El servicio comprueba la generación de nuevo antes de consumir el resultado."""
        with self.lock:
            sources = self.eligible(case_id)
        # No bloquear sondeos ni cambios de permisos durante la lectura de originales.
        self.verify_originals(sources)
        chunks = _SearchRows()
        old = getattr(previous, "versions", {})
        with self.connect() as conn:
            conn.execute("BEGIN")
            for offset in range(0, len(sources), 400):
                batch = sources[offset:offset + 400]
                marks = ",".join("?" for _ in batch)
                versions = conn.execute(
                    "SELECT source_id,generation,revision FROM source_generations "
                    f"JOIN source_index_jobs USING(source_id) WHERE source_id IN ({marks})",
                    [s["id"] for s in batch],
                )
                chunks.versions.update((k, (g, r)) for k, g, r in versions)
            unchanged = {k for k, v in chunks.versions.items() if old.get(k) == v}
            reusable = {}
            if unchanged:
                for row in previous:
                    if row["source_id"] in unchanged:
                        reusable.setdefault(row["source_id"], []).append(row)
            for offset in range(0, len(sources), 128):
                batch = sources[offset:offset + 128]
                need = [s["id"] for s in batch if s["id"] not in unchanged]
                pages = {}
                if need:
                    marks = ",".join("?" for _ in need)
                    pages = dict(conn.execute(
                        f"SELECT id,pages FROM sources WHERE id IN ({marks})", need,
                    ))
                for source in batch:
                    key = source["id"]
                    if key in unchanged:
                        chunks.extend(reusable.get(key, ()))
                    elif key in pages:
                        chunks.extend(make_chunks(source, json.loads(pages[key])))
                    else:
                        raise SourceScopeError("La biblioteca cambió durante la búsqueda.")
        return sources, chunks

    def collections(self):
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT body FROM source_collections ORDER BY rowid DESC"
            ).fetchall()
            sources = [json.loads(row[0]) for row in conn.execute("SELECT body FROM sources")]
        latest = {}
        for source in sources:
            key = source["document_id"]
            latest[key] = max(latest.get(key, 0), source["version"])
        counts = {}
        for source in sources:
            if source["version"] == latest[source["document_id"]] and source.get("collection_id"):
                counts.setdefault(source["collection_id"], Counter()).update(
                    [source.get("extraction_status", "ready")]
                )
        collections = [json.loads(row[0]) for row in rows]
        for collection in collections:
            collection["extraction_counts"] = dict(counts.get(collection["id"], {}))
        if self.corpus is not None:
            existing_ids = {collection["id"] for collection in collections}
            for col in self.corpus.collections():
                if col["id"] not in existing_ids:
                    collections.append(col)
        return collections

    def save_collection(self, collection):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            prev = conn.execute(
                "SELECT body FROM source_collections WHERE id=?", (collection["id"],),
            ).fetchone()
            if prev:
                # Refreshing an import's summary must preserve its reception policy.
                old = json.loads(prev[0])
                policy = {k: old[k] for k in ("default_at_intake", "parent_collection_id")
                          if k in old}
                collection = {**policy, **collection}
            if "default_at_intake" in collection and not isinstance(
                collection["default_at_intake"], bool
            ):
                raise DomainError("La selección automática de una colección debe ser booleana.")
            conn.execute(
                "INSERT INTO source_collections VALUES (?,?) "
                "ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (collection["id"], json.dumps(collection)),
            )

    def linked_collections(self, case_id):
        with self.connect() as conn:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT collection_id FROM case_source_collections WHERE case_id=? "
                    "ORDER BY collection_id",
                    (case_id,),
                ).fetchall()
            ]

    def link_all_collections(self, case_id):
        """Initialize the reception's scope once, including an intentionally empty selection."""
        with self.lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            inserted = conn.execute(
                "INSERT OR IGNORE INTO case_source_intake(case_id) VALUES (?)", (case_id,),
            )
            if not inserted.rowcount or conn.execute(
                "SELECT 1 FROM case_source_collections WHERE case_id=? LIMIT 1", (case_id,),
            ).fetchone():
                return
            default_ids = list(intake_default_collection_ids(conn))
            if self.corpus is not None:
                for cid in self.corpus.default_intake_collection_ids():
                    if cid not in default_ids:
                        default_ids.append(cid)
            conn.executemany(
                "INSERT OR IGNORE INTO case_source_collections VALUES (?,?)",
                [(case_id, cid) for cid in default_ids],
            )

    def legacy_collection_groups(self, case_id):
        with self.connect() as conn:
            return _legacy_collection_groups(conn, case_id)

    def link_collections(self, case_id, collection_ids, *, extend=False):
        selected = set(collection_ids)
        if len(collection_ids) != len(selected):
            raise DomainError("No repitas una colección en la selección.")
        with self.lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            available = {row[0] for row in conn.execute("SELECT id FROM source_collections")}
            if self.corpus is not None:
                available.update(self.corpus.collection_ids())
            if not selected <= available:
                raise DomainError("No se encontró una de las colecciones seleccionadas.")
            current = {row[0] for row in conn.execute(
                "SELECT collection_id FROM case_source_collections WHERE case_id=?", (case_id,),
            )}
            if extend:
                selected.update(current)
            for group in _legacy_collection_groups(conn, case_id):
                members = set(group)
                if selected & members and not members <= selected:
                    if not members <= current:
                        raise DomainError(
                            "Para dar acceso en este expediente histórico, selecciona el "
                            f"grupo completo de {group[0]} con sus archivos."
                        )
                    # Withdrawing any member withdraws the old unit of authorization.
                    selected.difference_update(members)
            conn.execute("INSERT OR IGNORE INTO case_source_intake(case_id) VALUES (?)", (case_id,))
            conn.executemany(
                "DELETE FROM case_source_collections WHERE case_id=? AND collection_id=?",
                [(case_id, item) for item in current - selected],
            )
            conn.executemany(
                "INSERT INTO case_source_collections VALUES (?,?)",
                [(case_id, item) for item in selected - current],
            )
        return sorted(selected)

    def scope_revoked(self, case_id, captured_collection_ids, *, current=None):
        if not captured_collection_ids:
            return False
        if current is None:
            current = self.linked_collections(case_id)
        captured, linked = set(captured_collection_ids), set(current)
        if not captured <= linked:
            return True
        # A legacy run may name just the parent; a partially restored group cannot
        # authorize free text captured when that parent covered the entire archive.
        return any(not captured.isdisjoint(group) and not linked.issuperset(group)
                   for group in self.legacy_collection_groups(case_id))

    def run_scope_revoked(self, case_id, run_id):
        """Verify the original collection access even after a newer run has replaced this one."""
        if not run_id:
            return False  # Legacy drafts without a run reference check their own source IDs.
        with self.connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT COALESCE(json_extract(p.body,'$.allowed_collection_ids'),"
                "json_extract(r.body,'$.allowed_collection_ids')) FROM source_runs r "
                "LEFT JOIN source_run_progress p ON p.run_id=r.id "
                "WHERE r.id=? AND r.case_id=?", (run_id, case_id),
            ).fetchone()
            if not row:
                return True
            if row[0] is not None:
                return self.scope_revoked(case_id, json.loads(row[0]))
            # Old runs stored document metadata in the immutable snapshot, which
            # is deliberately absent from compact progress. Check the saved and
            # current permissions of those versions, independently of validity.
            raw, = conn.execute(
                "SELECT body FROM source_runs WHERE id=? AND case_id=?", (run_id, case_id),
            ).fetchone()
            try:
                sources = source_snapshots.hydrate(
                    conn, json.loads(raw), run_id, case_id
                ).get("source_snapshot")
            except source_snapshots.SnapshotError:
                return True
            # A catalog audit may mention unread documents outside the snapshot
            # of text-ready sources. Its recorded collections also protect those findings.
            collections = {item[0] for item in conn.execute(
                "SELECT DISTINCT c.value FROM source_runs r LEFT JOIN source_run_progress p "
                "ON p.run_id=r.id, json_each(COALESCE(p.body,r.body),'$.results') f, "
                "json_each(f.value,'$.search_audit.collection_ids') c WHERE r.id=?", (run_id,),
            )}
        if sources is None:
            return True
        collections.update(source["collection_id"] for source in sources
                           if source.get("collection_id"))
        ids = {source["id"] for source in sources}
        return (self.scope_revoked(case_id, collections)
                or self.visible_source_ids(case_id, ids) != ids)

    def prepared_terms(self, chunks):
        from .source_preparation import load_terms
        return load_terms(self, chunks)

    def prepared_terms_for_sources(self, source_ids):
        from .source_preparation import load_terms_for_sources
        return load_terms_for_sources(self, source_ids)

    def eligible(self, case_id):
        return self.scoped(case_id, evidence_only=True)

    def save_run(self, run):
        encoded, payload = source_snapshots.encode(run)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            source_snapshots.store(conn, encoded, payload)
            if parent := run.get("secop_parent_run_id"):
                # El sondeo nunca debe ver un cierre entre la lectura inicial y
                # la publicación de la instantánea que incluye las constancias.
                conn.execute(
                    "UPDATE source_runs SET body=json_set(body,'$.status','superseded') "
                    "WHERE id=? AND case_id=? AND json_extract(body,'$.status')='running'",
                    (parent, run["case_id"]),
                )
                conn.execute(
                    "DELETE FROM source_run_progress WHERE run_id IN "
                    "(SELECT id FROM source_runs WHERE id=? AND case_id=?)",
                    (parent, run["case_id"]),
                )
            conn.execute(
                "INSERT INTO source_runs VALUES (?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (run["id"], run["case_id"], json.dumps(encoded)),
            )
            self._save_run_progress(conn, run)

    @staticmethod
    def _save_run_progress(conn, run):
        # El catálogo inmutable puede contener miles de fuentes. El progreso no
        # debe volver a serializarlo ni escribirlo por cada lote/petición.
        compact = source_snapshots.compact(run)
        conn.execute(
            "INSERT INTO source_run_progress(run_id,body) "
            "SELECT id,? FROM source_runs WHERE id=? AND case_id=? "
            "ON CONFLICT(run_id) DO UPDATE SET body=excluded.body",
            (json.dumps(compact), run["id"], run["case_id"]),
        )

    def save_run_progress(self, run):
        with self.connect() as conn:
            self._save_run_progress(conn, run)

    def latest_run(self, case_id, *, compact=False):
        with self.connect() as conn:
            conn.execute("BEGIN")
            # Las ejecuciones anteriores a esta tabla siguen siendo legibles.
            fields = ("COALESCE(p.body,json_remove(r.body,'$.source_snapshot',"
                      "'$._source_snapshot_sha256'))" if compact else "r.body,p.body,r.id")
            row = conn.execute(
                f"SELECT {fields} FROM source_runs r "
                "LEFT JOIN source_run_progress p ON p.run_id=r.id "
                "WHERE r.case_id=? ORDER BY r.rowid DESC LIMIT 1",
                (case_id,),
            ).fetchone()
            if not row:
                return None
            run = json.loads(row[0])
            if compact:
                return run
            run = source_snapshots.hydrate(conn, run, row[2], case_id)
            if row[1]:
                run.update(source_snapshots.compact(json.loads(row[1])))
            return run

    def recover(self):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # Do not deserialize completed catalogs or reserialize the snapshot on restart.
            ids = conn.execute(
                "SELECT r.id FROM source_runs r LEFT JOIN source_run_progress p ON p.run_id=r.id "
                "WHERE json_extract(COALESCE(p.body,r.body),'$.status')='running'"
            ).fetchall()
            for run_id, in ids:
                raw, progress = conn.execute(
                    "SELECT r.body,p.body FROM source_runs r "
                    "LEFT JOIN source_run_progress p ON p.run_id=r.id WHERE r.id=?", (run_id,),
                ).fetchone()
                run = json.loads(raw)
                if progress:
                    run.update(source_snapshots.compact(json.loads(progress)))
                run.update(
                    status="error",
                    error="La búsqueda se interrumpió. Reintenta para recuperar el avance.",
                )
                conn.execute("UPDATE source_runs SET body=? WHERE id=?", (json.dumps(run), run_id))
                self._save_run_progress(conn, run)
