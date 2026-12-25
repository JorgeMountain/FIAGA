"""Extracción incremental multi-formato a corpus_text.sqlite + FTS5 + cola OCR/IA (Fase 2).

Principios:
- `document_pages.literal_text` es 100 % literal e inmutable (compatible con `source_passages.py`).
- `document_blocks` guarda referencias exactas `(page_no, line_start, line_end)` verificadas por
  `literal_sha256` contra `document_pages.literal_text`; el contexto (`heading`, `ai_summary`)
  vive separado y nunca altera la cita literal.
- Bloqueo duro de PII: ningún documento `restricted_pii` entra a `corpus_text.sqlite` ni se envía
  a proveedores externos (OCR visión / enriquecimiento semántico).
- Procesamiento incremental y reanudable en disco con respaldo en `corpus_master.sqlite`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import email
import email.policy
import hashlib
import html
import json
import os
import re
import sqlite3
import tempfile
import textwrap
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import pymupdf
from lxml import etree

from .corpus_connectors import sha256_file
from .corpus_master import open_corpus_master, utc_now_iso
from .norm_index_builder import (
    RE_FORBIDDEN_AUDIT,
    classify_ocr_quality,
    inspect_noise,
)
from .ocr_text import has_ocr_text
from .source_reextract import add_ocr_text

TEXT_SCHEMA_VERSION = "1.0.0"
TEXT_EXTRACTOR_VERSION = "corpus_text_v1.0"

MAX_INGEST_PDF_BYTES = 200 * 1024 * 1024
MAX_INGEST_PDF_PAGES = 1500
MAX_INGEST_OFFICE_BYTES = 120 * 1024 * 1024
MAX_VIRTUAL_TEXT_CHARS = 8_000_000
VIRTUAL_PAGE_LINES = 40
BLOCK_TARGET_LINES = 28
BLOCK_MAX_LINES = 42

_RE_HEADING = re.compile(
    r"^\s*(?:"
    r"(?:ART[ÍI]CULO|CAP[ÍI]TULO|T[ÍI]TULO|SECCI[ÓO]N|LIBRO|CL[ÁA]USULA|PAR[ÁA]GRAFO)\b|"
    r"(?:CONSIDERANDO|RESUELVE|ACUERDA|DECRETA|OBJETO|VALOR|PLAZO|OBLIGACIONES|VIGENCIA)\b|"
    r"(?:PRIMERA|SEGUNDA|TERCERA|CUARTA|QUINTA|SEXTA|S[ÉE]PTIMA|OCTAVA|NOVENA|D[ÉE]CIMA)\b|"
    r"\d{1,2}\.\s+[A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑ\s]{3,}"
    r")",
    re.I,
)
_RE_HTML_STRIP = re.compile(r"<(?:script|style)[^>]*>.*?</(?:script|style)>", re.I | re.S)
_RE_HTML_TAGS = re.compile(r"<[^>]+>")
_RE_OPAQUE_NAME = re.compile(
    r"^(?:[A-Za-z]{1,2}\d{3,8}|\d{4,}|scan\w*|img_?\d+|doc_?\d+|documento\s*\d*|"
    r"anexo\s*\d*|soporte\s*\d*|archivo\s*\d*)(?:_[0-9a-f]{6,8})?$",
    re.I,
)

TEXT_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS text_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_text_meta (
    doc_id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    page_count INTEGER NOT NULL,
    char_count INTEGER NOT NULL,
    text_origin TEXT NOT NULL,
    ocr_quality_tier TEXT NOT NULL,
    any_page_needs_review INTEGER NOT NULL DEFAULT 0,
    header_excerpt TEXT NOT NULL DEFAULT '',
    ai_summary TEXT,
    ai_metadata_json TEXT,
    extractor_version TEXT NOT NULL,
    extracted_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_pages (
    doc_id TEXT NOT NULL REFERENCES document_text_meta(doc_id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL,
    method TEXT NOT NULL,
    needs_review INTEGER NOT NULL DEFAULT 0,
    char_count INTEGER NOT NULL,
    line_count INTEGER NOT NULL,
    literal_text TEXT NOT NULL,
    PRIMARY KEY (doc_id, page_no)
);

CREATE TABLE IF NOT EXISTS document_blocks (
    block_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES document_text_meta(doc_id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    page_no INTEGER NOT NULL,
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    heading TEXT NOT NULL DEFAULT '',
    clean_text TEXT NOT NULL,
    literal_sha256 TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
    doc_id UNINDEXED,
    title,
    logical_paths,
    dossier_text,
    entities_text,
    header_excerpt,
    ai_summary,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE VIRTUAL TABLE IF NOT EXISTS blocks_fts USING fts5(
    block_id UNINDEXED,
    doc_id UNINDEXED,
    page_no UNINDEXED,
    heading,
    clean_text,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE INDEX IF NOT EXISTS idx_pages_doc ON document_pages(doc_id);
CREATE INDEX IF NOT EXISTS idx_blocks_doc_seq ON document_blocks(doc_id, seq);
CREATE INDEX IF NOT EXISTS idx_text_meta_origin ON document_text_meta(text_origin);
"""


class CorpusTextVerificationError(RuntimeError):
    """Error al verificar integridad literal o aislamiento PII en corpus_text.sqlite."""


@dataclass(frozen=True)
class ExtractedPage:
    page_no: int
    method: str
    needs_review: bool
    literal_text: str


@dataclass(frozen=True)
class ExtractionOutcome:
    doc_id: str
    sha256: str
    status: str  # ready | partial | needs_ocr | error | unsupported
    text_origin: str | None = None
    ocr_quality_tier: str | None = None
    any_page_needs_review: bool = False
    pages: tuple[ExtractedPage, ...] = ()
    error_code: str | None = None


def _win_long(path: Path) -> str:
    raw = os.path.abspath(str(path))
    if os.name == "nt" and not raw.startswith("\\\\?\\"):
        return "\\\\?\\" + raw
    return raw


def open_corpus_text(db_path: Path, *, readonly: bool = False) -> sqlite3.Connection:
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


def init_corpus_text(db_path: Path) -> sqlite3.Connection:
    conn = open_corpus_text(db_path, readonly=False)
    conn.executescript(TEXT_SCHEMA_DDL)
    now = utc_now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO text_meta (key, value) VALUES ('schema_version', ?)",
        (TEXT_SCHEMA_VERSION,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO text_meta (key, value) VALUES ('extractor_version', ?)",
        (TEXT_EXTRACTOR_VERSION,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO text_meta (key, value) VALUES ('updated_at', ?)",
        (now,),
    )
    conn.commit()
    return conn


def _split_text_to_virtual_pages(
    text: str,
    *,
    method: str = "native",
    needs_review: bool = False,
) -> list[ExtractedPage]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if len(normalized) > MAX_VIRTUAL_TEXT_CHARS:
        normalized = normalized[:MAX_VIRTUAL_TEXT_CHARS]
    lines: list[str] = []
    for raw_line in normalized.splitlines():
        if len(raw_line) > 200:
            lines.extend(
                textwrap.wrap(
                    raw_line,
                    width=180,
                    replace_whitespace=False,
                    drop_whitespace=False,
                )
                or [""]
            )
        else:
            lines.append(raw_line)
    if not lines:
        return []
    pages: list[ExtractedPage] = []
    for idx in range(0, len(lines), VIRTUAL_PAGE_LINES):
        chunk_text = "\n".join(lines[idx : idx + VIRTUAL_PAGE_LINES])
        pages.append(
            ExtractedPage(
                page_no=idx // VIRTUAL_PAGE_LINES + 1,
                method=method,
                needs_review=needs_review,
                literal_text=chunk_text,
            )
        )
    return pages


def _alnum_count(text: str) -> int:
    return sum(1 for ch in text if ch.isalnum())


def extract_pdf_file(
    path: Path, doc_id: str, sha256: str, *, snapshot: bytes | None = None
) -> ExtractionOutcome:
    """Extrae páginas literales de PDF con PyMuPDF y detecta escaneados para cola OCR."""
    try:
        size_b = len(snapshot) if snapshot is not None else os.stat(_win_long(path)).st_size
    except OSError:
        return ExtractionOutcome(doc_id=doc_id, sha256=sha256, status="error", error_code="missing")
    if size_b > MAX_INGEST_PDF_BYTES:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="pdf_oversized"
        )
    if snapshot is not None and hashlib.sha256(snapshot).hexdigest() != sha256:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="sha256_mismatch"
        )
    try:
        doc = (
            pymupdf.open(stream=snapshot, filetype="pdf")
            if snapshot is not None else pymupdf.open(_win_long(path))
        )
    except Exception:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="pdf_corrupt"
        )

    try:
        if doc.is_encrypted:
            return ExtractionOutcome(
                doc_id=doc_id, sha256=sha256, status="error", error_code="pdf_encrypted"
            )
        total_pages = doc.page_count
        if total_pages == 0:
            return ExtractionOutcome(
                doc_id=doc_id, sha256=sha256, status="error", error_code="pdf_empty"
            )
        limit_pages = min(total_pages, MAX_INGEST_PDF_PAGES)
        pages: list[ExtractedPage] = []
        image_only_pages = 0
        total_alnum = 0
        any_review = False

        for p_idx in range(limit_pages):
            page = doc[p_idx]
            raw_text = page.get_text("text", sort=True) or ""
            text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
            alnum = _alnum_count(text)
            total_alnum += alnum
            has_img = bool(page.get_images(full=False))
            page_needs_ocr = alnum < 20 and has_img
            if page_needs_ocr:
                image_only_pages += 1
                any_review = True
            pages.append(
                ExtractedPage(
                    page_no=p_idx + 1,
                    method="native",
                    needs_review=page_needs_ocr,
                    literal_text=text,
                )
            )

        # Conservar las páginas digitales de un PDF mixto aunque sean muy breves.
        if (not image_only_pages and total_alnum < 40) or (
            image_only_pages
            and not any(not p.needs_review and has_ocr_text(p.literal_text) for p in pages)
        ):
            return ExtractionOutcome(
                doc_id=doc_id,
                sha256=sha256,
                status="needs_ocr",
                text_origin="ocr",
                ocr_quality_tier="needs_ocr",
                any_page_needs_review=True,
                pages=(),
            )

        full_text = "\n".join(p.literal_text for p in pages)
        noise = inspect_noise(full_text)
        has_noise = (
            noise["ocr_score"] >= 18.0
            or noise["umlauts"] >= 3
            or noise["spaced"] >= 5
            or noise["mixed"] >= 8
        )
        if has_noise:
            tier = classify_ocr_quality(full_text, len(pages), noise)
            if tier in {"auto_tier_b", "auto_tier_c"}:
                any_review = True
        else:
            tier = "native"
        is_partial = image_only_pages > 0 or total_pages > MAX_INGEST_PDF_PAGES
        status = "partial" if is_partial else "ready"
        return ExtractionOutcome(
            doc_id=doc_id,
            sha256=sha256,
            status=status,
            text_origin="native",
            ocr_quality_tier="native" if tier == "auto_tier_a" else tier,
            any_page_needs_review=any_review,
            pages=tuple(pages),
        )
    except Exception:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="pdf_extract_failed"
        )
    finally:
        doc.close()


def _extract_w_paragraph_text(p_elem, w_ns: str, *, skip_txbx: bool = True) -> str:
    """Extrae texto de un nodo `<w:p>` respetando saltos y tabulaciones."""
    parts: list[str] = []

    def _walk(node) -> None:
        tag = node.tag
        if skip_txbx and tag == f"{w_ns}txbxContent":
            return
        if tag == f"{w_ns}t" and node.text:
            parts.append(node.text)
        elif tag == f"{w_ns}tab":
            parts.append("\t")
        elif tag in (f"{w_ns}br", f"{w_ns}cr"):
            parts.append("\n")
        for child in node:
            _walk(child)

    _walk(p_elem)
    return "".join(parts).strip()


def _extract_w_table_rows(tbl_elem, w_ns: str) -> list[str]:
    """Extrae filas `<w:tr>` directamente del XML sin fallar por celdas combinadas irregulares."""
    rows_out: list[str] = []
    for child in tbl_elem:
        if child.tag != f"{w_ns}tr":
            continue
        cells_text: list[str] = []
        for tc in child:
            if tc.tag != f"{w_ns}tc":
                continue
            cell_parts: list[str] = []
            for sub in tc:
                if sub.tag == f"{w_ns}p":
                    ptxt = _extract_w_paragraph_text(sub, w_ns, skip_txbx=True)
                    if ptxt:
                        cell_parts.append(" ".join(ptxt.split()))
                elif sub.tag == f"{w_ns}tbl":
                    cell_parts.extend(_extract_w_table_rows(sub, w_ns))
            joined_cell = " ".join(cell_parts).strip()
            if joined_cell:
                cells_text.append(joined_cell)
        if cells_text:
            rows_out.append(" | ".join(cells_text))
    return rows_out


def extract_docx_file(path: Path, doc_id: str, sha256: str) -> ExtractionOutcome:
    """Extrae DOCX directamente desde OOXML (`lxml`), inmune a tablas combinadas irregulares."""
    try:
        size_b = os.stat(_win_long(path)).st_size
    except OSError:
        return ExtractionOutcome(doc_id=doc_id, sha256=sha256, status="error", error_code="missing")
    if size_b > MAX_INGEST_OFFICE_BYTES:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="docx_oversized"
        )
    try:
        with open(_win_long(path), "rb") as fh:
            head = fh.read(8)
    except OSError:
        return ExtractionOutcome(doc_id=doc_id, sha256=sha256, status="error", error_code="missing")
    # Algunos archivos viejos `.doc` (OLE binario) vienen guardados con extensión `.docx`.
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="pending_conversion", error_code=None
        )
    try:
        with zipfile.ZipFile(_win_long(path), "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return ExtractionOutcome(
                    doc_id=doc_id, sha256=sha256, status="error", error_code="docx_no_document_xml"
                )
            xml_bytes = zf.read("word/document.xml")
        parser = etree.XMLParser(recover=True, huge_tree=True)
        root = etree.fromstring(xml_bytes, parser=parser)
        w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        body = root.find(f"{w_ns}body")
        target = body if body is not None else root

        blocks: list[str] = []
        for elem in target:
            if elem.tag == f"{w_ns}p":
                txt = _extract_w_paragraph_text(elem, w_ns, skip_txbx=True)
                if txt:
                    blocks.append(txt)
            elif elem.tag == f"{w_ns}tbl":
                blocks.extend(_extract_w_table_rows(elem, w_ns))
            elif elem.tag == f"{w_ns}sdt":
                for sub in elem.iter():
                    if sub.tag == f"{w_ns}p":
                        txt = _extract_w_paragraph_text(sub, w_ns, skip_txbx=True)
                        if txt:
                            blocks.append(txt)

        # Extrae también cuadros de texto (`w:txbxContent`) en cualquier nivel del documento.
        for txbx in root.iter(f"{w_ns}txbxContent"):
            for p_node in txbx.iter(f"{w_ns}p"):
                joined = _extract_w_paragraph_text(p_node, w_ns, skip_txbx=False)
                if joined:
                    blocks.append(joined)

        full_text = "\n".join(blocks).strip()
        if not full_text:
            return ExtractionOutcome(
                doc_id=doc_id, sha256=sha256, status="error", error_code="docx_empty"
            )
        pages = _split_text_to_virtual_pages(full_text, method="native", needs_review=False)
        return ExtractionOutcome(
            doc_id=doc_id,
            sha256=sha256,
            status="ready",
            text_origin="native",
            ocr_quality_tier="native",
            any_page_needs_review=False,
            pages=tuple(pages),
        )
    except Exception:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="docx_corrupt"
        )


def extract_pptx_file(path: Path, doc_id: str, sha256: str) -> ExtractionOutcome:
    """Extrae diapositivas de PPTX directamente desde OOXML con zipfile + lxml."""
    try:
        with zipfile.ZipFile(_win_long(path), "r") as zf:
            slide_names = [
                n
                for n in zf.namelist()
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)
            ]
            slide_names.sort(key=lambda s: int(re.search(r"slide(\d+)\.xml$", s).group(1)))
            pages: list[ExtractedPage] = []
            ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
            for idx, sname in enumerate(slide_names, 1):
                root = etree.fromstring(zf.read(sname))
                lines: list[str] = []
                for p in root.xpath(".//a:p", namespaces=ns):
                    runs = [t.text for t in p.xpath(".//a:t", namespaces=ns) if t.text]
                    txt = "".join(runs).strip()
                    if txt:
                        lines.append(txt)
                slide_text = "\n".join(lines).strip()
                if slide_text:
                    pages.append(
                        ExtractedPage(
                            page_no=idx,
                            method="native",
                            needs_review=False,
                            literal_text=slide_text,
                        )
                    )
        if not pages:
            return ExtractionOutcome(
                doc_id=doc_id, sha256=sha256, status="error", error_code="pptx_empty"
            )
        return ExtractionOutcome(
            doc_id=doc_id,
            sha256=sha256,
            status="ready",
            text_origin="native",
            ocr_quality_tier="native",
            pages=tuple(pages),
        )
    except Exception:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="pptx_corrupt"
        )


def _decode_rtf(raw: bytes) -> str:
    """Decodificador RTF ligero con soporte para tildes cp1252 y exclusión de grupos binarios."""
    text = raw.decode("latin-1", errors="ignore")
    skip_destinations = {
        "fonttbl",
        "colortbl",
        "stylesheet",
        "info",
        "pict",
        "object",
        "header",
        "footer",
        "themedata",
        "colorschememapping",
        "datastore",
        "latentstyles",
        "xmlnstbl",
    }
    out: list[str] = []
    stack: list[tuple[int, bool]] = []
    uc_skip = 1
    ignorable = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "{":
            stack.append((uc_skip, ignorable))
            i += 1
        elif ch == "}":
            if stack:
                uc_skip, ignorable = stack.pop()
            i += 1
        elif ch == "\\":
            i += 1
            if i >= n:
                break
            nxt = text[i]
            if nxt in ("\\", "{", "}"):
                if not ignorable:
                    out.append(nxt)
                i += 1
            elif nxt == "*":
                ignorable = True
                i += 1
            elif nxt == "'":
                hex_part = text[i + 1 : i + 3]
                if len(hex_part) == 2 and all(c in "0123456789abcdefABCDEF" for c in hex_part):
                    if not ignorable:
                        out.append(bytes([int(hex_part, 16)]).decode("cp1252", errors="replace"))
                    i += 3
                else:
                    i += 1
            elif nxt in ("\r", "\n"):
                if not ignorable:
                    out.append("\n")
                i += 1
            elif nxt == "~":
                if not ignorable:
                    out.append(" ")
                i += 1
            elif nxt.isalpha():
                start = i
                while i < n and text[i].isalpha():
                    i += 1
                word = text[start:i]
                sign = ""
                if i < n and text[i] == "-":
                    sign = "-"
                    i += 1
                num_start = i
                while i < n and text[i].isdigit():
                    i += 1
                param = sign + text[num_start:i]
                if i < n and text[i] == " ":
                    i += 1
                if word in skip_destinations:
                    ignorable = True
                elif word == "uc" and param:
                    uc_skip = max(0, int(param))
                elif word == "u" and param:
                    codepoint = int(param)
                    if codepoint < 0:
                        codepoint += 65536
                    if not ignorable:
                        out.append(chr(codepoint))
                    # Salta los caracteres de reemplazo ANSI tras \uN
                    skipped = 0
                    while skipped < uc_skip and i < n:
                        if text[i] == "\\" and i + 3 <= n and text[i + 1] == "'":
                            i += 4
                        else:
                            i += 1
                        skipped += 1
                elif not ignorable:
                    if word in ("par", "line"):
                        out.append("\n")
                    elif word == "tab":
                        out.append("\t")
            else:
                i += 1
        elif ch in ("\r", "\n"):
            i += 1
        else:
            if not ignorable:
                out.append(ch)
            i += 1
    return "".join(out).strip()


def extract_rtf_file(path: Path, doc_id: str, sha256: str) -> ExtractionOutcome:
    try:
        raw = Path(_win_long(path)).read_bytes()
        decoded = _decode_rtf(raw)
        if not decoded.strip():
            return ExtractionOutcome(
                doc_id=doc_id, sha256=sha256, status="error", error_code="rtf_empty"
            )
        pages = _split_text_to_virtual_pages(decoded, method="native", needs_review=False)
        return ExtractionOutcome(
            doc_id=doc_id,
            sha256=sha256,
            status="ready",
            text_origin="native",
            ocr_quality_tier="native",
            pages=tuple(pages),
        )
    except Exception:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="rtf_corrupt"
        )


def extract_odt_file(path: Path, doc_id: str, sha256: str) -> ExtractionOutcome:
    try:
        with zipfile.ZipFile(_win_long(path), "r") as zf:
            root = etree.fromstring(zf.read("content.xml"))
        ns = {"text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0"}
        lines: list[str] = []
        for elem in root.xpath(".//text:h | .//text:p", namespaces=ns):
            txt = "".join(elem.itertext()).strip()
            if txt:
                lines.append(txt)
        full_text = "\n".join(lines).strip()
        if not full_text:
            return ExtractionOutcome(
                doc_id=doc_id, sha256=sha256, status="error", error_code="odt_empty"
            )
        pages = _split_text_to_virtual_pages(full_text, method="native", needs_review=False)
        return ExtractionOutcome(
            doc_id=doc_id,
            sha256=sha256,
            status="ready",
            text_origin="native",
            ocr_quality_tier="native",
            pages=tuple(pages),
        )
    except Exception:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="odt_corrupt"
        )


def extract_plain_file(
    path: Path, ext: str, doc_id: str, sha256: str, *, verify_digest: bool = False
) -> ExtractionOutcome:
    try:
        raw = Path(_win_long(path)).read_bytes()
    except OSError:
        return ExtractionOutcome(doc_id=doc_id, sha256=sha256, status="error", error_code="missing")
    if verify_digest and hashlib.sha256(raw).hexdigest() != sha256:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="sha256_mismatch"
        )
    if len(raw) > MAX_INGEST_OFFICE_BYTES:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="text_oversized"
        )
    if ext == ".eml":
        try:
            msg = email.message_from_bytes(raw, policy=email.policy.default)
            parts = [
                f"De: {msg.get('From', '')}",
                f"Para: {msg.get('To', '')}",
                f"Fecha: {msg.get('Date', '')}",
                f"Asunto: {msg.get('Subject', '')}",
                "",
            ]
            body = msg.get_body(preferencelist=("plain", "html"))
            if body is not None:
                content = body.get_content()
                if body.get_content_type() == "text/html":
                    content = _strip_html(content)
                parts.append(str(content))
            text = "\n".join(parts).strip()
        except Exception:
            text = _decode_bytes(raw)
    else:
        text = _decode_bytes(raw)
        if ext in {".html", ".htm"}:
            text = _strip_html(text)

    if not text.strip():
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code="text_empty"
        )
    pages = _split_text_to_virtual_pages(text, method="native", needs_review=False)
    return ExtractionOutcome(
        doc_id=doc_id,
        sha256=sha256,
        status="ready",
        text_origin="native",
        ocr_quality_tier="native",
        pages=tuple(pages),
    )


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def _strip_html(raw_html: str) -> str:
    cleaned = _RE_HTML_STRIP.sub(" ", raw_html)
    cleaned = re.sub(r"</?(?:p|div|br|tr|li|h[1-6])[^>]*>", "\n", cleaned, flags=re.I)
    cleaned = _RE_HTML_TAGS.sub(" ", cleaned)
    cleaned = html.unescape(cleaned)
    lines = [" ".join(ln.split()) for ln in cleaned.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _snapshot_verified_file(
    file_path: Path, expected_sha256: str, ext: str
) -> tuple[Path | None, str | None]:
    """Copia el archivo a un temporal privado verificando su SHA-256 en un solo paso."""
    expected = (expected_sha256 or "").strip().lower()
    hasher = hashlib.sha256()
    suffix = ext if ext and ext.startswith(".") else ".bin"
    tmp_path: Path | None = None
    try:
        with open(_win_long(file_path), "rb") as src:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as dst:
                tmp_path = Path(dst.name)
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    hasher.update(chunk)
                    dst.write(chunk)
    except OSError:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return None, "missing"
    actual = hasher.hexdigest().lower()
    if len(expected) == 64 and actual != expected:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None, "sha256_mismatch"
    return tmp_path, None


def extract_document_file(
    *,
    doc_id: str,
    sha256: str,
    ext: str,
    file_path: Path | None,
    inline_text: str | None = None,
) -> ExtractionOutcome:
    """Despacha al extractor nativo adecuado sin mutar el archivo de origen."""
    if inline_text is not None:
        pages = _split_text_to_virtual_pages(inline_text, method="inline", needs_review=False)
        if not pages:
            return ExtractionOutcome(
                doc_id=doc_id, sha256=sha256, status="error", error_code="inline_empty"
            )
        return ExtractionOutcome(
            doc_id=doc_id,
            sha256=sha256,
            status="ready",
            text_origin="inline",
            ocr_quality_tier="native",
            pages=tuple(pages),
        )

    if file_path is None or not os.path.isfile(_win_long(file_path)):
        return ExtractionOutcome(doc_id=doc_id, sha256=sha256, status="error", error_code="missing")

    ext_low = (ext or "").lower()
    supported = {
        ".pdf", ".docx", ".pptx", ".rtf", ".odt",
        ".txt", ".md", ".json", ".jsonl", ".xml", ".html", ".htm", ".eml",
    }
    if ext_low not in supported:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="unsupported", error_code=f"ext:{ext_low}"
        )

    verified_path, err = _snapshot_verified_file(file_path, sha256, ext_low)
    if err or verified_path is None:
        return ExtractionOutcome(
            doc_id=doc_id, sha256=sha256, status="error", error_code=err or "missing"
        )
    try:
        if ext_low == ".pdf":
            return extract_pdf_file(verified_path, doc_id, sha256)
        if ext_low == ".docx":
            return extract_docx_file(verified_path, doc_id, sha256)
        if ext_low == ".pptx":
            return extract_pptx_file(verified_path, doc_id, sha256)
        if ext_low == ".rtf":
            return extract_rtf_file(verified_path, doc_id, sha256)
        if ext_low == ".odt":
            return extract_odt_file(verified_path, doc_id, sha256)
        return extract_plain_file(verified_path, ext_low, doc_id, sha256)
    finally:
        try:
            verified_path.unlink(missing_ok=True)
        except OSError:
            pass


def _worker_extract_job(job: tuple[str, str, str, str | None, str | None]) -> ExtractionOutcome:
    doc_id, sha256, ext, path_str, inline_text = job
    return extract_document_file(
        doc_id=doc_id,
        sha256=sha256,
        ext=ext,
        file_path=Path(path_str) if path_str else None,
        inline_text=inline_text,
    )


def build_blocks_from_pages(
    doc_id: str, pages: list[ExtractedPage] | tuple[ExtractedPage, ...]
) -> list[dict]:
    """Segmenta páginas literales en bloques verificables byte a byte por `literal_sha256`."""
    blocks: list[dict] = []
    seq = 0
    active_heading = ""
    for page in pages:
        lines = page.literal_text.splitlines()
        if not lines:
            continue
        start = 0
        n = len(lines)
        while start < n:
            # Salta líneas vacías iniciales para evitar bloques vacíos.
            while start < n and not lines[start].strip():
                start += 1
            if start >= n:
                break
            if _RE_HEADING.match(lines[start]):
                active_heading = " ".join(lines[start].split())[:180]
            end = min(n, start + BLOCK_TARGET_LINES)
            # Busca un corte natural en encabezado o línea en blanco antes de BLOCK_MAX_LINES.
            for probe in range(start + 1, min(n, start + BLOCK_MAX_LINES)):
                if probe >= start + 8 and _RE_HEADING.match(lines[probe]):
                    end = probe
                    break
                if probe >= start + BLOCK_TARGET_LINES and not lines[probe].strip():
                    end = probe
                    break
            else:
                end = min(n, start + BLOCK_MAX_LINES)

            # Recorta líneas vacías al final del bloque.
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1

            slice_lines = lines[start:end]
            literal_slice = "\n".join(slice_lines)
            clean_lines = [ln for ln in slice_lines if not RE_FORBIDDEN_AUDIT.search(ln)]
            clean_text = "\n".join(clean_lines).strip()
            if clean_text:
                seq += 1
                line_start = start + 1
                line_end = end
                blocks.append(
                    {
                        "block_id": f"blk_{doc_id}_{seq:05d}",
                        "doc_id": doc_id,
                        "seq": seq,
                        "page_no": page.page_no,
                        "line_start": line_start,
                        "line_end": line_end,
                        "heading": active_heading,
                        "clean_text": clean_text,
                        "literal_sha256": hashlib.sha256(
                            literal_slice.encode("utf-8")
                        ).hexdigest(),
                    }
                )
            start = end
    return blocks


def _fetch_doc_context(master_conn: sqlite3.Connection, doc_id: str) -> tuple[str, str, str, str]:
    row = master_conn.execute(
        "SELECT title FROM documents WHERE doc_id = ?", (doc_id,)
    ).fetchone()
    title = row["title"] if row else ""
    paths = [
        r[0]
        for r in master_conn.execute(
            "SELECT logical_path FROM document_locations WHERE doc_id = ? AND is_active = 1",
            (doc_id,),
        )
    ]
    dossiers = [
        f"{r[0]} {r[1]} {r[2]}"
        for r in master_conn.execute(
            """
            SELECT d.dossier_key, d.title, dd.role_in_dossier
            FROM document_dossiers dd
            JOIN dossiers d ON d.dossier_id = dd.dossier_id
            WHERE dd.doc_id = ?
            """,
            (doc_id,),
        )
    ]
    entities = [
        f"{r[0]} {r[1]}"
        for r in master_conn.execute(
            "SELECT entity_value_norm, raw_value FROM document_entities WHERE doc_id = ?",
            (doc_id,),
        )
    ]
    return title, " | ".join(paths), " | ".join(dossiers), " | ".join(entities)


def _save_extraction_outcome(
    master_conn: sqlite3.Connection,
    text_conn: sqlite3.Connection,
    outcome: ExtractionOutcome,
) -> int:
    """Guarda páginas, bloques e índices FTS5 y actualiza el estado en corpus_master."""
    now = utc_now_iso()
    doc_id = outcome.doc_id
    if outcome.status == "needs_ocr" and outcome.error_code in {"ocr_no_text", "ocr_source_error"}:
        # Un lote antiguo pudo haber indexado solo marcadores como si fueran contenido.
        # La cola solo emite este resultado si no queda ninguna página aprovechable.
        if text_conn.execute(
            "DELETE FROM document_text_meta WHERE doc_id = ?", (doc_id,)
        ).rowcount:
            # Las páginas y bloques se eliminan en cascada. FTS5 no tiene claves foráneas.
            text_conn.execute("DELETE FROM docs_fts WHERE doc_id = ?", (doc_id,))
            text_conn.execute("DELETE FROM blocks_fts WHERE doc_id = ?", (doc_id,))
    if outcome.status in {"ready", "partial"} and outcome.pages:
        full_text = "\n".join(p.literal_text for p in outcome.pages)
        clean_header = "\n".join(
            ln for ln in full_text[:3000].splitlines() if not RE_FORBIDDEN_AUDIT.search(ln)
        )[:1500].strip()

        # Preserva ai_summary/ai_metadata_json previos si ya existían para este doc_id.
        prev_ai = text_conn.execute(
            "SELECT ai_summary, ai_metadata_json FROM document_text_meta WHERE doc_id = ?",
            (doc_id,),
        ).fetchone()
        ai_summary = prev_ai["ai_summary"] if prev_ai else None
        ai_meta = prev_ai["ai_metadata_json"] if prev_ai else None

        # FTS5 no tiene índice por doc_id. En la primera extracción no hay
        # entradas que sustituir. La metadata y los índices se guardan juntos.
        if prev_ai is not None:
            text_conn.execute("DELETE FROM docs_fts WHERE doc_id = ?", (doc_id,))
            text_conn.execute("DELETE FROM blocks_fts WHERE doc_id = ?", (doc_id,))
            text_conn.execute("DELETE FROM document_blocks WHERE doc_id = ?", (doc_id,))
            text_conn.execute("DELETE FROM document_pages WHERE doc_id = ?", (doc_id,))
        text_conn.execute(
            """
            INSERT INTO document_text_meta (
                doc_id, sha256, page_count, char_count, text_origin,
                ocr_quality_tier, any_page_needs_review, header_excerpt,
                ai_summary, ai_metadata_json, extractor_version, extracted_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(doc_id) DO UPDATE SET
                page_count = excluded.page_count,
                char_count = excluded.char_count,
                text_origin = excluded.text_origin,
                ocr_quality_tier = excluded.ocr_quality_tier,
                any_page_needs_review = excluded.any_page_needs_review,
                header_excerpt = excluded.header_excerpt,
                extractor_version = excluded.extractor_version,
                extracted_at = excluded.extracted_at
            """,
            (
                doc_id,
                outcome.sha256,
                len(outcome.pages),
                len(full_text),
                outcome.text_origin or "native",
                outcome.ocr_quality_tier or "native",
                1 if outcome.any_page_needs_review else 0,
                clean_header,
                ai_summary,
                ai_meta,
                TEXT_EXTRACTOR_VERSION,
                now,
            ),
        )
        text_conn.executemany(
            """
            INSERT INTO document_pages
                (doc_id, page_no, method, needs_review, char_count, line_count, literal_text)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    doc_id,
                    p.page_no,
                    p.method,
                    1 if p.needs_review else 0,
                    len(p.literal_text),
                    len(p.literal_text.splitlines()),
                    p.literal_text,
                )
                for p in outcome.pages
            ],
        )

        blocks = build_blocks_from_pages(doc_id, outcome.pages)
        text_conn.executemany(
            """
            INSERT INTO document_blocks
                (block_id, doc_id, seq, page_no, line_start, line_end,
                 heading, clean_text, literal_sha256)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    b["block_id"],
                    b["doc_id"],
                    b["seq"],
                    b["page_no"],
                    b["line_start"],
                    b["line_end"],
                    b["heading"],
                    b["clean_text"],
                    b["literal_sha256"],
                )
                for b in blocks
            ],
        )
        text_conn.executemany(
            "INSERT INTO blocks_fts (block_id, doc_id, page_no, heading, clean_text) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (b["block_id"], b["doc_id"], b["page_no"], b["heading"], b["clean_text"])
                for b in blocks
            ],
        )
        title, paths_txt, dos_txt, ent_txt = _fetch_doc_context(master_conn, doc_id)
        text_conn.execute(
            """
            INSERT INTO docs_fts
                (doc_id, title, logical_paths, dossier_text, entities_text,
                 header_excerpt, ai_summary)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (doc_id, title, paths_txt, dos_txt, ent_txt, clean_header, ai_summary or ""),
        )
        master_conn.execute(
            """
            UPDATE documents
            SET page_count = ?,
                extract_status = ?,
                text_origin = ?,
                ocr_quality_tier = ?,
                needs_review = ?,
                extractor_version = ?,
                extracted_at = ?,
                error_code = ?,
                updated_at = ?
            WHERE doc_id = ?
            """,
            (
                len(outcome.pages),
                outcome.status,
                outcome.text_origin,
                outcome.ocr_quality_tier,
                1 if outcome.any_page_needs_review else 0,
                TEXT_EXTRACTOR_VERSION,
                now,
                outcome.error_code,
                now,
                doc_id,
            ),
        )
        return len(blocks)

    master_conn.execute(
        """
        UPDATE documents
        SET extract_status = ?,
            text_origin = COALESCE(?, text_origin),
            ocr_quality_tier = COALESCE(?, ocr_quality_tier),
            needs_review = CASE WHEN ? = 'needs_ocr' THEN 1 ELSE needs_review END,
            extractor_version = ?,
            extracted_at = ?,
            error_code = ?,
            updated_at = ?
        WHERE doc_id = ?
        """,
        (
            outcome.status,
            outcome.text_origin,
            outcome.ocr_quality_tier,
            outcome.status,
            TEXT_EXTRACTOR_VERSION,
            now,
            outcome.error_code,
            now,
            doc_id,
        ),
    )
    return 0


def _resolve_pending_text_jobs(
    master_conn: sqlite3.Connection,
    *,
    lanes: tuple[str, ...],
    limit: int | None,
) -> list[tuple[str, str, str, str | None, str | None]]:
    placeholders = ",".join("?" for _ in lanes)
    sql = f"""
        SELECT d.doc_id, d.sha256, d.ext, d.inline_text,
               (
                   SELECT r.base_path || '|' || l.storage_path
                   FROM document_locations l
                   JOIN storage_roots r ON r.root_id = l.root_id
                   WHERE l.doc_id = d.doc_id
                     AND l.is_active = 1
                     AND l.storage_path IS NOT NULL
                   ORDER BY CASE WHEN r.connector_type = 'espejo_z_pg' THEN 0 ELSE 1 END,
                            l.loc_id
                   LIMIT 1
               ) AS resolved_storage
        FROM documents d
        WHERE d.lane IN ({placeholders})
          AND d.sensitivity != 'restricted_pii'
          AND d.extract_status = 'pending'
        ORDER BY CASE d.lane WHEN 'normative' THEN 0 ELSE 1 END, d.bytes ASC, d.doc_id
    """
    params: list = list(lanes)
    if limit is not None and limit > 0:
        sql += " LIMIT ?"
        params.append(int(limit))

    jobs: list[tuple[str, str, str, str | None, str | None]] = []
    for row in master_conn.execute(sql, params):
        path_str = None
        if row["resolved_storage"]:
            base_path, rel_storage = row["resolved_storage"].split("|", 1)
            path_str = str(Path(base_path) / rel_storage)
        jobs.append((row["doc_id"], row["sha256"], row["ext"], path_str, row["inline_text"]))
    return jobs


def extract_corpus_text(
    master_db: Path,
    text_db: Path,
    *,
    lanes: tuple[str, ...] = ("normative", "documental"),
    limit: int | None = None,
    workers: int = 4,
    commit_every: int = 100,
    progress_every: int = 500,
) -> dict:
    """Extrae incrementalmente todos los documentos `pending` de `lanes` a `corpus_text.sqlite`."""
    master_conn = open_corpus_master(master_db, readonly=False)
    text_conn = init_corpus_text(text_db)
    t0 = dt.datetime.now(dt.UTC)
    stats = {
        "queued": 0,
        "ready": 0,
        "partial": 0,
        "needs_ocr": 0,
        "error": 0,
        "unsupported": 0,
        "pages_written": 0,
        "blocks_written": 0,
    }
    try:
        jobs = _resolve_pending_text_jobs(master_conn, lanes=lanes, limit=limit)
        stats["queued"] = len(jobs)
        if not jobs:
            return stats

        processed = 0

        def _handle(outcome: ExtractionOutcome) -> None:
            nonlocal processed
            stats[outcome.status] = stats.get(outcome.status, 0) + 1
            stats["pages_written"] += len(outcome.pages)
            stats["blocks_written"] += _save_extraction_outcome(master_conn, text_conn, outcome)
            processed += 1
            if processed % commit_every == 0:
                text_conn.commit()
                master_conn.commit()
            if progress_every and processed % progress_every == 0:
                print(
                    f"[corpus_text] {processed}/{len(jobs)} | ready={stats['ready']} "
                    f"partial={stats['partial']} needs_ocr={stats['needs_ocr']} "
                    f"error={stats['error']}",
                    flush=True,
                )

        if workers <= 1 or len(jobs) <= 8:
            for job in jobs:
                _handle(_worker_extract_job(job))
        else:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_worker_extract_job, job) for job in jobs]
                for fut in as_completed(futures):
                    _handle(fut.result())

        text_conn.execute(
            "INSERT OR REPLACE INTO text_meta (key, value) VALUES ('updated_at', ?)",
            (utc_now_iso(),),
        )
        text_conn.commit()
        master_conn.commit()
        stats["elapsed_seconds"] = round((dt.datetime.now(dt.UTC) - t0).total_seconds(), 2)
        return stats
    finally:
        text_conn.close()
        master_conn.close()


def _empty_ocr_documents(text_conn: sqlite3.Connection) -> list[str]:
    """Barrido de auditoría reservado a verify y a la reparación explícita de históricos."""
    rows = text_conn.execute("SELECT doc_id, literal_text FROM document_pages WHERE method = 'ocr'")
    return sorted({r["doc_id"] for r in rows if not has_ocr_text(r["literal_text"])})


def _stored_pages(text_conn: sqlite3.Connection, doc_id: str) -> dict[int, ExtractedPage]:
    """Las lecturas inválidas conservan su posición, sin publicar marcadores en el índice."""
    rows = text_conn.execute(
        "SELECT page_no, method, needs_review, literal_text FROM document_pages "
        "WHERE doc_id = ? ORDER BY page_no",
        (doc_id,),
    )
    pages = {}
    for p in rows:
        n = p["page_no"]
        if p["method"] == "ocr" and not has_ocr_text(p["literal_text"]):
            pages[n] = ExtractedPage(n, "native", True, "")
        else:
            pages[n] = ExtractedPage(n, p["method"], bool(p["needs_review"]), p["literal_text"])
    return pages


def _ocr_pdf_batch(
    doc: pymupdf.Document,
    row: sqlite3.Row,
    text_conn: sqlite3.Connection,
    ocr_fn,
    max_pages: int,
    dpi: int,
    stats: dict,
) -> ExtractionOutcome:
    """Reanuda el PDF sin sustituir páginas nativas ni repetir lecturas útiles."""
    doc_id = row["doc_id"]
    count = min(doc.page_count, MAX_INGEST_PDF_PAGES)
    pages = _stored_pages(text_conn, doc_id)
    # El cursor sobrevive incluso cuando ninguna página del lote produjo texto indexable.
    cursor_key = f"ocr_next_page:{doc_id}"
    cursor = text_conn.execute(
        "SELECT value FROM text_meta WHERE key = ?", (cursor_key,)
    ).fetchone()
    start = int(cursor["value"]) if cursor else 1
    pending = [
        n
        for n in range(1, count + 1)
        if n not in pages or (pages[n].method == "native" and pages[n].needs_review)
    ]
    pending.sort(key=lambda n: (n - start) % count)
    attempted = pending[:max_pages]
    failures = 0
    blanks = 0
    for number in attempted:
        previous = pages.get(number)
        has_prev_native = bool(
            previous and previous.method == "native" and previous.literal_text.strip()
        )
        try:
            page = doc[number - 1]
            max_side = max(page.rect.width, page.rect.height)
            if max_side <= 0:
                failures += 1
                continue
            zoom = min(dpi / 72, 3199 / max_side)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            if not has_prev_native and pix.is_unicolor and pix.pixel(0, 0) == (255, 255, 255):
                pages[number] = ExtractedPage(number, "native", False, "")
                blanks += 1
                continue
            recognized = ocr_fn(pix.tobytes("png"))
        except (OSError, RuntimeError, ValueError):
            # No almacenar mensajes del proveedor, que podrían revelar contenido de la fuente.
            recognized = None
        if not has_ocr_text(recognized):
            failures += 1
            continue
        transcribed = recognized.replace("\r\n", "\n").replace("\r", "\n")
        if has_prev_native:
            transcribed, _ = add_ocr_text(previous.literal_text, transcribed)
        pages[number] = ExtractedPage(number, "ocr", True, transcribed)

    stats["pages_failed"] += failures
    stats["pages_blank"] += blanks
    stats["pages_ocr"] += len(attempted) - failures - blanks
    incomplete = len(pending) > len(attempted) or failures > 0
    if incomplete:
        text_conn.execute(
            "INSERT OR REPLACE INTO text_meta (key, value) VALUES (?, ?)",
            (cursor_key, str(attempted[-1] % count + 1)),
        )
    else:
        text_conn.execute("DELETE FROM text_meta WHERE key = ?", (cursor_key,))

    # Mantener la numeración física incluso cuando falla una página interior.
    ordered = tuple(pages.get(n, ExtractedPage(n, "native", True, "")) for n in range(1, count + 1))
    partial = incomplete or count < doc.page_count
    error_code = "ocr_no_text" if failures else None
    if not incomplete and count < doc.page_count:
        error_code = "ocr_page_limit"
    return _ocr_outcome(row, ordered, partial=partial, error_code=error_code)


def _ocr_outcome(
    row: sqlite3.Row,
    ordered: tuple[ExtractedPage, ...],
    *,
    partial: bool,
    error_code: str | None,
) -> ExtractionOutcome:
    if not any(has_ocr_text(p.literal_text) for p in ordered):
        return ExtractionOutcome(
            row["doc_id"],
            row["sha256"],
            "needs_ocr",
            text_origin="ocr",
            ocr_quality_tier="needs_ocr",
            any_page_needs_review=True,
            error_code=error_code or "ocr_no_text",
        )
    ocr_texts = [p.literal_text for p in ordered if p.method == "ocr"]
    tier = "needs_ocr"
    if not partial:
        if ocr_texts:
            full_text = "\n".join(ocr_texts)
            tier = classify_ocr_quality(full_text, len(ocr_texts), inspect_noise(full_text))
        else:
            tier = "native"
    return ExtractionOutcome(
        row["doc_id"],
        row["sha256"],
        "partial" if partial else "ready",
        text_origin="ocr" if ocr_texts else "native",
        ocr_quality_tier=tier,
        any_page_needs_review=partial or any(p.needs_review for p in ordered),
        pages=ordered,
        error_code=error_code,
    )


def run_ai_ocr_queue(
    master_db: Path,
    text_db: Path,
    *,
    ocr_fn,
    lanes: tuple[str, ...] = ("normative", "documental"),
    collection_ids: tuple[str, ...] | None = None,
    limit: int = 20,
    max_pages_per_doc: int = 20,
    dpi: int = 160,
    retry_empty: bool = False,
) -> dict:
    """Procesa un lote acotado de PDF escaneados o mixtos con `ocr_fn(png_bytes) -> str`.

    Bloquea estrictamente cualquier documento `restricted_pii` antes de leer bytes.
    Cada documento se visita a lo sumo una vez por ejecución, incluso ante fallos.
    Con `retry_empty` solo revisa los históricos `ready` con alguna página OCR vacía.
    """
    if limit < 0 or max_pages_per_doc < 1 or dpi < 1:
        raise ValueError("Se requiere límite no negativo, y páginas por documento y ppp positivos.")
    master_conn = open_corpus_master(master_db, readonly=False)
    text_conn = init_corpus_text(text_db)
    stats = {
        "processed": 0,
        "ready": 0,
        "partial": 0,
        "needs_ocr": 0,
        "error": 0,
        "pages_ocr": 0,
        "pages_blank": 0,
        "pages_failed": 0,
    }
    try:
        lane_ph = ",".join("?" for _ in lanes)
        params: list = list(lanes)
        status_filter = """
            (d.extract_status = 'needs_ocr'
             OR (d.extract_status = 'partial' AND d.needs_review = 1
                 AND COALESCE(d.error_code, '') != 'ocr_page_limit'))
        """
        if retry_empty:
            status_filter = (
                "d.extract_status = 'ready' AND d.doc_id IN (SELECT value FROM json_each(?))"
            )
            params.append(json.dumps(_empty_ocr_documents(text_conn)))
        col_filter = ""
        if collection_ids:
            col_ph = ",".join("?" for _ in collection_ids)
            col_filter = (
                f"AND EXISTS (SELECT 1 FROM document_locations l2 "
                f"WHERE l2.doc_id = d.doc_id AND l2.is_active = 1 "
                f"AND l2.collection_id IN ({col_ph}))"
            )
            params.extend(collection_ids)
        params.append(int(limit))

        rows = master_conn.execute(
            f"""
            SELECT d.doc_id, d.sha256, d.sensitivity,
                   (
                       SELECT r.base_path || '|' || l.storage_path
                       FROM document_locations l
                       JOIN storage_roots r ON r.root_id = l.root_id
                       WHERE l.doc_id = d.doc_id AND l.is_active = 1 AND l.storage_path IS NOT NULL
                       LIMIT 1
                   ) AS resolved_storage
            FROM documents d
            WHERE d.lane IN ({lane_ph})
              AND d.sensitivity != 'restricted_pii'
              AND {status_filter}
              AND d.ext = '.pdf'
              {col_filter}
            ORDER BY d.error_code IS NOT NULL, d.extracted_at,
                     CASE d.lane WHEN 'normative' THEN 0 ELSE 1 END, d.bytes, d.doc_id
            LIMIT ?
            """,
            params,
        ).fetchall()

        for row in rows:
            if row["sensitivity"] == "restricted_pii":
                raise CorpusTextVerificationError("Intento bloqueado de enviar PII a OCR externo.")
            stats["processed"] += 1
            try:
                if not row["resolved_storage"]:
                    raise FileNotFoundError
                base_path, rel_storage = row["resolved_storage"].split("|", 1)
                pdf_path = Path(base_path) / rel_storage
                if (
                    os.stat(_win_long(pdf_path)).st_size > MAX_INGEST_PDF_BYTES
                    or sha256_file(pdf_path) != row["sha256"]
                ):
                    raise ValueError("El PDF no coincide con el original catalogado.")
                doc = pymupdf.open(_win_long(pdf_path))
                if not doc.is_pdf or doc.needs_pass or not doc.page_count:
                    doc.close()
                    raise ValueError("PDF no legible.")
            except (OSError, ValueError, RuntimeError, pymupdf.FileDataError):
                if retry_empty:
                    # El original no es de confianza. Solo sanear el índice ya existente.
                    prior = tuple(_stored_pages(text_conn, row["doc_id"]).values())
                    outcome = _ocr_outcome(row, prior, partial=True, error_code="ocr_source_error")
                    _save_extraction_outcome(master_conn, text_conn, outcome)
                    text_conn.commit()
                else:
                    master_conn.execute(
                        "UPDATE documents SET error_code = 'ocr_source_error', extracted_at = ? "
                        "WHERE doc_id = ?",
                        (utc_now_iso(), row["doc_id"]),
                    )
                master_conn.commit()
                stats["error"] += 1
                continue
            with doc:
                outcome = _ocr_pdf_batch(
                    doc,
                    row,
                    text_conn,
                    ocr_fn,
                    max_pages_per_doc,
                    dpi,
                    stats,
                )
            _save_extraction_outcome(master_conn, text_conn, outcome)
            stats[outcome.status] += 1
            text_conn.commit()
            master_conn.commit()
        return stats
    finally:
        text_conn.close()
        master_conn.close()


def apply_ai_enrichment(
    master_db: Path,
    text_db: Path,
    *,
    enrich_fn,
    limit: int = 50,
    only_opaque_names: bool = True,
) -> dict:
    """Enriquece `ai_summary` y `docs_fts` con IA sin modificar `document_pages.literal_text`."""
    master_conn = open_corpus_master(master_db, readonly=True)
    text_conn = open_corpus_text(text_db, readonly=False)
    stats = {"candidates": 0, "enriched": 0, "skipped": 0}
    try:
        rows = text_conn.execute(
            """
            SELECT doc_id, header_excerpt
            FROM document_text_meta
            WHERE ai_summary IS NULL AND length(header_excerpt) >= 80
            ORDER BY doc_id
            """
        ).fetchall()
        for row in rows:
            if stats["enriched"] >= limit:
                break
            doc_id = row["doc_id"]
            doc_info = master_conn.execute(
                "SELECT title, sensitivity, lane FROM documents WHERE doc_id = ?",
                (doc_id,),
            ).fetchone()
            if not doc_info or doc_info["sensitivity"] == "restricted_pii":
                continue
            if only_opaque_names and not _RE_OPAQUE_NAME.match((doc_info["title"] or "").strip()):
                stats["skipped"] += 1
                continue
            stats["candidates"] += 1
            result = enrich_fn(doc_info["title"], row["header_excerpt"])
            if not result or not str(result.get("summary", "")).strip():
                continue
            summary = str(result["summary"]).strip()
            meta_json = json.dumps(result, ensure_ascii=False, sort_keys=True)
            text_conn.execute(
                """
                UPDATE document_text_meta
                SET ai_summary = ?, ai_metadata_json = ?
                WHERE doc_id = ?
                """,
                (summary, meta_json, doc_id),
            )
            title, paths_txt, dos_txt, ent_txt = _fetch_doc_context(master_conn, doc_id)
            text_conn.execute("DELETE FROM docs_fts WHERE doc_id = ?", (doc_id,))
            text_conn.execute(
                """
                INSERT INTO docs_fts
                    (doc_id, title, logical_paths, dossier_text, entities_text,
                     header_excerpt, ai_summary)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (doc_id, title, paths_txt, dos_txt, ent_txt, row["header_excerpt"], summary),
            )
            stats["enriched"] += 1
        text_conn.commit()
        return stats
    finally:
        text_conn.close()
        master_conn.close()


def verify_corpus_text(
    master_db: Path,
    text_db: Path,
    *,
    sample_literal_checks: int = 1000,
) -> dict:
    """Audita integridad SQLite, 0 fugas PII, FTS5 y coincidencia literal byte a byte."""
    master_conn = open_corpus_master(master_db, readonly=True)
    text_conn = open_corpus_text(text_db, readonly=True)
    try:
        integrity = text_conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise CorpusTextVerificationError(f"PRAGMA integrity_check falló: {integrity}")
        fk_errors = text_conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise CorpusTextVerificationError(f"Errores de clave foránea: {len(fk_errors)}")

        pii_ids = {
            r[0]
            for r in master_conn.execute(
                "SELECT doc_id FROM documents WHERE sensitivity = 'restricted_pii'"
            )
        }
        indexed_ids = {
            r[0] for r in text_conn.execute("SELECT doc_id FROM document_text_meta")
        }
        leaks = pii_ids & indexed_ids
        if leaks:
            raise CorpusTextVerificationError(
                f"Fuga crítica: {len(leaks)} documentos PII presentes en corpus_text.sqlite."
            )

        invalid = master_conn.execute(
            "SELECT COUNT(*) FROM documents WHERE extract_status = 'ready' "
            "AND doc_id IN (SELECT value FROM json_each(?))",
            (json.dumps(_empty_ocr_documents(text_conn)),),
        ).fetchone()[0]
        if invalid:
            raise CorpusTextVerificationError(
                f"Hay {invalid} documentos ready con páginas OCR sin texto legible. "
                "Usa ocr --retry-empty para reintentarlos."
            )

        meta_count = len(indexed_ids)
        docs_fts_count = text_conn.execute("SELECT COUNT(*) FROM docs_fts").fetchone()[0]
        blocks_count = text_conn.execute("SELECT COUNT(*) FROM document_blocks").fetchone()[0]
        blocks_fts_count = text_conn.execute("SELECT COUNT(*) FROM blocks_fts").fetchone()[0]
        pages_count = text_conn.execute("SELECT COUNT(*) FROM document_pages").fetchone()[0]
        if docs_fts_count != meta_count:
            raise CorpusTextVerificationError(
                f"Desincronización docs_fts ({docs_fts_count}) != document_text_meta ({meta_count})"
            )
        if blocks_fts_count != blocks_count:
            raise CorpusTextVerificationError(
                f"Desincronización blocks_fts ({blocks_fts_count}) != "
                f"document_blocks ({blocks_count})"
            )

        # Verificación literal byte a byte (muestra o 100 % si sample_literal_checks <= 0).
        sql_blocks = (
            "SELECT b.block_id, b.doc_id, b.page_no, b.line_start, b.line_end, "
            "b.literal_sha256, p.literal_text "
            "FROM document_blocks b "
            "JOIN document_pages p ON p.doc_id = b.doc_id AND p.page_no = b.page_no "
            "ORDER BY b.block_id"
        )
        if sample_literal_checks > 0:
            sql_blocks += f" LIMIT {int(sample_literal_checks)}"
        checked = 0
        for row in text_conn.execute(sql_blocks):
            lines = row["literal_text"].splitlines()
            start_i, end_i = row["line_start"] - 1, row["line_end"]
            if not (0 <= start_i < end_i <= len(lines)):
                raise CorpusTextVerificationError(
                    f"Rango de líneas inválido en bloque {row['block_id']}"
                )
            actual = hashlib.sha256("\n".join(lines[start_i:end_i]).encode("utf-8")).hexdigest()
            if actual != row["literal_sha256"]:
                raise CorpusTextVerificationError(
                    f"Desajuste literal byte a byte en bloque {row['block_id']}"
                )
            checked += 1

        by_origin = {
            r[0]: r[1]
            for r in text_conn.execute(
                "SELECT text_origin, COUNT(*) FROM document_text_meta GROUP BY text_origin"
            )
        }
        by_status = {
            r[0]: r[1]
            for r in master_conn.execute(
                "SELECT extract_status, COUNT(*) FROM documents "
                "WHERE lane IN ('normative', 'documental') GROUP BY extract_status ORDER BY 2 DESC"
            )
        }
        return {
            "integrity": "ok",
            "schema_version": TEXT_SCHEMA_VERSION,
            "pii_leaks": 0,
            "docs_indexed": meta_count,
            "pages_indexed": pages_count,
            "blocks_indexed": blocks_count,
            "literal_blocks_verified": checked,
            "by_text_origin": by_origin,
            "master_text_lane_status": by_status,
        }
    finally:
        text_conn.close()
        master_conn.close()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extracción incremental a corpus_text.sqlite.")
    parser.add_argument(
        "--master-db",
        type=Path,
        default=Path(r"D:\fiaga_corpus\corpus_master.sqlite"),
    )
    parser.add_argument(
        "--text-db",
        type=Path,
        default=Path(r"D:\fiaga_corpus\corpus_text.sqlite"),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_ext = sub.add_parser("extract", help="Extrae documentos pendientes a corpus_text.sqlite.")
    p_ext.add_argument("--lanes", default="normative,documental")
    p_ext.add_argument("--limit", type=int, default=None)
    p_ext.add_argument("--workers", type=int, default=4)

    p_ocr = sub.add_parser("ocr", help="Procesa páginas pendientes con OCR local.")
    p_ocr.add_argument("--engine", choices=("indra", "paddle"), default="indra")
    p_ocr.add_argument("--lanes", default="normative,documental")
    p_ocr.add_argument("--collection", action="append", dest="collections")
    p_ocr.add_argument("--limit", type=int, default=20)
    p_ocr.add_argument("--max-pages-per-doc", type=int, default=20)
    p_ocr.add_argument("--dpi", type=int, default=160)
    p_ocr.add_argument(
        "--retry-empty",
        action="store_true",
        help="Reintenta solo documentos ready con páginas OCR sin texto legible.",
    )

    p_ver = sub.add_parser("verify", help="Verifica integridad, PII y citas literales byte a byte.")
    p_ver.add_argument("--sample", type=int, default=2000)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.command == "extract":
        lanes = tuple(x.strip() for x in args.lanes.split(",") if x.strip())
        res = extract_corpus_text(
            args.master_db,
            args.text_db,
            lanes=lanes,
            limit=args.limit,
            workers=args.workers,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "ocr":
        from .local_ocr import create_local_ocr

        with create_local_ocr(args.engine) as ocr:
            res = run_ai_ocr_queue(
                args.master_db,
                args.text_db,
                ocr_fn=ocr,
                lanes=tuple(x.strip() for x in args.lanes.split(",") if x.strip()),
                collection_ids=tuple(args.collections or ()),
                limit=args.limit,
                max_pages_per_doc=args.max_pages_per_doc,
                dpi=args.dpi,
                retry_empty=args.retry_empty,
            )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "verify":
        res = verify_corpus_text(args.master_db, args.text_db, sample_literal_checks=args.sample)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    raise ValueError(f"Comando desconocido: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
