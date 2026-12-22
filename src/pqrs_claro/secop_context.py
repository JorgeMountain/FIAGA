"""Segunda búsqueda local de pasajes vinculados a un contrato específico de SECOP II."""

from __future__ import annotations

import re
import sqlite3
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from .corpus_entities import fold_ascii
from .external_connectors import _RE_EMAIL, _RE_PERSONAL_ID

_CONTRACT = re.compile(r"(?<![a-z0-9])CO1\.PCCNTR\.[0-9]{5,12}(?![a-z0-9]|[./-]\d)", re.I)
_OTHER_ID = re.compile(r"(?<![a-z0-9])CO1\.PCCNTR\.?([0-9]+)", re.I)
_EXCLUDED = re.compile(
    r"\b(?:pqrs\w*|peticion|respuesta|solicitud|nomina|historias? clinicas?)\b|"
    r"^secop ii (?:co1|udea)",
    re.I,
)
_SECONDS = 2.0
_BATCH = 48
_MAX_DOCS = 96
_MAX_BYTES = 96 * 1024 * 1024
_MAX_CHUNKS = 1200
# Un archivo inaccesible puede tardar más que el presupuesto de SQLite.
_READERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="secop-local")


def _locate(path, master, scope, case_id, ids, deadline, *, tables):
    """Solo recuperar ubicaciones FTS del ámbito autorizado, nunca resúmenes de IA."""
    if not path.is_file():
        return
    if tables:
        fts, lane = "rows_fts", "tabular"
        position = "s.sheet_index, f.excel_row_num, NULL"
        joins = """
            CROSS JOIN workbook_sheets s ON s.sheet_id=f.sheet_id AND s.doc_id=f.doc_id
            CROSS JOIN workbooks m ON m.doc_id=f.doc_id
        """
    else:
        fts, lane = "blocks_fts", "documental"
        position = "b.page_no, b.line_start, b.line_end"
        joins = """
            CROSS JOIN document_blocks b ON b.block_id=f.block_id AND b.doc_id=f.doc_id
            CROSS JOIN document_text_meta m ON m.doc_id=f.doc_id
            CROSS JOIN document_pages p ON p.doc_id=f.doc_id AND p.page_no=b.page_no
              AND p.method='native' AND p.needs_review=0
        """
    ph = ",".join("?" for _ in scope)
    sql = f"""
        SELECT f.doc_id, d.bytes, {position}
        FROM {fts} f
        CROSS JOIN master.documents d ON d.doc_id=f.doc_id
        {joins}
        WHERE {fts} MATCH ? AND d.lane=? AND m.sha256=d.sha256
          AND d.is_latest=1 AND d.catalog_validity!='superseded'
          AND d.extract_status='ready' AND d.needs_review=0
          AND d.doc_family NOT IN ('letter_pqrs','ticket_article','correspondence','oficio')
          AND d.sensitivity!='restricted_pii'
          AND (d.case_id=? OR (d.case_id IS NULL AND d.sensitivity!='case_private'))
          AND EXISTS (
              SELECT 1 FROM master.document_locations l
              JOIN master.storage_roots r ON r.root_id=l.root_id
              WHERE l.doc_id=d.doc_id AND l.collection_id IN ({ph})
                AND l.is_active=1 AND l.sensitivity_override!='restricted_pii'
                AND (l.sensitivity_override!='case_private' OR d.case_id IS NOT NULL)
                AND l.storage_path!='' AND r.base_path!=''
          )
        LIMIT 160
    """
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.05)) as conn:
        conn.execute("ATTACH DATABASE ? AS master", (master.resolve().as_uri() + "?mode=ro",))
        conn.execute("PRAGMA query_only=ON")
        conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 2000)
        for start in range(0, len(ids), _BATCH):
            if time.monotonic() >= deadline:
                raise TimeoutError
            # FTS tokeniza los puntos. La comprobación literal posterior es obligatoria.
            numbers = " OR ".join(f'"{v.rsplit(".", 1)[1]}"' for v in ids[start : start + _BATCH])
            query = f'"CO1 PCCNTR" AND ({numbers})'
            for sid, size, page, first, last in conn.execute(sql, [query, lane, case_id, *scope]):
                if tables:
                    yield sid, size, f"{sid}:s{page}:r{first}"
                else:
                    yield sid, size, f"{sid}:{page}:{first}:{last}"


def _excerpt(chunk, wanted):
    title = chunk["title"]
    filename = chunk["filename"]
    if any(_EXCLUDED.search(fold_ascii(v).replace("_", " ")) for v in (title, filename)):
        return None
    text = chunk["quote"]
    # Un nombre de hoja nunca identifica por sí mismo a todas las filas de un libro.
    body = text.partition("\n")[2] if chunk["lane"] == "tabular" else text
    match = _CONTRACT.search(body)
    if not match or match.group().upper() not in wanted:
        return None
    cid = match.group().upper()
    if any(f"CO1.PCCNTR.{v}" != cid for v in _OTHER_ID.findall(f"{title}\n{filename}\n{text}")):
        return None
    start = max(0, min(match.start() - 230, len(body) - 500))
    quote = body[start : start + 500].strip()
    if _RE_EMAIL.search(quote + "\n" + title) or _RE_PERSONAL_ID.search(quote + "\n" + title):
        return None
    return cid, quote


def local_evidence(library, case_id, collection_ids, rows) -> dict[str, list[dict]]:
    """Devuelve extractos, no citas aprobadas. Al citar se debe resolver el chunk original."""
    deadline = time.monotonic() + _SECONDS
    corpus = getattr(library, "corpus", None)
    if not isinstance(case_id, str) or not case_id.strip() or not corpus or not collection_ids:
        return {}
    task = _READERS.submit(_lookup, library, corpus, case_id, collection_ids, rows, deadline)
    try:
        return task.result(timeout=max(0, deadline - time.monotonic()))
    except TimeoutError:
        task.cancel()
        return {}


def _lookup(library, corpus, case_id, collection_ids, rows, deadline):
    try:
        scope = sorted(set(collection_ids) - {"restringido-pii"})
        if (
            not scope
            or time.monotonic() >= deadline
            or not corpus.master_db.is_file()
            or library.scope_revoked(case_id, scope)
        ):
            return {}
        wanted = {
            value.upper()
            for row in rows
            if _CONTRACT.fullmatch(value := str(row.get("id_contrato") or "").strip())
        }
        if not wanted:
            return {}
        ids = sorted(wanted)
        docs, chunks = set(), set()
        remaining = _MAX_BYTES
        for path, tables in ((corpus.text_db, False), (corpus.tabular_db, True)):
            if len(chunks) >= _MAX_CHUNKS:
                break
            for sid, size, chunk in _locate(
                path, corpus.master_db, scope, case_id, ids, deadline, tables=tables
            ):
                if sid not in docs:
                    if size <= 0 or size > remaining or len(docs) >= _MAX_DOCS:
                        continue
                    docs.add(sid)
                    remaining -= size
                chunks.add(chunk)
                if len(chunks) >= _MAX_CHUNKS:
                    break
        if not docs or time.monotonic() >= deadline:
            return {}
        # Una única materialización por lote verifica permisos, vigencia, páginas y SHA.
        _, originals = corpus.resolve_selected(
            docs, case_id, scope, chunk_ids=sorted(chunks), verify_sha=True
        )
        result = defaultdict(list)
        for chunk in originals:
            if time.monotonic() >= deadline:
                return {}
            if (
                chunk["source_id"] not in docs
                or chunk["chunk_id"] not in chunks
                or chunk["collection_id"] not in scope
                or chunk["origin_case_id"] not in (None, case_id)
                or chunk["needs_review"]
                or chunk["method"] != "native"
            ):
                continue
            pair = _excerpt(chunk, wanted)
            if pair is None:
                continue
            cid, quote = pair
            if len(result[cid]) == 2 or any(item["quote"] == quote for item in result[cid]):
                continue
            result[cid].append(
                {
                    "source_id": chunk["source_id"],
                    "chunk_id": chunk["chunk_id"],
                    "title": chunk["title"],
                    "quote": quote,
                }
            )
        if (
            library.scope_revoked(case_id, scope)
            or library.visible_source_ids(case_id, docs) != docs
            or time.monotonic() >= deadline
        ):
            return {}
        return dict(result)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error):
        return {}
