"""Curaduría auditable de vigencias normativas sobre el corpus unificado en disco.

Marca ``catalog_validity = 'current'`` únicamente en normas oficiales del catálogo
activo sin marcas de borrador/obsolescencia y sin derogatoria integral detectada
por una norma posterior del propio corpus. Conserva un historial auditable en
``validity_audit`` para inspección o reversión completa.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .corpus_entities import fold_ascii
from .corpus_master import open_corpus_master
from .corpus_text import open_corpus_text

_RE_NON_STATUTE_OR_DRAFT = re.compile(
    r"\b(?:"
    r"borrador|propuesta|proyecto\s+de\s+(?:acuerdo|decreto|resolucion|ley|politica)|"
    r"derogad[oa]s?|obsolet[oa]s?|no\s+vigente|anulad[oa]s?|reemplazad[oa]s?|"
    r"acuerdo\s+de\s+(?:pago|confidencialidad|grant)|"
    r"acuerdo\s+co[-\s]?investigacion|acuerdo\s+propiedad\s+intelectual|"
    r"concepto\s+juridico|administrator\s+guide|"
    r"abono\s+acuerdo\s+de\s+pago|adennda\s+al\s+acuerdo|"
    r"resumen\s+y\s+observaciones"
    r")\b",
    re.IGNORECASE,
)

_RE_OFFICIAL_NORM_SIGNAL = re.compile(
    r"\b(?:"
    r"ley(?:es)?|decreto(?:s)?|constitucion|estatuto(?:s)?|reglamento(?:s)?|politica(?:s)?|"
    r"acuerdo\s*(?:superior|academico|de\s+consejo|de\s+facultad|del\s+consejo|\d{1,5})|"
    r"resolucion(?:es)?\s*(?:rectoral|superior|academica|administrativa|de\s+decanat\w*|de\s+vicerrectoria|\d{1,6})|"
    r"circular(?:es)?|procedimiento(?:s)?|instructivo(?:s)?|directriz|directrices|guia(?:s)?|iso\s+\d+|"
    r"manual\s+de\s+(?:calidad|contratacion|funciones|politicas?|procedimientos?|operacion)|"
    r"(?:as|aa|rr|rs|acf|af)\s*[n°º.]?\s*\d{1,6}|"
    r"[a-z]{2}[-\s]+(?:pr|in|gu|po|fo|ma)[-\s]+\d{2}"
    r")\b",
    re.IGNORECASE,
)

_RE_PROCEDURE_VERSION = re.compile(
    r"\b([a-z]{2}[-\s]+(?:pr|in|gu|po|ma)[-\s]+\d{2})\b.*?\bv(?:ersion)?\s*0?(\d{1,2})\b",
    re.IGNORECASE,
)

_NORM_KIND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "acuerdo_superior",
        re.compile(
            r"\b(?:acuerdo\s+superior|as)\s*(?:n[o°º.]?\s*)?0*(\d{1,5})\s*"
            r"(?:de|del|/|-)?\s*(?:[\w\s]{0,25}?)?((?:19|20)\d{2})\b",
            re.IGNORECASE,
        ),
    ),
    (
        "acuerdo_academico",
        re.compile(
            r"\b(?:acuerdo\s+academico|aa)\s*(?:n[o°º.]?\s*)?0*(\d{1,5})\s*"
            r"(?:de|del|/|-)?\s*(?:[\w\s]{0,25}?)?((?:19|20)\d{2})\b",
            re.IGNORECASE,
        ),
    ),
    (
        "acuerdo_facultad",
        re.compile(
            r"\b(?:acuerdo\s+(?:de\s+|del\s+)?consejo\s+de\s+facultad|acf)\s*"
            r"(?:n[o°º.]?\s*)?0*(\d{1,5})\s*(?:de|del|/|-)?\s*(?:[\w\s]{0,25}?)?((?:19|20)\d{2})\b",
            re.IGNORECASE,
        ),
    ),
    (
        "resolucion_rectoral",
        re.compile(
            r"\b(?:resolucion\s+rectoral|rr)\s*(?:n[o°º.]?\s*)?0*(\d{1,6})\s*"
            r"(?:de|del|/|-)?\s*(?:[\w\s]{0,25}?)?((?:19|20)\d{2})\b",
            re.IGNORECASE,
        ),
    ),
    (
        "ley",
        re.compile(
            r"\bley\s*(?:n[o°º.]?\s*)?0*(\d{1,5})\s*"
            r"(?:de|del|/|-)?\s*(?:[\w\s]{0,25}?)?((?:19|20)\d{2})\b",
            re.IGNORECASE,
        ),
    ),
    (
        "decreto",
        re.compile(
            r"\bdecreto(?:\s+(?:ley|unico|reglamentario))?\s*(?:n[o°º.]?\s*)?0*(\d{1,5})\s*"
            r"(?:de|del|/|-)?\s*(?:[\w\s]{0,25}?)?((?:19|20)\d{2})\b",
            re.IGNORECASE,
        ),
    ),
)

_RE_FULL_DEROGATION = re.compile(
    r"\b(?:derog(?:a|ase|anse|uese|uense)|sustituy(?:e|ase)\s+integramente|subrog(?:a|ase))\s+"
    r"(?:en\s+su\s+totalidad\s+|integramente\s+|expresamente\s+)?(?:el\s+|la\s+)?"
    r"(acuerdo\s+superior|acuerdo\s+academico|acuerdo\s+(?:de\s+|del\s+)?consejo\s+de\s+facultad|"
    r"resolucion\s+rectoral|ley|decreto)\s*(?:n[o°º.]?\s*)?0*(\d{1,6})\s*"
    r"(?:de|del)\s*(?:[\w\s]{0,25}?)?((?:19|20)\d{2})\b",
    re.IGNORECASE,
)

_RE_PARTIAL_ARTICLE_PREFIX = re.compile(
    r"\b(?:articulo|art\.?|paragrafo|numeral|literal|inciso)\s+\d*\s*(?:del|de\s+la)?\s*$",
    re.IGNORECASE,
)


def _norm_key_from_kind(kind_text: str) -> str:
    folded = fold_ascii(kind_text).lower()
    if "superior" in folded:
        return "acuerdo_superior"
    if "academico" in folded:
        return "acuerdo_academico"
    if "facultad" in folded:
        return "acuerdo_facultad"
    if "rectoral" in folded:
        return "resolucion_rectoral"
    if "ley" in folded:
        return "ley"
    return "decreto"


def _extract_primary_norm_id(title: str, page1_text: str) -> tuple[str, int, int] | None:
    """Identifica el tipo, número y año de la norma principal de un documento."""
    for probe in (fold_ascii(title), fold_ascii(page1_text[:1200])):
        if not probe.strip():
            continue
        for kind, pattern in _NORM_KIND_PATTERNS:
            m = pattern.search(probe)
            if m:
                try:
                    return (kind, int(m.group(1)), int(m.group(2)))
                except ValueError:
                    continue
    return None


def _extract_procedure_version(title: str) -> tuple[str, int] | None:
    m = _RE_PROCEDURE_VERSION.search(fold_ascii(title))
    if not m:
        return None
    code = re.sub(r"[\s-]+", "-", m.group(1).upper()).strip("-")
    return code, int(m.group(2))


def _find_full_derogations(text: str) -> list[tuple[str, int, int]]:
    folded = fold_ascii(text)
    found: list[tuple[str, int, int]] = []
    for m in _RE_FULL_DEROGATION.finditer(folded):
        # Excluir derogatorias parciales de un solo artículo/numeral.
        before = folded[max(0, m.start() - 40):m.start()]
        if _RE_PARTIAL_ARTICLE_PREFIX.search(before):
            continue
        kind = _norm_key_from_kind(m.group(1))
        try:
            key = (kind, int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        if key not in found:
            found.append(key)
    return found


def _ensure_audit_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS validity_audit (
            audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id TEXT NOT NULL,
            prev_validity TEXT NOT NULL,
            new_validity TEXT NOT NULL,
            validity_origin TEXT NOT NULL DEFAULT 'inferred',
            reason TEXT NOT NULL,
            related_doc_ids_json TEXT NOT NULL,
            curated_at TEXT NOT NULL
        )
        """
    )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(validity_audit)")}
    if "validity_origin" not in cols:
        conn.execute(
            "ALTER TABLE validity_audit ADD COLUMN validity_origin TEXT NOT NULL DEFAULT 'inferred'"
        )


def curate_normative_validity(
    master_db: Path,
    text_db: Path,
    norm_db: Path | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Evalúa y actualiza `catalog_validity` de las normas del corpus con registro auditable."""
    now_iso = datetime.now(timezone.utc).isoformat()
    m_conn = open_corpus_master(master_db, readonly=dry_run)
    t_conn = open_corpus_text(text_db, readonly=True)
    try:
        rows = m_conn.execute(
            """
            SELECT d.doc_id, d.title, MIN(l.original_filename) AS original_filename,
                   d.lane, d.doc_family, d.extract_status, d.catalog_validity,
                   GROUP_CONCAT(DISTINCT l.collection_id) AS collections
            FROM documents d
            JOIN document_locations l ON l.doc_id = d.doc_id AND l.is_active = 1
            WHERE d.is_latest = 1
              AND d.sensitivity != 'restricted_pii'
              AND l.sensitivity_override != 'restricted_pii'
              AND (d.lane = 'normative' OR d.doc_family = 'norm')
            GROUP BY d.doc_id
            ORDER BY d.doc_id
            """
        ).fetchall()

        # Recopila texto inicial y final (donde suelen estar las cláusulas de vigencia/derogatoria).
        doc_texts: dict[str, tuple[str, str]] = {}
        for row in rows:
            did = row["doc_id"]
            pages = t_conn.execute(
                "SELECT page_no, literal_text FROM document_pages "
                "WHERE doc_id = ? ORDER BY page_no",
                (did,),
            ).fetchall()
            if not pages:
                doc_texts[did] = ("", "")
                continue
            head = "\n".join((p["literal_text"] or "") for p in pages[:2])
            tail = (
                "\n".join((p["literal_text"] or "") for p in pages[-2:])
                if len(pages) > 2
                else head
            )
            doc_texts[did] = (head, f"{head}\n{tail}")

        # 1) Mapea identificadores normativos y versiones de procedimientos.
        norm_identities: dict[str, tuple[str, int, int]] = {}
        proc_versions: dict[str, list[tuple[int, str, str]]] = {}
        for row in rows:
            did = row["doc_id"]
            title = row["title"] or row["original_filename"] or ""
            head_text = doc_texts[did][0]
            ident = _extract_primary_norm_id(title, head_text)
            if ident is not None:
                norm_identities[did] = ident
            pv = _extract_procedure_version(title)
            if pv is not None:
                code, ver = pv
                proc_versions.setdefault(code, []).append((ver, did, row["extract_status"] or ""))

        # 2) Detecta derogatorias integrales cruzadas entre normas del propio corpus.
        derogated_by: dict[tuple[str, int, int], list[str]] = {}
        for row in rows:
            did = row["doc_id"]
            if row["extract_status"] not in {"ready", "partial"}:
                continue
            repealer_ident = norm_identities.get(did)
            repealer_year = repealer_ident[2] if repealer_ident else 9999
            for target_key in _find_full_derogations(doc_texts[did][1]):
                if repealer_ident == target_key:
                    continue
                if target_key[2] > repealer_year:
                    continue
                derogated_by.setdefault(target_key, []).append(did)

        # Versiones anteriores de procedimientos con una versión superior lista.
        superseded_procs: dict[str, list[str]] = {}
        for _code, entries in proc_versions.items():
            ready_versions = [(v, d) for v, d, st in entries if st in {"ready", "partial"}]
            if len(ready_versions) < 2:
                continue
            max_ver = max(v for v, _ in ready_versions)
            newest_ids = [d for v, d in ready_versions if v == max_ver]
            for v, d, _st in entries:
                if v < max_ver:
                    superseded_procs[d] = newest_ids

        decisions: list[dict[str, Any]] = []
        counts = {"current": 0, "unknown": 0, "superseded": 0}
        derogation_hits = 0

        for row in rows:
            did = row["doc_id"]
            title = row["title"] or row["original_filename"] or ""
            fname = row["original_filename"] or ""
            prev_val = row["catalog_validity"] or "unknown"
            probe = re.sub(r"[_+.-]+", " ", fold_ascii(f"{title} {fname}"))
            probe = re.sub(r"([a-z])([A-Z])", r"\1 \2", probe)
            ident = norm_identities.get(did)

            new_val = "unknown"
            origin = "inferred"
            reason = "unclassified_normative_document"
            related: list[str] = []

            if prev_val == "superseded":
                # Jamás revertir una decisión previa de vigencia sustituida/derogada.
                new_val = "superseded"
                origin = "preserved_human_or_prior"
                reason = "preserved_prior_superseded_validity"
            elif did in superseded_procs:
                new_val = "superseded"
                reason = "superseded_by_newer_procedure_version"
                related = superseded_procs[did]
            elif _RE_NON_STATUTE_OR_DRAFT.search(probe):
                new_val = "unknown"
                reason = "draft_or_non_statute_marker"
            elif ident and ident in derogated_by:
                new_val = "unknown"
                reason = "explicit_derogation_detected_in_corpus"
                related = sorted(set(derogated_by[ident]))
                derogation_hits += 1
            elif row["extract_status"] not in {"ready", "partial"}:
                new_val = "unknown"
                reason = "text_not_ready"
            elif _RE_OFFICIAL_NORM_SIGNAL.search(probe) or ident is not None:
                new_val = "current"
                reason = "curated_active_normative_catalog_no_derogation"

            counts[new_val] += 1
            decisions.append(
                {
                    "doc_id": did,
                    "title": title,
                    "prev_validity": prev_val,
                    "new_validity": new_val,
                    "validity_origin": origin,
                    "reason": reason,
                    "related_doc_ids": related,
                }
            )

        updated_norm_docs = 0
        if not dry_run:
            _ensure_audit_table(m_conn)
            with m_conn:
                for dec in decisions:
                    if dec["new_validity"] != dec["prev_validity"]:
                        m_conn.execute(
                            "UPDATE documents SET catalog_validity = ?, updated_at = ? "
                            "WHERE doc_id = ?",
                            (dec["new_validity"], now_iso, dec["doc_id"]),
                        )
                    m_conn.execute(
                        "INSERT INTO validity_audit("
                        "doc_id, prev_validity, new_validity, validity_origin, reason, "
                        "related_doc_ids_json, curated_at"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            dec["doc_id"],
                            dec["prev_validity"],
                            dec["new_validity"],
                            dec["validity_origin"],
                            dec["reason"],
                            json.dumps(dec["related_doc_ids"], ensure_ascii=False),
                            now_iso,
                        ),
                    )

            if norm_db is not None and Path(norm_db).is_file():
                n_conn = sqlite3.connect(str(norm_db), timeout=30)
                try:
                    by_doc = {d["doc_id"]: d["new_validity"] for d in decisions}
                    with n_conn:
                        for did, val in by_doc.items():
                            cur = n_conn.execute(
                                "UPDATE norm_documents SET catalog_validity = ? "
                                "WHERE (source_id_origen = ? OR document_id = ?) "
                                "AND COALESCE(catalog_validity, 'unknown') != 'superseded'",
                                (val, did, did),
                            )
                            updated_norm_docs += cur.rowcount
                finally:
                    n_conn.close()

        return {
            "dry_run": dry_run,
            "total_normative": len(rows),
            "marked_current": counts["current"],
            "kept_unknown": counts["unknown"],
            "marked_superseded": counts["superseded"],
            "derogations_detected": derogation_hits,
            "synced_norm_documents": updated_norm_docs,
            "kept_unknown_samples": [
                {"doc_id": d["doc_id"], "title": d["title"], "reason": d["reason"]}
                for d in decisions
                if d["new_validity"] == "unknown"
            ][:20],
            "superseded_samples": [
                {"doc_id": d["doc_id"], "title": d["title"], "related": d["related_doc_ids"]}
                for d in decisions
                if d["new_validity"] == "superseded"
            ][:10],
        }
    finally:
        t_conn.close()
        m_conn.close()
