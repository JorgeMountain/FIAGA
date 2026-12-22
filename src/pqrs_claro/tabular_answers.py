"""Consultas de inventario verificables en los recorridos de Fuentes y de la bolsa."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3

from .external_evidence import read_inventory
from .secop_listing import _period, summary_text
from .secop_partial import _date_label, pesos
from .source_scope import _plain_lexical_text
from .tabular_report import build_report, choose_sheet

_LOG = logging.getLogger(__name__)
_PENDING = (
    "Conciliar la matriz y los expedientes con el inventario institucional, "
    "verificar las actuaciones del periodo y solicitar los comprobantes de tesorería."
)


def _hash(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _purpose(request):
    raw = " ".join(str(request.get(k) or "") for k in ("title", "description"))
    text = " ".join(_plain_lexical_text(raw).split())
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


def _summary(report):
    return {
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


def _attach(library, request, finding, input_sha, staged, purpose):
    from .unified_retriever import UnifiedRetriever

    case_id = request["case_id"]
    allowed = sorted(
        set(request["allowed_collection_ids"]) & set(library.linked_collections(case_id))
    )
    if not allowed or not library.corpus.tabular_db.is_file():
        return finding
    plan, payload = _listing(library, case_id, finding, staged)
    plan = plan or _period_plan(request)
    if not plan:
        return finding
    scope = dict(case_id=case_id, allowed_collection_ids=allowed, input_sha=input_sha)
    with UnifiedRetriever(library.corpus.corpus_dir) as engine:
        # Exigir una hoja de la clase de instrumento pedida. No inferir que un
        # listado de una subclase representa todos los contratos institucionales.
        text = _plain_lexical_text(request.get("description", "") + " " + request.get("title", ""))
        interadmin = bool(
            re.search(r"\binteradministrativos?\b", text)
            or ("convenio" in text and "contraparte" in text and "proceso en secop" in text)
        )
        sid = choose_sheet(engine, scope, interadmin=interadmin)
        if not sid:
            return finding
        plan = {**plan, "sheet_id": sid}
        report = build_report(engine, plan, scope, payload)
    if not report["totals"]["count"]:
        return finding
    did = report["doc_id"]
    anchor = next(r for r in report["rows"] if not r["reason"])
    cid = f"{did}:s{report['sheet_index']}:r{anchor['excel_row_num']}"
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
    trace = dict(
        plan=plan,
        report_hash=_hash(report),
        summary_hash=_hash(summary),
        summary=summary,
        purpose=purpose,
    )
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
        f"Se revisaron {len(report['rows'])} filas de {report['filename']}, "
        f"hoja {report['sheet_name']}."
    )
    gap = dict(
        kind="document",
        basis="unavailable_document",
        stage="evidence",
        reason_code="document_search",
        description=_PENDING,
    )
    result = {
        **finding,
        "tabular_result": summary,
        "supports": supports,
        "status": "needs_evidence",
        "summary": " ".join(filter(None, [message, finding.get("summary")])),
        "missing": [*finding.get("missing", []), gap],
    }
    if "candidate_documents" in result:
        result["candidate_documents"] = [
            {**d, "selected_as_support": True} if d.get("source_id") == did else d
            for d in result["candidate_documents"]
        ]
    return result


def attach_tables(library, request, finding, *, input_sha=None, staged=()):
    purpose = _purpose(request)
    if not purpose or not getattr(library, "corpus", None) or finding.get("status") == "error":
        return finding
    try:
        return _attach(library, request, finding, input_sha, staged, purpose)
    except (KeyError, ValueError, OSError, sqlite3.Error) as exc:
        _LOG.info("Consulta de matriz omitida (%s).", type(exc).__name__)
        return {
            **finding,
            "warnings": [
                *finding.get("warnings", []),
                "No se pudo verificar la matriz. Revisar su versión y alcance.",
            ],
        }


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
    return paragraphs


def report_for_attachment(library, case_id, support):
    from .unified_retriever import UnifiedRetriever

    trace = support["tabular_query"]
    plan = trace["plan"]
    scope = dict(
        case_id=case_id, allowed_collection_ids=library.linked_collections(case_id), input_sha=None
    )
    payload = None
    if plan.get("inventory_source"):
        source = library.get(plan["inventory_source"], case_id)["source"]
        payload = read_inventory(library, source, case_id)
    with UnifiedRetriever(library.corpus.corpus_dir) as engine:
        report = build_report(engine, plan, scope, payload)
    if (
        support["source_id"] != report["doc_id"]
        or support["sha256"] != report["sha256"]
        or _hash(report) != trace["report_hash"]
        or _summary(report) != trace.get("summary")
        or _hash(trace["summary"]) != trace.get("summary_hash")
    ):
        raise ValueError("La matriz cambió después de la consulta.")
    return report
