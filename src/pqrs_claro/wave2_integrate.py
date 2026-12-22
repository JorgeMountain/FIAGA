"""Integración repetible de fuentes, OCR y conversiones en una copia aislada."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from pathlib import Path

from .corpus_master import open_corpus_master
from .corpus_tabular import _save_tabular_outcome, extract_tabular_file, open_tabular_store
from .corpus_text import (
    _fetch_doc_context,
    _save_extraction_outcome,
    extract_document_file,
    open_corpus_text,
)
from .wave2_classification import classify_evidence, explicit_case_reference

COLLECTIONS = (
    "oficios-pqrs-z-p2",
    "actas-z-p3",
    "dependencias-ascon",
    "dependencias-ceset-asesoria",
)

DDL = """
CREATE TABLE IF NOT EXISTS wave2_classification (
    doc_id TEXT PRIMARY KEY REFERENCES documents(doc_id),
    label TEXT NOT NULL, role TEXT NOT NULL, basis TEXT NOT NULL,
    review INTEGER NOT NULL, restricted INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS wave2_case_groups (
    doc_id TEXT PRIMARY KEY REFERENCES documents(doc_id) ON DELETE CASCADE,
    reference_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wave2_derivatives (
    doc_id TEXT NOT NULL REFERENCES documents(doc_id), kind TEXT NOT NULL,
    source_sha TEXT NOT NULL, derived_sha TEXT NOT NULL,
    PRIMARY KEY (doc_id, kind)
);
"""


@contextmanager
def _stores(folder):
    with ExitStack() as stack:
        m = stack.enter_context(closing(open_corpus_master(folder / "corpus_master.sqlite")))
        t = stack.enter_context(closing(open_corpus_text(folder / "corpus_text.sqlite")))
        x = stack.enter_context(closing(open_tabular_store(folder / "tabular_store.sqlite")))
        m.executescript(DDL)
        yield m, t, x
        # En caso de interrupción, el estado del maestro nunca se adelanta al contenido.
        t.commit()
        x.commit()
        m.commit()


def _purge(conn, ids, *, tabular=False):
    if not ids:
        return
    tables = (
        ("sheets_fts", "rows_fts", "workbooks")
        if tabular
        else ("docs_fts", "blocks_fts", "document_text_meta")
    )
    args = (json.dumps(sorted(ids)),)
    # Un solo recorrido FTS por lote. Las tablas de base se borran en cascada.
    for table in tables:
        conn.execute(f"DELETE FROM {table} WHERE doc_id IN (SELECT value FROM json_each(?))", args)


def _protected(m, t, x):
    blocked = {
        r[0] for r in m.execute("SELECT doc_id FROM documents WHERE sensitivity='restricted_pii'")
    }
    for conn, table, tabular in ((t, "document_text_meta", False), (x, "workbooks", True)):
        found = blocked.intersection(r[0] for r in conn.execute(f"SELECT doc_id FROM {table}"))
        _purge(conn, found, tabular=tabular)
    return len(blocked)


def _block(m, did):
    m.execute(
        """UPDATE documents SET sensitivity='restricted_pii',lane='excluded',
        doc_family='restricted_pii',extract_status='excluded_pii',inline_text=NULL,
        needs_review=1 WHERE doc_id=?""",
        (did,),
    )
    m.execute("DELETE FROM document_entities WHERE doc_id=?", (did,))
    m.execute("DELETE FROM document_dossiers WHERE doc_id=?", (did,))


def _tag(m, doc, kind, source, derived):
    m.execute(
        "INSERT OR REPLACE INTO wave2_derivatives VALUES(?,?,?,?)", (doc, kind, source, derived)
    )


def _hash_file(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def apply_conversions(folder, converted):
    """Verifica ambas huellas. La cita apunta siempre al archivo original."""
    from .wave2_convert import converted_path

    totals = Counter()
    with _stores(folder) as (m, t, x):
        rows = m.execute("""
            SELECT d.doc_id,d.sha256,d.ext,l.original_filename,r.base_path,l.storage_path
            FROM documents d JOIN document_locations l USING(doc_id)
            JOIN storage_roots r USING(root_id)
            WHERE d.extract_status='pending_conversion'
             AND d.sensitivity!='restricted_pii' AND l.sensitivity_override!='restricted_pii'
             AND l.is_active=1 AND l.storage_path IS NOT NULL
            ORDER BY d.doc_id,l.loc_id""").fetchall()
        seen = set()
        for did, sha, ext, name, root, rel in rows:
            if did in seen:
                continue
            seen.add(did)
            path = converted_path(converted, sha, ext)
            if not path:
                totals["waiting"] += 1
                continue
            src = (Path(root) / rel).resolve()
            if not src.is_relative_to(Path(root).resolve()) or _hash_file(src) != sha:
                raise ValueError("Cambió el original de una conversión")
            h = _hash_file(path)
            if path.suffix.lower() == ".xlsx":
                data = extract_tabular_file(
                    doc_id=did, sha256=h, filename=name, ext=".xlsx", file_path=path
                )
                if data.status != "ready" or not data.sheets:
                    totals["unreadable"] += 1
                    continue
                _save_tabular_outcome(m, x, replace(data, sha256=sha, ext=ext))
            elif path.suffix.lower() in {".docx", ".pptx"}:
                data = extract_document_file(doc_id=did, sha256=h, ext=path.suffix, file_path=path)
                if data.status not in {"ready", "partial"} or not data.pages:
                    totals["unreadable"] += 1
                    continue
                _save_extraction_outcome(m, t, replace(data, sha256=sha))
            else:
                raise ValueError("Tipo de conversión desconocido")
            _tag(m, did, "conversion", sha, h)
            m.execute(
                "UPDATE documents SET text_origin='converted',needs_review=1,"
                "extractor_version=extractor_version||'+conversion_v1' WHERE doc_id=?",
                (did,),
            )
            totals[ext] += 1
            if (len(seen) - totals["waiting"]) % 100 == 0:
                t.commit()
                x.commit()
                m.commit()
                print("Conversiones", dict(totals), flush=True)
    return dict(totals)


def _transcript_hash(outcome):
    return hashlib.sha256(
        json.dumps(
            [(p.page_no, p.method, p.needs_review, p.literal_text) for p in outcome.pages],
            ensure_ascii=False,
        ).encode()
    ).hexdigest()


def apply_ocr(folder, batch):
    from .wave2_ocr import iter_outcomes

    totals = Counter()
    with _stores(folder) as (m, t, x):
        prior = {
            did: (sha, ext, status, restricted)
            for did, sha, ext, status, restricted in m.execute(
                "SELECT doc_id,sha256,ext,extract_status,"
                "sensitivity='restricted_pii' FROM documents"
            )
        }
        applied = dict(
            m.execute("SELECT doc_id,derived_sha FROM wave2_derivatives WHERE kind='ocr'")
        )
        exists = {r[0] for r in t.execute("SELECT doc_id FROM document_text_meta")}
        pending = []
        for data in iter_outcomes(batch):
            did = data.doc_id
            if did not in prior or prior[did][:2] != (data.sha256, ".pdf"):
                raise ValueError("No coincide la fuente del resultado OCR.")
            if prior[did][3]:
                totals["restricted"] += 1
                continue
            if data.status not in {"ready", "partial"} or not data.pages:
                totals["without_text"] += 1
                continue
            fingerprint = _transcript_hash(data)
            if applied.get(did) == fingerprint:
                totals["unchanged"] += 1
                continue
            if prior[did][2] not in {"needs_ocr", "partial"} and did not in applied:
                raise ValueError("El OCR no debe reemplazar una lectura nativa completa.")
            if [p.page_no for p in data.pages] != list(range(1, len(data.pages) + 1)):
                raise ValueError("Paginación no contigua.")
            if did in exists:
                native = t.execute(
                    "SELECT page_no,literal_text FROM document_pages "
                    "WHERE doc_id=? AND method='native' AND needs_review=0",
                    (did,),
                )
                for n, text in native:
                    if n > len(data.pages) or data.pages[n - 1].literal_text != text:
                        raise ValueError("El lote altera una página nativa previamente legible.")
            pending.append((data, fingerprint))
        if not pending:
            return dict(totals)
        old = exists.intersection(data.doc_id for data, _ in pending)
        saved = {
            did: (summary, meta)
            for did, summary, meta in t.execute(
                "SELECT doc_id,ai_summary,ai_metadata_json FROM document_text_meta "
                "WHERE doc_id IN (SELECT value FROM json_each(?)) "
                "AND (ai_summary IS NOT NULL OR ai_metadata_json IS NOT NULL)",
                (json.dumps(sorted(old)),),
            )
        }
        _purge(t, old)
        for data, fingerprint in pending:
            _save_extraction_outcome(m, t, data)
            if data.doc_id in saved:
                summary, meta = saved[data.doc_id]
                t.execute(
                    "UPDATE document_text_meta SET ai_summary=?,ai_metadata_json=? WHERE doc_id=?",
                    (summary, meta, data.doc_id),
                )
                t.execute(
                    "UPDATE docs_fts SET ai_summary=? WHERE doc_id=?", (summary or "", data.doc_id)
                )
            _tag(m, data.doc_id, "ocr", data.sha256, fingerprint)
            totals[data.status] += 1
            totals["ocr_pages"] += sum(p.method == "ocr" for p in data.pages)
    return dict(totals)


_FAMILY = {
    "respuesta": "historical_reply",
    "oficio": "correspondence",
    "correspondencia": "correspondence",
    "directriz": "directive",
    "acta": "act",
    "inicio": "act",
    "terminacion": "act",
    "suspension": "act",
    "liquidacion": "act",
    "modificacion": "contract_change",
    "contrato": "contract_record",
    "factura": "invoice",
    "comprobante": "payment_record",
    "supervision": "supervision_report",
    "informe": "report_memo",
}


def _probe(t, x, did, lane):
    if lane == "tabular":
        return "\n".join(
            h
            for (h,) in x.execute(
                "SELECT columns_json FROM workbook_sheets WHERE doc_id=? "
                "ORDER BY sheet_index LIMIT 6",
                (did,),
            )
        )[:7000]
    return "\n".join(
        p
        for (p,) in t.execute(
            "SELECT substr(literal_text,1,7000) FROM document_pages WHERE doc_id=? "
            "ORDER BY page_no LIMIT 3",
            (did,),
        )
    )[:7000]


def classify_corpus(folder):
    """Conserva las exclusiones previas. La etiqueta documental no confiere autoridad normativa."""
    counts = Counter(newly_blocked=0)
    with _stores(folder) as (m, t, x):
        rows = m.execute(
            """
          SELECT d.doc_id,d.title,d.lane,d.doc_family,max(l.collection_id=?)
          FROM documents d JOIN document_locations l USING(doc_id)
          WHERE d.is_latest=1 AND l.is_active=1
            AND l.collection_id IN (SELECT value FROM json_each(?))
            AND d.lane IN ('documental','tabular')
            AND d.sensitivity NOT IN ('restricted_pii','case_private')
          GROUP BY d.doc_id""",
            (COLLECTIONS[0], json.dumps(COLLECTIONS)),
        ).fetchall()
        m.execute("DELETE FROM wave2_case_groups")
        for did, title, lane, family, p2 in rows:
            header = _probe(t, x, did, lane)
            decision = classify_evidence(title, header, correspondence=bool(p2))
            m.execute(
                "INSERT OR REPLACE INTO wave2_classification VALUES (?,?,?,?,?,?)",
                (
                    did,
                    decision.label,
                    decision.role,
                    decision.basis,
                    decision.review,
                    decision.restricted,
                ),
            )
            if decision.restricted:
                _block(m, did)
                counts["newly_blocked"] += 1
                continue
            if lane == "tabular":
                continue
            if p2 and header:
                ref = explicit_case_reference(title, header)
                if ref:
                    key = hashlib.sha256("|".join(ref).encode()).hexdigest()
                    m.execute("INSERT INTO wave2_case_groups VALUES (?,?)", (did, key))
            if family in {"letter_pqrs", "historical_reply"}:
                family = "correspondence"
            family = _FAMILY.get(decision.label, family)
            m.execute(
                "UPDATE documents SET doc_family=?,needs_review=max(needs_review,?) WHERE doc_id=?",
                (family, decision.review, did),
            )
            if decision.label == "respuesta":
                m.execute(
                    "UPDATE OR IGNORE document_dossiers SET role_in_dossier='oficio_comunicacion' "
                    "WHERE doc_id=? "
                    "AND role_in_dossier='peticion_pqrs'",
                    (did,),
                )
                m.execute(
                    "DELETE FROM document_dossiers WHERE doc_id=? "
                    "AND role_in_dossier='peticion_pqrs'",
                    (did,),
                )
            if decision.role != "soporte" and header:
                m.execute(
                    """INSERT OR IGNORE INTO document_dossiers
                          SELECT dossier_id,doc_id,? FROM document_dossiers
                          WHERE doc_id=? AND role_in_dossier='soporte'""",
                    (decision.role, did),
                )
                m.execute(
                    "DELETE FROM document_dossiers WHERE doc_id=? AND role_in_dossier='soporte'",
                    (did,),
                )
        counts["restricted_total"] = _protected(m, t, x)
        counts["references"], counts["groups"] = m.execute(
            "SELECT count(*),count(DISTINCT reference_hash) FROM wave2_case_groups"
        ).fetchone()
        # Los cambios de rol y los nuevos alias también deben verse en la búsqueda léxica.
        selected = {r[0] for r in rows}
        updates = []
        for rowid, did, paths, dossiers, entities in t.execute(
            "SELECT rowid,doc_id,logical_paths,dossier_text,entities_text FROM docs_fts"
        ):
            if did in selected:
                _, *context = _fetch_doc_context(m, did)
                if context != [paths, dossiers, entities]:
                    updates.append((*context, rowid))
        t.executemany(
            "UPDATE docs_fts SET logical_paths=?,dossier_text=?,entities_text=? WHERE rowid=?",
            updates,
        )
        counts["refreshed"] = len(updates)
        m.execute(
            "DELETE FROM dossiers WHERE NOT EXISTS (SELECT 1 FROM document_dossiers dd "
            "WHERE dd.dossier_id=dossiers.dossier_id)"
        )
        labels = dict(m.execute("SELECT label,count(*) FROM wave2_classification GROUP BY label"))
        return {**dict(counts), "labels": labels}
