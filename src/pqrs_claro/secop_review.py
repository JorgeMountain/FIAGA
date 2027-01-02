"""Una lectura de la IA por consulta SECOP y una proyección por alcance solicitado."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
from urllib.parse import parse_qs, urlsplit

from .external_connectors import (
    SECOP_II_CONTRATOS_URL,
    SecopBudget,
    SecopIIConnector,
    _strip_contacts,
)
from .secop_classifier import VERSION, additional_forms, classifier_model, classify, decision
from .secop_context import local_evidence
from .secop_listing import _record
from .source_scope import _plain_lexical_text as plain

_JOBS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="secop-revision")
PROCESSES_URL = "https://www.datos.gov.co/resource/p6dx-8zbt.json"


def _notice(row):
    value = row.get("urlproceso") or ""
    if isinstance(value, dict):
        value = value.get("url") or ""
    try:
        url = urlsplit(value)
        if url.hostname != "community.secop.gov.co" or url.scheme != "https":
            return None
        code = parse_qs(url.query).get("noticeUID", [""])[0]
        return code if re.fullmatch(r"CO1\.NTC\.\d+", code) else None
    except (TypeError, ValueError, AttributeError):
        return None


def _processes(connector, rows, cancelled):
    """Vincula el portafolio BDOS con el aviso NTC y la misma entidad compradora."""
    if not isinstance(connector, SecopIIConnector) or connector.endpoint != SECOP_II_CONTRATOS_URL:
        return 0
    lookup = SecopIIConnector(
        endpoint=PROCESSES_URL,
        app_token=connector._app_token,
        http_get=connector._http_get,
        timeout=connector.timeout,
    )
    identifiers = Counter(r.get("proceso_de_compra", "") for r in rows)
    ids = sorted(k for k in identifiers if re.fullmatch(r"CO1\.BDOS\.\d{1,14}", str(k)))
    linked = set()
    budget = SecopBudget(time.monotonic() + 12, cancelled=cancelled)
    by_id = {}
    for start in range(0, len(ids), 100):
        if cancelled.is_set() or not budget.remaining():
            break
        keys = ids[start : start + 100]
        try:
            found = lookup._get_json(
                {
                    "$select": "id_del_portafolio,id_del_proceso,id_contrato,"
                    "nombre_del_procedimiento,nit_entidad,urlproceso",
                    "$where": "id_del_portafolio IN ('" + "','".join(keys) + "')",
                    "$limit": 500,
                },
                budget=budget,
            )
        except Exception:
            continue
        if len(found) >= 500:
            continue
        for line in found:
            key = line.get("id_del_portafolio")
            if key in keys:
                by_id[key] = line if key not in by_id else None
    for row in rows:
        key = row.get("proceso_de_compra", "")
        entry = by_id.get(key)
        if not entry or not _notice(row) or _notice(row) != _notice(entry):
            continue
        if not row.get("_buyer") or row["_buyer"] != str(entry.get("nit_entidad", "")):
            continue
        contract = str(entry.get("id_contrato") or "").upper().strip()
        if contract not in ("", "NO DEFINIDO", "NO REGISTRA", "NO APLICA", row["id_contrato"]):
            continue
        title = " ".join(_strip_contacts(str(entry.get("nombre_del_procedimiento") or "")).split())
        if not title or not re.fullmatch(r"CO1\.REQ\.\d+", str(entry.get("id_del_proceso", ""))):
            continue
        row["nombre_del_procedimiento"] = title[:600]
        row["id_del_proceso"] = entry["id_del_proceso"]
        row["proceso_compartido"] = identifiers[key] > 1 and contract != row["id_contrato"]
        linked.add(key)
    return len(linked)


def _local_check(snippets):
    """Una pista privada puede frenar una inclusión. No se copia al modelo ni al anexo."""
    for s in snippets:
        text = plain(s["quote"])
        if re.search(
            r"\b(?:no es|no corresponde a|no se trata de) (?:un )?"
            r"(?:contrato|convenio) interadministrativo\b",
            text,
        ):
            return True

    return False


def _run(pool, handle, assessor, connector, library, case_id, scope, profiles):
    result = pool.result(handle)
    record = result.get("record")
    if not record:
        return {profile: result for profile in profiles}
    then = time.monotonic()
    data = json.loads(record["payload"])
    initial = {r["id_contrato"] for r in data["rows"]}
    rows = sorted(data["rows"] + data["other_rows"], key=lambda r: r["id_contrato"])
    cancelled = handle.budget.cancelled
    processes = _processes(connector, rows, cancelled)
    for r in rows:
        r.pop("_buyer", None)
    forms = sorted({form for profile in profiles for form in profile})
    choices = classify(assessor, rows, handle.listing, forms, cancelled)

    def choice(row):
        return choices.get(row["id_contrato"].split(".")[-1])

    uncertain = [
        r
        for r in rows
        if r["id_contrato"] not in initial
        or not choice(r)
        or choice(r).kind != "interadministrativo"
    ]
    support = local_evidence(library, case_id, scope, uncertain) if not cancelled.is_set() else {}
    elapsed = round((time.monotonic() - then) * 1000)
    projects = {}
    for profile in profiles:
        retained, other = [], []
        for row in rows:
            key = row["id_contrato"]
            proof = support.get(key, [])
            current = decision(row, choice(row), key in initial, profile, _local_check(proof))
            if proof and current["decision"] == "pending":
                current["missing"] = (
                    "Hay una coincidencia local del ID. Comprobar el instrumento firmado "
                    "y sus anexos en el expediente."
                )
            item = {**row, "classification": current}
            if current["decision"] == "include":
                retained.append(item)
            else:
                other.append(item)
        added = sum(r["id_contrato"] not in initial for r in retained)
        removed = sum(r["id_contrato"] in initial for r in other)
        excluded = sum(r["classification"]["decision"] == "exclude" for r in other)
        meta = dict(
            version=VERSION,
            reviewed=len(choices),
            included=len(retained),
            excluded=excluded,
            pending=len(other) - excluded,
            initial_count=len(initial),
            added=added,
            removed=removed,
            model=str(classifier_model(assessor)),
            processes=processes,
            local_matches=len(support),
            forms=list(profile),
        )
        source = record["listing"]
        revised = _record(
            handle.listing,
            retained,
            other,
            source["pages"],
            source["complete"],
            classification=meta,
        )
        revised["queried_at"] = record["queried_at"]
        if profile:
            prefix = hashlib.sha256(",".join(profile).encode()).hexdigest()[:8]
            revised["external_id"] += "_C_" + prefix
            revised["title"] += " · Bloque C"
        else:
            revised["title"] += " · Interadministrativos"
        projects[profile] = {
            **result,
            "record": revised,
            "listing": revised["listing"],
            "review_ms": elapsed,
            "message": result["message"]
            + (" Faltan fichas por revisar con IA." if len(choices) != len(rows) else ""),
        }
    return projects


class ReviewJobs:
    def __init__(self, pool, handles, requests, assessor, connector, library, case_id):
        self.jobs = {}
        self.pool = pool
        self.profiles = {}
        if not callable(getattr(assessor, "classify_secop", None)):
            return
        groups = {}
        for req in requests:
            rid = req["id"]
            for handle, _ in handles[rid].values():
                if handle.listing and handle.listing.interadmin:
                    profile = additional_forms(req)
                    self.profiles[rid] = profile
                    _, profiles, scope = groups.setdefault(
                        handle.key, (handle, set(), set(req.get("allowed_collection_ids") or []))
                    )
                    profiles.add(profile)
                    scope.intersection_update(req.get("allowed_collection_ids") or [])
        for key, (handle, profiles, scope) in groups.items():
            self.jobs[key] = _JOBS.submit(
                copy_context().run,
                _run,
                pool,
                handle,
                assessor,
                connector,
                library,
                case_id,
                scope,
                profiles,
            )

    def result(self, handle, rid):
        if handle.key not in self.jobs:
            return self.pool.result(handle)
        return deepcopy(self.jobs[handle.key].result()[self.profiles[rid]])

    def close(self):
        for job in self.jobs.values():
            job.cancel()
