"""Carril Tabular (tabular_store.sqlite) para libros Excel (.xlsx/.xlsm) y CSV/TSV (Fase 2).

Extrae hojas, encabezados detectados automáticamente y filas estructuradas en JSON
con trazabilidad exacta `(doc_id, sheet_name, excel_row_num)` más índices FTS5
(`sheets_fts` y `rows_fts`) para localización y consultas SQL seguras sin alucinaciones.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from io import StringIO
from pathlib import Path

from lxml import etree

from .corpus_master import open_corpus_master, utc_now_iso

TABULAR_SCHEMA_VERSION = "1.0.0"
TABULAR_EXTRACTOR_VERSION = "corpus_tabular_v1.0"

MAX_TABULAR_BYTES = 150 * 1024 * 1024
MAX_ROWS_PER_SHEET = 25_000
MAX_COLS_PER_SHEET = 120
MAX_CELL_CHARS = 1000
MAX_ROW_TEXT_CHARS = 4000

_EXCEL_EPOCH = dt.date(1899, 12, 30)
_BUILTIN_DATE_FMT_IDS = frozenset({14, 15, 16, 17, 18, 19, 20, 21, 22, 45, 46, 47})
_RE_CELL_COL = re.compile(r"^([A-Za-z]+)")
_RE_DATE_FMT = re.compile(r"(?:yy|dd|mm)", re.I)

TABULAR_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS tabular_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workbooks (
    doc_id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    filename TEXT NOT NULL,
    ext TEXT NOT NULL,
    sheet_count INTEGER NOT NULL,
    total_rows INTEGER NOT NULL,
    extractor_version TEXT NOT NULL,
    extracted_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workbook_sheets (
    sheet_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES workbooks(doc_id) ON DELETE CASCADE,
    sheet_index INTEGER NOT NULL,
    sheet_name TEXT NOT NULL,
    header_row_num INTEGER NOT NULL,
    col_count INTEGER NOT NULL,
    row_count INTEGER NOT NULL,
    truncated INTEGER NOT NULL DEFAULT 0,
    columns_json TEXT NOT NULL,
    sample_rows_json TEXT NOT NULL,
    schema_fingerprint TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sheet_rows (
    sheet_id TEXT NOT NULL REFERENCES workbook_sheets(sheet_id) ON DELETE CASCADE,
    excel_row_num INTEGER NOT NULL,
    row_json TEXT NOT NULL,
    row_text TEXT NOT NULL,
    PRIMARY KEY (sheet_id, excel_row_num)
);

CREATE VIRTUAL TABLE IF NOT EXISTS sheets_fts USING fts5(
    sheet_id UNINDEXED,
    doc_id UNINDEXED,
    filename,
    sheet_name,
    columns_text,
    sample_text,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE VIRTUAL TABLE IF NOT EXISTS rows_fts USING fts5(
    sheet_id UNINDEXED,
    doc_id UNINDEXED,
    excel_row_num UNINDEXED,
    row_text,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE INDEX IF NOT EXISTS idx_sheets_doc ON workbook_sheets(doc_id);
CREATE INDEX IF NOT EXISTS idx_rows_sheet ON sheet_rows(sheet_id);
"""


class TabularVerificationError(RuntimeError):
    """Error al verificar integridad o aislamiento PII en tabular_store.sqlite."""


@dataclass(frozen=True)
class ExtractedSheet:
    sheet_index: int
    sheet_name: str
    header_row_num: int
    columns: tuple[str, ...]
    rows: tuple[tuple[int, dict[str, str], str], ...]  # (excel_row_num, row_dict, row_text)
    truncated: bool = False


@dataclass(frozen=True)
class TabularOutcome:
    doc_id: str
    sha256: str
    filename: str
    ext: str
    status: str  # ready | pending_conversion | error | unsupported
    sheets: tuple[ExtractedSheet, ...] = ()
    error_code: str | None = None


def _win_long(path: Path) -> str:
    raw = os.path.abspath(str(path))
    if os.name == "nt" and not raw.startswith("\\\\?\\"):
        return "\\\\?\\" + raw
    return raw


def open_tabular_store(db_path: Path, *, readonly: bool = False) -> sqlite3.Connection:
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


def init_tabular_store(db_path: Path) -> sqlite3.Connection:
    conn = open_tabular_store(db_path, readonly=False)
    conn.executescript(TABULAR_SCHEMA_DDL)
    now = utc_now_iso()
    conn.execute(
        "INSERT OR IGNORE INTO tabular_meta (key, value) VALUES ('schema_version', ?)",
        (TABULAR_SCHEMA_VERSION,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO tabular_meta (key, value) VALUES ('extractor_version', ?)",
        (TABULAR_EXTRACTOR_VERSION,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO tabular_meta (key, value) VALUES ('updated_at', ?)",
        (now,),
    )
    conn.commit()
    return conn


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _format_excel_serial_date(raw_val: str) -> str:
    try:
        serial = float(raw_val)
    except ValueError:
        return raw_val
    # Rango plausible de fechas Excel (1950 a 2099).
    if not (18_000 <= serial <= 74_000):
        return raw_val
    days = int(serial)
    target = _EXCEL_EPOCH + dt.timedelta(days=days)
    return target.isoformat()


def _load_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    strings: list[str] = []
    with zf.open("xl/sharedStrings.xml") as fh:
        for _event, elem in etree.iterparse(fh, events=("end",), recover=True):
            if _local_tag(elem.tag) == "si":
                parts = [
                    node.text
                    for node in elem.iter()
                    if _local_tag(node.tag) == "t" and node.text
                ]
                strings.append("".join(parts))
                elem.clear()
    return strings


def _load_date_style_indices(zf: zipfile.ZipFile) -> set[int]:
    if "xl/styles.xml" not in zf.namelist():
        return set()
    try:
        root = etree.fromstring(zf.read("xl/styles.xml"))
    except Exception:
        return set()
    custom_date_fmts: set[int] = set()
    for elem in root.iter():
        if _local_tag(elem.tag) == "numFmt":
            try:
                fid = int(elem.get("numFmtId", "-1"))
            except ValueError:
                continue
            code = elem.get("formatCode", "")
            # Descarta colores entre corchetes y literales entre comillas antes de probar fecha.
            stripped = re.sub(r"\[[^\]]*\]|\"[^\"]*\"", "", code)
            if _RE_DATE_FMT.search(stripped):
                custom_date_fmts.add(fid)

    date_xfs: set[int] = set()
    cell_xfs = None
    for elem in root.iter():
        if _local_tag(elem.tag) == "cellXfs":
            cell_xfs = elem
            break
    if cell_xfs is not None:
        xf_idx = 0
        for child in cell_xfs:
            if _local_tag(child.tag) == "xf":
                try:
                    num_fmt_id = int(child.get("numFmtId", "0"))
                except ValueError:
                    num_fmt_id = 0
                if num_fmt_id in _BUILTIN_DATE_FMT_IDS or num_fmt_id in custom_date_fmts:
                    date_xfs.add(xf_idx)
                xf_idx += 1
    return date_xfs


def _resolve_workbook_sheets(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    """Devuelve lista ordenada de `(sheet_name, zip_member_path)`."""
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names:
        return []
    wb_root = etree.fromstring(zf.read("xl/workbook.xml"))
    rel_map: dict[str, str] = {}
    if "xl/_rels/workbook.xml.rels" in names:
        rels_root = etree.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        for rel in rels_root:
            rid = rel.get("Id")
            target = rel.get("Target", "")
            if rid and target:
                clean = target.lstrip("/")
                if not clean.startswith("xl/"):
                    clean = "xl/" + clean
                rel_map[rid] = clean

    sheets: list[tuple[str, str]] = []
    for elem in wb_root.iter():
        if _local_tag(elem.tag) == "sheet":
            sname = elem.get("name") or f"Hoja_{len(sheets) + 1}"
            rid = None
            for k, v in elem.attrib.items():
                if _local_tag(k) == "id":
                    rid = v
                    break
            target = rel_map.get(rid or "")
            if target and target in names:
                sheets.append((sname, target))
    return sheets


def _clean_cell_value(val: str) -> str:
    cleaned = " ".join(val.replace("\r\n", "\n").replace("\r", "\n").split())
    if len(cleaned) > MAX_CELL_CHARS:
        cleaned = cleaned[:MAX_CELL_CHARS]
    return cleaned


def _dedup_headers(raw_headers: list[str], col_count: int) -> tuple[str, ...]:
    seen: dict[str, int] = {}
    result: list[str] = []
    for idx in range(col_count):
        base = raw_headers[idx] if idx < len(raw_headers) else ""
        base = " ".join(base.split())[:100]
        if not base:
            base = f"col_{idx + 1}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        name = base if count == 1 else f"{base}_{count}"
        result.append(name)
    return tuple(result)


def _detect_header_index(raw_rows: list[tuple[int, dict[int, str]]]) -> int:
    """Elige la mejor fila de encabezados entre las primeras 15 filas no vacías."""
    probe = raw_rows[:15]
    best_idx = 0
    best_score = -1.0
    for idx, (_rnum, cells) in enumerate(probe):
        vals = [v for v in cells.values() if v]
        if not vals:
            continue
        non_numeric = sum(1 for v in vals if not re.fullmatch(r"[-+]?\d+(?:[.,]\d+)?", v))
        distinct = len(set(vals))
        avg_len = sum(len(v) for v in vals) / len(vals)
        # Penaliza títulos largos en una sola celda o filas puramente numéricas.
        length_penalty = 0.5 if avg_len > 60 else 1.0
        score = (non_numeric * 2.0 + distinct) * length_penalty
        if len(vals) == 1:
            score *= 0.25
        if score > best_score:
            best_score = score
            best_idx = idx
    return best_idx


def _finalize_sheet(
    sheet_index: int,
    sheet_name: str,
    raw_rows: list[tuple[int, dict[int, str]]],
    truncated: bool,
) -> ExtractedSheet | None:
    if not raw_rows:
        return None
    hdr_pos = _detect_header_index(raw_rows)
    header_row_num, header_cells = raw_rows[hdr_pos]

    max_col = max((max(cells.keys(), default=0) for _rn, cells in raw_rows), default=0)
    col_count = min(MAX_COLS_PER_SHEET, max_col + 1)
    raw_headers = [header_cells.get(c, "") for c in range(col_count)]
    columns = _dedup_headers(raw_headers, col_count)

    data_rows: list[tuple[int, dict[str, str], str]] = []
    for excel_row_num, cells in raw_rows[hdr_pos + 1 :]:
        row_dict: dict[str, str] = {}
        parts: list[str] = []
        for col_i, col_name in enumerate(columns):
            val = cells.get(col_i, "")
            if val:
                row_dict[col_name] = val
                parts.append(f"{col_name}: {val}")
        if row_dict:
            row_text = " | ".join(parts)[:MAX_ROW_TEXT_CHARS]
            data_rows.append((excel_row_num, row_dict, row_text))

    return ExtractedSheet(
        sheet_index=sheet_index,
        sheet_name=sheet_name,
        header_row_num=header_row_num,
        columns=columns,
        rows=tuple(data_rows),
        truncated=truncated,
    )


def extract_xlsx_file(
    path: Path,
    doc_id: str,
    sha256: str,
    filename: str,
    ext: str,
    *,
    max_rows_per_sheet: int = MAX_ROWS_PER_SHEET,
) -> TabularOutcome:
    """Extrae un libro `.xlsx`/`.xlsm` en streaming con `zipfile` + `lxml.etree`."""
    try:
        size_b = os.stat(_win_long(path)).st_size
    except OSError:
        return TabularOutcome(doc_id, sha256, filename, ext, status="error", error_code="missing")
    if size_b > MAX_TABULAR_BYTES:
        return TabularOutcome(
            doc_id, sha256, filename, ext, status="error", error_code="xlsx_oversized"
        )
    try:
        with zipfile.ZipFile(_win_long(path), "r") as zf:
            shared = _load_shared_strings(zf)
            date_styles = _load_date_style_indices(zf)
            sheet_entries = _resolve_workbook_sheets(zf)
            if not sheet_entries:
                return TabularOutcome(
                    doc_id, sha256, filename, ext, status="error", error_code="xlsx_no_sheets"
                )

            extracted_sheets: list[ExtractedSheet] = []
            for s_idx, (sheet_name, member_path) in enumerate(sheet_entries, 1):
                raw_rows: list[tuple[int, dict[int, str]]] = []
                truncated = False
                fallback_rnum = 0
                with zf.open(member_path) as fh:
                    for _event, elem in etree.iterparse(fh, events=("end",), recover=True):
                        if _local_tag(elem.tag) != "row":
                            continue
                        fallback_rnum += 1
                        r_attr = elem.get("r")
                        excel_row_num = (
                            int(r_attr) if (r_attr and r_attr.isdigit()) else fallback_rnum
                        )
                        cells: dict[int, str] = {}
                        fallback_cidx = 0
                        for c_elem in elem:
                            if _local_tag(c_elem.tag) != "c":
                                continue
                            ref = c_elem.get("r") or ""
                            m_col = _RE_CELL_COL.match(ref)
                            col_idx = (
                                _col_letters_to_index(m_col.group(1))
                                if m_col
                                else fallback_cidx
                            )
                            fallback_cidx = col_idx + 1
                            if col_idx >= MAX_COLS_PER_SHEET:
                                continue

                            c_type = c_elem.get("t") or ""
                            s_attr = c_elem.get("s")
                            val_text = ""
                            if c_type == "inlineStr":
                                parts = [
                                    n.text
                                    for n in c_elem.iter()
                                    if _local_tag(n.tag) == "t" and n.text
                                ]
                                val_text = "".join(parts)
                            else:
                                v_node = None
                                for child in c_elem:
                                    if _local_tag(child.tag) == "v":
                                        v_node = child
                                        break
                                if v_node is not None and v_node.text is not None:
                                    raw_v = v_node.text
                                    if c_type == "s":
                                        try:
                                            val_text = shared[int(raw_v)]
                                        except (ValueError, IndexError):
                                            val_text = raw_v
                                    elif c_type == "b":
                                        val_text = "TRUE" if raw_v == "1" else "FALSE"
                                    elif c_type in {"str", "e"}:
                                        val_text = raw_v
                                    else:
                                        if (
                                            s_attr
                                            and s_attr.isdigit()
                                            and int(s_attr) in date_styles
                                        ):
                                            val_text = _format_excel_serial_date(raw_v)
                                        else:
                                            val_text = raw_v

                            cleaned = _clean_cell_value(val_text)
                            if cleaned:
                                cells[col_idx] = cleaned

                        elem.clear()
                        if cells:
                            if len(raw_rows) >= max_rows_per_sheet + 15:
                                truncated = True
                                break
                            raw_rows.append((excel_row_num, cells))

                sheet_obj = _finalize_sheet(s_idx, sheet_name, raw_rows, truncated)
                if sheet_obj is not None:
                    extracted_sheets.append(sheet_obj)

        if not extracted_sheets:
            return TabularOutcome(
                doc_id, sha256, filename, ext, status="error", error_code="xlsx_empty"
            )
        return TabularOutcome(
            doc_id=doc_id,
            sha256=sha256,
            filename=filename,
            ext=ext,
            status="ready",
            sheets=tuple(extracted_sheets),
        )
    except Exception:
        return TabularOutcome(
            doc_id, sha256, filename, ext, status="error", error_code="xlsx_corrupt"
        )


def extract_csv_file(
    path: Path,
    doc_id: str,
    sha256: str,
    filename: str,
    ext: str,
    *,
    max_rows_per_sheet: int = MAX_ROWS_PER_SHEET,
) -> TabularOutcome:
    """Extrae `.csv`/`.tsv` detectando delimitador y codificación."""
    try:
        raw_bytes = Path(_win_long(path)).read_bytes()
    except OSError:
        return TabularOutcome(doc_id, sha256, filename, ext, status="error", error_code="missing")
    if len(raw_bytes) > MAX_TABULAR_BYTES:
        return TabularOutcome(
            doc_id, sha256, filename, ext, status="error", error_code="csv_oversized"
        )
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None or not text.strip():
        return TabularOutcome(doc_id, sha256, filename, ext, status="error", error_code="csv_empty")

    delimiter = "\t" if ext == ".tsv" else ","
    if ext != ".tsv":
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;|\t")
            delimiter = dialect.delimiter
        except csv.Error:
            delimiter = ";" if sample.count(";") > sample.count(",") else ","

    raw_rows: list[tuple[int, dict[int, str]]] = []
    truncated = False
    reader = csv.reader(StringIO(text), delimiter=delimiter)
    for rnum, row in enumerate(reader, 1):
        cells = {
            c_idx: _clean_cell_value(cell)
            for c_idx, cell in enumerate(row[:MAX_COLS_PER_SHEET])
            if _clean_cell_value(cell)
        }
        if cells:
            if len(raw_rows) >= max_rows_per_sheet + 15:
                truncated = True
                break
            raw_rows.append((rnum, cells))

    sheet_obj = _finalize_sheet(1, Path(filename).stem[:80] or "datos", raw_rows, truncated)
    if sheet_obj is None:
        return TabularOutcome(doc_id, sha256, filename, ext, status="error", error_code="csv_empty")
    return TabularOutcome(
        doc_id=doc_id,
        sha256=sha256,
        filename=filename,
        ext=ext,
        status="ready",
        sheets=(sheet_obj,),
    )


def _snapshot_verified_tabular(
    file_path: Path, expected_sha256: str, ext: str
) -> tuple[Path | None, str | None]:
    """Copia el archivo tabular a un temporal privado verificando SHA-256 antes de leer."""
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


def extract_tabular_file(
    *,
    doc_id: str,
    sha256: str,
    filename: str,
    ext: str,
    file_path: Path | None,
    max_rows_per_sheet: int = MAX_ROWS_PER_SHEET,
) -> TabularOutcome:
    ext_low = (ext or "").lower()
    if ext_low == ".xls":
        return TabularOutcome(doc_id, sha256, filename, ext_low, status="pending_conversion")
    if file_path is None or not os.path.isfile(_win_long(file_path)):
        return TabularOutcome(
            doc_id, sha256, filename, ext_low, status="error", error_code="missing"
        )
    if ext_low not in {".xlsx", ".xlsm", ".csv", ".tsv"}:
        return TabularOutcome(
            doc_id, sha256, filename, ext_low, status="unsupported", error_code=f"ext:{ext_low}"
        )
    verified_path, err = _snapshot_verified_tabular(file_path, sha256, ext_low)
    if err or verified_path is None:
        return TabularOutcome(
            doc_id, sha256, filename, ext_low, status="error", error_code=err or "missing"
        )
    try:
        if ext_low in {".xlsx", ".xlsm"}:
            return extract_xlsx_file(
                verified_path,
                doc_id,
                sha256,
                filename,
                ext_low,
                max_rows_per_sheet=max_rows_per_sheet,
            )
        return extract_csv_file(
            verified_path,
            doc_id,
            sha256,
            filename,
            ext_low,
            max_rows_per_sheet=max_rows_per_sheet,
        )
    finally:
        try:
            verified_path.unlink(missing_ok=True)
        except OSError:
            pass


def _worker_tabular_job(job: tuple[str, str, str, str, str | None, int]) -> TabularOutcome:
    doc_id, sha256, filename, ext, path_str, max_rows = job
    return extract_tabular_file(
        doc_id=doc_id,
        sha256=sha256,
        filename=filename,
        ext=ext,
        file_path=Path(path_str) if path_str else None,
        max_rows_per_sheet=max_rows,
    )


def _save_tabular_outcome(
    master_conn: sqlite3.Connection,
    tab_conn: sqlite3.Connection,
    outcome: TabularOutcome,
) -> tuple[int, int]:
    now = utc_now_iso()
    doc_id = outcome.doc_id
    if outcome.status == "ready" and outcome.sheets:
        total_rows = sum(len(s.rows) for s in outcome.sheets)
        # Evitar dos recorridos de FTS5 por libro nuevo.
        if tab_conn.execute("SELECT 1 FROM workbooks WHERE doc_id=?", (doc_id,)).fetchone():
            tab_conn.execute("DELETE FROM sheets_fts WHERE doc_id = ?", (doc_id,))
            tab_conn.execute("DELETE FROM rows_fts WHERE doc_id = ?", (doc_id,))
            tab_conn.execute("DELETE FROM workbooks WHERE doc_id = ?", (doc_id,))
        tab_conn.execute(
            """
            INSERT INTO workbooks
                (doc_id, sha256, filename, ext, sheet_count, total_rows,
                 extractor_version, extracted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                doc_id,
                outcome.sha256,
                outcome.filename,
                outcome.ext,
                len(outcome.sheets),
                total_rows,
                TABULAR_EXTRACTOR_VERSION,
                now,
            ),
        )
        for sheet in outcome.sheets:
            sheet_id = f"sht_{doc_id}_{sheet.sheet_index:03d}"
            cols_json = json.dumps(list(sheet.columns), ensure_ascii=False)
            sample = [r[1] for r in sheet.rows[:5]]
            sample_json = json.dumps(sample, ensure_ascii=False)
            schema_fp = hashlib.sha256(cols_json.encode("utf-8")).hexdigest()[:24]
            tab_conn.execute(
                """
                INSERT INTO workbook_sheets
                    (sheet_id, doc_id, sheet_index, sheet_name, header_row_num,
                     col_count, row_count, truncated, columns_json, sample_rows_json,
                     schema_fingerprint)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sheet_id,
                    doc_id,
                    sheet.sheet_index,
                    sheet.sheet_name,
                    sheet.header_row_num,
                    len(sheet.columns),
                    len(sheet.rows),
                    1 if sheet.truncated else 0,
                    cols_json,
                    sample_json,
                    schema_fp,
                ),
            )
            tab_conn.execute(
                """
                INSERT INTO sheets_fts
                    (sheet_id, doc_id, filename, sheet_name, columns_text, sample_text)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    sheet_id,
                    doc_id,
                    outcome.filename,
                    sheet.sheet_name,
                    " | ".join(sheet.columns),
                    " || ".join(r[2] for r in sheet.rows[:5]),
                ),
            )
            if sheet.rows:
                tab_conn.executemany(
                    "INSERT INTO sheet_rows (sheet_id, excel_row_num, row_json, row_text) "
                    "VALUES (?, ?, ?, ?)",
                    [
                        (sheet_id, rnum, json.dumps(rdict, ensure_ascii=False), rtext)
                        for rnum, rdict, rtext in sheet.rows
                    ],
                )
                tab_conn.executemany(
                    "INSERT INTO rows_fts (sheet_id, doc_id, excel_row_num, row_text) "
                    "VALUES (?, ?, ?, ?)",
                    [(sheet_id, doc_id, rnum, rtext) for rnum, _rdict, rtext in sheet.rows],
                )

        master_conn.execute(
            """
            UPDATE documents
            SET page_count = ?,
                extract_status = 'ready',
                text_origin = 'tabular',
                ocr_quality_tier = 'native',
                needs_review = 0,
                extractor_version = ?,
                extracted_at = ?,
                error_code = NULL,
                updated_at = ?
            WHERE doc_id = ?
            """,
            (len(outcome.sheets), TABULAR_EXTRACTOR_VERSION, now, now, doc_id),
        )
        return len(outcome.sheets), total_rows

    master_conn.execute(
        """
        UPDATE documents
        SET extract_status = ?,
            extractor_version = ?,
            extracted_at = ?,
            error_code = ?,
            updated_at = ?
        WHERE doc_id = ?
        """,
        (outcome.status, TABULAR_EXTRACTOR_VERSION, now, outcome.error_code, now, doc_id),
    )
    return 0, 0


def extract_corpus_tabular(
    master_db: Path,
    tabular_db: Path,
    *,
    limit: int | None = None,
    workers: int = 4,
    max_rows_per_sheet: int = MAX_ROWS_PER_SHEET,
    commit_every: int = 50,
    progress_every: int = 250,
) -> dict:
    """Extrae incrementalmente los documentos `pending` del carril `tabular`."""
    master_conn = open_corpus_master(master_db, readonly=False)
    tab_conn = init_tabular_store(tabular_db)
    t0 = dt.datetime.now(dt.UTC)
    stats = {
        "queued": 0,
        "ready": 0,
        "pending_conversion": 0,
        "error": 0,
        "unsupported": 0,
        "sheets_written": 0,
        "rows_written": 0,
    }
    try:
        sql = """
            SELECT d.doc_id, d.sha256, d.ext, d.title,
                   (
                       SELECT r.base_path || '|' || l.storage_path || '|' || l.original_filename
                       FROM document_locations l
                       JOIN storage_roots r ON r.root_id = l.root_id
                       WHERE l.doc_id = d.doc_id
                         AND l.is_active = 1
                         AND l.storage_path IS NOT NULL
                       ORDER BY l.loc_id
                       LIMIT 1
                   ) AS resolved_info
            FROM documents d
            WHERE d.lane = 'tabular'
              AND d.sensitivity != 'restricted_pii'
              AND d.extract_status = 'pending'
            ORDER BY CASE WHEN d.sensitivity = 'control_matrix' THEN 0 ELSE 1 END,
                     d.bytes ASC, d.doc_id
        """
        params: list = []
        if limit is not None and limit > 0:
            sql += " LIMIT ?"
            params.append(int(limit))

        jobs: list[tuple[str, str, str, str, str | None, int]] = []
        for row in master_conn.execute(sql, params):
            path_str = None
            filename = f"{row['title']}{row['ext']}"
            if row["resolved_info"]:
                base_path, rel_storage, orig_fname = row["resolved_info"].split("|", 2)
                path_str = str(Path(base_path) / rel_storage)
                filename = orig_fname or filename
            jobs.append(
                (row["doc_id"], row["sha256"], filename, row["ext"], path_str, max_rows_per_sheet)
            )

        stats["queued"] = len(jobs)
        if not jobs:
            return stats

        processed = 0

        def _handle(outcome: TabularOutcome) -> None:
            nonlocal processed
            stats[outcome.status] = stats.get(outcome.status, 0) + 1
            s_cnt, r_cnt = _save_tabular_outcome(master_conn, tab_conn, outcome)
            stats["sheets_written"] += s_cnt
            stats["rows_written"] += r_cnt
            processed += 1
            if processed % commit_every == 0:
                tab_conn.commit()
                master_conn.commit()
            if progress_every and processed % progress_every == 0:
                print(
                    f"[corpus_tabular] {processed}/{len(jobs)} | ready={stats['ready']} "
                    f"sheets={stats['sheets_written']} rows={stats['rows_written']} "
                    f"error={stats['error']}",
                    flush=True,
                )

        if workers <= 1 or len(jobs) <= 8:
            for job in jobs:
                _handle(_worker_tabular_job(job))
        else:
            with ProcessPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_worker_tabular_job, job) for job in jobs]
                for fut in as_completed(futures):
                    _handle(fut.result())

        tab_conn.execute(
            "INSERT OR REPLACE INTO tabular_meta (key, value) VALUES ('updated_at', ?)",
            (utc_now_iso(),),
        )
        tab_conn.commit()
        master_conn.commit()
        stats["elapsed_seconds"] = round((dt.datetime.now(dt.UTC) - t0).total_seconds(), 2)
        return stats
    finally:
        tab_conn.close()
        master_conn.close()


def verify_tabular_store(master_db: Path, tabular_db: Path) -> dict:
    """Audita integridad SQLite, 0 fugas PII y sincronización FTS5 de tabular_store.sqlite."""
    master_conn = open_corpus_master(master_db, readonly=True)
    tab_conn = open_tabular_store(tabular_db, readonly=True)
    try:
        integrity = tab_conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise TabularVerificationError(f"PRAGMA integrity_check falló: {integrity}")
        fk_errors = tab_conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise TabularVerificationError(f"Errores de clave foránea: {len(fk_errors)}")

        pii_ids = {
            r[0]
            for r in master_conn.execute(
                "SELECT doc_id FROM documents WHERE sensitivity = 'restricted_pii'"
            )
        }
        wb_ids = {r[0] for r in tab_conn.execute("SELECT doc_id FROM workbooks")}
        leaks = pii_ids & wb_ids
        if leaks:
            raise TabularVerificationError(
                f"Fuga crítica: {len(leaks)} documentos PII presentes en tabular_store.sqlite."
            )

        sheets_cnt = tab_conn.execute("SELECT COUNT(*) FROM workbook_sheets").fetchone()[0]
        sheets_fts_cnt = tab_conn.execute("SELECT COUNT(*) FROM sheets_fts").fetchone()[0]
        rows_cnt = tab_conn.execute("SELECT COUNT(*) FROM sheet_rows").fetchone()[0]
        rows_fts_cnt = tab_conn.execute("SELECT COUNT(*) FROM rows_fts").fetchone()[0]
        if sheets_cnt != sheets_fts_cnt:
            raise TabularVerificationError(
                f"Desincronización sheets_fts ({sheets_fts_cnt}) != workbook_sheets ({sheets_cnt})"
            )
        if rows_cnt != rows_fts_cnt:
            raise TabularVerificationError(
                f"Desincronización rows_fts ({rows_fts_cnt}) != sheet_rows ({rows_cnt})"
            )

        by_status = {
            r[0]: r[1]
            for r in master_conn.execute(
                "SELECT extract_status, COUNT(*) FROM documents "
                "WHERE lane = 'tabular' GROUP BY extract_status ORDER BY 2 DESC"
            )
        }
        return {
            "integrity": "ok",
            "schema_version": TABULAR_SCHEMA_VERSION,
            "pii_leaks": 0,
            "workbooks_indexed": len(wb_ids),
            "sheets_indexed": sheets_cnt,
            "rows_indexed": rows_cnt,
            "master_tabular_lane_status": by_status,
        }
    finally:
        tab_conn.close()
        master_conn.close()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extracción incremental a tabular_store.sqlite.")
    parser.add_argument(
        "--master-db",
        type=Path,
        default=Path(r"D:\fiaga_corpus\corpus_master.sqlite"),
    )
    parser.add_argument(
        "--tabular-db",
        type=Path,
        default=Path(r"D:\fiaga_corpus\tabular_store.sqlite"),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_ext = sub.add_parser("extract", help="Extrae hojas Excel/CSV pendientes.")
    p_ext.add_argument("--limit", type=int, default=None)
    p_ext.add_argument("--workers", type=int, default=4)
    p_ext.add_argument("--max-rows", type=int, default=MAX_ROWS_PER_SHEET)

    sub.add_parser("verify", help="Audita integridad, PII y conteos de tabular_store.sqlite.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.command == "extract":
        res = extract_corpus_tabular(
            args.master_db,
            args.tabular_db,
            limit=args.limit,
            workers=args.workers,
            max_rows_per_sheet=args.max_rows,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "verify":
        res = verify_tabular_store(args.master_db, args.tabular_db)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    raise ValueError(f"Comando desconocido: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
