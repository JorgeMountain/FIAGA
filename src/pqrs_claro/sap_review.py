"""Cruce documental por expediente. Las contabilizaciones son pistas, no giros."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import date

from .corpus_vectors import _stamp
from .financial_access import in_scope
from .financial_cache import VerifiedCache
from .sap_index import FILENAME, PROJECTS, _read, candidates, check
from .sap_tables import contract_ref, verify_tables
from .sap_text import verify_text
from .sap_types import Entry

_RECONCILIATIONS = VerifiedCache(limit=8)
_SAP = {"sap_doc", "sap_ref", "finance_doc", "order_no"}
_ANCHORS = PROJECTS | {"order_no", "sap_doc"}
_OFFICIAL = re.compile(r"CO1\.PCCNTR\.\d{3,15}")


@dataclass(frozen=True)
class Link:
    official: str
    ref: tuple[str, str]
    start: str
    end: str
    anchor: Entry
    cross: Entry | None


def _iso(value):
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return ""


def _visible(bridge, master, scope, entry, sha, lane):
    rec = bridge._query_doc_record(
        master,
        entry.doc_id,
        case_id=scope["case_id"],
        allowed_collections=scope["allowed_collection_ids"],
    )
    if (
        not rec
        or rec["sha256"] != sha
        or sha == scope.get("input_sha")
        or rec["lane"] != lane
        or rec["case_id"]
        or rec["needs_review"]
        or rec["extract_status"] != "ready"
        or rec["doc_family"]
        in {"financial_extract", "letter_pqrs", "historical_reply", "ticket_article"}
        or not in_scope(master, rec, scope.get("input_sha"))
    ):
        return False
    allowed = master.execute(
        """SELECT 1 FROM document_locations l JOIN collections c USING(collection_id)
        WHERE l.doc_id=? AND l.collection_id=? AND l.is_active=1
        AND l.sensitivity_override NOT IN ('restricted_pii','case_private')
        AND c.default_sensitivity NOT IN ('restricted_pii','case_private')""",
        (entry.doc_id, rec["collection_id"]),
    ).fetchone()
    if not allowed:
        return False
    try:
        return bridge.original(
            entry.doc_id, scope["case_id"], scope["allowed_collection_ids"], verify_sha=True
        )
    except (ValueError, KeyError, OSError):
        return False


def _checked(bridge, master, scope, records, verified):
    tables = []
    for lane, sha, item in records:
        key = item.doc_id, sha, lane
        if key not in verified:
            verified[key] = _visible(bridge, master, scope, item, sha, lane)
        if not verified[key]:
            continue
        if lane == "tabular":
            tables.append(item)
        elif lane == "documental" and verify_text(bridge.corpus_dir, item):
            yield item
    if tables:
        valid = verify_tables(bridge.corpus_dir, tables)
        yield from (item for item in tables if item in valid)


def _targets(report, payload, fingerprint):
    if not payload or hashlib.sha256(payload).hexdigest() != fingerprint:
        raise ValueError("Constancia de SECOP alterada.")
    data = json.loads(payload)
    ids = Counter(r.get("id_contrato") for r in data["rows"] + data.get("other_rows", []))
    inventory = {
        r["id_contrato"]: r
        for r in data["rows"]
        if ids[r.get("id_contrato")] == 1
        and _OFFICIAL.fullmatch(r.get("id_contrato") or "")
        and (r.get("classification") or {}).get("decision") == "include"
    }
    eligible = {}
    blocked = set()
    for row in report["rows"]:
        cid = row["official_id"]
        if row["reason"] or cid not in inventory:
            continue
        if row["match"] != "ID coincidente":
            blocked.add(cid)
            continue
        ref = contract_ref(row["data"].get(report["columns"]["id"]))
        tab = re.match(r"^(\d+)\b", report["sheet_name"])
        key = (tab[1] if tab else "source") + "-" + str(row["excel_row_num"])
        eligible[key] = (cid, ref, inventory[cid])
    return eligible, blocked


def _paths(entries, report, targets):
    """Exige ID directo o fila y referencia del mismo libro."""
    crosses = {}
    anchors = []
    owners = defaultdict(set)
    for e in entries:
        r = dict(e.refs)
        key = r.get("matrix_row")
        if key and e.doc_id == report["doc_id"] and key in targets:
            cid, ref, _ = targets[key]
            if not ref or ref != r.get("contract_no"):
                continue
            if r.get("secop_id") == cid and not e.review:
                crosses[key] = e
    by_id = {val[0]: val for val in targets.values()}
    for e in entries:
        r = dict(e.refs)
        key = r.get("matrix_row")
        cross = None
        if key:
            if (
                key not in crosses
                or e.doc_id != report["doc_id"]
                or targets[key][1] != r.get("contract_no")
            ):
                continue
            cid, ref, contract = targets[key]
            cross = crosses[key]
            if r.get("secop_id", cid) != cid:
                continue
        elif r.get("secop_id") in by_id:
            cid, ref, contract = by_id[r["secop_id"]]
        else:
            continue
        start = _iso(contract.get("fecha_de_inicio_del_contrato")) or _iso(
            contract.get("fecha_de_firma")
        )
        end = _iso(contract.get("fecha_de_fin_del_contrato"))
        for pair in e.refs:
            if pair[0] in _ANCHORS and not e.review:
                owners[pair].add(cid)
                anchors.append(Link(cid, pair, start, end, e, cross))
    return owners, anchors


def _window(link, day):
    if not day:
        return "undated"
    if (link.start and day < link.start) or (link.end and day > link.end):
        return "outside"
    return "inside" if link.start and link.end else "unknown"


def _transaction_keys(entry):
    """Nunca equiparar una orden con un documento de pago por el número solo."""
    r = dict(entry.refs)
    if (
        entry.review
        or r.get("movement", "EGRESO") != "EGRESO"
        or r.get("operation", "BASE") != "BASE"
    ):
        return set()
    year = r.get("fiscal_year") or (_iso(r.get("booking_date")) or _iso(entry.paid_on))[:4]
    return {
        (k, v, year)
        for k, v in entry.refs
        if k in (_SAP | {"payment_doc"}) and (year or k == "order_no")
    }


def _related_receipts(unique, others, extra, report):
    """Une el comprobante con el asiento SAP solo por documento, tipo y ejercicio comunes."""
    transactions = defaultdict(set)
    for item in others:
        r = dict(item.refs)
        if not r.keys() & _SAP or "matrix_row" in r:
            continue
        day = _iso(r.get("booking_date")) or _iso(item.paid_on)
        if day and not report["start"] <= day <= report["end"]:
            continue
        for pair in item.refs:
            if pair in unique:
                for token in _transaction_keys(item):
                    transactions[token].add(unique[pair])
    for e in dict.fromkeys([*others, *extra]):
        if e.receipt:
            matches = {t for key in _transaction_keys(e) for t in transactions.get(key, ())}
            if len({t.official for t in matches}) == 1:
                chain = min(matches, key=lambda t: t.ref)
                projects = {p for p in e.refs if p[0] in PROJECTS}
                if not projects or chain.ref in projects:
                    yield e, chain


def _join(anchors, others, report, targets, blocked, extra=()):
    owners = defaultdict(set)
    for link in anchors:
        owners[link.ref].add(link.official)
    # Un mismo código asociado a varios convenios en el ámbito autorizado es ambiguo.
    for item in others:
        values = dict(item.refs)
        for pair in item.refs:
            if pair not in owners:
                continue
            if values.get("secop_id"):
                owners[pair].add(values["secop_id"])
            if values.get("matrix_row") and item.doc_id == report["doc_id"]:
                key = values["matrix_row"]
                if key not in targets or values.get("contract_no") != targets[key][1]:
                    owners[pair].add("conflict")
                else:
                    owners[pair].add(targets[key][0])
    unique = {}
    for link in anchors:
        if len(owners[link.ref]) == 1:
            unique.setdefault(link.ref, link)
    linked = set()
    sap = set()
    docs = set()
    accounts = set()
    outside = set()
    inside = set()
    evidence = []
    paid = defaultdict(set)
    direct_sap = set()
    detail = []
    secondary = dict(_related_receipts(unique, others, extra, report))
    for e in dict.fromkeys([*others, *secondary]):
        r = dict(e.refs)
        links = [unique[k] for k in e.refs if k in unique]
        if e in secondary:
            links.append(secondary[e])
        if not links or e.review or len({link.official for link in links}) != 1:
            continue
        link = links[0]
        cid = link.official
        if r.get("secop_id", cid) != cid or "matrix_row" in r:
            continue
        if r.get("movement", "EGRESO") != "EGRESO" or r.get("operation", "BASE") != "BASE":
            continue
        day = _iso(r.get("booking_date")) or _iso(e.paid_on)
        if day and not report["start"] <= day <= report["end"]:
            continue
        if not day and "movement" in r:
            continue
        window = _window(link, day)
        for k, v in e.refs:
            if k in _SAP:
                sap.add((k, v, r.get("fiscal_year", day[:4])))
                linked.add(cid)
        if r.keys() & _SAP or "payment_doc" in r:
            detail.append((link, e, day, window))
        if "payment_doc" in r:
            docs.add((r["payment_doc"], r.get("fiscal_year", day[:4])))
            linked.add(cid)
        if not e.receipt:
            continue
        reference = (cid, e.receipt)
        if r.get("movement") == "EGRESO" and r.get("operation") == "BASE" and day:
            accounts.add(reference)
            if e in secondary or r.keys() & _SAP:
                direct_sap.add(reference)
            if window == "inside":
                inside.add(reference)
            if window == "outside":
                outside.add(reference)
            linked.add(cid)
            evidence.append((link, e, day, window))
        # Un gasto de proyecto puede corresponder a un tercero. Exigir además
        # la identificación directa del contrato o su pedido SAP no compartido.
        if (
            e.paid
            and _iso(e.paid_on)
            and report["start"] <= e.paid_on <= report["end"]
            and _window(link, e.paid_on) == "inside"
            and e.amount
            and (r.get("secop_id") == cid or any(t.ref[0] == "order_no" for t in links))
        ):
            paid[e.receipt].add((cid, e.paid_on, e.amount))
    summary = dict(
        contracts=len({v.official for v in unique.values()}),
        projects=sum(k[0] in PROJECTS for k in unique),
        conflicts=len(blocked),
        ambiguous=sum(len(s) > 1 for s in owners.values()),
        linked_contracts=len(linked),
        sap_references=len(sap),
        payment_documents=len(docs),
        accounting_receipts=len(accounts),
        inside_dates=len(inside - outside),
        outside_dates=len(outside - inside),
        receipt_contracts=len({c for c, _ in accounts}),
        direct_sap_receipts=len(direct_sap),
        direct_payments=sum(len(s) == 1 for s in paid.values()),
    )
    return summary, list(unique.values()), evidence, detail


def _version(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino


def review(bridge, scope, report, payload, fingerprint, *, cache=None, audit=None):
    from .sap_citations import example

    if not getattr(bridge, "corpus_dir", None):
        return {}, [], []
    path = bridge.corpus_dir / FILENAME
    if not path.is_file() or not scope.get("allowed_collection_ids"):
        return {}, [], []
    targets, blocked = _targets(report, payload, fingerprint)
    if not targets:
        return {}, [], []
    signature = (
        _stamp(bridge.corpus_dir),
        _version(path),
        scope["case_id"],
        scope.get("input_sha"),
        tuple(sorted(scope["allowed_collection_ids"])),
        fingerprint,
        report["sha256"],
        report["sheet_id"],
        report["start"],
        report["end"],
        tuple((k, cid, ref) for k, (cid, ref, _) in targets.items()),
        tuple(sorted(blocked)),
    )
    if cache is not None and audit is None and signature in cache:
        originals, results = cache[signature]
        if all(_version(name) == stat for name, stat in originals.items()):
            return results
    # Inventarios distintos pueden contener exactamente los mismos contratos
    # conciliados. Verificar cada SHA antes de reutilizar el cálculo compartido.
    common = (
        str(bridge.corpus_dir.resolve()),
        signature[:5],
        signature[6:],
        tuple(
            sorted(
                (
                    v[0],
                    v[2].get("fecha_de_inicio_del_contrato"),
                    v[2].get("fecha_de_firma"),
                    v[2].get("fecha_de_fin_del_contrato"),
                )
                for v in targets.values()
            )
        ),
    )
    reuse = _RECONCILIATIONS.get(common) if audit is None else None
    if reuse is not None:
        stats, paths, evidence, detail = reuse
        return stats, example(bridge, scope, paths, evidence, detail), evidence
    keys = {("secop_id", a[0]) for a in targets.values()}
    keys.update(("matrix_row", k) for k in targets)
    verified = {}
    with (
        closing(_read(bridge.corpus_dir, FILENAME)) as db,
        closing(_read(bridge.corpus_dir, "corpus_master.sqlite")) as master,
    ):
        master.row_factory = sqlite3.Row
        check(db, bridge.corpus_dir)
        entries = list(_checked(bridge, master, scope, candidates(db, keys), verified))
        from .sap_projects import supplement

        additional, project_stats = supplement(
            bridge, master, scope, report, targets, entries, verified
        )
        owners, anchors = _paths(entries, report, targets)
        # Las hojas de terceros se contrastan con contrato, CRP y proyecto.
        # Mantener como primera opción la relación directa de la matriz.
        if additional:
            _, additions = _paths([*entries, *additional], report, targets)
            for link in additions:
                if link.anchor in additional:
                    owners[link.ref].add(link.official)
                    anchors.append(link)
        others = list(_checked(bridge, master, scope, candidates(db, owners.keys()), verified))
        tokens = {
            (k, v)
            for entry in others
            if dict(entry.refs).keys() & _SAP
            for k, v, _ in _transaction_keys(entry)
        }
        existing = set(others)
        more = (rec for rec in candidates(db, tokens) if rec[2].receipt and rec[2] not in existing)
        extra = list(_checked(bridge, master, scope, more, verified))
        stats, paths, evidence, detail = _join(anchors, others, report, targets, blocked, extra)
        check(db, bridge.corpus_dir)
    from .archive_hints import lookup
    from .sap_treasury import reconcile

    keys = {("secop_id", t[0]) for t in targets.values()}
    keys.update(("contract_no", t[1]) for t in targets.values() if t[1])
    keys.update(p.ref for p in paths)
    keys.update((k,v) for _, e, _, _ in detail for k,v in e.refs if k in _SAP or k=="payment_doc")
    keys.update(("receipt", e.receipt) for _, e, _, _ in detail if e.receipt)
    hints = lookup(bridge.corpus_dir, scope["allowed_collection_ids"], scope.get("input_sha"), keys)
    if hints:
        stats["archive_review"] = hints
    stats["project_review"] = project_stats
    stats["treasury_review"] = reconcile(
        bridge, scope, report, paths, detail, evidence, audit=audit, verified=verified
    )
    if not stats["treasury_review"].get("unavailable"):
        _RECONCILIATIONS.put(common, verified.values(), (stats, paths, evidence, detail))
    if audit is not None:
        audit.update(paths=paths, entries=detail, blocked=sorted(blocked))
    result = stats, example(bridge, scope, paths, evidence, detail), evidence
    if cache is not None:
        cache[signature] = (
            {_path: _version(_path) for _path in verified.values() if _path},
            result,
        )
    return result
