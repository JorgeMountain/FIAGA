"""Contrato único de confianza textual por página y rango verificado.

Distingue páginas nativas limpias (incluso dentro de PDF mixtos con otras páginas
escaneadas), pasajes OCR verificados visualmente contra el PDF original por SHA-256
y pasajes pendientes de revisión humana. Nunca convierte ``method='ocr'`` en ``native``
ni sustituye los controles de ámbito, vigencia o aprobación humana.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Mapping
from typing import Any, Literal

_VISION_BLOCKING_FLAGS = (
    "identity_conflict",
    "review_only",
    "partial_extract",
    "row_example",
    "mention_only",
    "locator_only",
)


def visual_range_matches(row: Mapping[str, Any]) -> bool:
    """La comprobación corresponde al rango completo, nunca a otros recortes de la página."""
    audit = row.get("ocr_verification") or {}
    return (
        row.get("ocr_vision_verified") is True
        and row.get("needs_review") is False
        and isinstance(audit, Mapping)
        and audit.get("source_method") == row.get("method")
        and audit.get("method") == "openai_vision"
        and audit.get("verified") is True
        and audit.get("status") == "verified"
        and audit.get("critical_check") == "matched"
        and type(audit.get("confidence")) in (float, int)
        and 0.85 <= audit["confidence"] <= 1
        and type(audit.get("parts_total")) is int
        and audit["parts_total"] > 0
        and not audit.get("mismatches")
        and audit.get("parts_verified") == audit.get("parts_total")
        and all(
            row.get(k) is not None and row[k] == audit.get(k)
            for k in (
                "source_id",
                "sha256",
                "version",
                "page",
                "line_start",
                "line_end",
                "extraction_revision",
                "chunk_id",
            )
        )
    )


def is_vision_verified(source: Mapping[str, Any]) -> bool:
    """Comprueba que el pasaje posee una verificación visual vigente, íntegra y no restringida."""
    if not isinstance(source, Mapping):
        return False
    if source.get("method") not in {"ocr", "native"}:
        return False
    quote = source.get("quote")
    if not isinstance(quote, str) or not quote.strip():
        return False
    if (
        source.get("review_status") == "rejected"
        or source.get("validity") in {"repealed", "superseded"}
        or source.get("is_latest") is False
    ):
        return False
    meta = source.get("retrieval_metadata") or {}
    if any(source.get(k) or meta.get(k) for k in _VISION_BLOCKING_FLAGS):
        return False
    if not visual_range_matches(source):
        return False
    expected_sha = hashlib.sha256(quote.encode("utf-8")).hexdigest()
    return source["ocr_verification"].get("quote_sha256") == expected_sha


def is_verified_ocr(source: Mapping[str, Any]) -> bool:
    """Verdadero únicamente para un fragmento OCR cotejado visualmente en su rango exacto."""
    return (
        isinstance(source, Mapping)
        and source.get("method") == "ocr"
        and is_vision_verified(source)
    )


def has_trusted_text(source: Mapping[str, Any]) -> bool:
    """Acepta texto nativo limpio o texto OCR con verificación visual vigente e íntegra."""
    if not isinstance(source, Mapping) or source.get("needs_review") is not False:
        return False
    if source.get("method") == "native":
        return True
    return is_verified_ocr(source)


def apply_visual_verdict(row: Mapping[str, Any], audit: Mapping[str, Any]) -> dict[str, Any]:
    """Resuelve solo la alerta de transcripción en esta copia verificada del pasaje."""
    meta = row.get("retrieval_metadata") or {}
    result = dict(row, ocr_verification=audit)
    quote = row.get("quote")
    if (
        not audit.get("verified")
        or not isinstance(quote, str)
        or not quote.strip()
        or audit.get("quote_sha256") != hashlib.sha256(quote.encode("utf-8")).hexdigest()
        or row.get("review_status") == "rejected"
        or row.get("validity") in {"repealed", "superseded"}
        or row.get("is_latest") is False
        or "passage_confidence" in meta
        or any(row.get(k) or meta.get(k) for k in _VISION_BLOCKING_FLAGS)
    ):
        return result
    return dict(result, needs_review=False, ocr_vision_verified=True)


def text_trust_level(
    source: Mapping[str, Any],
) -> Literal["native_clean", "ocr_vision_verified", "needs_review"]:
    if not isinstance(source, Mapping) or source.get("needs_review") is not False:
        return "needs_review"
    if source.get("method") == "native":
        return "native_clean"
    if is_verified_ocr(source):
        return "ocr_vision_verified"
    return "needs_review"


def attach_review_metadata(
    master_conn: sqlite3.Connection,
    docs_by_id: Mapping[str, dict[str, Any]],
) -> None:
    """Enriquece metadatos de diagnóstico solo para documentos marcados ``needs_review``."""
    flagged = [did for did, doc in docs_by_id.items() if doc and doc.get("needs_review")]
    if not flagged:
        return
    for offset in range(0, len(flagged), 400):
        batch = flagged[offset : offset + 400]
        ph = ",".join("?" for _ in batch)
        try:
            rows = master_conn.execute(
                f"""
                SELECT doc_id, page_count, text_origin, ocr_quality_tier, error_code
                FROM documents
                WHERE doc_id IN ({ph})
                """,
                batch,
            ).fetchall()
        except sqlite3.OperationalError:
            return
        for row in rows:
            target = docs_by_id.get(row["doc_id"])
            if target is not None:
                target["page_count"] = row["page_count"]
                target["text_origin"] = row["text_origin"]
                target["ocr_quality_tier"] = row["ocr_quality_tier"]
                target["error_code"] = row["error_code"]


def localized_clean_pages(
    text_conn: sqlite3.Connection,
    docs_by_id: Mapping[str, Mapping[str, Any]],
) -> set[tuple[str, int]]:
    """Devuelve ``(doc_id, page_no)`` de páginas nativas limpias dentro de PDF mixtos.

    Solo libera una página si la alerta ``needs_review`` del documento está
    acotada con certeza a otras páginas (``0 < review_pages < page_count``),
    el inventario ``1..page_count`` está completo, ``error_code`` es nulo,
    el documento no es ``financial_extract`` ni ``converted`` ni ruido global
    (``auto_tier_b``/``auto_tier_c``), y los conteos de esa página coinciden.
    """
    candidates: dict[str, Mapping[str, Any]] = {}
    for did, doc in docs_by_id.items():
        if not doc or not bool(doc.get("needs_review")):
            continue
        if str(doc.get("ext") or "").lower() != ".pdf":
            continue
        if doc.get("doc_family") == "financial_extract":
            continue
        if doc.get("extract_status") not in {"ready", "partial"}:
            continue
        if doc.get("error_code") is not None:
            continue
        if doc.get("text_origin") == "converted":
            continue
        if doc.get("ocr_quality_tier") in {"auto_tier_b", "auto_tier_c"}:
            continue
        page_count = doc.get("page_count")
        if type(page_count) is not int or page_count < 2:
            continue
        if not doc.get("sha256") or not doc.get("extractor_version"):
            continue
        candidates[did] = doc
    if not candidates:
        return set()

    localized_docs: list[str] = []
    ids = sorted(candidates)
    for offset in range(0, len(ids), 400):
        batch = ids[offset : offset + 400]
        ph = ",".join("?" for _ in batch)
        try:
            rows = text_conn.execute(
                f"""
                SELECT m.doc_id, m.sha256, m.extractor_version, m.page_count,
                       m.any_page_needs_review,
                       COUNT(*) AS actual_pages,
                       MIN(p.page_no) AS first_page,
                       MAX(p.page_no) AS last_page,
                       SUM(CASE WHEN p.needs_review != 0 THEN 1 ELSE 0 END) AS review_pages
                FROM document_pages p
                JOIN document_text_meta m ON m.doc_id = p.doc_id
                WHERE m.doc_id IN ({ph})
                GROUP BY m.doc_id
                """,
                batch,
            ).fetchall()
        except sqlite3.OperationalError:
            return set()
        for row in rows:
            did = row["doc_id"]
            doc = candidates.get(did)
            if doc is None:
                continue
            expected_pages = doc["page_count"]
            review_pages = int(row["review_pages"] or 0)
            if (
                row["sha256"] == doc["sha256"]
                and row["extractor_version"] == doc["extractor_version"]
                and int(row["any_page_needs_review"] or 0) == 1
                and row["page_count"] == expected_pages
                and row["actual_pages"] == expected_pages
                and row["first_page"] == 1
                and row["last_page"] == expected_pages
                and 0 < review_pages < expected_pages
            ):
                localized_docs.append(did)

    if not localized_docs:
        return set()

    clean: set[tuple[str, int]] = set()
    for offset in range(0, len(localized_docs), 400):
        batch = localized_docs[offset : offset + 400]
        ph = ",".join("?" for _ in batch)
        try:
            pages = text_conn.execute(
                f"""
                SELECT doc_id, page_no, literal_text, char_count, line_count
                FROM document_pages
                WHERE doc_id IN ({ph}) AND method = 'native' AND needs_review = 0
                """,
                batch,
            ).fetchall()
        except sqlite3.OperationalError:
            return set()
        for page in pages:
            literal = page["literal_text"]
            if (
                isinstance(literal, str)
                and literal.strip()
                and "\ufffd" not in literal
                and "\x00" not in literal
                and page["char_count"] == len(literal)
                and page["line_count"] == len(literal.splitlines())
            ):
                clean.add((page["doc_id"], int(page["page_no"])))
    return clean
