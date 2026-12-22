"""Endpoints de consulta e incorporación trazable desde fuentes externas (SECOP II, etc.)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter
from pydantic import Field

from .external_connectors import (
    BOGOTA_TZ,
    ExternalConnector,
    default_connectors,
    extract_suggested_secop_query,
)
from .models import DomainError, StrictModel
from .storage import Conflict


class ExternalSearchInput(StrictModel):
    provider: str = Field(default="secop_ii", min_length=1, max_length=60)
    query: str = Field(default="", max_length=240)
    request_id: str | None = Field(default=None, max_length=120)
    limit: int = Field(default=5, ge=1, le=10)


class ExternalImportInput(StrictModel):
    provider: str = Field(default="secop_ii", min_length=1, max_length=60)
    external_id: str = Field(min_length=1, max_length=120)
    request_id: str | None = Field(default=None, max_length=120)
    reprepare: bool = True


def _safe_filename(provider_id: str, external_id: str) -> str:
    prov = re.sub(r"[^A-Za-z0-9_-]+", "_", provider_id.strip()).strip("_-").upper() or "EXT"
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", external_id.strip()).strip("._-") or "consulta"
    return f"{prov}_{slug[:80]}.txt"


def external_router(
    cases,
    library,
    *,
    preparation=None,
    reviews=None,
    connectors: dict[str, ExternalConnector] | None = None,
):
    providers = connectors if connectors is not None else default_connectors()
    router = APIRouter()

    def _connector(provider_id: str) -> ExternalConnector:
        conn = providers.get(provider_id)
        if conn is None:
            raise DomainError(f"Conector externo no disponible: {provider_id}.")
        return conn

    @router.get("/api/external/providers")
    def list_providers():
        return {
            "providers": [
                {
                    "id": conn.provider_id,
                    "label": conn.label,
                    "description": conn.description,
                }
                for conn in providers.values()
            ]
        }

    @router.post("/api/cases/{case_id}/external/search")
    def search_external(case_id: str, body: ExternalSearchInput):
        case = cases.get(case_id)
        conn = _connector(body.provider)
        query = body.query.strip()
        if not query and body.request_id:
            texts: list[str] = []
            req = next(
                (
                    r
                    for r in (case.get("identification") or {}).get("requests", [])
                    if r["id"] == body.request_id
                ),
                None,
            )
            if req:
                texts.extend([req.get("title", ""), req.get("description", "")])
            if reviews is not None:
                try:
                    rev = reviews.get(case_id)
                    row = next(
                        (r for r in rev.get("requests", []) if r["request_id"] == body.request_id),
                        None,
                    )
                    if row:
                        texts.extend(p.get("description", "") for p in row.get("pending", []))
                        texts.extend(p.get("why_unresolved", "") for p in row.get("pending", []))
                        texts.extend(p.get("text", "") for p in row.get("paragraphs", []))
                        texts.extend(
                            s.get("quote", "") for s in row.get("available_supports", [])[:8]
                        )
                except Exception:
                    pass
            query = extract_suggested_secop_query(*texts)
        if not query:
            raise DomainError("Escribe un código de contrato o término para consultar en SECOP II.")
        results = conn.search(query, limit=body.limit)
        # El texto completo de evidencia se regenera en el servidor al importar.
        public_results: list[dict[str, Any]] = [
            {k: v for k, v in item.items() if k != "evidence_text"} for item in results
        ]
        return {
            "provider": conn.provider_id,
            "provider_label": conn.label,
            "query_used": query,
            "queried_at": datetime.now(BOGOTA_TZ).isoformat(),
            "results": public_results,
        }

    @router.post("/api/cases/{case_id}/external/import", status_code=201)
    def import_external(case_id: str, body: ExternalImportInput):
        cases.assert_open(case_id)
        case = cases.get(case_id)
        conn = _connector(body.provider)
        record = conn.fetch_by_id(body.external_id)
        if record is None:
            raise DomainError(
                f"No se encontró el contrato «{body.external_id}» en {conn.label}."
            )
        evidence_bytes = record["evidence_text"].encode("utf-8")
        safe_name = _safe_filename(conn.provider_id, record["external_id"])
        existing_same = [
            s
            for s in library.list(case_id)
            if s.get("case_id") == case_id
            and s.get("category") == "case_evidence"
            and s.get("filename") == safe_name
        ]
        prior_latest = max(existing_same, key=lambda s: s["version"]) if existing_same else None
        source = library.add(
            safe_name,
            evidence_bytes,
            title=record["title"],
            origin=(
                f"{record['provider_label']} · {record['url']} · "
                f"Consultado: {record['queried_at']}"
            ),
            category="case_evidence",
            case_id=case_id,
            document_id=prior_latest["document_id"] if prior_latest else None,
        )
        is_duplicate = bool(prior_latest and source["id"] == prior_latest["id"])
        preparation_started = False
        preparation_queued = False
        target_ids = [body.request_id] if body.request_id else None
        if body.reprepare and preparation is not None and case.get("status") == "confirmed":
            try:
                job = preparation.start(
                    case_id,
                    case["version"],
                    target_request_ids=target_ids,
                    force_redraft_targets=bool(target_ids),
                )
                preparation_started = True
                preparation_queued = bool(isinstance(job, dict) and job.get("queued_followup"))
            except Conflict:
                preparation_started = False
        return {
            "provider": conn.provider_id,
            "external_id": record["external_id"],
            "source_id": source["id"],
            "document_id": source["document_id"],
            "version": source["version"],
            "title": source["title"],
            "duplicate": is_duplicate,
            "url": record["url"],
            "target_request_id": body.request_id,
            "preparation_started": preparation_started,
            "preparation_queued": preparation_queued,
        }

    return router
