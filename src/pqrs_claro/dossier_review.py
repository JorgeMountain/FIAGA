"""Vínculos locales del listado SECOP. Las referencias pendientes no pasan al oficio."""

import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date

from .financial_cache import VerifiedCache, scope_key
from .ingestion.financial import _flat, _private
from .retrieval_local import _role, _secop_ids
from .sap_index import _read
from .sap_review import _iso, _targets, _visible
from .sap_tables import contract_ref
from .sap_types import Entry

_CACHE = VerifiedCache()
_START = re.compile(r"\bfecha de inicio del contrato\s+(\d\d?)/(\d\d?)/(\d{4})\b", re.I)
_END = re.compile(
    r"\bfecha de terminaci[oó]n del\s+(?:contrato\s+)?(\d\d?/\d\d?/\d{4})\b", re.I
)
_NUMBER = re.compile(r"\bn[uú]mero del contrato\s+(.{2,52})$", re.I)
_PHASES = (
    "minuta",
    "acta_inicio",
    "prorroga",
    "adicion_otrosi",
    "liquidacion",
    "supervision",
    "garantia",
)


def _date(raw):
    m = _START.search(raw)
    return _calendar(*m.groups()) if m else ""


def _calendar(day, month, year):
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return ""


def _end_agrees(pages, contract):
    """Preferir, entre inicios probados, una versión compatible con el fin publicado."""
    expected = _iso(contract.get("fecha_de_fin_del_contrato"))
    endings = [_calendar(*d.split("/")) for _, p in pages for d in _END.findall(p)]
    return bool(expected and endings == [expected])


def _display(pages, contract):
    """Una versión local corrobora el inicio solo si los datos explícitos coinciden."""
    ref = contract_ref(contract.get("referencia_del_contrato"))
    begin = _iso(contract.get("fecha_de_inicio_del_contrato"))
    if not ref or not begin:
        return None
    dates = []
    found = None
    for page, raw in pages:
        lines = raw.splitlines()
        for n, line in enumerate(lines, 1):
            if day := _date(line):
                dates.append(day)
                for j in range(max(1, n - 22), n):
                    match = _NUMBER.search(lines[j - 1])
                    if match and contract_ref(match[1]) == ref and day == begin:
                        snippet = "\n".join(lines[j - 1 : n])
                        if len(snippet) <= 2200 and not _private(snippet, _flat(snippet)):
                            found = (page, j, n, day)
    return found if dates == [begin] else None


def _scan(bridge, scope, targets, payload):
    folder = bridge.corpus_dir
    data = json.loads(payload)
    include = {v[0]: v[2] for v in targets.values()}
    pending = {
        r.get("id_contrato")
        for r in data.get("other_rows", [])
        if (r.get("classification") or {}).get("decision") == "pending"
    }
    official = {
        r.get("id_contrato")
        for r in data["rows"]
        if (r.get("classification") or {}).get("decision") == "include"
    }
    stats = Counter()
    matches = defaultdict(set)
    verified = {}
    choices = []
    with (
        closing(_read(folder, "corpus_master.sqlite")) as m,
        closing(_read(folder, "corpus_text.sqlite")) as t,
    ):
        m.row_factory = sqlite3.Row
        for did, raw in t.execute(
            "select doc_id,clean_text from blocks_fts where blocks_fts match 'PCCNTR'"
        ):
            matches[did].update(_secop_ids(raw))
        distinct = set()
        for did, ids in sorted(matches.items()):
            if len(ids) != 1 or not ids.intersection(official | pending):
                continue
            cid = next(iter(ids))
            rec = m.execute("select sha256 from documents where doc_id=?", (did,)).fetchone()
            if not rec:
                continue
            p = _visible(bridge, m, scope, Entry(did, "", ()), rec[0], "documental")
            if not p:
                continue
            verified[did] = p
            pages = t.execute(
                """select page_no,literal_text from document_pages join document_text_meta
                using(doc_id) where doc_id=? and sha256=? and method='native' and needs_review=0
                order by page_no""",
                (did, rec[0]),
            ).fetchall()
            pages_ids = set()
            id_line = None
            for n, raw in pages:
                for i, line in enumerate(raw.splitlines(), 1):
                    ids_here = _secop_ids(line)
                    pages_ids.update(ids_here)
                    if cid in ids_here and not id_line and not _private(line, _flat(line)):
                        id_line = (n, i)
            if pages_ids != {cid} or not id_line:
                continue
            if cid in pending:
                stats["pending_documents"] += 1
                continue
            distinct.add(cid)
            stats["documents"] += 1
            kind = _role(pages[0][1][:330])
            if kind in _PHASES:
                stats[kind] += 1
            if cid not in include:
                continue
            details = _display(pages, include[cid])
            if not details:
                continue
            pg, first, last, day = details
            page, lineno = id_line
            stats["start_confirmations"] += 1
            choices.append(
                (
                    not _end_agrees(pages, include[cid]),
                    cid,
                    did,
                    rec[0],
                    day,
                    f"{did}:{pg}:{first}:{last}",
                    f"{did}:{page}:{lineno}:{lineno}",
                )
            )
    stats["contracts"] = len(distinct)
    return dict(stats), [choice[1:] for choice in sorted(choices)], tuple(verified.values())


def review_dossiers(bridge, scope, report, payload, fingerprint):
    if not getattr(bridge, "corpus_dir", None) or not scope.get("allowed_collection_ids"):
        return {}, []
    eligible, _ = _targets(report, payload, fingerprint)
    if not eligible:
        return {}, []
    key = (
        *scope_key(bridge.corpus_dir, scope),
        fingerprint,
        report["sha256"],
        report["sheet_id"],
        tuple(sorted(v[0] for v in eligible.values())),
    )
    current = _CACHE.get(key)
    if current is None:
        counts, choices, files = _scan(bridge, scope, eligible, payload)
        _CACHE.put(key, files, (counts, choices))
    else:
        counts, choices = current
    for cid, did, sha, day, screen, identity in choices:
        if screen == identity:
            continue
        _, parts = bridge.resolve_selected(
            [did],
            scope["case_id"],
            scope["allowed_collection_ids"],
            chunk_ids=[screen, identity],
            verify_sha=True,
        )
        valid = {
            p["chunk_id"]: p
            for p in parts
            if p["sha256"] == sha
            and not p.get("needs_review")
            and p.get("origin_case_id") in (None, scope["case_id"])
        }
        if screen not in valid or identity not in valid:
            continue
        selected = []
        for field, key in (("start", screen), ("official_id", identity)):
            c = valid[key]
            selected.append(
                {
                    **c,
                    "role": "historical_evidence"
                    if c["category"] == "historical_attachment"
                    else "fact",
                    "reason": "Cotejo de la fecha de inicio y el identificador de contrato.",
                    "dossier_citation": dict(
                        kind="contract_start",
                        field=field,
                        day=day,
                        official=cid,
                        literal=hashlib.sha256(c["quote"].encode()).hexdigest(),
                    ),
                }
            )
        if paragraphs(selected, "inventory"):
            return counts, selected
    return counts, []


def paragraphs(supports, inventory_chunk):
    parts = [s for s in supports if s.get("dossier_citation")]
    if len(parts) != 2:
        return []
    for s in parts:
        meta = s["dossier_citation"]
        if (
            not isinstance(meta, dict)
            or meta.get("kind") != "contract_start"
            or meta.get("literal") != hashlib.sha256(s.get("quote", "").encode()).hexdigest()
            or s.get("needs_review")
        ):
            return []
    by_field = {s["dossier_citation"].get("field"): s for s in parts}
    if set(by_field) != {"start", "official_id"}:
        return []
    detail, identifier = by_field["start"], by_field["official_id"]
    day = _date(detail["quote"])
    ids = _secop_ids(identifier["quote"])
    if (
        not day
        or len(ids) != 1
        or not detail.get("source_id")
        or not detail.get("sha256")
        or detail.get("source_id") != identifier.get("source_id")
        or detail.get("sha256") != identifier.get("sha256")
        or any(
            s["dossier_citation"].get("day") != day
            or s["dossier_citation"].get("official") not in ids
            for s in parts
        )
    ):
        return []
    cid = next(iter(ids))
    return [
        dict(
            text=f"Para el contrato {cid}, el registro del expediente y la ficha "
            f"de SECOP II coinciden en la fecha de inicio del contrato, "
            f"el {day[8:]}/{day[5:7]}/{day[:4]}. Esta fecha debe distinguirse de la "
            "firma del acta de inicio.",
            cited_chunk_ids=[inventory_chunk, detail["chunk_id"], identifier["chunk_id"]],
        )
    ]
