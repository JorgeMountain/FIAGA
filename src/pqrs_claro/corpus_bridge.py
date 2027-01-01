"""Puente de solo lectura entre FIAGA (`SourceLibrary`/`SourceService`) y el corpus unificado.

Permite que FIAGA consulte, visualice originales, valide citas byte a byte y controle
permisos por colección directamente sobre `corpus_master.sqlite`, `corpus_text.sqlite`,
`tabular_store.sqlite` y `normativa_estructurada.sqlite` sin duplicar decenas de GB en
`data/biblioteca.sqlite` ni cargar el corpus entero en RAM.

Invariantes obligatorios:
- 0 fugas PII (`sensitivity != 'restricted_pii'` en todas las consultas y colecciones).
- Solo lectura estricta sobre el corpus y los repositorios de disco (`?mode=ro`).
- Verificación de SHA-256 del archivo original en disco antes de entregarlo o reconciliarlo.
- Respeto absoluto de `allowed_collection_ids` y `case_id` en cada lectura.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any

from .corpus_master import open_corpus_master
from .corpus_tabular import open_tabular_store
from .corpus_text import open_corpus_text
from .generation_cache import Versions
from .models import DomainError
from .text_trust import attach_review_metadata, localized_clean_pages
from .unified_retriever import _map_doc_to_fiaga_category, _stable_files

_RE_TEXT_CHUNK = re.compile(r"^(doc_[0-9a-f]+):(\d+):(\d+):(\d+)$")
_RE_TAB_CHUNK = re.compile(r"^(doc_[0-9a-f]+):s(\d+):r(\d+)$")
_PREVIEW_ROWS_PER_SHEET = 300


def _win_long(path: Path) -> str:
    raw = str(path.resolve())
    if os.name == "nt" and len(raw) >= 248 and not raw.startswith("\\\\?\\"):
        return "\\\\?\\" + raw
    return raw


def _sha256_path(path: Path) -> str:
    h = hashlib.sha256()
    with open(_win_long(path), "rb") as fh:
        while block := fh.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def _relative_original(base: Path, relative: str) -> Path:
    """El catálogo asocia un original a una raíz, nunca a una ruta arbitraria."""
    suffix = Path(relative)
    root = base.resolve()
    if suffix.anchor or ".." in suffix.parts:
        raise DomainError("Ruta de original inválida en el catálogo.")
    path = (root / suffix).resolve()
    if not path.is_relative_to(root):
        raise DomainError("El original está fuera del repositorio autorizado.")
    return path


def _check_library_version(root: Path, rec: dict) -> dict[str, Any]:
    """Reconciliar el identificador inmutable doc_* con la edición de la biblioteca."""
    relative = Path(rec["storage_path"])
    parts = relative.parts
    if (
        len(parts) != 3
        or parts[0] != "library"
        or parts[2] != "original" + rec["ext"]
        or rec["external_id"] != f"biblioteca:{parts[1]}"
    ):
        raise DomainError("La ruta no corresponde a la fuente de la biblioteca.")
    db = _relative_original(root, "biblioteca.sqlite")
    try:
        tags = json.loads(rec["source_tags_json"])
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            row = conn.execute(
                """SELECT s.document_id, s.version, s.body FROM sources s
                   WHERE s.id=? AND s.version=(SELECT max(version) FROM sources
                                              WHERE document_id=s.document_id)""",
                (parts[1],),
            ).fetchone()
        body = json.loads(row[2]) if row else None
    except (sqlite3.Error, TypeError, ValueError) as exc:
        raise DomainError("No se pudo comprobar la edición de la biblioteca.") from exc
    if (
        not isinstance(tags, dict)
        or not isinstance(body, dict)
        or (row[0], row[1]) != (tags.get("document_id"), tags.get("version"))
        or body.get("id") != parts[1]
        or body.get("sha256") != rec["sha256"]
        or body.get("document_id") != row[0]
        or body.get("version") != row[1]
        or body.get("case_id") != rec["case_id"]
        or (body.get("collection_id") or "normativa-biblioteca") != rec["collection_id"]
        or body.get("validity") in {"superseded", "repealed"}
        or body.get("review_status") == "rejected"
        or body.get("is_latest") is False
    ):
        raise DomainError("Fuente, permisos o edición distintos en la biblioteca de originales.")
    return body


class UnifiedCorpusBridge:
    """Adaptador de solo lectura sobre el directorio del corpus unificado en disco."""

    def __init__(self, corpus_dir: Path, *, library_data_dir: Path | None = None) -> None:
        self.corpus_dir = Path(corpus_dir)
        self.library_data_dir = Path(library_data_dir) if library_data_dir is not None else None
        self.master_db = self.corpus_dir / "corpus_master.sqlite"
        self.text_db = self.corpus_dir / "corpus_text.sqlite"
        self.tabular_db = self.corpus_dir / "tabular_store.sqlite"
        self.norm_db = self.corpus_dir / "normativa_estructurada.sqlite"
        self._summaries = Versions(limit=40)

    def _summary(self, key, compute, paths):
        """Solo metadatos. La entrega de originales siempre revalida acceso y SHA."""
        stamp = _stable_files(*paths)
        if stamp is None:
            return compute()
        cached = self._summaries.get((key, stamp))
        if cached is not None and _stable_files(*paths) == stamp:
            return cached
        value = compute()
        if _stable_files(*paths) == stamp:
            self._summaries.store((key, stamp), value)
        return value

    def is_ready(self) -> bool:
        return self.master_db.is_file() and self.text_db.is_file()

    def fingerprint(self) -> dict[str, Any]:
        paths = (self.master_db, self.text_db, self.norm_db, self.tabular_db,
                 self.corpus_dir / "sap_links.sqlite", self.corpus_dir / "document_links.sqlite")
        return self._summary("fingerprint", self._fingerprint,
                             tuple(path for path in paths if path.is_file()))

    def _fingerprint(self) -> dict[str, Any]:
        """Huella determinística y rápida del estado actual del corpus en disco."""
        files: dict[str, Any] = {}
        for key, path in (
            ("master", self.master_db),
            ("text", self.text_db),
            ("tabular", self.tabular_db),
            ("norm", self.norm_db),
            ("sap", self.corpus_dir / "sap_links.sqlite"),
            ("links", self.corpus_dir / "document_links.sqlite"),
        ):
            if path.is_file():
                st = path.stat()
                files[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
                # Una escritura confirmada en WAL puede ser visible sin haber
                # modificado todavía el archivo principal. Ignorar WAL vacíos.
                try:
                    wal = Path(f"{path}-wal").stat()
                except FileNotFoundError:
                    pass
                else:
                    if wal.st_size:
                        files[key]["wal"] = {"size": wal.st_size, "mtime_ns": wal.st_mtime_ns}
            else:
                files[key] = None

        doc_count = 0
        latest_update = None
        if self.master_db.is_file():
            m_conn = open_corpus_master(self.master_db, readonly=True)
            try:
                row = m_conn.execute(
                    "SELECT COUNT(*), MAX(updated_at) FROM documents "
                    "WHERE sensitivity != 'restricted_pii'"
                ).fetchone()
                if row:
                    doc_count = int(row[0] or 0)
                    latest_update = row[1]
            finally:
                m_conn.close()

        norm_digest = None
        if self.norm_db.is_file():
            uri = f"file:{self.norm_db.resolve().as_posix()}?mode=ro"
            n_conn = sqlite3.connect(uri, uri=True)
            try:
                row = n_conn.execute(
                    "SELECT value FROM norm_meta WHERE key = 'generation_digest'"
                ).fetchone()
                if row:
                    norm_digest = row[0]
            except sqlite3.OperationalError:
                pass
            finally:
                n_conn.close()

        return {
            "corpus_dir": str(self.corpus_dir.resolve()),
            "files": files,
            "doc_count": doc_count,
            "latest_update": latest_update,
            "norm_generation_digest": norm_digest,
        }

    def collections(self) -> list[dict[str, Any]]:
        return self._summary("collections", self._collections, (self.master_db,))

    def _collections(self) -> list[dict[str, Any]]:
        """Lista colecciones no-PII del corpus en el formato esperado por la UI de FIAGA."""
        if not self.master_db.is_file():
            return []
        m_conn = open_corpus_master(self.master_db, readonly=True)
        try:
            col_rows = m_conn.execute(
                """
                SELECT collection_id, title, domain_lane, description,
                       default_sensitivity, enabled_by_default
                FROM collections
                WHERE default_sensitivity != 'restricted_pii'
                  AND collection_id != 'restringido-pii'
                ORDER BY collection_id
                """
            ).fetchall()

            doc_rows = m_conn.execute(
                """
                SELECT l.collection_id, d.doc_id, d.extract_status
                FROM document_locations l
                JOIN documents d ON d.doc_id = l.doc_id
                WHERE l.is_active = 1
                  AND d.is_latest = 1
                  AND d.sensitivity != 'restricted_pii'
                  AND l.sensitivity_override != 'restricted_pii'
                  AND d.catalog_validity != 'superseded'
                """
            ).fetchall()

            dossier_rows = m_conn.execute(
                """
                SELECT l.collection_id, COUNT(DISTINCT dd.dossier_id) AS groups
                FROM document_locations l
                JOIN documents d ON d.doc_id = l.doc_id
                JOIN document_dossiers dd ON dd.doc_id = d.doc_id
                WHERE l.is_active = 1
                  AND d.sensitivity != 'restricted_pii'
                  AND l.sensitivity_override != 'restricted_pii'
                GROUP BY l.collection_id
                """
            ).fetchall()
            group_counts = {r["collection_id"]: int(r["groups"]) for r in dossier_rows}

            seen_col_doc: set[tuple[str, str]] = set()
            totals: Counter[str] = Counter()
            status_counts: dict[str, Counter[str]] = {}
            for r in doc_rows:
                cid, did, st = r["collection_id"], r["doc_id"], r["extract_status"] or "pending"
                if (cid, did) in seen_col_doc:
                    continue
                seen_col_doc.add((cid, did))
                totals[cid] += 1
                bucket = status_counts.setdefault(cid, Counter())
                if st == "ready":
                    bucket["ready"] += 1
                elif st == "partial":
                    bucket["partial"] += 1
                elif st in {"pending", "needs_ocr", "pending_conversion"}:
                    bucket["pending"] += 1
                else:
                    bucket["unsupported"] += 1

            result: list[dict[str, Any]] = []
            for r in col_rows:
                cid = r["collection_id"]
                total = totals.get(cid, 0)
                if total == 0:
                    continue
                label = r["title"] or cid
                result.append(
                    {
                        "id": cid,
                        "name": label,
                        "title": label,
                        "domain_lane": r["domain_lane"],
                        "description": (
                            r["description"] or f"Colección del corpus unificado ({cid})"
                        ),
                        "origin": "unified_corpus",
                        "read_only": True,
                        "default_at_intake": bool(r["enabled_by_default"]),
                        "source_count": total,
                        "group_count": group_counts.get(cid, 0),
                        "extraction_counts": dict(status_counts.get(cid, {})),
                    }
                )
            return result
        finally:
            m_conn.close()

    def collection_ids(self) -> set[str]:
        return {c["id"] for c in self.collections()}

    def default_intake_collection_ids(self) -> list[str]:
        return sorted(c["id"] for c in self.collections() if c.get("default_at_intake"))

    def eligible_doc_count(
        self,
        case_id: str | None,
        allowed_collections: Iterable[str],
    ) -> int:
        cols = sorted(
            {
                c.strip()
                for c in allowed_collections
                if c and c.strip() and c.strip() != "restringido-pii"
            }
        )
        if not cols or not self.master_db.is_file():
            return 0
        return self._summary(
            ("count", case_id, tuple(cols)), lambda: self._count(case_id, cols),
            (self.master_db,),
        )

    def _count(self, case_id, cols):
        m_conn = open_corpus_master(self.master_db, readonly=True)
        try:
            ph = ",".join("?" for _ in cols)
            params: list[Any] = [*cols]
            case_clause = "AND d.case_id IS NULL"
            if case_id is not None:
                case_clause = "AND (d.case_id IS NULL OR d.case_id = ?)"
                params.append(case_id)
            row = m_conn.execute(
                f"""
                SELECT COUNT(DISTINCT d.doc_id)
                FROM documents d
                JOIN document_locations l ON l.doc_id = d.doc_id AND l.is_active = 1
                WHERE l.collection_id IN ({ph})
                  AND d.sensitivity != 'restricted_pii'
                  AND l.sensitivity_override != 'restricted_pii'
                  AND d.is_latest = 1
                  AND d.catalog_validity != 'superseded'
                  AND d.extract_status IN ('ready', 'partial')
                  {case_clause}
                """,
                params,
            ).fetchone()
            return int(row[0] or 0) if row else 0
        finally:
            m_conn.close()

    def has_source(self, source_id: str) -> bool:
        if not isinstance(source_id, str) or not source_id.startswith("doc_"):
            return False
        if not self.master_db.is_file():
            return False
        m_conn = open_corpus_master(self.master_db, readonly=True)
        try:
            row = m_conn.execute(
                "SELECT 1 FROM documents WHERE doc_id = ? AND sensitivity != 'restricted_pii'",
                (source_id,),
            ).fetchone()
            return row is not None
        finally:
            m_conn.close()

    def _query_doc_record(
        self,
        m_conn: sqlite3.Connection,
        source_id: str,
        *,
        case_id: str | None,
        allowed_collections: Iterable[str] | None,
        allow_superseded: bool = False,
    ) -> dict[str, Any] | None:
        params: list[Any] = [source_id]
        col_clause = ""
        if allowed_collections is not None:
            cols = sorted(
                {
                    c.strip()
                    for c in allowed_collections
                    if c and c.strip() and c.strip() != "restringido-pii"
                }
            )
            if not cols:
                return None
            col_ph = ",".join("?" for _ in cols)
            # Buscar los alias del documento antes de filtrar la colección. Con una
            # sola colección el índice por colección recorre todo el Archivo general.
            col_clause = f"AND +l.collection_id IN ({col_ph})"
            params.extend(cols)
        case_clause = "AND d.sensitivity != 'case_private'"
        if case_id is not None:
            case_clause = (
                "AND (d.sensitivity != 'case_private' "
                "OR (d.case_id IS NOT NULL AND d.case_id = ?))"
            )
            params.append(case_id)
        val_clause = "" if allow_superseded else "AND d.catalog_validity != 'superseded'"

        row = m_conn.execute(
            f"""
            SELECT d.doc_id, d.sha256, d.title, d.ext, d.bytes, d.doc_family, d.lane,
                   d.unit_or_issuer, d.year, d.sensitivity, d.catalog_validity,
                   d.is_latest, d.case_id, d.extract_status, d.extractor_version,
                   d.needs_review, d.extracted_at, d.created_at,
                   l.collection_id, l.logical_path, l.storage_path, l.original_filename,
                   r.base_path, r.root_id, r.connector_type, r.is_readonly, r.config_json,
                   l.source_tags_json, l.external_id, d.doc_date
            FROM documents d
            JOIN document_locations l ON l.doc_id = d.doc_id AND l.is_active = 1
            LEFT JOIN storage_roots r ON r.root_id = l.root_id
            WHERE d.doc_id = ?
              AND d.sensitivity != 'restricted_pii'
              AND l.sensitivity_override != 'restricted_pii'
              AND d.is_latest = 1
              {val_clause}
              {col_clause}
              {case_clause}
            ORDER BY CASE WHEN l.storage_path IS NOT NULL THEN 0 ELSE 1 END, l.loc_id
            LIMIT 1
            """,
            params,
        ).fetchone()
        from .financial_access import in_scope

        if not (row and in_scope(m_conn, row)):
            return None
        rec = dict(row)
        if rec.get("needs_review"):
            attach_review_metadata(m_conn, {rec["doc_id"]: rec})
        return rec

    @staticmethod
    def _to_source_body(
        rec: dict[str, Any], *, current_case_id: str | None = None
    ) -> dict[str, Any]:
        ext = str(rec.get("ext") or "").lower()
        other_case_antecedent = bool(rec.get("case_id") and rec["case_id"] != current_case_id)
        if other_case_antecedent:
            category = (
                "historical_response"
                if rec.get("doc_family") in {"ticket_article", "correspondence", "oficio"}
                else "historical_attachment"
            )
        else:
            category = _map_doc_to_fiaga_category(
                rec["lane"], rec["doc_family"], rec["title"], rec["logical_path"]
            )
        location_kind = "page" if ext == ".pdf" else "section"
        if rec["lane"] == "tabular":
            category = "historical_attachment"
            location_kind = "section"
        origin = rec["unit_or_issuer"] or f"Corpus unificado ({rec['collection_id']})"
        if other_case_antecedent:
            origin = f"Antecedente de expediente {rec['case_id']} · {origin}"
        return {
            "id": rec["doc_id"],
            "document_id": rec["doc_id"],
            "version": 1,
            "sha256": rec["sha256"],
            "title": rec["title"],
            "filename": rec["original_filename"],
            "category": category,
            "origin": origin,
            "collection_id": rec["collection_id"],
            "case_id": None if other_case_antecedent else rec["case_id"],
            "origin_case_id": rec["case_id"],
            "validity": rec["catalog_validity"] or "unknown",
            "review_status": "pending",
            "is_latest": bool(rec["is_latest"]),
            "extraction_status": rec["extract_status"] or "ready",
            "extraction_revision": rec["extractor_version"] or "corpus_text_v1.0",
            "extracted_at": rec["extracted_at"],
            "uploaded_at": rec["created_at"],
            "location_kind": location_kind,
            "needs_review": bool(rec["needs_review"]),
            "logical_path": rec["logical_path"],
            "lane": rec["lane"],
            "doc_family": rec["doc_family"],
        }

    def visible_source_ids(
        self,
        source_ids: Iterable[str],
        case_id: str | None,
        allowed_collections: Iterable[str] | None,
    ) -> set[str]:
        wanted = [sid for sid in source_ids if isinstance(sid, str) and sid.startswith("doc_")]
        if not wanted or not self.master_db.is_file():
            return set()
        m_conn = open_corpus_master(self.master_db, readonly=True)
        try:
            visible: set[str] = set()
            for sid in wanted:
                rec = self._query_doc_record(
                    m_conn,
                    sid,
                    case_id=case_id,
                    allowed_collections=allowed_collections,
                    allow_superseded=True,
                )
                if rec is not None:
                    visible.add(sid)
            return visible
        finally:
            m_conn.close()

    def get(
        self,
        source_id: str,
        case_id: str | None = None,
        allowed_collections: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        """Devuelve `{'source': ..., 'pages': [...]}` compatible con `SourceLibrary.get`."""
        if not self.master_db.is_file():
            raise KeyError("Fuente no encontrada en este expediente.")
        m_conn = open_corpus_master(self.master_db, readonly=True)
        try:
            rec = self._query_doc_record(
                m_conn,
                source_id,
                case_id=case_id,
                allowed_collections=allowed_collections,
                allow_superseded=True,
            )
            if rec is None:
                raise KeyError("Fuente no encontrada en este expediente.")
        finally:
            m_conn.close()

        source = self._to_source_body(rec, current_case_id=case_id)
        pages: list[dict[str, Any]] = []
        if rec["lane"] == "tabular" and self.tabular_db.is_file():
            t_conn = open_tabular_store(self.tabular_db, readonly=True)
            try:
                sheets = t_conn.execute(
                    """
                    SELECT sheet_id, sheet_index, sheet_name, row_count
                    FROM workbook_sheets
                    WHERE doc_id = ?
                    ORDER BY sheet_index
                    """,
                    (source_id,),
                ).fetchall()
                for sh in sheets:
                    row_lines = [
                        f"Hoja: {sh['sheet_name']} (filas: {sh['row_count']})"
                    ]
                    rows = t_conn.execute(
                        """
                        SELECT excel_row_num, row_text
                        FROM sheet_rows
                        WHERE sheet_id = ?
                        ORDER BY excel_row_num
                        LIMIT ?
                        """,
                        (sh["sheet_id"], _PREVIEW_ROWS_PER_SHEET),
                    ).fetchall()
                    for r in rows:
                        row_lines.append(f"[Fila {r['excel_row_num']}] {r['row_text']}")
                    pages.append(
                        {
                            "number": int(sh["sheet_index"]),
                            "text": "\n".join(row_lines),
                            "method": "native",
                            "needs_review": source["needs_review"],
                        }
                    )
            finally:
                t_conn.close()
        elif self.text_db.is_file():
            tx_conn = open_corpus_text(self.text_db, readonly=True)
            try:
                clean_pages = localized_clean_pages(tx_conn, {source_id: rec})
                p_rows = tx_conn.execute(
                    """
                    SELECT page_no, method, needs_review, literal_text
                    FROM document_pages
                    WHERE doc_id = ?
                    ORDER BY page_no
                    """,
                    (source_id,),
                ).fetchall()
                for p in p_rows:
                    p_method = p["method"] if p["method"] in {"native", "ocr"} else "native"
                    page_no = int(p["page_no"])
                    page_clean = (source_id, page_no) in clean_pages and p_method == "native"
                    pages.append(
                        {
                            "number": page_no,
                            "text": p["literal_text"],
                            "method": p_method,
                            "needs_review": (
                                False
                                if page_clean
                                else bool(p["needs_review"] or source["needs_review"])
                            ),
                        }
                    )
            finally:
                tx_conn.close()
        return {"source": source, "pages": pages}

    def _original_path(self, rec: dict, *, verify_sha: bool) -> Path:
        if not rec.get("base_path") or not rec.get("storage_path"):
            raise DomainError(
                "El original de esta fuente es solo referencial (sin copia local en disco)."
            )
        root = Path(rec["base_path"])
        path = _relative_original(root, rec["storage_path"])
        if rec["connector_type"] == "biblioteca_sqlite":
            # Tras trasladar un índice, solo la biblioteca declarada puede suplir
            # una ausencia. Nunca ocultar un fichero existente con otra huella.
            if self.library_data_dir is not None and not path.exists():
                root = self.library_data_dir
                path = _relative_original(root, rec["storage_path"])
            _check_library_version(root, rec)
        if not os.path.isfile(_win_long(path)):
            raise DomainError(
                "Falta el original de esta fuente en el repositorio local. Restaura su copia."
            )
        if verify_sha and _sha256_path(path) != rec["sha256"]:
            raise DomainError(
                "El original en disco cambió respecto al catálogo del corpus unificado."
            )
        return path

    def original(
        self,
        source_id: str,
        case_id: str | None = None,
        allowed_collections: Iterable[str] | None = None,
        *,
        verify_sha: bool = True,
        candidate: dict | None = None,
    ) -> Path:
        """Resuelve la ruta original en disco del corpus y verifica su SHA-256."""
        if not self.master_db.is_file():
            raise KeyError("Fuente no encontrada en este expediente.")
        m_conn = open_corpus_master(self.master_db, readonly=True)
        try:
            rec = self._query_doc_record(
                m_conn,
                source_id,
                case_id=case_id,
                allowed_collections=allowed_collections,
                allow_superseded=candidate is None,
            )
            if rec is None:
                raise KeyError("Fuente no encontrada en este expediente.")
        finally:
            m_conn.close()

        if candidate is not None:
            source = self._to_source_body(rec, current_case_id=case_id)
            if (
                candidate.get("source_id") != source_id
                or rec["extract_status"] not in {"ready", "partial"}
                or rec["catalog_validity"] == "repealed"
                or any(candidate.get(k) != source.get(k) for k in (
                    "document_id", "version", "sha256", "collection_id", "case_id"
                ))
            ):
                raise DomainError("El cotejo no corresponde a esta versión de la fuente.")
        return self._original_path(rec, verify_sha=verify_sha)

    def resolve_selected(
        self,
        source_ids: Iterable[str],
        case_id: str | None,
        allowed_collections: Iterable[str],
        *,
        chunk_ids: Iterable[str] | None = None,
        verify_sha: bool = True,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Materializa fuentes y pasajes literales únicamente para los `doc_*` solicitados."""
        wanted = sorted(
            {sid for sid in source_ids if isinstance(sid, str) and sid.startswith("doc_")}
        )
        if not wanted:
            return [], []
        if not self.master_db.is_file():
            raise KeyError("El corpus unificado no está disponible.")

        m_conn = open_corpus_master(self.master_db, readonly=True)
        records: dict[str, dict[str, Any]] = {}
        try:
            for sid in wanted:
                rec = self._query_doc_record(
                    m_conn,
                    sid,
                    case_id=case_id,
                    allowed_collections=allowed_collections,
                    allow_superseded=False,
                )
                if rec is None or rec.get("extract_status") not in {"ready", "partial"}:
                    raise PermissionError(
                        "Una fuente del corpus unificado ya no pertenece al expediente."
                    )
                records[sid] = rec
        finally:
            m_conn.close()

        if verify_sha:
            for rec in records.values():
                base_path, storage_path = rec.get("base_path"), rec.get("storage_path")
                # El conector de biblioteca exige binario. Solo otros conectores
                # pueden aportar registros referenciales sin una copia local.
                if rec["connector_type"] == "biblioteca_sqlite" or (base_path and storage_path):
                    self._original_path(rec, verify_sha=True)

        sources_out = [
            self._to_source_body(records[sid], current_case_id=case_id) for sid in wanted
        ]
        source_by_id = {s["id"]: s for s in sources_out}

        wanted_chunks_by_doc: dict[str, list[str]] = {}
        if chunk_ids is not None:
            for cid in chunk_ids:
                if not isinstance(cid, str):
                    continue
                doc_prefix = cid.split(":", 1)[0]
                if doc_prefix in source_by_id:
                    wanted_chunks_by_doc.setdefault(doc_prefix, []).append(cid)

        chunks_out: list[dict[str, Any]] = []
        seen_chunk_ids: set[str] = set()

        text_docs = [sid for sid in wanted if records[sid]["lane"] != "tabular"]
        if text_docs and self.text_db.is_file():
            tx_conn = open_corpus_text(self.text_db, readonly=True)
            try:
                clean_pages = localized_clean_pages(
                    tx_conn, {sid: records[sid] for sid in text_docs}
                )
                for sid in text_docs:
                    src = source_by_id[sid]
                    explicit = wanted_chunks_by_doc.get(sid)
                    if explicit:
                        page_cache: dict[int, tuple[list[str], str, bool]] = {}
                        for cid in explicit:
                            m_txt = _RE_TEXT_CHUNK.match(cid)
                            if not m_txt:
                                continue
                            _, p_str, ls_str, le_str = m_txt.groups()
                            page_no, l_start, l_end = int(p_str), int(ls_str), int(le_str)
                            if page_no not in page_cache:
                                prow = tx_conn.execute(
                                    "SELECT literal_text, method, needs_review "
                                    "FROM document_pages WHERE doc_id = ? AND page_no = ?",
                                    (sid, page_no),
                                ).fetchone()
                                if not prow:
                                    continue
                                p_method = (
                                    prow["method"]
                                    if prow["method"] in {"native", "ocr"}
                                    else "native"
                                )
                                page_clean = (sid, page_no) in clean_pages and p_method == "native"
                                page_cache[page_no] = (
                                    prow["literal_text"].splitlines(),
                                    p_method,
                                    False
                                    if page_clean
                                    else bool(prow["needs_review"] or src["needs_review"]),
                                )
                            lines, method, needs_rev = page_cache[page_no]
                            if not (1 <= l_start <= l_end <= len(lines)):
                                continue
                            quote = "\n".join(lines[l_start - 1 : l_end])
                            if not quote.strip() or cid in seen_chunk_ids:
                                continue
                            seen_chunk_ids.add(cid)
                            chunks_out.append(
                                {
                                    **src,
                                    "source_id": sid,
                                    "chunk_id": cid,
                                    "page": page_no,
                                    "line_start": l_start,
                                    "line_end": l_end,
                                    "quote": quote,
                                    "method": method,
                                    "needs_review": needs_rev,
                                    **(
                                        {"document_needs_review": True}
                                        if src["needs_review"] and not needs_rev
                                        else {}
                                    ),
                                }
                            )
                    else:
                        rows = tx_conn.execute(
                            """
                            SELECT b.page_no, b.line_start, b.line_end,
                                   p.literal_text, p.method, p.needs_review
                            FROM document_blocks b
                            JOIN document_pages p
                              ON p.doc_id = b.doc_id AND p.page_no = b.page_no
                            WHERE b.doc_id = ?
                            ORDER BY b.seq
                            """,
                            (sid,),
                        ).fetchall()
                        for r in rows:
                            lines = r["literal_text"].splitlines()
                            l_start, l_end = int(r["line_start"]), int(r["line_end"])
                            if not (1 <= l_start <= l_end <= len(lines)):
                                continue
                            quote = "\n".join(lines[l_start - 1 : l_end])
                            page_no = int(r["page_no"])
                            cid = f"{sid}:{page_no}:{l_start}:{l_end}"
                            if not quote.strip() or cid in seen_chunk_ids:
                                continue
                            seen_chunk_ids.add(cid)
                            r_method = (
                                r["method"] if r["method"] in {"native", "ocr"} else "native"
                            )
                            page_clean = (sid, page_no) in clean_pages and r_method == "native"
                            needs_rev = (
                                False
                                if page_clean
                                else bool(r["needs_review"] or src["needs_review"])
                            )
                            chunks_out.append(
                                {
                                    **src,
                                    "source_id": sid,
                                    "chunk_id": cid,
                                    "page": page_no,
                                    "line_start": l_start,
                                    "line_end": l_end,
                                    "quote": quote,
                                    "method": r_method,
                                    "needs_review": needs_rev,
                                    **(
                                        {"document_needs_review": True}
                                        if src["needs_review"] and not needs_rev
                                        else {}
                                    ),
                                }
                            )
            finally:
                tx_conn.close()

        tab_docs = [sid for sid in wanted if records[sid]["lane"] == "tabular"]
        if tab_docs and self.tabular_db.is_file():
            tb_conn = open_tabular_store(self.tabular_db, readonly=True)
            try:
                for sid in tab_docs:
                    src = source_by_id[sid]
                    explicit = wanted_chunks_by_doc.get(sid)
                    sheets = {
                        int(s["sheet_index"]): dict(s)
                        for s in tb_conn.execute(
                            "SELECT sheet_id, sheet_index, sheet_name FROM workbook_sheets "
                            "WHERE doc_id = ?",
                            (sid,),
                        )
                    }
                    if explicit:
                        for cid in explicit:
                            m_tab = _RE_TAB_CHUNK.match(cid)
                            if not m_tab:
                                continue
                            _, s_str, r_str = m_tab.groups()
                            s_idx, r_num = int(s_str), int(r_str)
                            sh = sheets.get(s_idx)
                            if not sh or cid in seen_chunk_ids:
                                continue
                            row_rec = tb_conn.execute(
                                "SELECT row_text FROM sheet_rows "
                                "WHERE sheet_id = ? AND excel_row_num = ?",
                                (sh["sheet_id"], r_num),
                            ).fetchone()
                            if not row_rec:
                                continue
                            quote = (
                                f"Hoja: {sh['sheet_name']} (fila Excel {r_num})\n"
                                f"{row_rec['row_text']}"
                            )
                            seen_chunk_ids.add(cid)
                            chunks_out.append(
                                {
                                    **src,
                                    "source_id": sid,
                                    "chunk_id": cid,
                                    "page": s_idx,
                                    "line_start": r_num,
                                    "line_end": r_num,
                                    "quote": quote,
                                    "method": "native",
                                    "needs_review": src["needs_review"],
                                }
                            )
                    else:
                        for s_idx, sh in sorted(sheets.items()):
                            rows = tb_conn.execute(
                                "SELECT excel_row_num, row_text FROM sheet_rows "
                                "WHERE sheet_id = ? ORDER BY excel_row_num LIMIT 50",
                                (sh["sheet_id"],),
                            ).fetchall()
                            for r in rows:
                                r_num = int(r["excel_row_num"])
                                cid = f"{sid}:s{s_idx}:r{r_num}"
                                if cid in seen_chunk_ids:
                                    continue
                                quote = (
                                    f"Hoja: {sh['sheet_name']} (fila Excel {r_num})\n"
                                    f"{r['row_text']}"
                                )
                                seen_chunk_ids.add(cid)
                                chunks_out.append(
                                    {
                                        **src,
                                        "source_id": sid,
                                        "chunk_id": cid,
                                        "page": s_idx,
                                        "line_start": r_num,
                                        "line_end": r_num,
                                        "quote": quote,
                                        "method": "native",
                                        "needs_review": src["needs_review"],
                                    }
                                )
            finally:
                tb_conn.close()

        return sources_out, chunks_out

    def status(self) -> dict[str, Any]:
        """Resumen de solo lectura para diagnóstico y monitoreo en API."""
        ready = self.is_ready()
        if not ready:
            return {
                "ready": False,
                "corpus_dir": str(self.corpus_dir),
                "collections": [],
            }
        m_conn = open_corpus_master(self.master_db, readonly=True)
        try:
            by_lane = {
                r[0]: int(r[1])
                for r in m_conn.execute(
                    "SELECT lane, COUNT(*) FROM documents "
                    "WHERE sensitivity != 'restricted_pii' GROUP BY lane"
                )
            }
            by_status = {
                r[0]: int(r[1])
                for r in m_conn.execute(
                    "SELECT extract_status, COUNT(*) FROM documents "
                    "WHERE sensitivity != 'restricted_pii' GROUP BY extract_status"
                )
            }
            dossiers = int(m_conn.execute("SELECT COUNT(*) FROM dossiers").fetchone()[0])
            entities = int(m_conn.execute("SELECT COUNT(*) FROM document_entities").fetchone()[0])
        finally:
            m_conn.close()
        cols = self.collections()
        return {
            "ready": True,
            "corpus_dir": str(self.corpus_dir),
            "norm_v2_ready": self.norm_db.is_file(),
            "tabular_ready": self.tabular_db.is_file(),
            "collections_count": len(cols),
            "by_lane": by_lane,
            "by_status": by_status,
            "dossiers_count": dossiers,
            "entities_count": entities,
            "collections": cols,
        }
