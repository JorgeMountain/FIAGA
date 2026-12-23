"""Cronometría del piloto en un proceso aislado. Una instancia por expediente.

La salida nunca contiene solicitudes, rutas, identificadores, cabeceras ni textos
de error. Los intervalos pueden solaparse y anidarse. No se suman como tiempo
de pared. Los intentos HTTP miden el transporte hasta recibir las cabeceras.
"""

from __future__ import annotations

import threading
from contextlib import ExitStack
from functools import wraps
from time import perf_counter
from unittest.mock import patch

import httpx
from openai import OpenAI

from pqrs_claro import tabular_answers
from pqrs_claro.draft_service import DraftService
from pqrs_claro.external_connectors import SECOP_II_CONTRATOS_DATASET, SecopIIConnector
from pqrs_claro.ocr_vision_verifier import OcrVisionVerifier
from pqrs_claro.retrieval_tabular import TabularLane
from pqrs_claro.secop_lookup import _MESSAGES, SecopLookups
from pqrs_claro.source_assessment import OpenAISourceAssessor
from pqrs_claro.source_service import SourceService
from pqrs_claro.unified_retriever import UnifiedRetriever

_ACTIVE = threading.Lock()
_PATH = f"/resource/{SECOP_II_CONTRATOS_DATASET}.json"


def _http_stage(request):
    url = request.url
    if url.scheme != "https" or url.port not in (None, 443) or url.userinfo:
        return None
    if request.method == "GET" and url.host in {"www.datos.gov.co", "datos.gov.co"}:
        return "secop_http" if url.path == _PATH else None
    if request.method == "POST" and url.host == "api.openai.com" and url.path == "/v1/responses":
        return "openai_http"
    return None


def _excel(row):
    return str(row.get("filename") or "").lower().endswith((".xls", ".xlsx", ".xlsm", ".xlsb"))


def _rows(rows):
    return {"rows": len(rows), "excel_rows": sum(map(_excel, rows))}


def _rag(result):
    d = result.diagnostics
    plan = d.get("plan_ms", 0)
    rerank = d.get("rerank_ms", 0)
    vector = d.get("vector_search") or {}
    return {
        "candidates": len(result.candidates),
        "local_ms": round(max(0, d["total_ms"] - plan - rerank), 2) if "total_ms" in d else None,
        "plan_ms": plan,
        "rerank_ms": rerank,
        "vector_ms": vector.get("ms"),
        "vector_ready": vector.get("status") == "ready",
        "excel_candidates": sum(
            _excel(c) and c.get("retrieval_metadata", {}).get("lane") == "tabular"
            for c in result.candidates
        ),
    }


def _sheet(result):
    return {
        "excel": _excel(result),
        "scanned": result.get("sheet_total_rows"),
        "matched": result.get("matched_count"),
        "truncated": bool(result.get("truncated")),
        "partial": bool(result.get("partial_extract")),
    }


def _usage(result):
    usage = getattr(result, "usage", None)
    data = {}
    for name in ("input_tokens", "output_tokens"):
        value = getattr(usage, name, None)
        if type(value) is int:
            data[name] = value
    return data


class LiveTrace:
    """Medir dentro de un bloque que incluya la espera de todos los trabajadores."""

    def __init__(self):
        self._lock = threading.Lock()
        self._stack = ExitStack()
        self._events = []
        self._submitted = set()
        self._read = set()
        self._start = self._end = None

    def __enter__(self):
        if self._start is not None or not _ACTIVE.acquire(blocking=False):
            raise RuntimeError("Use una sola traza por proceso y una instancia nueva por caso.")
        self._stack.callback(_ACTIVE.release)
        self._start = perf_counter()
        try:
            self._watch(SourceService, "run", "sources")
            self._watch(OcrVisionVerifier, "verify_candidates", "ocr_check")
            self._watch(OpenAISourceAssessor, "assess", "assess")
            self._watch(DraftService, "run", "drafting")
            self._watch(UnifiedRetriever, "retrieve", "rag", _rag)
            self._watch(TabularLane, "_search_tabular", "tabular_search", _rows)
            self._watch(TabularLane, "query_tabular_sheet", "tabular_query", _sheet)
            self._watch(tabular_answers, "_attach", "tabular_auto")
            self._watch(SecopLookups, "submit", "secop_submit")
            self._watch(SecopLookups, "result", "secop_lookup")
            self._watch(SecopIIConnector, "_get_json", "secop_json", lambda r: {"rows": len(r)})
            self._watch(OpenAI, "request", "openai_call", _usage)
            # MockTransport, conectores inyectados y copias locales no pasan por aquí.
            self._watch(httpx.HTTPTransport, "handle_request", "transport")
        except BaseException:
            self._stack.close()
            raise
        return self

    def __exit__(self, *exc):
        self._end = perf_counter()
        self._stack.close()

    def _watch(self, obj, method, stage, describe=None):
        original = getattr(obj, method)

        @wraps(original)
        def traced(*args, **kwargs):
            name = stage
            if name == "transport":
                request = args[1] if len(args) > 1 else kwargs["request"]
                name = _http_stage(request)
                if name is None:
                    return original(*args, **kwargs)
            started = perf_counter()
            event = {
                "stage": name,
                "start_ms": round((started - self._start) * 1000, 2),
                "ms": None,
                "error": False,
            }
            with self._lock:
                self._events.append(event)
            result = None
            failed = True
            try:
                result = original(*args, **kwargs)
                failed = False
                return result
            finally:
                elapsed = round((perf_counter() - started) * 1000, 2)
                with self._lock:
                    event.update(ms=elapsed, error=failed)
                    if not failed:
                        # Un cambio de esquema no debe alterar la respuesta evaluada.
                        try:
                            if describe:
                                event.update(describe(result))
                            else:
                                self._detail(event, args, kwargs, result)
                        except Exception:
                            event["measurement_error"] = True

        self._stack.enter_context(patch.object(obj, method, traced))

    def _detail(self, event, args, kwargs, result):
        stage = event["stage"]
        if stage.endswith("_http"):
            code = result.status_code
            event.update(status=code, error=not 200 <= code < 300)
        elif stage == "tabular_auto":
            event["attached"] = bool(result.get("tabular_result"))
        elif stage == "secop_submit":
            key = (id(result), result.started)
            event.update(reused=key in self._submitted, listing=result.listing is not None)
            self._submitted.add(key)
        elif stage == "secop_lookup":
            handle = args[1] if len(args) > 1 else kwargs["handle"]
            key = (id(handle), handle.started)
            if key in self._read:
                event["stage"] = "secop_reuse"
                return
            self._read.add(key)
            status = result.get("status")
            event.update(
                status=status if status in _MESSAGES else "unknown",
                attempted=bool(result["attempted"]),
                attempts=result["attempts"],
                duration_ms=result["duration_ms"],
                error=status in {"unavailable", "timeout", "queue_timeout", "circuit_open"},
            )

    def summary(self):
        """ms mide la llamada, duration_ms en secop_lookup incluye la espera en cola."""
        if self._start is None:
            raise RuntimeError("La medición aún no ha empezado.")
        with self._lock:
            events = [dict(e) for e in self._events]
        stages = {}
        for event in events:
            group = stages.setdefault(
                event["stage"], dict(count=0, errors=0, pending=0, total_ms=0.0)
            )
            group["count"] += 1
            group["errors"] += int(event["error"])
            group["pending"] += int(event["ms"] is None)
            group["total_ms"] = round(group["total_ms"] + (event["ms"] or 0), 2)
        wall = round(((self._end or perf_counter()) - self._start) * 1000, 2)
        return {"wall_ms": wall, "stages": stages, "events": events}
