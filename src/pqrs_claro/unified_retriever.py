"""Motor de recuperación general unificado en disco (2 etapas + 3 carriles + IA opcional).

Reemplaza la indexación monolítica en RAM por recuperación *disk-first* sobre:
1. Carril Documental y Dossiers (`corpus_master.sqlite` + `corpus_text.sqlite`)
2. Carril Normativo estructurado (`normativa_estructurada.sqlite` / `norm_v2`)
3. Carril Tabular (`tabular_store.sqlite` para Excel/CSV con filas exactas)

Invariantes obligatorios:
- 0 fugas PII (`sensitivity != 'restricted_pii'` verificado antes y después).
- Permisos estrictos por `allowed_collection_ids`, `case_id`, `input_sha` y `catalog_validity`.
- Citas 100 % literales compatibles con `source_passages.resolve_passages()`.
- Planificación y reranking con IA (OpenAI) opcionales con respaldo determinístico inmediato.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import time
from collections import Counter, OrderedDict, defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import copy_context
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from openai import OpenAI, OpenAIError
from pydantic import Field

from .config import DEFAULT_GENERAL_SERVICE_TIER, provider_options
from .corpus_entities import extract_entities_and_dossiers, fold_ascii
from .corpus_master import open_corpus_master
from .corpus_tabular import open_tabular_store
from .corpus_text import open_corpus_text
from .field_routing import route
from .models import StrictModel
from .performance_metrics import metrics_http_client, provider_call
from .retrieval_documental import DocumentalLane
from .retrieval_documental import _map_doc_to_fiaga_category as _map_doc_to_fiaga_category
from .retrieval_local import DossierQuery
from .retrieval_normative import NormativeLane
from .retrieval_normative import _normalize_norm_category as _normalize_norm_category
from .retrieval_query import (
    QueryPlan,
    _extract_norm_title_refs,
    _extract_requested_articles,
    build_deterministic_plan,
    extract_query_tokens,
)
from .retrieval_query import (
    documentary_expression as documentary_expression,
)
from .retrieval_query import (
    sanitize_fts_query as sanitize_fts_query,
)
from .retrieval_tabular import TabularLane
from .text_trust import attach_review_metadata
from .unified_vector_candidates import augment_candidates

_LANE_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="unified-lanes")

UNIFIED_RETRIEVER_VERSION = "unified_v3.6"


class _AIQueryPlanSchema(StrictModel):
    lanes: list[Literal["documental", "tabular", "normative"]] = Field(min_length=1, max_length=3)
    search_queries: list[str] = Field(min_length=1, max_length=4)
    tabular_queries: list[str] = Field(default_factory=list, max_length=2)
    normative_queries: list[str] = Field(default_factory=list, max_length=2)
    extra_identifiers: list[str] = Field(default_factory=list, max_length=8)


class _AIRerankPick(StrictModel):
    chunk_id: str = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=300)


class _AIRerankSchema(StrictModel):
    selected: list[_AIRerankPick] = Field(min_length=1, max_length=24)


@dataclass
class RetrievalResult:
    candidates: list[dict[str, Any]]
    plan: QueryPlan
    diagnostics: dict[str, Any] = field(default_factory=dict)


_EXACT_ANCHOR_TYPES = frozenset({"secop_id", "project_code", "contract_no", "order_no"})
_RE_SECOP_EXACT_ID = re.compile(r"\bCO1\.(?:PCCNTR|BDOS|NTC|REQ)\.?\d{5,12}\b", re.IGNORECASE)
_LABELLED_ORDER = re.compile(
    r"\b(?:pedido|orden(?: de compra)?|sap)\s+(?:sap\s+)?(?:n[.º°o]*\s*)?"
    r"[:#-]?\s*((?:45|80)\d{8})\b(?!\s*(?:pesos|cop|usd|d[oó]lares)\b)", re.I,
)


def _should_skip_ai_planner(query_text: str, base_plan: QueryPlan) -> str | None:
    """Omite la llamada extra del planificador cuando ya existen anclas inequívocas."""
    text = query_text or ""
    anchors = {(kind, value.upper()) for kind, value in base_plan.exact_entities
               if kind in _EXACT_ANCHOR_TYPES}
    anchors.update(("secop_id", code.upper()) for code in _RE_SECOP_EXACT_ID.findall(text))
    norms = set(_extract_norm_title_refs([text]))
    # El índice también reconoce importes sin separadores como pedidos y años
    # como números de contrato. No basta esa señal para omitir la expansión.
    if len(anchors) == 1 and not norms:
        kind, code = next(iter(anchors))
        if kind == "contract_no" or (
            kind == "order_no" and code not in _LABELLED_ORDER.findall(text)
        ):
            return None
        return "exact_identifier"
    if not anchors and len(norms) == 1:
        _, _, year = next(iter(norms))
        if year and _extract_requested_articles([text], lists=True):
            return "explicit_norm_article"
    return None


class OpenAIQueryPlanner:
    """Expande consultas PQRS con sinónimos institucionales/jurídicos usando OpenAI."""

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        timeout: float = 20.0,
        service_tier: str = DEFAULT_GENERAL_SERVICE_TIER,
        reasoning_effort: str | None = None,
    ) -> None:
        self.model = model
        self.service_tier = service_tier
        self.reasoning_effort = reasoning_effort
        self._http_client = metrics_http_client(timeout=timeout)
        self.client = OpenAI(
            api_key=api_key, timeout=timeout, max_retries=1, http_client=self._http_client
        )

    def close(self) -> None:
        close_fn = getattr(self.client, "close", None)
        if callable(close_fn):
            close_fn()
        http_client = getattr(self, "_http_client", None)
        if http_client is not None:
            http_client.close()
            self._http_client = None

    def plan(self, query_text: str, base_plan: QueryPlan) -> QueryPlan:
        instructions = (
            "Eres un planificador de búsqueda documental para la Facultad de Ingeniería (UdeA). "
            "A partir de una solicitud PQRS en español, elige qué carriles consultar "
            "(`documental`, `tabular`, `normative`) y genera consultas cortas de palabras clave "
            "(2 a 6 términos cada una, sin operadores booleanos ni puntuación) que capturen "
            "sinónimos jurídicos y administrativos reales (ej. prórroga / ampliación / otrosí, "
            "valor / monto / presupuesto, liquidación / acta de cierre). "
            "No inventes números de contrato ni normas que no aparezcan en la pregunta."
        )
        api_options = provider_options(
            getattr(self, "service_tier", DEFAULT_GENERAL_SERVICE_TIER),
            getattr(self, "reasoning_effort", None),
        )
        try:
            response = provider_call(
                "retrieval.plan",
                self.client.responses.parse,
                model=self.model,
                **api_options,
                store=False,
                instructions=instructions,
                input=query_text[:3000],
                text_format=_AIQueryPlanSchema,
            )
            parsed: _AIQueryPlanSchema | None = response.output_parsed
            if parsed is None:
                return base_plan
        except (OpenAIError, Exception):
            return base_plan

        merged_lanes = tuple(dict.fromkeys(list(parsed.lanes) + list(base_plan.lanes)))
        merged_lex = tuple(
            dict.fromkeys(list(base_plan.lexical_queries) + list(parsed.search_queries))
        )[:6]
        merged_tab = tuple(
            dict.fromkeys(list(base_plan.tabular_queries) + list(parsed.tabular_queries))
        )[:4]
        merged_norm = tuple(
            dict.fromkeys(list(base_plan.normative_queries) + list(parsed.normative_queries))
        )[:4]

        extra_ents = list(base_plan.exact_entities)
        if parsed.extra_identifiers:
            det_ents, _ = extract_entities_and_dossiers(
                logical_path="",
                filename="",
                title=" ".join(parsed.extra_identifiers),
                evidence_source="ai_plan",
            )
            for ent in det_ents:
                pair = (ent.entity_type, ent.value_norm)
                if pair not in extra_ents:
                    extra_ents.append(pair)

        return QueryPlan(
            raw_query=query_text,
            exact_entities=tuple(extra_ents),
            lanes=merged_lanes,
            lexical_queries=merged_lex,
            tabular_queries=merged_tab,
            normative_queries=merged_norm,
            year_hints=base_plan.year_hints,
            planner_used="openai",
        )


class OpenAIReranker:
    """Reordena candidatos ya autorizados garantizando cobertura y cero invención de IDs."""

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        timeout: float = 25.0,
        service_tier: str = DEFAULT_GENERAL_SERVICE_TIER,
        reasoning_effort: str | None = None,
    ) -> None:
        self.model = model
        self.service_tier = service_tier
        self.reasoning_effort = reasoning_effort
        self._http_client = metrics_http_client(timeout=timeout)
        self.client = OpenAI(
            api_key=api_key, timeout=timeout, max_retries=1, http_client=self._http_client
        )

    def close(self) -> None:
        close_fn = getattr(self.client, "close", None)
        if callable(close_fn):
            close_fn()
        http_client = getattr(self, "_http_client", None)
        if http_client is not None:
            http_client.close()
            self._http_client = None

    def rerank(
        self,
        query_text: str,
        candidates: list[dict[str, Any]],
        *,
        limit: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        if len(candidates) <= 1:
            return candidates[:limit], False
        pool = candidates[:30]
        by_id = {c["chunk_id"]: c for c in pool}
        compact_items = []
        for c in pool:
            meta = c.get("retrieval_metadata") or {}
            compact_items.append(
                {
                    "chunk_id": c["chunk_id"],
                    "lane": meta.get("lane", ""),
                    "title": c.get("title", "")[:140],
                    "dossiers": meta.get("dossiers", [])[:3],
                    "breadcrumb": meta.get("breadcrumb", "")[:140],
                    "article_status": meta.get("article_status", ""),
                    "contract_match": meta.get("contract_match"),
                    "dossier_role": meta.get("dossier_role"),
                    "reference_date": meta.get("reference_date"),
                    "effective_date": meta.get("effective_date"),
                    "sheet_name": meta.get("sheet_name", ""),
                    "page": c.get("page"),
                    "excerpt": (c.get("quote") or "")[:450],
                }
            )
        instructions = (
            "Eres un selector de evidencia documental para responder PQRS institucionales. "
            "Recibirás la solicitud y hasta 30 candidatos ya autorizados de los carriles "
            "documental, tabular y normativo. Selecciona y ordena los mejores `chunk_id` "
            f"(máximo {limit}) para cubrir todos los aspectos de la solicitud, evitando "
            "repeticiones innecesarias y priorizando normas vigentes, minutas/prórrogas/actas "
            "del expediente exacto y filas de matrices que respondan cifras o fechas. "
            "Un vínculo project_only o unverified no acredita la identidad del contrato. "
            "Conserva las fuentes discrepantes y los artículos pedidos explícitamente. "
            "Devuelve SOLO `chunk_id` presentes en la lista recibida."
        )
        payload = json.dumps(
            {"solicitud": query_text[:2500], "candidatos": compact_items},
            ensure_ascii=False,
        )
        api_options = provider_options(
            getattr(self, "service_tier", DEFAULT_GENERAL_SERVICE_TIER),
            getattr(self, "reasoning_effort", None),
        )
        try:
            response = provider_call(
                "retrieval.rerank",
                self.client.responses.parse,
                model=self.model,
                **api_options,
                store=False,
                instructions=instructions,
                input=payload,
                text_format=_AIRerankSchema,
            )
            parsed: _AIRerankSchema | None = response.output_parsed
            if parsed is None:
                return candidates[:limit], False
        except (OpenAIError, Exception):
            return candidates[:limit], False

        ordered: list[dict[str, Any]] = []
        seen: set[str] = set()
        for pick in parsed.selected:
            cid = pick.chunk_id
            if cid in by_id and cid not in seen:
                item = dict(by_id[cid])
                meta = dict(item.get("retrieval_metadata") or {})
                meta["ai_rerank_reason"] = pick.reason
                item["retrieval_metadata"] = meta
                ordered.append(item)
                seen.add(cid)
                if len(ordered) >= limit:
                    break

        # Rellena hasta `limit` con el orden RRF original si la IA devolvió menos.
        for c in candidates:
            if len(ordered) >= limit:
                break
            if c["chunk_id"] not in seen:
                ordered.append(c)
                seen.add(c["chunk_id"])
        return ordered[:limit], True


def _stable_files(*paths):
    """Identificar índices publicados. No reutilizar si SQLite mantiene cambios pendientes."""
    stamps = []
    try:
        for path in paths:
            st = path.stat()
            # Windows puede conservar tamaño y fecha durante un checkpoint. Incluir
            # la cabecera de SQLite y la del índice WAL, sin usar sus datos como
            # permisos. Evitar abrir por fuera de SQLite un fichero bloqueado en POSIX.
            headers = []
            if os.name == "nt":
                with path.open("rb", buffering=0) as db_file:
                    headers.append(db_file.read(100))
                try:
                    with Path(str(path) + "-shm").open("rb", buffering=0) as shm:
                        headers.append(shm.read(48))
                except FileNotFoundError:
                    pass
            journals = []
            for suffix in ("-wal", "-journal"):
                try:
                    journal = Path(str(path) + suffix).stat()
                    if journal.st_size:
                        return None
                    journals.append((suffix, journal.st_ino, journal.st_mtime_ns))
                except FileNotFoundError:
                    pass
            stamps.append(
                (
                    path,
                    st.st_dev,
                    st.st_ino,
                    st.st_ctime_ns,
                    st.st_mtime_ns,
                    st.st_size,
                    tuple(headers),
                    tuple(journals),
                )
            )
    except OSError:
        return None
    return tuple(stamps)


class UnifiedRetriever(DocumentalLane, NormativeLane, TabularLane):
    """Recuperador unificado en disco sobre corpus_master, corpus_text, tabular y norm_v2."""

    def __init__(
        self,
        corpus_dir: Path,
        *,
        master_db: Path | None = None,
        text_db: Path | None = None,
        tabular_db: Path | None = None,
        norm_db: Path | None = None,
        planner: OpenAIQueryPlanner | None = None,
        reranker: OpenAIReranker | None = None,
        use_synonyms: bool = True,
        dynamic_caps: bool = True,
        related_documents: bool = True,
        use_vectors: bool = True,
        vector_search: Any = None,
        vector_cache_dir: Path | None = None,
        parallel_fts: bool = True,
        parallel_vectors: bool = True,
    ) -> None:
        self.corpus_dir = Path(corpus_dir)
        self.master_db = Path(master_db) if master_db else self.corpus_dir / "corpus_master.sqlite"
        self.text_db = Path(text_db) if text_db else self.corpus_dir / "corpus_text.sqlite"
        self.tabular_db = (
            Path(tabular_db) if tabular_db else self.corpus_dir / "tabular_store.sqlite"
        )
        self.norm_db = (
            Path(norm_db) if norm_db else self.corpus_dir / "normativa_estructurada.sqlite"
        )
        self.planner = planner
        self.reranker = reranker
        self.use_synonyms = use_synonyms
        self.dynamic_caps = dynamic_caps
        self.related_documents = related_documents
        self.use_vectors = use_vectors
        self.vector_search = vector_search
        self.vector_cache_dir = vector_cache_dir
        self.parallel_fts = parallel_fts
        self.parallel_vectors = parallel_vectors
        self._fts_hits = OrderedDict()
        self._vector_scopes = OrderedDict()
        self._fts_lock = Lock()

        if not self.master_db.is_file():
            raise FileNotFoundError(f"No se encontró corpus_master.sqlite en {self.master_db}")

    def close(self) -> None:
        with self._fts_lock:
            self._fts_hits.clear()
            self._vector_scopes.clear()
        if self.planner is not None:
            self.planner.close()
        if self.reranker is not None:
            self.reranker.close()
        if self.vector_search is not None and hasattr(self.vector_search, "close"):
            self.vector_search.close()

    def __enter__(self) -> UnifiedRetriever:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _open_text(self) -> sqlite3.Connection:
        return open_corpus_text(self.text_db, readonly=True)

    def _open_tabular(self) -> sqlite3.Connection:
        return open_tabular_store(self.tabular_db, readonly=True)

    def _text_index_stamp(self):
        return _stable_files(self.master_db, self.text_db)

    def _resolve_allowed_collections(
        self,
        master_conn: sqlite3.Connection,
        requested: Iterable[str] | None,
    ) -> frozenset[str]:
        if requested is not None:
            # Bloqueo fail-closed: nunca admite `restringido-pii` en el motor abierto.
            return frozenset(
                c.strip() for c in requested if c and c.strip() and c.strip() != "restringido-pii"
            )
        rows = master_conn.execute(
            """
            SELECT collection_id
            FROM collections
            WHERE enabled_by_default = 1 AND default_sensitivity != 'restricted_pii'
            """
        ).fetchall()
        return frozenset(r[0] for r in rows)

    def _authorize_doc_ids(
        self,
        master_conn: sqlite3.Connection,
        doc_ids: set[str],
        *,
        allowed_collections: frozenset[str],
        case_id: str | None,
        input_sha: str | None,
    ) -> dict[str, dict[str, Any]]:
        """Verifica permisos y bloqueo PII en lote para un conjunto candidato de `doc_id`s."""
        if not doc_ids or not allowed_collections:
            return {}
        id_list = sorted(doc_ids)
        col_list = sorted(allowed_collections)
        authorized: dict[str, dict[str, Any]] = {}

        # Divide en lotes seguros para el límite de variables SQLite (<999).
        chunk_size = 400
        col_ph = ",".join("?" for _ in col_list)
        # Con un catálogo grande, comprobar los alias de los candidatos en vez de
        # recorrer todas las ubicaciones de cada colección para unos pocos pasajes.
        aliases = "JOIN document_locations l"
        if master_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND tbl_name='document_locations' "
            "AND name='idx_locations_doc_id'"
        ).fetchone():
            aliases = "CROSS JOIN document_locations l INDEXED BY idx_locations_doc_id"
        for start in range(0, len(id_list), chunk_size):
            batch_ids = id_list[start : start + chunk_size]
            id_ph = ",".join("?" for _ in batch_ids)
            params: list[Any] = [*batch_ids, *col_list]
            # Los documentos marcados `case_private` pertenecen exclusivamente a su `case_id`.
            # Los documentos públicos/institucionales de otros expedientes sí pueden consultarse
            # como antecedentes (conservando `origin_case_id` y rol de antecedente histórico).
            case_clause = "AND d.sensitivity != 'case_private'"
            if case_id is not None:
                case_clause = (
                    "AND (d.sensitivity != 'case_private' "
                    "OR (d.case_id IS NOT NULL AND d.case_id = ?))"
                )
                params.append(case_id)
            sha_clause = ""
            if input_sha:
                sha_clause = "AND d.sha256 != ?"
                params.append(input_sha)

            sql = f"""
                SELECT d.doc_id, d.sha256, d.title, d.ext, d.doc_family, d.lane,
                       d.unit_or_issuer, d.year, d.doc_date, d.sensitivity, d.catalog_validity,
                       d.is_latest, d.case_id, d.extract_status, d.extractor_version,
                       d.needs_review,
                       l.collection_id, l.logical_path, l.original_filename
                FROM documents d
                {aliases}
                  ON l.doc_id = d.doc_id AND l.is_active = 1
                WHERE d.doc_id IN ({id_ph})
                  AND l.collection_id IN ({col_ph})
                  AND d.sensitivity != 'restricted_pii'
                  AND l.sensitivity_override != 'restricted_pii'
                  AND d.is_latest = 1
                  AND d.catalog_validity != 'superseded'
                  {case_clause}
                  {sha_clause}
                ORDER BY d.doc_id, l.loc_id
            """
            for row in master_conn.execute(sql, params):
                did = row["doc_id"]
                if did not in authorized:
                    authorized[did] = dict(row)

        from .financial_access import in_scope

        authorized = {
            doc: entry
            for doc, entry in authorized.items()
            if in_scope(master_conn, entry, input_sha)
        }
        if authorized:
            attach_review_metadata(master_conn, authorized)
            # Adjunta dossiers a cada documento autorizado para contexto del reranker/lector.
            auth_ids = sorted(authorized.keys())
            for start in range(0, len(auth_ids), 400):
                batch_ids = auth_ids[start : start + 400]
                ph = ",".join("?" for _ in batch_ids)
                for r in master_conn.execute(
                    f"""
                    SELECT dd.doc_id, d.dossier_key, d.title, dd.role_in_dossier
                    FROM document_dossiers dd
                    JOIN dossiers d ON d.dossier_id = dd.dossier_id
                    WHERE dd.doc_id IN ({ph})
                    """,
                    batch_ids,
                ):
                    if r["role_in_dossier"] != "soporte":
                        authorized[r["doc_id"]].setdefault("role_in_dossier", r["role_in_dossier"])
                    authorized[r["doc_id"]].setdefault("dossiers", []).append(
                        f"{r['dossier_key']} ({r['role_in_dossier']})"
                    )
        return authorized

    def retrieve(
        self,
        query: str,
        *,
        limit: int = 20,
        case_id: str | None = None,
        allowed_collection_ids: Iterable[str] | None = None,
        input_sha: str | None = None,
        lanes: tuple[str, ...] | None = None,
        use_ai_planner: bool = True,
        use_ai_reranker: bool = True,
        max_per_doc: int | None = None,
        reference_date: str | None = None,
    ) -> RetrievalResult:
        """Ejecuta recuperación unificada en 2 etapas y devuelve candidatos verificados."""
        t0 = time.perf_counter()
        base_plan = build_deterministic_plan(
            query,
            forced_lanes=lanes,
            use_synonyms=self.use_synonyms,
            dynamic_caps=self.dynamic_caps,
        )
        dossier = (
            DossierQuery.from_query(query, reference_date, exact_entities=base_plan.exact_entities)
            if self.related_documents
            else None
        )
        features = {
            "use_synonyms": self.use_synonyms,
            "dynamic_caps": self.dynamic_caps,
            "related_documents": self.related_documents,
        }
        planner_skip_reason = (
            _should_skip_ai_planner(query, base_plan)
            if (use_ai_planner and self.planner is not None)
            else None
        )
        plan = (
            self.planner.plan(query, base_plan)
            if (use_ai_planner and self.planner is not None and planner_skip_reason is None)
            else base_plan
        )
        t_plan = time.perf_counter()

        master_conn = open_corpus_master(self.master_db, readonly=True)
        try:
            allowed_cols = self._resolve_allowed_collections(master_conn, allowed_collection_ids)
            if not allowed_cols or limit <= 0:
                return RetrievalResult(
                    candidates=[],
                    plan=plan,
                    diagnostics={
                        "reason": "no_allowed_collections_or_zero_limit",
                        "vector_search": {"status": "skipped"},
                        "local_features": features,
                    },
                )

            lane_candidates: dict[str, list[dict[str, Any]]] = {}
            lane_timings: dict[str, float] = {}

            # Cada tarea abre su propia conexión de lectura. La fusión respeta siempre
            # el orden documental, normativo, tabular y por último semántico.
            def table_lane():
                start = time.perf_counter()
                with closing(open_corpus_master(self.master_db, readonly=True)) as db:
                    rows = self._search_tabular(
                        db, plan, dossier=dossier, allowed_collections=allowed_cols,
                        case_id=case_id, input_sha=input_sha,
                    )
                return rows, round((time.perf_counter() - start) * 1000, 2)

            vector_options = dict(
                lanes=lanes or ("documental", "normative", "tabular"),
                normative_intent="normative" in plan.lanes,
                tabular_intent="tabular" in plan.lanes,
                allowed_collections=allowed_cols,
                case_id=case_id,
                input_sha=input_sha,
                reference_date=reference_date,
                limit=max(30, limit),
                max_per_doc=max_per_doc,
            )

            def semantic_lane():
                start = time.perf_counter()
                with closing(open_corpus_master(self.master_db, readonly=True)) as db:
                    result = augment_candidates(
                        self, db, query, [], defer_merge=True, **vector_options
                    )
                return result, round((time.perf_counter() - start) * 1000, 2)

            vector_task = None
            table_task = None
            if self.use_vectors and self.vector_search is None:
                vector_task = _LANE_POOL.submit(copy_context().run, semantic_lane)
            if "tabular" in plan.lanes and self.tabular_db.is_file():
                table_task = _LANE_POOL.submit(copy_context().run, table_lane)

            if "documental" in plan.lanes and self.text_db.is_file():
                tl0 = time.perf_counter()
                lane_candidates["documental"] = self._search_documental(
                    master_conn,
                    plan,
                    dossier=dossier,
                    allowed_collections=allowed_cols,
                    case_id=case_id,
                    input_sha=input_sha,
                    reference_date=reference_date,
                )
                if dossier:
                    from .act_evidence import acts

                    lane_candidates["documental"][:0] = acts(
                        self, master_conn, dossier, query, allowed_cols, case_id, input_sha
                    )
                lane_timings["documental_ms"] = round((time.perf_counter() - tl0) * 1000, 2)

            if "normative" in plan.lanes and self.norm_db.is_file():
                tl0 = time.perf_counter()
                lane_candidates["normative"] = self._search_normative(
                    master_conn,
                    plan,
                    allowed_collections=allowed_cols,
                    case_id=case_id,
                    input_sha=input_sha,
                )
                if self.dynamic_caps and self.text_db.is_file() and "documental" in plan.lanes:
                    extra = self._literal_norm_blocks(
                        master_conn,
                        query,
                        lane_candidates["normative"],
                        allowed_cols,
                        case_id,
                        input_sha,
                    )
                    lane_candidates["normative"].extend(extra)
                    if not dossier and not _extract_requested_articles([query], lists=True):
                        from .norm_topics import topic_passages

                        topical = topic_passages(
                            self,
                            master_conn,
                            query,
                            allowed_cols,
                            case_id,
                            input_sha,
                            reference_date,
                        )
                        lane_candidates["documental"][:0] = topical
                lane_timings["normative_ms"] = round((time.perf_counter() - tl0) * 1000, 2)

            if table_task is not None:
                lane_candidates["tabular"], lane_timings["tabular_ms"] = table_task.result()

            from .field_routing import prioritize_supports

            if not dossier and self.text_db.is_file() and (not lanes or "documental" in lanes):
                from .institutional_acts import appointments

                acts_found = appointments(
                    self, master_conn, query, allowed_cols, case_id, input_sha, reference_date
                )
                if acts_found:
                    lane_candidates.setdefault("documental", [])[:0] = acts_found

            if (self.related_documents and "documental" in plan.lanes
                    and self.text_db.is_file() and (not lanes or "documental" in lanes)):
                from .document_links import related

                started = time.perf_counter()
                docs = lane_candidates.setdefault("documental", [])
                links = related(
                    self, master_conn, query, docs, allowed_cols,
                    case_id, input_sha, reference_date, dossier,
                )
                if links:
                    # Conservar primero el documento ancla, seguido de sus complementos.
                    reserved = [c for c in docs if c["retrieval_metadata"].get("coverage_priority")]
                    docs[:] = [*reserved, *links, *docs]
                lane_timings["related_ms"] = round((time.perf_counter() - started) * 1000, 2)

            prioritize_supports(plan.raw_query, lane_candidates.get("documental", []))
            fused = self._fuse_and_cap_lanes(
                lane_candidates,
                plan=plan,
                pool_limit=max(limit, 30),
                max_per_doc=max_per_doc,
                result_limit=limit,
            )

            if vector_task is not None:
                from .unified_vector_candidates import merge_deferred

                (semantic, vector_diagnostics), lane_timings["vector_ms"] = vector_task.result()
                fused, vector_diagnostics = merge_deferred(
                    self, query, fused, semantic, vector_diagnostics,
                    limit=vector_options["limit"], max_per_doc=max_per_doc,
                )
            else:
                vector_start = time.perf_counter()
                fused, vector_diagnostics = augment_candidates(
                    self, master_conn, query, fused, **vector_options
                )
                lane_timings["vector_ms"] = round((time.perf_counter() - vector_start) * 1000, 2)
            from .article_context import complete_articles
            from .financial_access import prioritize_details

            fused = prioritize_details(fused)
            if reference_date:
                fused = [
                    row for row in fused
                    if (row["retrieval_metadata"].get("issued_on") or "") <= reference_date
                ]
            if dossier:
                from .act_evidence import qualify

                qualify(self.text_db, plan.raw_query, dossier, fused)
            if self.dynamic_caps:
                fused = complete_articles(self.text_db, fused, max_per_doc)
            t_rerank0 = time.perf_counter()
            ai_reranked = False
            if use_ai_reranker and self.reranker is not None and len(fused) > 1:
                if dossier and self.text_db.is_file():
                    from .act_passages import reserve_act_passages

                    fused = reserve_act_passages(
                        self, master_conn, plan.raw_query, dossier, fused, allowed_cols,
                        case_id, input_sha, limit, max_per_doc,
                    )
                final_candidates, ai_reranked = self.reranker.rerank(query, fused, limit=limit)
                reserved = [c for c in fused if c["retrieval_metadata"].get("coverage_priority")]
                if reserved:
                    # Evita que el reordenamiento pierda artículos pedidos por número.
                    ranked = {c["chunk_id"]: c for c in final_candidates}
                    front = [ranked.pop(c["chunk_id"], c) for c in reserved]
                    final_candidates = [*front, *ranked.values()][:limit]
            else:
                final_candidates = fused[:limit]
            t_rerank1 = time.perf_counter()

            # Compuerta final fail-closed antes de entregar candidatos al lector.
            verified_candidates = self._final_safety_check(
                final_candidates,
                allowed_collections=allowed_cols,
                case_id=case_id,
                input_sha=input_sha,
            )

            diagnostics = {
                "engine": UNIFIED_RETRIEVER_VERSION,
                "field_sources": route(query).sources(),
                "local_features": features,
                "reference_date": dossier.cutoff if dossier else None,
                "planner_used": plan.planner_used,
                **(
                    {"planner_skipped_reason": planner_skip_reason}
                    if planner_skip_reason
                    else {}
                ),
                "ai_reranked": ai_reranked,
                "lanes_requested": list(plan.lanes),
                "exact_entities": [f"{k}:{v}" for k, v in plan.exact_entities],
                "lane_hit_counts": {k: len(v) for k, v in lane_candidates.items()},
                "fused_pool_count": len(fused),
                "vector_search": vector_diagnostics,
                "returned_count": len(verified_candidates),
                "plan_ms": round((t_plan - t0) * 1000, 2),
                **lane_timings,
                "rerank_ms": round((t_rerank1 - t_rerank0) * 1000, 2),
                "total_ms": round((time.perf_counter() - t0) * 1000, 2),
            }
            if dossier and "documental" in plan.lanes:
                from .archive_hints import dossier_keys, lookup

                if hints := lookup(
                    self.master_db.parent, allowed_cols, input_sha, dossier_keys(dossier)
                ):
                    diagnostics["archive_review"] = hints
            return RetrievalResult(
                candidates=verified_candidates,
                plan=plan,
                diagnostics=diagnostics,
            )
        finally:
            master_conn.close()

    def _vector_ids(self, db, scope, case_id, input_sha, lanes, *, allow_norms):
        """Reutilizar la preselección solo dentro del mismo catálogo y expediente.

        Cada acierto se autoriza otra vez antes de recuperar sus líneas.
        """
        from .unified_vector_candidates import _allowed_ids

        stamp = _stable_files(self.master_db)
        key = (stamp, frozenset(scope), case_id, input_sha, frozenset(lanes), allow_norms)
        if stamp is not None:
            with self._fts_lock:
                cached = self._vector_scopes.get(key)
                if cached is not None:
                    self._vector_scopes.move_to_end(key)
            if cached is not None and _stable_files(self.master_db) == stamp:
                return cached
        ids = frozenset(_allowed_ids(db, scope, case_id, input_sha, lanes, allow_norms=allow_norms))
        if stamp is not None and _stable_files(self.master_db) == stamp:
            with self._fts_lock:
                self._vector_scopes[key] = ids
                if len(self._vector_scopes) > 3:
                    self._vector_scopes.popitem(last=False)
        return ids

    def _ranked_ids(self, db, stamp, context, sql, args):
        """Solo identificadores FTS, sin documentos, citas, preguntas ni decisiones finales."""
        if stamp is None:
            return db.execute(sql, args).fetchall()
        key = (stamp, context, sql, hashlib.sha256(json.dumps(args).encode()).digest())
        with self._fts_lock:
            cached = self._fts_hits.get(key)
            if cached is not None:
                self._fts_hits.move_to_end(key)
        if cached is not None and self._text_index_stamp() == stamp:
            return cached
        # No mantener el bloqueo durante una lectura. Otra consulta puede avanzar.
        hits = tuple(db.execute(sql, args).fetchall())
        if self._text_index_stamp() == stamp:
            with self._fts_lock:
                self._fts_hits[key] = hits
                if len(self._fts_hits) > 64:
                    self._fts_hits.popitem(last=False)
        return hits

    def _fuse_and_cap_lanes(
        self,
        lane_candidates: dict[str, list[dict[str, Any]]],
        *,
        plan: QueryPlan,
        pool_limit: int,
        max_per_doc: int | None,
        result_limit: int,
    ) -> list[dict[str, Any]]:
        """Fusiona carriles con cuotas equilibradas y tope por documento (diversidad)."""
        active_lanes = [ln for ln in plan.lanes if lane_candidates.get(ln)]
        if not active_lanes:
            return []
        standard_cap = 3 if max_per_doc is None else max_per_doc

        # Deduplica chunk_id globalmente y limita repeticiones por doc_id.
        selected: list[dict[str, Any]] = []
        seen_chunks: set[str] = set()
        seen_quotes: set[tuple[str, str]] = set()
        per_doc_counts: Counter[str] = Counter()
        cursors = {ln: 0 for ln in active_lanes}
        caps: dict[str, int] = {}

        def add_candidate(cand: dict[str, Any], *, reserve: bool = False) -> bool:
            cid, did = cand["chunk_id"], cand["source_id"]
            if cid in seen_chunks or per_doc_counts[did] >= caps.get(did, standard_cap):
                return False
            if self.dynamic_caps:
                # Mantener desacuerdos y fuentes independientes, incluso si son muy similares.
                signature = (did, " ".join(cand["quote"].split()))
                if signature in seen_quotes:
                    return False
                seen_quotes.add(signature)
            if reserve:
                cand["retrieval_metadata"]["coverage_priority"] = True
            selected.append(cand)
            seen_chunks.add(cid)
            per_doc_counts[did] += 1
            return True

        if self.dynamic_caps and "normative" in active_lanes:
            units = lane_candidates["normative"]
            requested = _extract_requested_articles([plan.raw_query], lists=True)
            relevant: dict[str, set[str]] = defaultdict(set)
            explicit = []
            topics = {t for t in extract_query_tokens(plan.raw_query) if len(t) >= 5} - {
                "articulo",
                "articulos",
                "normativa",
                "normas",
                "acuerdo",
                "superior",
                "resolucion",
                "rectoral",
                "decreto",
                "facultad",
            }
            covered: dict[str, set[str]] = defaultdict(set)
            for cand in units:
                meta = cand["retrieval_metadata"]
                number = str(meta.get("article_number") or "").lower().strip()
                if not number:
                    continue
                if meta["explicit_article"]:
                    explicit.append(cand)
                did = cand["source_id"]
                if number in requested:
                    relevant[did].add(number)
                elif not requested and len(topics) > standard_cap:
                    matched = topics.intersection(extract_query_tokens(cand["quote"]))
                    if matched:
                        covered[did].update(matched)
                        relevant[did].add(number)
            if max_per_doc is None:
                for did, nums in relevant.items():
                    useful = len(nums) if requested else min(len(nums), len(covered[did]))
                    caps[did] = min(8, max(3, useful))
            if explicit:
                # Asegurar otra fuente nombrada cuando el límite no permite todos los artículos.
                first_id = explicit[0]["source_id"]
                other = next((c for c in explicit if c["source_id"] != first_id), None)
                if not other:
                    other = next(
                        (
                            c
                            for c in units
                            if c["source_id"] != first_id
                            and c["retrieval_metadata"]["direct_norm_match"]
                        ),
                        None,
                    )
                ordered = [explicit[0], *([other] if other else []), *explicit[1:]]
                for cand in ordered:
                    if len(selected) >= min(result_limit, pool_limit, 8):
                        break
                    add_candidate(cand, reserve=True)

        for c in lane_candidates.get("documental", ()):
            if len(selected) >= min(result_limit, pool_limit, 3):
                break
            if (c["retrieval_metadata"].get("act_heading")
                    or c["retrieval_metadata"].get("appointment")):
                add_candidate(c, reserve=True)

        if self.dynamic_caps and not _extract_requested_articles([plan.raw_query]):
            from .article_context import academic_topics

            for topic in academic_topics(fold_ascii(plan.raw_query).lower())[:2]:
                if len(selected) >= min(result_limit, pool_limit):
                    break
                for c in lane_candidates.get("documental", ()):
                    info = c["retrieval_metadata"]
                    if (
                        info.get("lane") == "normative"
                        and topic in fold_ascii(str(info.get("heading") or "")).lower()
                        and add_candidate(c, reserve=True)
                    ):
                        break
            for c in lane_candidates.get("documental", ()):
                if len(selected) >= min(result_limit, pool_limit, 4):
                    break
                if c["retrieval_metadata"].get("topic_support"):
                    add_candidate(c, reserve=True)

        # Patrón de turnos ponderado: prioriza el primer carril y asegura presencia de los demás.
        # Una petición compuesta puede requerir soportes y matrices distintas.
        # Reservar una fila literal por libro, sin convertirla en un agregado.
        if "tabular" in active_lanes and route(plan.raw_query).matrix:
            books = set()
            purposes = set()
            supports = [
                c
                for c in lane_candidates["tabular"]
                if c["retrieval_metadata"].get("execution_purpose")
            ]
            coverage = defaultdict(set)
            for cand in supports:
                coverage[cand["source_id"]].add(cand["retrieval_metadata"]["execution_purpose"])
            # Preferir esquemas complementarios del mismo libro. Cada fila conserva su identidad.
            for cand in sorted(supports, key=lambda c: -len(coverage[c["source_id"]])):
                purpose = cand["retrieval_metadata"].get("execution_purpose")
                if not purpose or purpose in purposes:
                    continue
                if len(purposes) >= 3 or len(selected) >= max(1, result_limit // 3):
                    break
                if add_candidate(cand, reserve=True):
                    purposes.add(purpose)
                    books.add(cand["source_id"])
            # Una misma fila en dos revisiones no debe desplazar otro esquema.
            chosen = {" ".join(c["quote"].split()) for c in selected if c["source_id"] in books}
            distinct, versions = [], []
            for cand in supports:
                body = " ".join(cand["quote"].split())
                (versions if body in chosen else distinct).append(cand)
                chosen.add(body)
            # Conservar también las procedencias si ya se cubrieron las filas distintas.
            examples = (
                distinct
                + versions
                + [
                    c
                    for c in lane_candidates["tabular"]
                    if not c["retrieval_metadata"].get("execution_purpose")
                ]
            )
            for cand in examples:
                meta = cand["retrieval_metadata"]
                if not meta.get("row_example") or cand["source_id"] in books:
                    continue
                if len(books) >= 3 or len(selected) >= max(1, result_limit // 3):
                    break
                if add_candidate(cand, reserve=True):
                    books.add(cand["source_id"])
        turn_cycle: list[str] = []
        for ln in active_lanes:
            weight = 3 if ln == "documental" else 2
            turn_cycle.extend([ln] * weight)

        stalled = 0
        idx = 0
        while len(selected) < pool_limit and stalled < len(turn_cycle):
            ln = turn_cycle[idx % len(turn_cycle)]
            idx += 1
            items = lane_candidates[ln]
            picked = False
            while cursors[ln] < len(items):
                cand = items[cursors[ln]]
                cursors[ln] += 1
                if add_candidate(cand):
                    picked = True
                    break
            stalled = 0 if picked else stalled + 1
        return selected

    def _final_safety_check(
        self,
        candidates: list[dict[str, Any]],
        *,
        allowed_collections: frozenset[str],
        case_id: str | None,
        input_sha: str | None,
    ) -> list[dict[str, Any]]:
        safe: list[dict[str, Any]] = []
        for c in candidates:
            if c.get("collection_id") not in allowed_collections:
                raise ValueError("Fuga de alcance detectada en UnifiedRetriever.")
            if c.get("case_id") not in (None, case_id):
                raise ValueError("Fuga de expediente privado detectada en UnifiedRetriever.")
            if input_sha and c.get("sha256") == input_sha:
                continue
            if not (c.get("quote") or "").strip():
                continue
            safe.append(c)
        return safe


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Prueba de consulta sobre UnifiedRetriever.")
    parser.add_argument("query", help="Consulta PQRS o pregunta a recuperar.")
    parser.add_argument("--corpus-dir", type=Path, default=Path(r"D:\fiaga_corpus"))
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--lanes", default=None, help="Opcional: documental,tabular,normative")
    parser.add_argument("--ai", action="store_true", help="Activa planificador y reranker OpenAI.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    planner = reranker = None
    if args.ai:
        from .config import Settings

        settings = Settings.load()
        if settings.api_key:
            planner = OpenAIQueryPlanner(
                settings.api_key,
                settings.resolved_fast_model,
                service_tier=settings.general_service_tier,
                reasoning_effort=settings.auxiliary_reasoning_effort,
            )
            reranker = OpenAIReranker(
                settings.api_key,
                settings.resolved_fast_model,
                service_tier=settings.general_service_tier,
                reasoning_effort=settings.auxiliary_reasoning_effort,
            )
    lanes = tuple(x.strip() for x in args.lanes.split(",") if x.strip()) if args.lanes else None
    with UnifiedRetriever(args.corpus_dir, planner=planner, reranker=reranker) as retriever:
        res = retriever.retrieve(
            args.query,
            limit=args.limit,
            lanes=lanes,
            use_ai_planner=bool(planner),
            use_ai_reranker=bool(reranker),
        )
    summary = {
        "diagnostics": res.diagnostics,
        "plan": {
            "lanes": list(res.plan.lanes),
            "exact_entities": [list(p) for p in res.plan.exact_entities],
            "lexical_queries": list(res.plan.lexical_queries),
            "tabular_queries": list(res.plan.tabular_queries),
            "normative_queries": list(res.plan.normative_queries),
        },
        "top_candidates": [
            {
                "channel": c["retrieval_channel"],
                "score": c["retrieval_score"],
                "title": c["title"],
                "collection": c["collection_id"],
                "page": c["page"],
                "lines": f"{c['line_start']}-{c['line_end']}",
                "chunk_id": c["chunk_id"],
                "dossiers": (c.get("retrieval_metadata") or {}).get("dossiers", []),
                "snippet": c["quote"][:220].replace("\n", " "),
            }
            for c in res.candidates
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
