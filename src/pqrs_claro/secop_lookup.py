"""Consultas SECOP II aisladas de la lectura y la escritura de SourceLibrary."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from .external_connectors import (
    _RE_EMAIL,
    _RE_PERSONAL_ID,
    _RE_SECOP_CONTRACT,
    BOGOTA_TZ,
    ExternalConnector,
    SecopBudget,
    SecopIIConnector,
)
from .secop_listing import ListingQuery, collect

# Cola común para que una preparación por expediente no multiplique los hilos.
_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="secop")
_MESSAGES = {
    "verified": "El ID oficial coincide. Falta evaluar el respaldo de cada dato solicitado.",
    "ambiguous": "Confirma el ID oficial del contrato o el documento que lo vincula.",
    "not_found": "Sin coincidencias en SECOP II para los criterios consultados.",
    "missing_criteria": "Faltan datos contractuales utilizables para consultar SECOP II.",
    "unavailable": "SECOP II no está disponible. La verificación queda pendiente.",
    "timeout": "SECOP II no respondió dentro del plazo. La verificación queda pendiente.",
    "queue_timeout": "Se agotó el plazo en cola antes de enviar la consulta a SECOP II.",
    "circuit_open": "La pausa temporal de SECOP II impidió enviar la consulta.",
}


@dataclass
class _Lookup:
    key: tuple[str, str]
    query: str
    started: float
    queried_at: str
    budget: SecopBudget
    public_terms: str = ""
    listing: ListingQuery | None = None
    future: Future[None] | None = None


class SecopLookups:
    """Una instancia por preparación. Ninguna copia sustituye la próxima consulta."""

    def __init__(
        self,
        connector: ExternalConnector | None,
        *,
        timeout: float = 9.0,
        institutional: bool = False,
        review_listings: bool = False,
    ):
        self._connector = connector
        self._institutional = institutional
        self._review_listings = review_listings
        self._timeout = timeout
        self._handles: dict[tuple[str, str], _Lookup] = {}
        self._lock = threading.RLock()
        self._closed = False
        self._db = sqlite3.connect(":memory:", check_same_thread=False)
        self._db.execute("CREATE TABLE lookups (id INTEGER PRIMARY KEY, result TEXT NOT NULL)")

    def submit(
        self,
        query: str,
        *,
        scope: str = "",
        public_terms: str = "",
        listing: ListingQuery | None = None,
    ) -> _Lookup:
        """Recibe solo términos contractuales depurados. El ámbito nunca sale del proceso."""
        started = time.monotonic()
        if listing:
            query = listing.label
            scope = "provisional" if listing.provisional else "definitivo"
        query = " ".join((query or "").split())
        if len(query) > 240 or _RE_EMAIL.search(query) or _RE_PERSONAL_ID.search(query):
            query = ""
        contract = _RE_SECOP_CONTRACT.fullmatch(query)
        if contract:
            query = f"CO1.PCCNTR.{contract.group(1)}"
            scope = ""
            public_terms = ""
        key = (query.casefold(), " ".join(scope.split()).casefold())
        with self._lock:
            if self._closed:
                raise RuntimeError("La preparación SECOP II ya se cerró.")
            if key in self._handles:
                return self._handles[key]
            handle = _Lookup(
                key,
                query,
                started,
                datetime.now(BOGOTA_TZ).isoformat(timespec="seconds"),
                SecopBudget(started + self._timeout),
                public_terms=public_terms,
                listing=listing,
            )
            self._handles[key] = handle
            if not query:
                self._finish(handle, "missing_criteria")
            elif self._connector is None:
                self._finish(handle, "unavailable")
            else:
                handle.future = _WORKERS.submit(self._search, handle)
            return handle

    def _search(self, handle: _Lookup) -> None:
        budget = handle.budget
        if budget.cancelled.is_set() or not budget.remaining():
            return
        try:
            if handle.listing is not None:
                review = self._review_listings and handle.listing.interadmin
                record = collect(self._connector, handle.listing, budget, for_review=review)
                record["queried_at"] = handle.queried_at
                if record["listing"]["count"] or (review and record["listing"]["scanned"]):
                    self._finish(handle, "verified", record=record)
                else:
                    self._finish(handle, "not_found", listing=record["listing"])
                return
            if isinstance(self._connector, SecopIIConnector):
                options = {"public_terms": handle.public_terms} if handle.public_terms else {}
                if self._institutional:
                    options["institutional"] = True
                rows = self._connector.search(handle.query, limit=10, budget=budget, **options)
            else:
                # Otros conectores implementan el protocolo básico, sin control HTTP.
                budget.attempts += 1
                rows = self._connector.search(handle.query, limit=10)
            matches = [
                row
                for row in rows
                if _RE_SECOP_CONTRACT.fullmatch(handle.query)
                and row.get("external_id") == handle.query
            ]
            if not rows:
                self._finish(handle, "not_found")
            elif len(matches) == 1 and matches[0].get("evidence_text"):
                self._finish(handle, "verified", record=matches[0])
            else:
                self._finish(handle, "ambiguous", candidates=rows)
        except Exception as exc:
            # No incluir la excepción (cabeceras o parámetros) en la constancia.
            if budget.paused and not budget.attempts:
                status = "circuit_open"
            elif isinstance(exc, (TimeoutError, httpx.TimeoutException)) or isinstance(
                exc.__cause__, httpx.TimeoutException
            ):
                status = "timeout"
            else:
                status = "unavailable"
            self._finish(handle, status)

    def _finish(
        self,
        handle: _Lookup,
        status: str,
        *,
        record: dict[str, Any] | None = None,
        candidates: list[dict[str, Any]] | None = None,
        listing: dict | None = None,
    ) -> None:
        with self._lock:
            if self._closed:
                return
            budget = handle.budget
            if not budget.remaining() or budget.cancelled.is_set():
                status, record, candidates = budget.timeout_status(), None, None
            result = {
                "query": handle.query,
                "queried_at": handle.queried_at,
                "duration_ms": round(1000 * min(self._timeout, time.monotonic() - handle.started)),
                "attempted": bool(budget.attempts),
                "attempts": budget.attempts,
                "status": status,
                "message": _MESSAGES[status],
                "record": record,
                "candidates": candidates or [],
            }
            if handle.listing:
                result["listing"] = (
                    (record or {}).get("listing")
                    or listing
                    or {
                        "nit": "890980040",
                        "start": str(handle.listing.start),
                        "end": str(handle.listing.end),
                        "provisional": handle.listing.provisional,
                        "pages": 0,
                        "scanned": 0,
                        "count": 0,
                        "complete": False,
                        "xlsx": False,
                        "years": [],
                        "scope": "Consulta institucional",
                    }
                )
                if record:
                    result["incomplete"] = True
                    result["message"] = (
                        "Falta cotejar el inventario con los registros institucionales."
                        if record["listing"]["complete"]
                        else "Falta completar las páginas de SECOP II y cotejar el inventario."
                    )
            # Una respuesta tardía nunca reemplaza un cierre por tiempo agotado.
            self._db.execute(
                "INSERT OR IGNORE INTO lookups VALUES (?, ?)",
                (id(handle), json.dumps(result, ensure_ascii=False)),
            )

    def result(self, handle: _Lookup) -> dict[str, Any]:
        """Espera solo el plazo restante y devuelve una copia para cada petición."""
        if self._handles.get(handle.key) is not handle:
            raise ValueError("Consulta ajena a esta preparación.")
        if handle.future is not None:
            try:
                handle.future.result(timeout=handle.budget.remaining())
            except TimeoutError:
                handle.budget.cancelled.set()
            if handle.budget.cancelled.is_set() or not handle.budget.remaining():
                self._finish(handle, handle.budget.timeout_status())
        with self._lock:
            row = self._db.execute(
                "SELECT result FROM lookups WHERE id = ?", (id(handle),)
            ).fetchone()
            return json.loads(row[0])

    def close(self) -> None:
        """Descarta la caché sin esperar hilos HTTP que terminaron fuera del plazo."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for handle in self._handles.values():
                handle.budget.cancelled.set()
                if handle.future is not None:
                    handle.future.cancel()
            self._db.close()
