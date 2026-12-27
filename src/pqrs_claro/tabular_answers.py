"""Consultas de inventario verificables en los recorridos de Fuentes y de la bolsa."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor

from .external_evidence import read_inventory
from .field_review import field_review, matrix_coverage
from .field_routing import BY_NAME
from .matrix_records import records_paragraphs, records_plan
from .secop_listing import _period, inventory_scope_gap, summary_text
from .secop_partial import _date_label, pesos
from .source_scope import _plain_lexical_text
from .tabular_report import build_report, choose_sheet, norm, reference_counts

_LOG = logging.getLogger(__name__)
_AUX = ThreadPoolExecutor(max_workers=2, thread_name_prefix="expediente-finanzas")
_PENDING = (
    "Conciliar la matriz y los expedientes con el inventario institucional, "
    "verificar las actuaciones del periodo y solicitar los comprobantes de tesorería."
)
_UNIT = re.compile(
    r"\b(?:de|por) (?:la |el )?(?P<name>(?:facultad|instituto|escuela|centro|"
    r"direccion|departamento|unidad|vicerrectoria|sede|seccional) [^,;:.!?]+?)"
    r"(?=$|[,;:.!?]| (?:(?:en|durante|entre|de|del|para) (?:20\d\d|(?:el |los )?"
    r"(?:ano|anos|periodo|vigencia|vigencias))|por (?:entidad|contraparte|ano)|"
    r"suscritos|firmados|celebrados|que se)\b)"
)
_SCOPED = {"grouped", "records"}
_FILTERS = re.compile(
    r"\b(?:con (?!base en|el valor|su valor|la matriz)|ejecucion|ejecutados?|vigentes?|"
    r"liquidacion|liquidados?|terminados?|suspendidos?|activos?|estado|cerrados?|"
    r"como contratista|pagos?|giros?|por encima|superior(?:es)?|inferior(?:es)?|"
    r"excepto|excluyendo|solo|unicamente|exclusivamente|que superen|cuyo|incluyendo solo|"
    r"posterior(?:es)?|anterior(?:es)?|despues|antes|desde|hasta|a la fecha|"
    r"semestre|trimestre|bimestre|mes(?:es)?|radicacion|recepcion|actualidad|"
    r"enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|"
    r"diciembre|por objeto|contraparte (?:es|sea|igual)|mas de|menos de)\b|[<>$=]"
)


def _unit_period(description):
    text = " ".join(_plain_lexical_text(description).split())
    units = {norm(m["name"]) for m in _UNIT.finditer(text)}
    if len(units) != 1 or not re.search(r"\binteradministrativos\b", text):
        return None
    if not re.search(
        r"\b(?:suscritos|firmados|celebrados|suscribieron|firmaron|celebraron|suscripcion|firma)\b",
        text,
    ):
        return None
    if not re.search(r"\b(?:cuantos|cantidad|numero|recuento|total de)\b", text):
        return None
    if _FILTERS.search(text):
        return None
    years = list(dict.fromkeys(re.findall(r"\b20\d{2}\b", text)))
    if not years or len(years) > 2 or re.search(r"\d", re.sub(r"\b20\d{2}\b", "", text)):
        return None
    if len(years) == 2 and (
        years[1] <= years[0] or (
            int(years[1]) - int(years[0]) > 1
            and not re.search(r"\b(?:entre 20\d\d y|20\d\d (?:a|al)) 20\d\d\b", text)
        )
    ):
        return None
    unit = units.pop()
    if re.search(r"\b(?:facultad|escuela|instituto|sede|unidad|centro)\b", unit.split(" ", 1)[-1]):
        return None
    if len(unit.split()) < 2 or unit.endswith((" de", " en", " y")):
        return None
    return unit, years


def _matrix_unit(request):
    parsed = _unit_period(request.get("description") or "")
    if not parsed:
        return None
    refs = request.get("source_refs") or []
    if refs:
        original = " ".join(r.get("quote") or "" for r in refs)
        original = re.sub(r"^\s*\d+[.)]\s*", "", original).strip()
        if _unit_period(original) != parsed:
            return None
    return parsed[0]


def _hash(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _purpose(request):
    if records_plan(request):
        return "records"
    raw = " ".join(str(request.get(k) or "") for k in ("title", "description"))
    text = " ".join(_plain_lexical_text(raw).split())
    unit = _matrix_unit(request)
    if unit:
        text = _UNIT.sub("", text)
    elif _UNIT.search(text) or re.search(
        r"\b(?:facultad(?:es)?|escuelas?|vicerrectorias?|seccional(?:es)?|sedes?)\b", text
    ):
        return None
    if not re.search(r"\b(?:convenios?|contratos?|interadministrativos?)\b", text):
        return None
    if re.search(
        r"\b(?:no (?:anexe|adjunte|entregue)|solo (?:los )?de|(?:suscritos|celebrados) con|"
        r"prestacion de servicios|por encima|superior(?:es)? a|inferior(?:es)? a|"
        r"excluyendo|excepto|"
        r"(?:convenios?|contratos?|interadministrativos?) (?:con|de la|del|para|nro|no|n[°º])|"
        r"solo|solamente|unicamente|exclusivamente|(?:mayor|menor)(?:es)? (?:a|que)|"
        r"co1\.|sap|nit|(?:contratista|contraparte) (?:es|sea|igual a)|"
        r"por objeto|cuyo objeto|(?:primer|segundo) semestre|trimestre|bimestre)\b",
        text,
    ):
        return None
    if re.search(r"\b(?:contrato|convenio)\s+(?:n[.°º]?\s*)?[\w.-]*\d", text):
        return None
    if not re.search(r"\b(?:contraparte|contrapartes|por entidad|por contratista)\b", text):
        return None
    if not re.search(r"\b(?:valor total|cuantia|monto total|valor contractual)\b", text):
        return None
    if unit:
        return "grouped"
    if re.search(r"\b(?:listado|tabla|matriz|excel|columnas)\b", text):
        return "detail"
    if re.search(r"\b(?:total de|por ano|por vigencia|cuantos|discriminando|agrupados)\b", text):
        return "summary"
    return None


def _listing(library, case_id, finding, staged):
    for log in finding.get("secop_lookups", []):
        if log.get("status") != "verified" or not log.get("listing"):
            continue
        meta = log["listing"]
        sid = log.get("source_id")
        anchor = next(
            (
                s
                for s in finding.get("supports", [])
                if s.get("source_id") == sid
                and not s.get("needs_review")
                and (s.get("quote") or "").split() == summary_text(meta).split()
            ),
            None,
        )
        if not anchor:
            continue
        payload = next(
            (
                item.inventory
                for item in staged
                if item.source["id"] == sid and getattr(item, "inventory", None)
            ),
            None,
        )
        if not payload:
            payload = read_inventory(library, library.get(sid, case_id)["source"], case_id)
        return dict(
            start=meta["start"],
            end=meta["end"],
            provisional=bool(meta.get("provisional")),
            inventory_sha256=meta["inventory_sha256"],
            inventory_source=sid,
            inventory_chunk=anchor["chunk_id"],
        ), payload
    return None, None


def _period_plan(request):
    text = _plain_lexical_text(request.get("description") or "")
    years = sorted(set(int(y) for y in re.findall(r"\b20\d{2}\b", text)))
    if len(years) > 1 and not re.search(r"\b(?:desde|hasta|del|entre|al|a)\b", text):
        return None
    period = _period(text, request)
    if not period:
        context = (request.get("context") or {}).get("document_context") or {}
        for entry in context.get("excerpts", []):
            snippet = _plain_lexical_text(entry.get("quote", ""))
            match = re.search(
                r"\b(?:periodo|desde)\b.{0,140}?(?:radicacion|recepcion|a la fecha)", snippet
            )
            if match and (period := _period(match[0], request)):
                break
    if not period:
        return None
    start, end, provisional = period
    return dict(start=start.isoformat(), end=end.isoformat(), provisional=provisional)


def scoped_plan(request):
    """Recrear los criterios de la petición sin confiar en el filtro de una lectura anterior."""
    purpose = _purpose(request)
    if purpose == "records":
        return {**records_plan(request), "mode": purpose}
    if purpose == "grouped":
        years = re.findall(r"\b20\d{2}\b", request.get("description") or "")
        return dict(start=f"{min(years)}-01-01", end=f"{max(years)}-12-31",
                    provisional=False, mode=purpose, unit=_matrix_unit(request))
    return None


def _summary(report, *, include_period=True, include_references=True):
    summary = {
        k: report[k]
        for k in (
            "unit",
            "totals",
            "years",
            "all_rows",
            "process_count",
            "only_zero_payments",
            "earlier",
            "later",
            "undated",
            "unknown",
            "reconciliation",
            "sheet_name",
            "filename",
            "start",
            "end",
            "provisional",
        )
    }
    if include_period:
        from .field_review import period_process_count

        summary["period_process_count"] = period_process_count(report)
    if include_references:
        summary["references"] = reference_counts(report)[0]
    if report.get("mode"):
        summary.update(mode=report["mode"], exclusions=report["exclusions"])
        if report["mode"] == "grouped":
            summary["groups"] = report["groups"]
        else:
            cols = report["columns"]
            keys = ("id", "party", "value", "date", "object", "status")
            summary["columns"] = {k: cols[k] for k in keys}
            summary["records"] = [
                dict(excel_row_num=r["excel_row_num"],
                     data={k: r["data"].get(k) for k in summary["columns"].values()})
                for r in report["rows"]
            ]
    return summary


def _attach(library, request, finding, input_sha, staged, purpose, reports=None, sap_cache=None):
    from .unified_retriever import UnifiedRetriever

    case_id = request["case_id"]
    allowed = sorted(
        set(request["allowed_collection_ids"]) & set(library.linked_collections(case_id))
    )
    if not allowed or not library.corpus.tabular_db.is_file():
        return finding
    payload = None
    if purpose in _SCOPED:
        plan = scoped_plan(request)
    else:
        plan = None
        if not inventory_scope_gap(request):
            plan, payload = _listing(library, case_id, finding, staged)
        plan = plan or _period_plan(request)
    if not plan:
        return finding
    scope = dict(case_id=case_id, allowed_collection_ids=allowed, input_sha=input_sha)
    key = (case_id, request["id"], tuple(allowed), input_sha, purpose, _hash(plan))
    cached = reports.get(key) if reports is not None else None
    if cached:
        report = cached
        plan = {**plan, "sheet_id": report["sheet_id"]}
    else:
        # Exigir una hoja de la clase de instrumento pedida. No inferir que un
        # listado de una subclase representa todos los contratos institucionales.
        text = _plain_lexical_text(request.get("description", "") + " " + request.get("title", ""))
        interadmin = bool(
            re.search(r"\binteradministrativos?\b", text)
            or ("convenio" in text and "contraparte" in text and "proceso en secop" in text)
        )
        with UnifiedRetriever(library.corpus.corpus_dir) as engine:
            sid = choose_sheet(engine, scope, interadmin=interadmin)
            if not sid:
                return finding
            plan = {**plan, "sheet_id": sid}
            report = build_report(engine, plan, scope, payload)
    if not report["totals"]["count"]:
        return finding
    did = report["doc_id"]
    candidates = {
        f"{did}:s{report['sheet_index']}:r{r['excel_row_num']}": r
        for r in report["rows"] if not r["reason"]
    }
    prior = next((s for s in finding.get("supports", []) if s["chunk_id"] in candidates), None)
    cid = prior["chunk_id"] if prior else next(iter(candidates))
    anchor = candidates[cid]
    _, chunks = library.corpus.resolve_selected(
        [did], case_id, allowed, chunk_ids=[cid], verify_sha=True
    )
    chunk = next((r for r in chunks if r["chunk_id"] == cid), None)
    if (
        not chunk
        or chunk["sha256"] != report["sha256"]
        or chunk.get("needs_review")
        or chunk.get("origin_case_id") not in (None, case_id)
        or library.scope_revoked(case_id, allowed)
    ):
        return finding
    summary = _summary(report)
    if reports is not None:
        reports[key] = report
    trace = dict(
        plan=plan,
        report_hash=_hash(report),
        summary_hash=_hash(summary),
        summary=summary,
        purpose=purpose,
    )
    if purpose == "detail":
        from .matrix_fields import coverage as breakdown

        trace["coverage_3b"] = breakdown(report)
    locator = {
        **chunk,
        "role": "historical_evidence" if chunk["category"] == "historical_attachment" else "fact",
        "reason": (
            f"Fila de referencia de la hoja {report['sheet_name']}. Se analizaron "
            f"{len(report['rows'])} filas. Consultar el desglose y los pendientes del anexo."
        ),
        "sheet_name": report["sheet_name"],
        "excel_row_num": anchor["excel_row_num"],
        "tabular_query": trace,
    }
    if prior:
        if (prior.get("needs_review") or prior.get("source_id") != did
                or prior.get("sha256") != report["sha256"]
                or prior.get("quote") != chunk.get("quote")):
            return finding
        locator.update(prior, tabular_query=trace)
    supports = [locator, *(s for s in finding.get("supports", []) if s["chunk_id"] != cid)]
    if len(supports) > 8:
        return {
            **finding,
            "warnings": [
                *finding.get("warnings", []),
                "Revisar el desglose tabular. La selección ya ocupa todos los soportes admitidos.",
            ],
        }
    message = (
        f"Se revisaron {report['all_rows']['count']} filas de {report['filename']}, "
        f"hoja {report['sheet_name']}."
    )
    coverage = matrix_coverage(request, report)
    missing = [
        f"{BY_NAME[key].label} ({item['reported_rows']} de {item['rows']} filas con dato)"
        for key, item in coverage.items()
        if item["reported_rows"] < item["rows"]
    ]
    gap = dict(
        kind="document",
        basis="unavailable_document",
        stage="evidence",
        reason_code="document_search",
        description=_PENDING + (" Revisar " + ", ".join(missing[:5]) + "." if missing else ""),
    )
    if purpose in _SCOPED:
        gap["description"] = (
            "Comprobar el alcance de la matriz, las fechas y las cuantías pendientes antes "
            "de certificar el total por contraparte."
            if purpose == "grouped" else
            "Verificar la ejecución en el periodo y los instrumentos sin inicio acreditado."
        )
    result = {
        **finding,
        "tabular_result": summary,
        "matrix_coverage": coverage,
        "supports": supports,
        "status": "needs_evidence",
        "summary": " ".join(filter(None, [message, finding.get("summary")])),
        "missing": [*finding.get("missing", []), gap],
    }
    from .financial_access import reference_review

    if "paid" in coverage and payload:
        from .dossier_review import review_dossiers

        dossier_job = _AUX.submit(
            review_dossiers, library.corpus, scope, report, payload, plan.get("inventory_sha256")
        )
        try:
            hints = reference_review(library.corpus, scope, payload, plan.get("inventory_sha256"))
            if hints:
                result["financial_review"] = hints
        except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
            _LOG.info("No se pudo cotejar la referencia financiera (%s).", type(exc).__name__)
        try:
            from .sap_review import review

            totals, examples, _ = review(
                library.corpus,
                scope,
                report,
                payload,
                plan.get("inventory_sha256"),
                cache=sap_cache,
            )
            if library.scope_revoked(case_id, allowed):
                return finding
            if totals:
                result["sap_review"] = {
                    k: v
                    for k, v in totals.items()
                    if k not in {"treasury_review", "project_review", "archive_review"}
                }
                for name in ("treasury_review", "project_review", "archive_review"):
                    if totals.get(name):
                        result[name] = totals[name]
            previous = {s["chunk_id"] for s in supports}
            if len(supports) + len(examples) <= 8 and not any(
                s["chunk_id"] in previous for s in examples
            ):
                result["supports"] = [*supports, *examples]
        except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
            _LOG.info("Cruce SAP no disponible (%s).", type(exc).__name__)
            result["warnings"] = [
                *result.get("warnings", []),
                "No se pudo verificar el cruce con SAP y Tesorería.",
            ]
        try:
            counts, more = dossier_job.result()
            if library.scope_revoked(case_id, allowed):
                return finding
            if counts:
                result["dossier_review"] = counts
            used = {s["chunk_id"] for s in result["supports"]}
            if len(used) + len(more) <= 8 and all(s["chunk_id"] not in used for s in more):
                result["supports"] = [*result["supports"], *more]
        except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
            _LOG.info("Cotejo de expediente omitido (%s).", type(exc).__name__)
    if "candidate_documents" in result:
        result["candidate_documents"] = [
            {**d, "selected_as_support": True}
            if d.get("source_id") in {s["source_id"] for s in result["supports"]}
            else d
            for d in result["candidate_documents"]
        ]
    return result


def attach_tables(
    library, request, finding, *, input_sha=None, staged=(), reports=None, sap_cache=None
):
    purpose = _purpose(request)
    if not purpose or not getattr(library, "corpus", None) or finding.get("status") == "error":
        return finding
    try:
        result = _attach(library, request, finding, input_sha, staged, purpose, reports, sap_cache)
        if (purpose == "records" and "tabular_result" not in finding
                and result.get("tabular_result")):
            from .matrix_periods import check_periods

            return check_periods(library, request, result, input_sha)
        if (purpose == "grouped" and "tabular_result" not in finding
                and result.get("tabular_result")):
            from .matrix_checks import reconcile_grouping

            # El último control es el de alcance genérico añadido por _attach.
            # Sustituirlo por el residual concreto solo si se reprodujo el libro original.
            before = {**result, "missing": finding.get("missing", [])}
            verified = reconcile_grouping(
                request, before,
                lambda: report_for_attachment(library, request["case_id"], result["supports"][0],
                                              staged=staged),
            )
            if verified is not before:
                return verified
        return result
    except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
        _LOG.info("Consulta de matriz omitida (%s).", type(exc).__name__)
        return {
            **finding,
            "warnings": [
                *finding.get("warnings", []),
                "No se pudo verificar la matriz. Revisar su versión y alcance.",
            ],
        }


class FieldPreparation:
    """Solo vive durante una preparación. La lectura y la cita usan la misma hoja."""

    def __init__(self, library, secop, received_date, input_sha):
        self.library = library
        self.secop = secop
        self.received_date = received_date
        self.input_sha = input_sha
        self.reports = {}
        self.eligible_ids = {}
        self.sap_cache = {}

    def filter_followup(self, request, feedback, candidates):
        """La ampliación sobre giros colectivos exige un ID único del cruce en el periodo."""
        from .field_review import filter_transactions

        matrix = (feedback or {}).get("matrix")
        if not matrix or "paid" not in feedback.get("fields", {}):
            return candidates
        key = (
            request.get("case_id"),
            request["id"],
            tuple(sorted(request.get("allowed_collection_ids", []))),
        )
        return filter_transactions(candidates, self.eligible_ids.get(key, frozenset()))

    def preview(self, request, finding):
        req = {**request, "secop_received_date": self.received_date}
        preview = self.secop.preview(req, finding)
        purpose = _purpose(req)
        if purpose and getattr(self.library, "corpus", None) and finding.get("status") != "error":
            try:
                preview = _attach(
                    self.library,
                    req,
                    preview,
                    self.input_sha,
                    self.secop.staged,
                    purpose,
                    self.reports,
                    self.sap_cache,
                )
            except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
                _LOG.info("No hay prelectura tabular verificada (%s).", type(exc).__name__)
        key = (req.get("case_id"), req["id"], tuple(sorted(req.get("allowed_collection_ids", []))))
        self.eligible_ids.pop(key, None)
        if preview.get("tabular_result"):
            trace = preview["supports"][0]["tabular_query"]
            for report in self.reports.values():
                if (
                    report["sheet_id"] == trace["plan"]["sheet_id"]
                    and _hash(report) == trace["report_hash"]
                ):
                    self.eligible_ids[key] = frozenset(
                        row["official_id"]
                        for row in report["rows"]
                        if not row["reason"]
                        and row["official_id"]
                        and row["match"] == "ID coincidente"
                    )
                    break
        return field_review(req, preview)

    def finish(self, request, finding):
        from .field_review import finalize_fields

        req = {**request, "secop_received_date": self.received_date}
        result = attach_tables(
            self.library,
            req,
            finding,
            input_sha=self.input_sha,
            staged=self.secop.staged,
            reports=self.reports,
            sap_cache=self.sap_cache,
        )
        return finalize_fields(req, result)


def _amounts(result):
    n = result["value_count"]
    return (
        f"{pesos(result['value'])} en {n} de {result['count']} filas"
        if n
        else "sin cuantías verificables"
    )


def _summary_lines(s):
    total = s["totals"]
    lines = [
        f"De las {total['count']} filas con firma en el periodo, {total['value_count']} "
        f"informan cuantía. El subtotal de los valores reportados es {pesos(total['value'])}."
        if total["value_count"]
        else "No se acreditaron cuantías de las firmas del periodo."
    ]
    annual = [f"{g['year']} ({_amounts(g)})" for g in s["years"]]
    if annual:
        lines.append("Por año de suscripción se registran " + ", ".join(annual) + ".")
    all_rows = s["all_rows"]
    if all_rows["paid_count"] and s.get("only_zero_payments"):
        lines.append(
            f"En la hoja completa, el importe del giro figura como cero en "
            f"{all_rows['paid_count']} de {all_rows['count']} filas. Las "
            f"{all_rows['count'] - all_rows['paid_count']} restantes carecen de un importe "
            "verificable."
        )
    if total["paid_count"]:
        lines.append(
            f"Solo {total['paid_count']} de las {total['count']} filas del periodo consignan "
            f"un importe de giro, con un subtotal de {pesos(total['paid'])}."
            if total["paid_count"] < total["count"]
            else f"El subtotal de giros de las firmas del periodo es {pesos(total['paid'])}."
        )
    else:
        lines.append("Ninguna de las firmas del periodo tiene un importe de giro verificable.")
    lines.append(
        "Para establecer el total efectivamente girado por la Universidad se requieren "
        "los comprobantes de tesorería."
    )
    return " ".join(lines)


def _grouped_paragraphs(s, cid):
    from .tabular_export import _clean

    totals = s["totals"]
    included = totals["count"]
    excluded = s["exclusions"]
    lines = [
        f"En la hoja {s['sheet_name']} se identificaron {included} filas de la dependencia "
        f"{s['unit']} con referencia, contraparte y fecha de suscripción entre el "
        f"{_date_label(s['start'])} y el {_date_label(s['end'])}. "
        f"Corresponden a {s['references']['parties']} denominaciones de contraparte. "
        f"Solo se suman las cuantías informadas ({_amounts(totals)})."
    ]
    entries = []
    for group in s["groups"]:
        count = group["count"]
        label = "fila" if count == 1 else "filas"
        ref = ", ".join(str(n) for n in group["excel_rows"][:8])
        if count > 8:
            ref += " y otras del desglose"
        entries.append(
            f"{group['year']} · {_clean(group['party'])} ({label} {ref}) · {_amounts(group)}"
        )
    if len(entries) <= 60:
        for start in range(0, len(entries), 4):
            lines.append(". ".join(entries[start:start + 4]) + ".")
    else:
        lines.append("El desglose por año, contraparte y fila se prepara en la matriz anexa.")
    unique = sum(excluded.get(k, 0) for k in ("unidentified", "duplicate", "conflict"))
    outside = excluded.get("earlier", 0) + excluded.get("later", 0)
    lines.append(
        f"Se excluyeron {outside} filas con firma fuera del periodo, "
        f"{excluded.get('undated', 0)} sin fecha verificable y {unique} por identificación "
        f"insuficiente, contradictoria o repetida. En {included - totals['value_count']} "
        "filas incluidas falta una cuantía verificable. El subtotal es parcial. "
        "Queda pendiente comprobar la modalidad de cada instrumento y la cobertura de la matriz."
    )
    return [dict(text=text, cited_chunk_ids=[cid]) for text in lines]


def table_paragraphs(finding):
    s = finding.get("tabular_result")
    if not s:
        return []
    anchor = next(
        (r for r in finding["supports"] if r.get("tabular_query") and not r.get("needs_review")),
        None,
    )
    if not anchor:
        return []
    trace = anchor["tabular_query"]
    if s != trace.get("summary") or _hash(s) != trace["summary_hash"]:
        return []
    plan = trace["plan"]
    cid = anchor["chunk_id"]
    if s.get("mode") or plan.get("mode"):
        if s.get("mode") != plan.get("mode") or plan.get("mode") != trace.get("purpose"):
            return []
        if s["mode"] == "grouped":
            return _grouped_paragraphs(s, cid)
        if s["mode"] == "records":
            from .contrast_records import matrix_conflicts

            return records_paragraphs(s, cid, disputed=matrix_conflicts(finding))
        return []
    unit = s.get("unit") or ""
    origin = (
        f"La matriz de la {unit}"
        if unit.startswith("Facultad")
        else (f"La matriz de {unit}" if unit else "La matriz institucional consultada")
    )
    info = (
        f"{origin} contiene {s['all_rows']['count']} filas. "
        f"En {s['totals']['count']} se verificó una fecha de firma entre el "
        f"{_date_label(s['start'])} y el {_date_label(s['end'])}. "
    )
    if s["earlier"] or s["undated"]:
        info += (
            f"Se revisan por separado {s['earlier']} firmas anteriores y "
            f"{s['undated']} filas sin fecha verificable. "
        )
    if s["later"]:
        info += f"Se excluyeron {s['later']} firmas posteriores al corte. "
    info += (
        "La respuesta es parcial. Falta comprobar la cobertura institucional, "
        "la modalidad y la ejecución de cada instrumento en el periodo."
    )
    if s["provisional"] and not plan.get("inventory_source"):
        info += " El corte es provisional hasta confirmar la radicación."
    lines = [info]
    if trace["purpose"] == "detail":
        total = s["totals"]
        if counts := s.get("references"):
            lines.append(
                f"En las filas incluidas se cuentan {counts['parties']} nombres de contraparte "
                f"y {counts['distinct']} referencias distintas según el texto registrado. "
                f"Filas sin referencia identificable: {counts['missing']}. "
                "Estas cifras no confirman el número de convenios únicos."
            )
        if total["value_count"]:
            subtotal = (
                f"El subtotal de las cuantías registradas en el periodo es "
                f"{pesos(total['value'])} ({total['value_count']} de {total['count']} filas). "
            )
            missing = total["count"] - total["value_count"]
            if missing:
                subtotal += f"Falta la cuantía de {missing} fila{'s' if missing != 1 else ''}. "
            lines.append(
                subtotal + "Este subtotal corresponde a la matriz y no acredita pagos "
                "ni el valor total de todos los convenios solicitados."
            )
        else:
            lines.append("No hay cuantías verificables para calcular el subtotal del periodo.")
        if "period_process_count" in s:
            message = (
                f"De las {total['count']} filas con firma en el periodo, "
                f"{s['period_process_count']} informan el número del proceso SECOP, "
                f"{total['value_count']} la cuantía y {total['paid_count']} el valor girado. "
            )
            if total["paid_count"] < total["count"]:
                message += (
                    f"Verificar los giros de {total['count'] - total['paid_count']} filas "
                    "en los soportes de tesorería. "
                )
            lines.append(message.strip())
        lines.append(
            f"El número del proceso SECOP figura en {s['process_count']} de las "
            f"{s['all_rows']['count']} filas. La matriz no acredita por separado los números "
            "internos ni los firmantes y cargos de ambas partes. Los campos vacíos requieren "
            "verificación en los expedientes."
        )
    else:
        lines.append(_summary_lines(s))
    paragraphs = [dict(text=t, cited_chunk_ids=[cid]) for t in lines]
    if plan.get("inventory_chunk"):
        link = plan["inventory_chunk"]
        if not any(
            r.get("chunk_id") == link
            and r.get("source_id") == plan["inventory_source"]
            and not r.get("needs_review")
            for r in finding["supports"]
        ):
            return []
        rec = s["reconciliation"]
        text = (
            f"El cruce por identificador oficial encontró {rec['matched']} coincidencias "
            "entre la matriz y el inventario de SECOP II. "
        )
        if rec["value_conflicts"] or rec["date_conflicts"]:
            text += (
                f"Hay que conciliar {len(rec['value_conflicts'])} diferencias de valor "
                f"y {len(rec['date_conflicts'])} de fecha de firma. "
            )
        text += (
            "Las cifras de ambas fuentes se superponen y no deben sumarse."
            if rec["matched"]
            else "No hay base para sumar ambas fuentes sin conciliar sus registros."
        )
        if rec["matched"] and not rec["matched_paid"]:
            text += " Ninguna de las filas coincidentes informa el valor girado por la Universidad."
        paragraphs.append(dict(text=text, cited_chunk_ids=[cid, link]))
        from .sap_citations import paragraphs as sap_paragraphs

        paragraphs.extend(sap_paragraphs(finding["supports"], link))
        from .dossier_review import paragraphs as dossier_paragraphs

        paragraphs.extend(dossier_paragraphs(finding["supports"], link))
    if (
        trace.get("purpose") == "detail"
        and trace.get("coverage_3b", {}).get("period_rows") == s["totals"]["count"]
    ):
        from .matrix_fields import paragraphs_from_coverage

        paragraphs.extend(
            dict(text=text, cited_chunk_ids=[cid])
            for text in paragraphs_from_coverage(trace["coverage_3b"])
        )
    from .matrix_fields import additional_breakdown

    if detail := additional_breakdown(trace):
        paragraphs.append(dict(text=detail, cited_chunk_ids=[cid]))
    return paragraphs


def _report_inventory(library, case_id, plan, staged):
    """Durante la lectura del catálogo la constancia nueva aún no se ha publicado."""
    sid = plan.get("inventory_source")
    if not sid:
        return None
    for item in staged:
        source = item.source
        if source["id"] != sid or item.duplicate:
            continue
        meta = source.get("secop_inventory") or {}
        if (not case_id or source.get("case_id") != case_id
                or source.get("category") != "case_evidence"
                or not item.inventory or not meta.get("inventory_sha256")
                or meta["inventory_sha256"] != plan.get("inventory_sha256")
                or item.data != summary_text(meta).encode("utf-8")):
            raise ValueError("La constancia provisional no corresponde al informe.")
        # build_report coteja la huella de los bytes contra el plan antes del cruce.
        return item.inventory
    source = library.get(sid, case_id)["source"]
    return read_inventory(library, source, case_id)


def report_for_attachment(library, case_id, support, *, staged=()):
    from .unified_retriever import UnifiedRetriever

    trace = support["tabular_query"]
    plan = trace["plan"]
    scope = dict(
        case_id=case_id, allowed_collection_ids=library.linked_collections(case_id), input_sha=None
    )
    payload = _report_inventory(library, case_id, plan, staged)
    with UnifiedRetriever(library.corpus.corpus_dir) as engine:
        report = build_report(engine, plan, scope, payload)
    if plan.get("mode") and not any(
        support["chunk_id"] == f"{report['doc_id']}:s{report['sheet_index']}:r{r['excel_row_num']}"
        for r in report["rows"]
    ):
        raise ValueError("La fila de referencia no pertenece al alcance solicitado.")
    if "coverage_3b" in trace:
        from .matrix_fields import coverage as breakdown

        if trace["purpose"] != "detail" or trace["coverage_3b"] != breakdown(report):
            raise ValueError("Cambió la cobertura por parte del convenio.")
    if (
        support["source_id"] != report["doc_id"]
        or support["sha256"] != report["sha256"]
        or _hash(report) != trace["report_hash"]
        or _summary(
            report,
            include_period="period_process_count" in trace.get("summary", {}),
            include_references="references" in trace.get("summary", {}),
        )
        != trace.get("summary")
        or _hash(trace["summary"]) != trace.get("summary_hash")
    ):
        raise ValueError("La matriz cambió después de la consulta.")
    return report
