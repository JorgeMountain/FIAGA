"""Localizadores por clave literal de documentos relacionados. Ningún vínculo es una cita."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

from .corpus_entities import fold_ascii
from .corpus_vectors import _stamp
from .dossier_links import _ELIGIBLE, _eligible_location, _literal, _read_block
from .retrieval_local import _CUTOFF, _iso, _labelled_date

FILENAME = "document_links.sqlite"
VERSION = 1
_ACT = re.compile(
    r"\b(resolucion rectoral|resolucion decanal|acuerdo superior|acuerdo academico|"
    r"ley|decreto|circular)\s+(?:n[°º.o]*\s*)?(\d{1,7})\b(?:\s+del?)?\s+"
    r"(?:\d{1,2} de \w+ del? )?((?:19|20)\d{2})\b"
)
_CONTRACT = re.compile(
    r"\b(?:contrato|convenio|pedido|orden de (?:compra|servicio)|sap)\s*"
    r"(?:sap\s*)?(?:n(?:umero|ro|o)?[°º.#: ]*)?(\d{7,12})\b(?![-/.]\d)"
)
_CODE = re.compile(r"\b[a-z]{2,8}\d{1,5}[-/]\d{2,8}\b(?![-/.]\d)")
_SECOP = re.compile(r"\bco1[._]pccntr[._]\d+\b(?![._]\d)")
_MAIL = re.compile(
    r"\b(?:message-id|in-reply-to|references)\s*:\s*<([^<>\s]{4,160}@[^<>\s]{3,160})>",
    re.I,
)
_COURSE = re.compile(
    r"\b(?:curso|diplomado|programa|proyecto) denominado [\"“]?([^\n.,;\"]{32,220})"
)
_PREFILTER = re.compile(
    r"contrato|convenio|pedido|sap\b|co1[._]|orden de |resoluci|acuerdo |"
    r"ley |decreto |circular |denominado|message-id|in-reply-to|references:|"
    r"[a-z]\d{1,5}[-/]\d\d"
)


def keys(text):
    """Excluir identificadores parciales o ambiguos y no persistir texto ni direcciones."""
    if not _PREFILTER.search(text.lower()):
        return set()
    flat = " ".join(fold_ascii(text).lower().split())
    refs = {("act", f"{kind}/{int(code)}/{year}") for kind, code, year in _ACT.findall(flat)}
    refs.update(("contract", number) for number in _CONTRACT.findall(flat))
    refs.update(("code", number) for number in _CODE.findall(flat))
    refs.update(("secop", code.replace("_", ".")) for code in _SECOP.findall(flat))
    refs.update(("message", key) for key in _MAIL.findall(text))
    for course in _COURSE.findall(flat):
        words = re.findall(r"\b[a-z]{5,}\b", course)[:8]
        if len(set(words)) >= 7:
            refs.add(("course", " ".join(words)))
    kinds = Counter(k for k, _ in refs)
    return {
        (k, hashlib.sha256(value.encode()).hexdigest())
        for k, value in refs
        if kinds[k] == 1 or k == "message"
    }


def _read(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def build(folder: Path):
    """Publicar de forma atómica solo los localizadores de bloques con procedencia válida."""
    folder = folder.resolve()
    stamp = _stamp(folder)
    counts = Counter()
    with tempfile.TemporaryDirectory(dir=folder, prefix=".links-") as tmp:
        file = Path(tmp) / FILENAME
        with (
            closing(_read(folder / "corpus_master.sqlite")) as master,
            closing(_read(folder / "corpus_text.sqlite")) as text,
            closing(sqlite3.connect(file)) as db,
        ):
            allowed = dict(master.execute(
                f"""SELECT d.doc_id,d.sha256 FROM documents d WHERE {_ELIGIBLE}
                    AND d.doc_family!='institutional_locator' AND {_eligible_location()}"""
            ))
            db.executescript("""
                CREATE TABLE meta(version INTEGER,stamp TEXT);
                CREATE TABLE links(kind TEXT,ref TEXT,doc TEXT,sha TEXT,block TEXT,literal TEXT,
                    PRIMARY KEY(kind,ref,doc)) WITHOUT ROWID;
            """)
            db.execute("INSERT INTO meta VALUES(?,?)", (VERSION, stamp))
            # La búsqueda posterior contrasta la cita literal, nunca el texto normalizado.
            for did, sha, bid, literal, body in text.execute("""
                    SELECT b.doc_id,m.sha256,b.block_id,b.literal_sha256,b.clean_text
                    FROM document_blocks b JOIN document_text_meta m USING(doc_id)
                    ORDER BY b.doc_id,b.seq"""):
                if allowed.get(did) != sha or not body:
                    continue
                for kind, ref in keys(body):
                    result = db.execute(
                        "INSERT OR IGNORE INTO links VALUES (?,?,?,?,?,?)",
                        (kind, ref, did, sha, bid, literal),
                    )
                    counts[kind] += result.rowcount
            db.execute("CREATE INDEX by_doc ON links(doc,kind)")
            db.commit()
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("Índice de relaciones inconsistente.")
        if stamp != _stamp(folder):
            raise ValueError("Cambió el corpus, se conserva el índice anterior.")
        os.replace(file, folder / FILENAME)
    return dict(counts)


_EVALUATION = re.compile(r"\b(?:evaluacion|calificacion|criterios|puntaje|parametros)\b")
_ATTACHMENTS = re.compile(
    r"\b(?:anexos?|copia|otrosi|prorroga|liquidacion|modificacion|acta|plan (?:de )?actividades|"
    r"informe|soportes?|comprobantes?|facturas?|pago|giro|desembolso|adjuntos?|correo)\b"
)
_APPOINTMENT = re.compile(r"\b(?:posesion|posesiona|encarg\w+|renuncia|remover|retiro|revocar)\b")


def _anchors(query, candidates):
    """No convertir una mención incidental, una fila ni un ejemplo en consulta."""
    wanted = {}
    text = fold_ascii(query).lower()
    if _EVALUATION.search(text) or _ATTACHMENTS.search(text):
        for key in sorted(keys(query)):
            wanted[key] = "evaluation" if _EVALUATION.search(text) else "explicit"
    for cand in candidates:
        meta = cand["retrieval_metadata"]
        if not meta.get("coverage_priority") or meta.get("origin_case_id"):
            continue
        if meta.get("appointment"):
            for key in keys(cand["quote"]):
                if key[0] == "act":
                    wanted[key] = "appointment"
        elif meta.get("doc_family") == "contract_record" and _ATTACHMENTS.search(text):
            for key in sorted(keys(cand["quote"])):
                if key[0] in {"code", "course"}:
                    wanted[key] = "copy"
    return wanted


def _read_links(db, wanted):
    for key, why in list(wanted.items())[:6]:
        # Una referencia masiva no autoriza elegir arbitrariamente el primer documento.
        rows = db.execute(
            "SELECT doc,sha,block,literal FROM links WHERE kind=? AND ref=? LIMIT 33", key
        ).fetchall()
        if len(rows) > 32:
            continue
        for row in rows:
            yield key, why, *row


def _relevant(why, meta, quote):
    text = fold_ascii(meta["title"] + " " + quote).lower()
    if why == "appointment":
        return meta["doc_family"] == "institutional_act" and _APPOINTMENT.search(text)
    if why == "evaluation":
        return _EVALUATION.search(text)
    if why == "copy":
        return meta["doc_family"] != "contract_record" and _ATTACHMENTS.search(text)
    return _ATTACHMENTS.search(text)


def _related_blocks(text, links, allowed, query, cutoff):
    bids = {}
    selected = set()
    numbers = set(re.findall(r"\b\d{2,3}\b", query))
    counts = Counter(row[2] for row in links)

    def priority(row):
        # Una referencia más específica y el rótulo ordenan, nunca prueban una firma.
        did = row[2]
        title = fold_ascii(allowed.get(did, {}).get("title", "")).lower()
        return (
            row[1] != "appointment",
            not (row[0][0] == "course" and re.search(r"\bplan (?:de )?actividades\b", title)),
            not re.search(r"\bfirmad[oa]\b", title),
            -counts[did],
            did,
        )

    for key, why, did, sha, bid, literal in sorted(links, key=priority):
        doc = allowed.get(did)
        if (
            not doc or doc["sha256"] != sha or doc["case_id"] or did in selected
            or doc["lane"] != "documental" or doc["doc_family"] == "institutional_locator"
        ):
            continue
        if cutoff and (
            (doc["doc_date"] or "") > cutoff or (doc["year"] or 0) > int(cutoff[:4])
        ):
            continue
        row = _read_block(text, bid, did, sha)
        quote = _literal(row) if row and row["literal_sha256"] == literal else ""
        if not quote or key not in keys(quote) or not _relevant(why, doc, quote):
            continue
        bids[bid] = key[0]
        selected.add(did)
        if why == "copy" and key[0] == "course" and numbers:
            # Contrastar también la cantidad solicitada en el plan, no solo el rótulo.
            for block, body in text.execute(
                "SELECT block_id,clean_text FROM document_blocks "
                "WHERE doc_id=? ORDER BY seq LIMIT 16",
                (did,),
            ):
                if block == bid or not numbers.intersection(re.findall(r"\b\d{2,3}\b", body)):
                    continue
                if re.search(
                    r"\b(?:graduados|beneficiarios|participantes|estudiantes|horas)\b", body, re.I
                ):
                    detail = _read_block(text, block, did, sha)
                    if detail and _literal(detail):
                        bids[block] = "course_detail"
                        break
            if "course_detail" in bids.values():
                break
        if len(bids) >= 3:
            break
    return bids


def related(engine, master, query, candidates, scope, case_id, input_sha, date, dossier):
    """Resolver el localizador mediante los permisos y las líneas originales del lector."""
    folder = engine.text_db.parent
    path = folder / FILENAME
    if not path.is_file() or not (wanted := _anchors(query, candidates)):
        return []
    try:
        with closing(_read(path)) as db:
            if db.execute("SELECT version,stamp FROM meta").fetchone() != (VERSION, _stamp(folder)):
                return []
            links = list(_read_links(db, wanted))
    except sqlite3.Error:
        return []  # Índice auxiliar ausente o ilegible, mantener la búsqueda ordinaria.
    if not links:
        return []
    allowed = engine._authorize_doc_ids(
        master, {r[2] for r in links}, allowed_collections=scope,
        case_id=case_id, input_sha=input_sha,
    )
    cutoff = _labelled_date(_CUTOFF, fold_ascii(query).lower()) or _iso(date)
    with closing(engine._open_text()) as text:
        bids = _related_blocks(text, links, allowed, query, cutoff)
        if not bids:
            return []
        items = engine._materialize_blocks(
            text, list(bids), allowed, dict.fromkeys(bids, 5.0), dossier, case_id,
            copy_ids=list(bids),
        )
        for item in items:
            item["retrieval_metadata"]["related_key"] = "literal"
        return items
