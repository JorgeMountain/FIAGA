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
from .retrieval_local import _CUTOFF, _EFFECTIVE, _SIGNED, _iso, _labelled_date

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
_COPY_ROLES = {
    "modification": re.compile(r"\b(?:otrosi|otro si|adicion|prorroga|modificacion)\b"),
    "report": re.compile(r"\binforme\b"),
    "plan": re.compile(r"\bplan (?:de )?actividades\b"),
    "start": re.compile(r"\bacta (?:de )?(?:inicio|iniciacion)\b"),
    "settlement": re.compile(r"\bacta (?:de )?(?:terminacion y )?liquidacion\b"),
}


def _conflicting_code(text, expected):
    # keys() omite todos los códigos al encontrar dos distintos en un bloque.
    # La clave del curso que sobreviva no debe rehabilitar una pieza ambigua.
    identifiers = _CODE.findall(fold_ascii(text).lower().replace("_", " "))
    return any(("code", hashlib.sha256(code.encode()).hexdigest()) not in expected
               for code in identifiers)


def _anchors(query, candidates):
    """No convertir una mención incidental, una fila ni un ejemplo en consulta."""
    wanted = {}
    copies = {}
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
        elif (
            meta.get("doc_family") == "contract_record" and _ATTACHMENTS.search(text)
            and not meta.get("related_key") and cand.get("source_id")
        ):
            copies.setdefault(cand["source_id"], []).append(cand)
    # No mezclar las claves de dos posibles originales ni encadenar las de un anexo.
    if len(copies) == 1:
        original = next(iter(copies.values()))
        refs = {key for c in original for key in keys(c["quote"]) if key[0] in {"code", "course"}}
        if (
            all(k[0] == "course" and k in refs and why == "explicit" for k, why in wanted.items())
            and len({kind for kind, _ in refs}) == len(refs)
            and not any(_conflicting_code(c.get("title", "") + " " + c["quote"], refs)
                        for c in original)
        ):
            wanted.update(dict.fromkeys(sorted(refs), "copy"))
    return wanted


def _read_links(db, wanted):
    expected = {kind: ref for kind, ref in wanted}
    for key, why in list(wanted.items())[:6]:
        # Una referencia masiva no autoriza elegir arbitrariamente el primer documento.
        rows = db.execute(
            "SELECT doc,sha,block,literal FROM links WHERE kind=? AND ref=? LIMIT 33", key
        ).fetchall()
        if not rows or len(rows) > 32:
            continue
        incompatible = set()
        if why == "copy":
            # Un curso puede repetirse en contratos distintos. Comprobar también
            # las claves indexadas en otras páginas, en un solo lote acotado.
            placeholders = ",".join("?" for _ in rows)
            others = db.execute(
                f"SELECT doc,kind,ref FROM links WHERE doc IN ({placeholders}) "
                "AND kind IN ('code','course')",
                [r[0] for r in rows],
            )
            incompatible = {
                doc for doc, kind, ref in others if kind in expected and expected[kind] != ref
            }
        for row in rows:
            if row[0] not in incompatible:
                yield key, why, *row


def _relevant(why, meta, quote):
    text = fold_ascii(meta["title"] + " " + quote).lower()
    if why == "appointment":
        return meta["doc_family"] == "institutional_act" and _APPOINTMENT.search(text)
    if why == "evaluation":
        return _EVALUATION.search(text)
    return _ATTACHMENTS.search(text)


def _copy_role(doc, quote, kind):
    """El título o encabezado orienta la lectura. Nunca acredita el vínculo o la firma."""
    title = fold_ascii(doc["title"]).lower().replace("_", " ")
    heading = " ".join(fold_ascii(quote[:120]).lower().split())
    for role, pattern in _COPY_ROLES.items():
        if pattern.search(title) or pattern.match(heading):
            # El objeto por sí solo sirve para localizar planes, no otrosíes ni informes.
            return role if kind == "code" or role == "plan" else None
    return None


def _after_cutoff(row, cutoff):
    if not cutoff:
        return False
    page = fold_ascii(row["literal_text"]).lower()
    return any((_labelled_date(pattern, page) or "") > cutoff for pattern in (_SIGNED, _EFFECTIVE))


def _related_blocks(text, links, allowed, query, cutoff, wanted):
    bids = {}
    roles = {}
    selected = set()
    numbers = set(re.findall(r"\b\d{2,3}\b", query))
    counts = Counter(row[2] for row in links)
    requested = fold_ascii(query).lower()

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

    ranked = []
    for key, why, did, sha, bid, literal in sorted(links, key=priority):
        doc = allowed.get(did)
        if (
            not doc or doc["sha256"] != sha or doc["case_id"]
            or doc["lane"] != "documental" or doc["doc_family"] == "institutional_locator"
        ):
            continue
        if cutoff and (
            (doc["doc_date"] or "") > cutoff or (doc["year"] or 0) > int(cutoff[:4])
        ):
            continue
        row = _read_block(text, bid, did, sha)
        quote = _literal(row) if row and row["literal_sha256"] == literal else ""
        if not quote or key not in (refs := keys(quote)):
            continue
        if why != "copy":
            if did not in selected and _relevant(why, doc, quote):
                bids[bid] = key[0]
                selected.add(did)
                if len(selected) == 3:
                    break
            continue
        role = _copy_role(doc, quote, key[0])
        if (
            not role or _after_cutoff(row, cutoff)
            or _conflicting_code(doc["title"] + " " + quote, wanted)
        ):
            continue
        # Una sola reserva por función documental. Desempatar por la presencia
        # literal del código y el objeto juntos antes de elegir entre versiones.
        order = (
            not _COPY_ROLES[role].search(requested),
            tuple(_COPY_ROLES).index(role),
            bool(doc["needs_review"] or row["needs_review"]),
            -sum(k in {"code", "course"} for k, _ in refs),
        )
        ranked.append((order, key, role, did, sha, bid))

    for _, key, role, did, sha, bid in sorted(ranked, key=lambda r: r[0]):
        if did in selected or role in roles.values():
            continue
        bids[bid] = key[0]
        selected.add(did)
        roles[did] = role
        if role == "plan" and key[0] == "course" and numbers:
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
                    if (
                        detail and (quote := _literal(detail)) and not _after_cutoff(detail, cutoff)
                        and not _conflicting_code(quote, wanted)
                    ):
                        bids[block] = "course_detail"
                        break
        if len(selected) >= 3:
            break
    return bids, roles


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
    if "copy" in wanted.values():
        originals = {
            c["source_id"] for c in candidates if c["retrieval_metadata"].get("coverage_priority")
        }
        links = [row for row in links if row[2] not in originals]
    if not links:
        return []
    allowed = engine._authorize_doc_ids(
        master, {r[2] for r in links}, allowed_collections=scope,
        case_id=case_id, input_sha=input_sha,
    )
    cutoff = _labelled_date(_CUTOFF, fold_ascii(query).lower()) or _iso(date)
    with closing(engine._open_text()) as text:
        bids, roles = _related_blocks(text, links, allowed, query, cutoff, wanted)
        if not bids:
            return []
        items = engine._materialize_blocks(
            text, list(bids), allowed, dict.fromkeys(bids, 5.0), dossier, case_id,
            copy_ids=list(bids),
        )
        for item in items:
            item["retrieval_metadata"]["related_key"] = "literal"
            if role := roles.get(item["source_id"]):
                item["retrieval_metadata"]["related_role"] = role
        return items
