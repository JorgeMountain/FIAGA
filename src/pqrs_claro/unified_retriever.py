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
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from openai import OpenAI, OpenAIError
from pydantic import Field

from .corpus_entities import extract_entities_and_dossiers, fold_ascii
from .corpus_master import open_corpus_master
from .corpus_tabular import open_tabular_store
from .corpus_text import open_corpus_text
from .field_routing import route, suggested_rows
from .models import StrictModel
from .retrieval_local import DossierQuery, synonym_query
from .source_scope import _STOPWORDS as SCOPE_STOPWORDS
from .unified_vector_candidates import augment_candidates

UNIFIED_RETRIEVER_VERSION = "unified_v3.2"

_EXTRA_STOPWORDS = frozenset(
    {
        "cual",
        "cuales",
        "cuando",
        "donde",
        "como",
        "quien",
        "quienes",
        "porque",
        "sobre",
        "entre",
        "hacia",
        "desde",
        "hasta",
        "para",
        "segun",
        "mediante",
        "respecto",
        "derecho",
        "peticion",
        "solicita",
        "requiere",
        "adjunta",
        "anexo",
        "copia",
        "copias",
        "documento",
        "documentos",
        "archivo",
        "archivos",
        "facultad",
        "ingenieria",
        "universidad",
        "antioquia",
        "udea",
    }
)
_ALL_STOPWORDS = SCOPE_STOPWORDS | _EXTRA_STOPWORDS

_RE_TOKENS = re.compile(r"[a-z0-9]+")
_RE_NORMATIVE_INTENT = re.compile(
    r"\b(?:acuerdo|estatuto|reglamento|ley|decreto|articulo|norma|normativa|"
    r"resolucion\s+rectoral|vigente|vigencia|derogad|competencia|manual\s+de|"
    r"politica\s+institucional|circular|regimen|obligacion\s+legal|marco\s+juridico)\b",
    re.I,
)
_RE_TABULAR_INTENT = re.compile(
    r"\b(?:matriz|matrices|cuantos|cuantas|total|totales|valor|valores|monto|montos|"
    r"presupuesto|listado|consolidado|relacion|indicador|indicadores|viatico|viaticos|"
    r"tabla|excel|hoja|contratista|contratistas|pedido|pedidos|pagos|desembolsos|"
    r"45\d{8}|80\d{8}|ascon|buppe)\b",
    re.I,
)
_RE_YEAR_TOKEN = re.compile(r"\b((?:19[89]\d|20[0-3]\d))\b")
_RE_ARTICLE_REF = re.compile(
    r"\b(?:art[ií]culos?|arts?\.?)\s*(?:del?\s+)?(?:n[°ºo.]*\s*)?"
    r"(\d+(?:\s*(?:bis|ter))?|primero|segundo|tercero|cuarto|quinto|"
    r"sexto|s[eé]ptimo|octavo|noveno|d[eé]cimo)\b",
    re.I,
)
_RE_ARTICLE_NEXT = re.compile(
    r"\s*(,|;|y|e|al?|hasta(?:\s+el)?|[-–])\s*(\d{1,4}(?:\s*(?:bis|ter))?)\b", re.I
)
_ORDINAL_TO_NUM = {
    "primero": "1",
    "segundo": "2",
    "tercero": "3",
    "cuarto": "4",
    "quinto": "5",
    "sexto": "6",
    "septimo": "7",
    "octavo": "8",
    "noveno": "9",
    "decimo": "10",
}
_RE_AS_FULL = re.compile(
    r"\bacuerdo\s+superior\s+(?:n[°ºo.]*\s*)?(\d+)(?:\s+de\s+(\d{4}))?\b", re.I
)
_RE_RR_FULL = re.compile(
    r"\bresoluci[oó]n\s+rectoral\s+(?:n[°ºo.]*\s*)?(\d+)(?:\s+de\s+(\d{4}))?\b", re.I
)
_RE_CF_FULL = re.compile(
    r"\bacuerdo\s+(?:de\s+)?consejo\s+de\s+facultad\s+(?:n[°ºo.]*\s*)?(\d+)(?:\s+de\s+(\d{4}))?\b",
    re.I,
)
_RE_LEY_FULL = re.compile(r"\bley\s+(?:n[°ºo.]*\s*)?(\d+)(?:\s+de\s+(\d{4}))?\b", re.I)


def _extract_norm_title_refs(texts: Iterable[str]) -> list[tuple[str, str, str | None]]:
    """Extrae pares (kind, number, year) de normas nombradas en la consulta."""
    refs: list[tuple[str, str, str | None]] = []
    seen: set[tuple[str, str]] = set()
    for text in texts:
        for kind, pat in (
            ("acuerdo_superior", _RE_AS_FULL),
            ("resolucion_rectoral", _RE_RR_FULL),
            ("acuerdo_facultad", _RE_CF_FULL),
            ("ley", _RE_LEY_FULL),
        ):
            for m in pat.finditer(text or ""):
                num, yr = m.group(1), m.group(2)
                if (kind, num) not in seen:
                    seen.add((kind, num))
                    refs.append((kind, num, yr))
    return refs


def _extract_requested_articles(texts: Iterable[str], *, lists: bool = False) -> set[str]:
    found: set[str] = set()
    for text in texts:
        for m in _RE_ARTICLE_REF.finditer(text or ""):
            raw = fold_ascii(m.group(1)).lower().strip()
            norm = _ORDINAL_TO_NUM.get(raw, raw)
            if norm:
                found.add(norm)
            if not lists:
                continue
            position = m.end()
            while len(found) < 24 and (item := _RE_ARTICLE_NEXT.match(text, position)):
                sep, number = item.group(1).lower(), item.group(2).lower()
                if sep not in {",", ";", "y", "e"} and norm.isdigit() and number.isdigit():
                    if len(norm) > 4:
                        break
                    start, stop = int(norm), int(number)
                    if not start < stop < start + 24:
                        break
                    found.update(str(i) for i in range(start + 1, stop))
                found.add(number)
                norm, position = number, item.end()
    return found


def _articles_by_norm(text: str) -> dict[tuple[str, str, str | None], set[str]]:
    """Distingue «1 a 4 del Acuerdo ... y 1 de la Ley ...» de dos listas idénticas."""
    groups: dict[tuple[str, str, str | None], set[str]] = defaultdict(set)
    matches = list(_RE_ARTICLE_REF.finditer(text))
    named = _extract_norm_title_refs([text])
    for i, match in enumerate(matches):
        stop = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        part = text[match.start() : stop]
        refs = _extract_norm_title_refs([part])
        if not refs or re.search(r"\by\s+(?:la\s+ley|el\s+acuerdo)\b", part, re.I):
            prefix = text[matches[i - 1].end() if i else 0 : match.start()]
            refs = _extract_norm_title_refs([prefix])[-1:] or refs
        if not refs and len(named) == 1:
            refs = named
        if refs:
            groups[refs[0]].update(_extract_requested_articles([part], lists=True))
    return groups


def _expand_norm_abbreviations(texts: Iterable[str]) -> list[str]:
    extra: list[str] = []
    for text in texts:
        for m in _RE_AS_FULL.finditer(text or ""):
            num, yr = m.group(1), m.group(2)
            extra.append(f"AS {num} {yr}" if yr else f"AS {num}")
        for m in _RE_RR_FULL.finditer(text or ""):
            num, yr = m.group(1), m.group(2)
            extra.append(f"RR {num} {yr}" if yr else f"RR {num}")
    return list(dict.fromkeys(extra))


_DOSSIER_ROLE_PRIORITY: dict[str, int] = {
    "minuta": 100,
    "acta_inicio": 92,
    "prorroga": 90,
    "adicion_otrosi": 88,
    "liquidacion": 86,
    "estudio_previo": 80,
    "crp_cdp": 76,
    "poliza": 72,
    "resolucion": 70,
    "norma": 70,
    "matriz_control": 68,
    "oficio_comunicacion": 65,
    "peticion_pqrs": 64,
    "informe": 60,
    "acta": 58,
    "factura_pago": 50,
    "soporte": 30,
}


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


@dataclass(frozen=True)
class QueryPlan:
    raw_query: str
    exact_entities: tuple[tuple[str, str], ...]
    lanes: tuple[str, ...]
    lexical_queries: tuple[str, ...]
    tabular_queries: tuple[str, ...]
    normative_queries: tuple[str, ...]
    year_hints: tuple[int, ...]
    planner_used: str = "deterministic"


@dataclass
class RetrievalResult:
    candidates: list[dict[str, Any]]
    plan: QueryPlan
    diagnostics: dict[str, Any] = field(default_factory=dict)


def extract_query_tokens(text: str) -> list[str]:
    folded = fold_ascii(text or "").lower()
    out: list[str] = []
    seen: set[str] = set()
    for tok in _RE_TOKENS.findall(folded):
        if tok in _ALL_STOPWORDS:
            continue
        if len(tok) <= 1 and not tok.isdigit():
            continue
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def sanitize_fts_query(raw_text: str, *, operator: str = "OR", max_terms: int = 10) -> str:
    """Construye una expresión FTS5 segura, inmune a signos de puntuación o sintaxis rota."""
    tokens = extract_query_tokens(raw_text)[:max_terms]
    if not tokens:
        fallback = [t for t in _RE_TOKENS.findall(fold_ascii(raw_text or "").lower()) if len(t) > 1]
        tokens = fallback[:max_terms]
    if not tokens:
        return ""
    safe_terms = [f'"{tok}"' for tok in tokens]
    return f" {operator} ".join(safe_terms)


_GENERIC_TABLE_TERMS = frozenset(
    "entregue indique adjunte cuales tienen listado completo tabla columnas numero "
    "contrato contratos convenio convenios bloque bloques periodo valor total mayor "
    "menor entidad fecha fueron durante dentro no si estan cada personas".split()
)


def documentary_expression(raw, op, *, matrix):
    """Preserva la búsqueda conjunta y los códigos. Acota la expansión de listados."""
    if matrix and op == "OR":
        terms = extract_query_tokens(raw)
        focused = [t for t in terms if t not in _GENERIC_TABLE_TERMS]
        if len(terms) >= 4 and sum(len(t) >= 4 for t in focused) >= 2:
            raw = " ".join(focused)
    return sanitize_fts_query(raw, operator=op)


def build_deterministic_plan(
    query_text: str,
    *,
    forced_lanes: tuple[str, ...] | None = None,
    use_synonyms: bool = True,
    dynamic_caps: bool = True,
) -> QueryPlan:
    """Planificador determinístico rápido basado en entidades exactas y señales de dominio."""
    folded = fold_ascii(query_text or "")
    entities, _dossiers = extract_entities_and_dossiers(
        logical_path="",
        filename="",
        title=query_text,
        evidence_source="query",
    )
    exact_entities = tuple((e.entity_type, e.value_norm) for e in entities)
    years = tuple(sorted({int(m.group(1)) for m in _RE_YEAR_TOKEN.finditer(folded)}))

    if forced_lanes:
        lanes = tuple(forced_lanes)
    else:
        has_tabular = bool(
            _RE_TABULAR_INTENT.search(folded)
            or route(query_text).matrix
            or any(et in {"order_no", "project_code", "contract_no"} for et, _ in exact_entities)
        )
        from .article_context import academic_topics
        from .norm_topics import topics
        has_normative = bool(
            _RE_NORMATIVE_INTENT.search(folded)
            or (dynamic_caps and academic_topics(folded))
            or (dynamic_caps and topics(query_text))
            or (dynamic_caps and _RE_ARTICLE_REF.search(query_text))
            or any(et in {"agreement_no", "law_no", "resolution_no"} for et, _ in exact_entities)
        )
        has_contract_id = any(
            et in {"order_no", "project_code", "contract_no"} for et, _ in exact_entities
        )
        lane_list: list[str] = []
        # Cuando la pregunta es claramente normativa (sin código contractual/SAP),
        # prioriza el carril estructurado `norm_v2` al frente de la fusión.
        if has_normative and not has_contract_id:
            lane_list.append("normative")
        lane_list.append("documental")
        if has_tabular:
            lane_list.append("tabular")
        if has_normative and "normative" not in lane_list:
            lane_list.append("normative")
        lanes = tuple(lane_list)

    tokens = extract_query_tokens(query_text)
    lex_queries: list[str] = []
    # Alta precisión (AND con los tokens más discriminativos) + alta cobertura (OR).
    rare_tokens = sorted(tokens, key=lambda t: (-int(any(c.isdigit() for c in t)), -len(t)))
    if len(rare_tokens) >= 2:
        lex_queries.append(" ".join(rare_tokens[:4]))
    if tokens:
        lex_queries.append(" ".join(tokens[:10]))
    if exact_entities:
        lex_queries.append(" ".join(val for _et, val in exact_entities[:6]))
    synonyms = synonym_query(query_text) if use_synonyms else ""
    if synonyms:
        lex_queries.append(synonyms)
    lex_unique = tuple(dict.fromkeys(q.strip() for q in lex_queries if q.strip()))

    tab_queries: list[str] = []
    if "tabular" in lanes:
        if exact_entities:
            tab_queries.append(" ".join(val for _et, val in exact_entities[:6]))
        if rare_tokens:
            tab_queries.append(" ".join(rare_tokens[:6]))

    norm_queries: list[str] = []
    if "normative" in lanes:
        if rare_tokens:
            norm_queries.append(" ".join(rare_tokens[:6]))
        if tokens:
            norm_queries.append(" ".join(tokens[:10]))
        if synonyms:
            norm_queries.append(synonyms)

    return QueryPlan(
        raw_query=query_text,
        exact_entities=exact_entities,
        lanes=lanes,
        lexical_queries=lex_unique,
        tabular_queries=tuple(dict.fromkeys(q for q in tab_queries if q)),
        normative_queries=tuple(dict.fromkeys(q for q in norm_queries if q)),
        year_hints=years,
        planner_used="deterministic",
    )


class OpenAIQueryPlanner:
    """Expande consultas PQRS con sinónimos institucionales/jurídicos usando OpenAI."""

    def __init__(self, api_key: str, model: str, *, timeout: float = 20.0) -> None:
        self.model = model
        self.client = OpenAI(api_key=api_key, timeout=timeout, max_retries=1)

    def close(self) -> None:
        close_fn = getattr(self.client, "close", None)
        if callable(close_fn):
            close_fn()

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
        try:
            response = self.client.responses.parse(
                model=self.model,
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

    def __init__(self, api_key: str, model: str, *, timeout: float = 25.0) -> None:
        self.model = model
        self.client = OpenAI(api_key=api_key, timeout=timeout, max_retries=1)

    def close(self) -> None:
        close_fn = getattr(self.client, "close", None)
        if callable(close_fn):
            close_fn()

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
        try:
            response = self.client.responses.parse(
                model=self.model,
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


def _normalize_norm_category(raw_category: str | None, title: str, logical_path: str = "") -> str:
    """Traduce `norm_documents.categoria` a la categoría normativa esperada por FIAGA."""
    raw = (raw_category or "").strip().lower()
    if raw in {"national_norm", "norma_nacional"}:
        return "national_norm"
    if raw in {"institutional_norm", "norma_institucional"}:
        return "institutional_norm"
    return _map_doc_to_fiaga_category("normative", "norm", title, logical_path)


def _map_doc_to_fiaga_category(lane: str, doc_family: str, title: str, logical_path: str) -> str:
    if lane == "normative" or doc_family == "norm":
        probe = f"{title} {logical_path}"
        if re.search(r"\b(?:ley|decreto|constituci[oó]n)\b", probe, re.I):
            return "national_norm"
        return "institutional_norm"
    if doc_family in {"letter_pqrs", "ticket_article", "historical_reply"}:
        return "historical_response"
    return "historical_attachment"


def _channel_code(lane: str, doc_family: str, has_case_id: bool) -> str:
    if has_case_id:
        return "E_v2"
    if lane == "normative":
        return "N_v2"
    if lane == "tabular":
        return "T_v2"
    if doc_family == "act":
        return "D_v2"
    if doc_family == "resolution":
        return "P_v2"
    return "H_v2"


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
            stamps.append((path, st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns,
                           st.st_size, tuple(headers), tuple(journals)))
    except OSError:
        return None
    return tuple(stamps)


class UnifiedRetriever:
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

        authorized = {doc: entry for doc, entry in authorized.items()
                      if in_scope(master_conn, entry, input_sha)}
        if authorized:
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
        plan = (
            self.planner.plan(query, base_plan)
            if (use_ai_planner and self.planner is not None)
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
                        master_conn, query, lane_candidates["normative"],
                        allowed_cols, case_id, input_sha,
                    )
                    lane_candidates["normative"].extend(extra)
                    if not dossier and not _extract_requested_articles([query], lists=True):
                        from .norm_topics import topic_passages

                        topical = topic_passages(
                            self, master_conn, query, allowed_cols, case_id, input_sha, reference_date
                        )
                        lane_candidates["documental"][:0] = topical
                lane_timings["normative_ms"] = round((time.perf_counter() - tl0) * 1000, 2)

            if "tabular" in plan.lanes and self.tabular_db.is_file():
                tl0 = time.perf_counter()
                lane_candidates["tabular"] = self._search_tabular(
                    master_conn,
                    plan,
                    dossier=dossier,
                    allowed_collections=allowed_cols,
                    case_id=case_id,
                    input_sha=input_sha,
                )
                lane_timings["tabular_ms"] = round((time.perf_counter() - tl0) * 1000, 2)

            from .field_routing import prioritize_supports

            prioritize_supports(plan.raw_query, lane_candidates.get("documental", []))
            fused = self._fuse_and_cap_lanes(
                lane_candidates,
                plan=plan,
                pool_limit=max(limit, 30),
                max_per_doc=max_per_doc,
                result_limit=limit,
            )

            vector_start = time.perf_counter()
            fused, vector_diagnostics = augment_candidates(
                self,
                master_conn,
                query,
                fused,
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
            lane_timings["vector_ms"] = round((time.perf_counter() - vector_start) * 1000, 2)
            from .article_context import complete_articles
            from .financial_access import prioritize_details

            fused = prioritize_details(fused)
            if dossier:
                from .act_evidence import qualify

                qualify(self.text_db, plan.raw_query, dossier, fused)
            if self.dynamic_caps:
                fused = complete_articles(self.text_db, fused, max_per_doc)
            t_rerank0 = time.perf_counter()
            ai_reranked = False
            if use_ai_reranker and self.reranker is not None and len(fused) > 1:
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
        if cached is not None and _stable_files(self.master_db, self.text_db) == stamp:
            return cached
        # No mantener el bloqueo durante una lectura. Otra consulta puede avanzar.
        hits = tuple(db.execute(sql, args).fetchall())
        if _stable_files(self.master_db, self.text_db) == stamp:
            with self._fts_lock:
                self._fts_hits[key] = hits
                if len(self._fts_hits) > 64:
                    self._fts_hits.popitem(last=False)
        return hits

    def _search_documental(
        self,
        master_conn: sqlite3.Connection,
        plan: QueryPlan,
        *,
        dossier: DossierQuery | None,
        allowed_collections: frozenset[str],
        case_id: str | None,
        input_sha: str | None,
        reference_date: str | None = None,
    ) -> list[dict[str, Any]]:
        """Búsqueda en 2 etapas: Entidades/Dossiers + docs_fts -> blocks_fts + páginas literales."""
        stamp = _stable_files(self.master_db, self.text_db)
        context = (
            allowed_collections, case_id, input_sha, reference_date,
            hashlib.sha256(repr(plan).encode()).digest(),
        )
        text_conn = open_corpus_text(self.text_db, readonly=True)
        try:
            doc_scores: Counter[str] = Counter()
            matched_dossier_ids: set[str] = set()

            # Adjunta `corpus_master.sqlite` en solo lectura para filtrar permisos y PII
            # ANTES de aplicar los límites FTS5 (`LIMIT 30` / `LIMIT 35`, hallazgo #17).
            col_list = sorted(allowed_collections)
            col_ph = ",".join("?" for _ in col_list)
            master_uri = f"file:{self.master_db.resolve().as_posix()}?mode=ro"
            text_conn.execute("ATTACH DATABASE ? AS master", (master_uri,))
            auth_params: list[Any] = [*col_list]
            private_case_clause = ""
            if case_id is not None:
                private_case_clause = " OR (md.case_id IS NOT NULL AND md.case_id = ?)"
                auth_params.append(case_id)
            sha_clause = ""
            if input_sha:
                sha_clause = " AND md.sha256 != ?"
                auth_params.append(input_sha)

            # Con una sola colección SQLite puede elegir el índice (colección, activa)
            # y recorrer miles de ubicaciones por cada fragmento de FTS. Buscar por
            # documento acota el trabajo a sus alias y mantiene todos los permisos.
            location_index = ""
            if text_conn.execute(
                "SELECT 1 FROM master.sqlite_master WHERE type='index' "
                "AND tbl_name='document_locations' AND name='idx_locations_doc_id'"
            ).fetchone():
                location_index = "INDEXED BY idx_locations_doc_id "

            def _auth_exists(doc_col: str) -> str:
                return (
                    f"EXISTS (SELECT 1 FROM master.documents md "
                    f"JOIN master.document_locations ml {location_index}"
                    f"  ON ml.doc_id = md.doc_id AND ml.is_active = 1 "
                    f"WHERE md.doc_id = {doc_col} "
                    f"  AND ml.collection_id IN ({col_ph}) "
                    f"  AND md.sensitivity != 'restricted_pii' "
                    f"  AND ml.sensitivity_override != 'restricted_pii' "
                    f"  AND md.is_latest = 1 "
                    f"  AND COALESCE(md.catalog_validity, 'unknown') != 'superseded' "
                    f"  AND (md.sensitivity != 'case_private'{private_case_clause})"
                    f"{sha_clause})"
                )

            # Etapa 1A: Lookup determinístico por entidades exactas y dossiers (< 5 ms).
            for etype, norm_val in plan.exact_entities:
                for r in text_conn.execute(
                    f"""
                    SELECT e.doc_id FROM master.document_entities e
                    WHERE e.entity_type = ? AND e.entity_value_norm = ?
                      AND {_auth_exists("e.doc_id")}
                    LIMIT 80
                    """,
                    [etype, norm_val, *auth_params],
                ):
                    doc_scores[r["doc_id"]] += 12.0

                for dr in text_conn.execute(
                    f"""
                    SELECT d.dossier_id, dd.doc_id, dd.role_in_dossier
                    FROM master.dossiers d
                    JOIN master.document_dossiers dd ON dd.dossier_id = d.dossier_id
                    WHERE d.dossier_key = ?
                      AND {_auth_exists("dd.doc_id")}
                    LIMIT 120
                    """,
                    [norm_val, *auth_params],
                ):
                    matched_dossier_ids.add(dr["dossier_id"])
                    role_w = _DOSSIER_ROLE_PRIORITY.get(dr["role_in_dossier"], 30) / 10.0
                    doc_scores[dr["doc_id"]] += 10.0 + role_w

            # Etapa 1B: Búsqueda FTS5 a nivel documento (`docs_fts`), pre-filtrada por permisos.
            # rank usa los mismos pesos BM25. FTS5 ordena internamente y aplica los
            # permisos antes de LIMIT sin resolver cada ubicación del conjunto completo.
            docs_auth_sql = _auth_exists("docs_fts.doc_id")
            matrix = "tabular" in plan.lanes and not dossier and route(plan.raw_query).matrix
            for q_idx, raw_q in enumerate(plan.lexical_queries):
                for op, boost in (("AND", 2.0), ("OR", 1.0)):
                    fts_expr = documentary_expression(raw_q, op, matrix=matrix)
                    if not fts_expr:
                        continue
                    try:
                        rows = text_conn.execute(
                            f"""
                            SELECT doc_id,
                                   rank AS score
                            FROM docs_fts
                            WHERE docs_fts MATCH ?
                              AND {docs_auth_sql}
                            AND rank MATCH 'bm25(0.0, 4.0, 2.0, 3.5, 3.5, 1.5, 2.5)'
                            ORDER BY rank
                            LIMIT 30
                            """,
                            [fts_expr, *auth_params],
                        ).fetchall()
                    except sqlite3.OperationalError:
                        continue
                    for rank, row in enumerate(rows, 1):
                        doc_scores[row["doc_id"]] += (boost * (1.0 / (15.0 + rank))) * (
                            1.15 if q_idx == 0 else 1.0
                        )

            # Expande hermanos clave de los dossiers de los mejores documentos encontrados.
            top_stage1 = [did for did, _ in doc_scores.most_common(20)]
            if top_stage1 and not dossier:
                ph = ",".join("?" for _ in top_stage1)
                for r in master_conn.execute(
                    f"SELECT DISTINCT dossier_id FROM document_dossiers WHERE doc_id IN ({ph})",
                    top_stage1,
                ):
                    matched_dossier_ids.add(r["dossier_id"])

            sibling_docs: set[str] = set()
            related: list[str] = []
            if dossier and matched_dossier_ids:
                # Solo expandir claves aportadas por la pregunta. El contexto de un
                # proyecto grande puede incluir pedidos de varios contratistas.
                keys = sorted({v for values in dossier.ids.values() for v in values})[:24]
                ph = ",".join("?" for _ in keys)
                members = text_conn.execute(
                    f"""
                    SELECT DISTINCT doc.doc_id, doc.title, doc.doc_date, dd.role_in_dossier,
                           ml.original_filename, ml.logical_path
                    FROM master.dossiers d
                    CROSS JOIN master.document_dossiers dd ON dd.dossier_id = d.dossier_id
                    CROSS JOIN master.documents doc ON doc.doc_id = dd.doc_id
                    CROSS JOIN master.document_locations ml {location_index}
                      ON ml.doc_id = doc.doc_id
                    WHERE d.dossier_key IN ({ph})
                      AND doc.lane = 'documental'
                      AND doc.extract_status IN ('ready', 'partial')
                      AND ml.is_active = 1 AND ml.sensitivity_override != 'restricted_pii'
                      AND ml.collection_id IN ({col_ph})
                      AND {_auth_exists("doc.doc_id")}
                    ORDER BY doc.doc_date DESC, doc.doc_id
                    LIMIT 400
                    """,
                    [*keys, *col_list, *auth_params],
                )
                details = {}
                for row in members:
                    match = dossier.inspect(dict(row), fallback_role=row["role_in_dossier"])
                    if match and match["contract_match"] != "unverified":
                        details[row["doc_id"]] = match
                related = dossier.diversify(details)[:8]
                for did in related:
                    doc_scores[did] += 3.0
            elif matched_dossier_ids:
                d_list = sorted(matched_dossier_ids)[:12]
                ph = ",".join("?" for _ in d_list)
                per_dos: dict[str, list[tuple[int, str]]] = defaultdict(list)
                # Empezar por los 12 dossiers. El plan inverso evaluaba el permiso
                # de cada documento del corpus. Conservar el orden del índice previo
                # (carril, estado, fila) para los empates antes de most_common().
                for r in text_conn.execute(
                    f"""
                    SELECT dd.dossier_id, dd.doc_id, dd.role_in_dossier
                    FROM master.document_dossiers dd
                    CROSS JOIN master.documents doc ON doc.doc_id = dd.doc_id
                    WHERE dd.dossier_id IN ({ph})
                      AND doc.lane IN ('documental', 'normative')
                      AND doc.extract_status IN ('ready', 'partial')
                      AND {_auth_exists("doc.doc_id")}
                    ORDER BY doc.lane, doc.extract_status, doc.rowid,
                             dd.dossier_id, dd.role_in_dossier
                    """,
                    [*d_list, *auth_params],
                ):
                    prio = _DOSSIER_ROLE_PRIORITY.get(r["role_in_dossier"], 30)
                    per_dos[r["dossier_id"]].append((prio, r["doc_id"]))
                for _dos_id, members in per_dos.items():
                    members.sort(key=lambda x: (-x[0], x[1]))
                    for prio, did in members[:4]:
                        sibling_docs.add(did)
                        doc_scores[did] += 1.5 + (prio / 50.0)

            # Etapa 2: Búsqueda FTS5 a nivel bloque (`blocks_fts`), scoped + global.
            block_scores: Counter[str] = Counter()
            block_to_doc: dict[str, str] = {}
            links = {}
            if dossier:
                from .wave3_dossiers import find_related

                links = find_related(master_conn, text_conn, dossier, col_list, input_sha)
                for did, link in links.items():
                    bid = link["block"]
                    block_to_doc[bid] = did
                    block_scores[bid] += 0.4
                    doc_scores[did] += 3.0
                related = list(dict.fromkeys([*links, *related]))
            stage1_winners = [did for did, _ in doc_scores.most_common(40)]
            if related:
                stage1_winners = list(dict.fromkeys(related + stage1_winners))[:40]

            for raw_q in plan.lexical_queries[:4]:
                for op, boost in (("AND", 2.2), ("OR", 1.0)):
                    fts_expr = documentary_expression(raw_q, op, matrix=matrix)
                    if not fts_expr:
                        continue
                    # 2A: Scoped a documentos ganadores de Etapa 1 (alta precisión en dossiers).
                    if stage1_winners:
                        ph = ",".join("?" for _ in stage1_winners)
                        try:
                            scoped_rows = self._ranked_ids(
                                text_conn, stamp, context,
                                f"""
                                SELECT block_id, doc_id
                                FROM blocks_fts
                                WHERE blocks_fts MATCH ? AND doc_id IN ({ph})
                                AND rank MATCH 'bm25(0.0, 0.0, 0.0, 2.5, 1.0)'
                                ORDER BY rank
                                LIMIT 45
                                """,
                                [fts_expr, *stage1_winners],
                            )
                        except sqlite3.OperationalError:
                            scoped_rows = []
                        for rank, row in enumerate(scoped_rows, 1):
                            bid = row["block_id"]
                            block_to_doc[bid] = row["doc_id"]
                            block_scores[bid] += (boost * 2.0) / (15.0 + rank)

                    # 2B: Búsqueda global en `blocks_fts` pre-filtrada por permisos.
                    blocks_auth_sql = _auth_exists("blocks_fts.doc_id")
                    try:
                        global_rows = self._ranked_ids(
                            text_conn, stamp, context,
                            f"""
                            SELECT block_id, doc_id
                            FROM blocks_fts
                            WHERE blocks_fts MATCH ?
                              AND {blocks_auth_sql}
                            AND rank MATCH 'bm25(0.0, 0.0, 0.0, 2.5, 1.0)'
                            ORDER BY rank
                            LIMIT 35
                            """,
                            [fts_expr, *auth_params],
                        )
                    except sqlite3.OperationalError:
                        global_rows = []
                    for rank, row in enumerate(global_rows, 1):
                        bid = row["block_id"]
                        block_to_doc[bid] = row["doc_id"]
                        block_scores[bid] += boost / (20.0 + rank)

            # Si documentos de un dossier exacto no tuvieron hit de bloque, agrega su primer bloque.
            docs_with_blocks = set(block_to_doc.values())
            missing_key_docs = [
                did
                for did in (stage1_winners[:15] + sorted(sibling_docs))
                if did not in docs_with_blocks
            ]
            if missing_key_docs:
                ph = ",".join("?" for _ in missing_key_docs[:25])
                for row in text_conn.execute(
                    f"""
                    SELECT block_id, doc_id
                    FROM document_blocks
                    WHERE doc_id IN ({ph}) AND seq = 1
                    """,
                    missing_key_docs[:25],
                ):
                    bid, did = row["block_id"], row["doc_id"]
                    block_to_doc[bid] = did
                    block_scores[bid] += 0.04

            # Una petición documental también puede precisar contexto normativo.
            # Las disposiciones de referencia no acreditan la entrega del documento.
            from .article_context import academic_topics

            if (self.dynamic_caps and "normative" in plan.lanes
                    and not _extract_requested_articles([plan.raw_query])):
                for topic in academic_topics(fold_ascii(plan.raw_query).lower())[:2]:
                    for bid, did in text_conn.execute(
                        f"""
                        SELECT b.block_id,b.doc_id FROM blocks_fts b
                        CROSS JOIN master.documents md ON md.doc_id=b.doc_id
                        WHERE blocks_fts MATCH ? AND md.lane='normative'
                        AND md.case_id IS NULL AND {_auth_exists("b.doc_id")}
                        AND (b.heading LIKE 'Art_culo %' OR b.heading LIKE 'Art.%')
                        ORDER BY rank LIMIT 6
                        """, [f'"{topic}"', *auth_params],
                    ):
                        block_to_doc[bid] = did
                        block_scores[bid] += 5.5
            if not block_scores:
                return []

            # Combina puntuación de bloque + puntuación de documento/dossier Etapa 1.
            candidate_doc_ids = set(block_to_doc.values())
            auth_docs = self._authorize_doc_ids(
                master_conn,
                candidate_doc_ids,
                allowed_collections=allowed_collections,
                case_id=case_id,
                input_sha=input_sha,
            )
            if not auth_docs:
                return []

            ranked_blocks: list[tuple[float, str]] = []
            for bid, bscore in block_scores.items():
                did = block_to_doc[bid]
                meta = auth_docs.get(did)
                if meta is None:
                    continue
                # Si `normative` tiene su propio carril activo, prioriza aquí `documental`
                # sin descartar normas que no hayan sido compiladas en norm_v2.
                year_bonus = 0.08 if (meta.get("year") in plan.year_hints) else 0.0
                d_bonus = min(1.5, doc_scores.get(did, 0.0) * 0.06)
                ranked_blocks.append((bscore + d_bonus + year_bonus, bid))

            ranked_blocks.sort(key=lambda x: (-x[0], x[1]))
            score_map = {bid: sc for sc, bid in ranked_blocks}
            # Reservar un bloque por documento complementario antes del límite global.
            anchors: dict[str, str] = {}
            for _, bid in ranked_blocks:
                did = block_to_doc[bid]
                if did in related:
                    anchors.setdefault(did, bid)
            top_bids = list(dict.fromkeys([*anchors.values(), *score_map]))[:45]
            if not top_bids:
                return []

            for did, link in links.items():
                if did in auth_docs:
                    auth_docs[did]["dossier_link"] = link
            return self._materialize_blocks(
                text_conn, top_bids, auth_docs, score_map, dossier, case_id
            )
        finally:
            text_conn.close()

    def _literal_norm_blocks(self, master, query, structured, scope, case_id, input_sha):
        """Buscar encabezados en copias autorizadas que carecen de unidades estructuradas."""
        wanted = _articles_by_norm(query)
        if not wanted:
            return []
        # Si ya hay una unidad validada de la misma copia y número, conservarla.
        covered = {
            (c["source_id"], str(c["retrieval_metadata"].get("article_number")))
            for c in structured if c["retrieval_metadata"].get("explicit_article")
        }
        matches = {}
        for did, title, year in master.execute(
            """SELECT doc_id,title,year FROM documents WHERE lane='normative'
               AND case_id IS NULL AND sensitivity!='restricted_pii' AND is_latest=1
               AND extract_status IN ('ready','partial') ORDER BY doc_id"""
        ):
            title = re.sub(r"[_+./-]+", " ", title or "").strip()
            refs = _extract_norm_title_refs([title])
            if len(refs) != 1 or re.search(r"\b(modifica|adiciona|reglamenta)\w*", title, re.I):
                continue
            kind, number, edition = refs[0]
            years = set(re.findall(r"\b(?:19|20)\d{2}\b", title))
            if edition or year:
                years.add(str(edition or year))
            for key, articles in wanted.items():
                k, num, y = key
                if kind != k or number.lstrip("0") != num.lstrip("0") or (y and years != {y}):
                    continue
                for article in sorted(articles):
                    if (did, article) not in covered:
                        matches.setdefault(did, {})[article] = key
        if not matches:
            return []
        authorized = self._authorize_doc_ids(
            master, set(matches), allowed_collections=scope, case_id=case_id, input_sha=input_sha,
        )
        blocks = {}
        seen = set()
        with closing(open_corpus_text(self.text_db, readonly=True)) as text:
            for did in sorted(authorized):
                for bid, body in text.execute(
                    """SELECT block_id,clean_text FROM document_blocks
                       WHERE doc_id=? AND clean_text LIKE '%art%' ORDER BY seq""", (did,)
                ):
                    headings = _extract_requested_articles(
                        line for line in body.splitlines()
                        if re.match(r"^\s*art(?:[ií]culo\b|\.)", line, re.I)
                    )
                    for article in sorted(headings & matches[did].keys()):
                        key = matches[did][article], article
                        if key in seen or len(blocks) >= 24:
                            continue
                        blocks[bid] = article
                        seen.add(key)
            if not blocks:
                return []
            candidates = self._materialize_blocks(
                text, list(blocks), authorized, dict.fromkeys(blocks, 4.0), None, case_id,
            )
        self.protect_literal_articles(query, candidates)
        result = []
        for c in candidates:
            meta = c["retrieval_metadata"]
            if not meta.get("explicit_article"):
                continue
            numbers = _extract_requested_articles(
                line for line in c["quote"].splitlines()
                if re.match(r"^\s*art(?:[ií]culo\b|\.)", line, re.I)
            )
            matched = numbers & matches[c["source_id"]].keys()
            if not matched:
                continue
            meta["article_number"] = min(matched)
            meta["direct_norm_match"] = True
            result.append(c)
        return result

    @staticmethod
    def protect_literal_articles(query, candidates):
        """Protege artículos explícitos en PDF aunque la norma no tenga índice estructurado."""
        requested = _articles_by_norm(query)
        if not requested:
            return
        for candidate in candidates:
            info = candidate["retrieval_metadata"]
            if info.get("lane") != "normative" or info.get("unit_id"):
                continue
            title = re.sub(r"[_+./-]+", " ", candidate.get("title") or "").strip()
            refs = _extract_norm_title_refs([title])
            if len(refs) != 1 or re.search(r"\b(modifica|adiciona|reglamenta)\w*", title, re.I):
                continue
            kind, number, edition = refs[0]
            years = set(re.findall(r"\b(?:19|20)\d{2}\b", title))
            if edition or info.get("year"):
                years.add(str(edition or info["year"]))
            headings = _extract_requested_articles(
                line
                for line in candidate["quote"].splitlines()
                if re.match(r"^\s*art(?:[ií]culo\b|\.)", line, re.I)
            )
            for (asked_kind, asked_number, year), articles in requested.items():
                if (
                    kind == asked_kind
                    and number.lstrip("0") == asked_number.lstrip("0")
                    and (not year or years == {year})
                    and headings & articles
                ):
                    info["explicit_article"] = True
                    info["coverage_priority"] = True
                    break

    @staticmethod
    def _materialize_blocks(text_conn, top_bids, auth_docs, score_map, dossier, case_id):
        """Releer las líneas del original incluso si la pista solo procede del índice vectorial."""
        ph = ",".join("?" for _ in top_bids)
        rows = text_conn.execute(
            f"""
            SELECT b.block_id, b.doc_id, b.page_no, b.line_start, b.line_end,
                   b.heading, p.literal_text, p.method, p.needs_review
            FROM document_blocks b
            JOIN document_pages p
              ON p.doc_id = b.doc_id AND p.page_no = b.page_no
            WHERE b.block_id IN ({ph})
            """,
            top_bids,
        ).fetchall()

        candidates: list[dict[str, Any]] = []
        for row in rows:
            did = row["doc_id"]
            meta = auth_docs.get(did)
            if meta is None:
                continue
            lines = row["literal_text"].splitlines()
            l_start, l_end = int(row["line_start"]), int(row["line_end"])
            if not (1 <= l_start <= l_end <= len(lines)):
                continue
            literal_quote = "\n".join(lines[l_start - 1 : l_end])
            if not literal_quote.strip():
                continue
            evidence = {}
            if dossier and meta["lane"] == "documental":
                link = meta.get("dossier_link")
                if link and link["block"] != row["block_id"]:
                    link = None
                evidence = dossier.inspect(
                    meta,
                    literal_quote,
                    fallback_role=link["match"]["dossier_role"] if link else "",
                    date_context=row["literal_text"] if dossier.cutoff else "",
                )
                if link and evidence:
                    evidence["link_basis"] = "literal"
                    if link["match"]["contract_match"] == "linked":
                        evidence.update(
                            contract_match="linked",
                            link_source=link["match"]["link_source"],
                            link_reference=link["match"]["link_reference"],
                        )
                if (
                    evidence
                    and evidence["contract_match"] == "unverified"
                    and evidence["contract_refs"]
                    and set(dossier.ids) != {"project_code"}
                ):
                    # Un expediente sin vínculo con la clave consultada no acredita
                    # los hechos de otro contrato encontrado por similitud textual.
                    continue
            if evidence is None:
                continue
            other_case_antecedent = bool(meta.get("case_id") and meta["case_id"] != case_id)
            if other_case_antecedent:
                category = (
                    "historical_response"
                    if meta["doc_family"] in {"ticket_article", "correspondence", "oficio"}
                    else "historical_attachment"
                )
            else:
                category = _map_doc_to_fiaga_category(
                    meta["lane"], meta["doc_family"], meta["title"], meta["logical_path"]
                )
            ext = str(meta.get("ext") or "").lower()
            method_val = row["method"] if row["method"] in {"native", "ocr"} else "native"
            needs_rev = bool(row["needs_review"] or meta["needs_review"])
            block_score = float(score_map[row["block_id"]])
            block_score *= 0.88 if (method_val == "ocr" or needs_rev) else 1.12
            candidates.append(
                {
                    "id": did,
                    "source_id": did,
                    "document_id": did,
                    "version": 1,
                    "sha256": meta["sha256"],
                    "chunk_id": f"{did}:{row['page_no']}:{l_start}:{l_end}",
                    "title": meta["title"],
                    "filename": meta["original_filename"],
                    "category": category,
                    "collection_id": meta["collection_id"],
                    "case_id": None if other_case_antecedent else meta["case_id"],
                    "origin_case_id": meta["case_id"],
                    "validity": meta["catalog_validity"],
                    "review_status": "pending",
                    "is_latest": bool(meta["is_latest"]),
                    "extraction_status": meta["extract_status"],
                    "extraction_revision": meta["extractor_version"] or "corpus_text_v1.0",
                    "location_kind": "page" if ext == ".pdf" else "section",
                    "page": int(row["page_no"]),
                    "line_start": l_start,
                    "line_end": l_end,
                    "quote": literal_quote,
                    "method": method_val,
                    "needs_review": needs_rev,
                    "retrieval_channel": _channel_code(
                        meta["lane"], meta["doc_family"], bool(meta["case_id"])
                    ),
                    "retrieval_score": round(block_score, 5),
                    "retrieval_metadata": {
                        "lane": meta["lane"],
                        **evidence,
                        "doc_family": meta["doc_family"],
                        "logical_path": meta["logical_path"],
                        "heading": row["heading"],
                        "dossiers": meta.get("dossiers", []),
                        "year": meta.get("year"),
                        "origin_case_id": meta["case_id"],
                        "is_external_case_antecedent": other_case_antecedent,
                    },
                }
            )
        candidates.sort(key=lambda c: (-c["retrieval_score"], c["chunk_id"]))
        if dossier:
            # Un cruce indirecto solo resulta útil acompañado por la cita original.
            # Si la segunda comprobación descartó su soporte, se retira también el cruce.
            direct = {
                c["chunk_id"] for c in candidates
                if c["retrieval_metadata"].get("contract_match") == "exact"
            }
            candidates = [
                c for c in candidates
                if not c["retrieval_metadata"].get("link_source")
                or c["retrieval_metadata"]["link_source"] in direct
            ]
            # Prioriza un pasaje literal por tipo y contrato. Mantiene los demás
            # pasajes (incluidas versiones discrepantes) entre los candidatos.
            best = {}
            for cand in candidates:
                info = cand["retrieval_metadata"]
                if info.get("contract_match") in {"exact", "linked", "project_only"}:
                    best.setdefault(cand["source_id"], cand)
            order = dossier.diversify({did: c["retrieval_metadata"] for did, c in best.items()})[:8]
            picked = {best[did]["chunk_id"] for did in order}
            candidates = [best[did] for did in order] + [
                c for c in candidates if c["chunk_id"] not in picked
            ]
            proofs = {
                c["retrieval_metadata"]["link_source"] for c in candidates
                if c["retrieval_metadata"].get("link_source")
            }
            if proofs:
                candidates.sort(key=lambda c: c["chunk_id"] not in proofs)
                for c in candidates:
                    if c["chunk_id"] in proofs:
                        c["retrieval_metadata"]["coverage_priority"] = True
        return candidates

    def _search_normative(
        self,
        master_conn: sqlite3.Connection,
        plan: QueryPlan,
        *,
        allowed_collections: frozenset[str],
        case_id: str | None,
        input_sha: str | None,
    ) -> list[dict[str, Any]]:
        """Recupera artículos estructurados desde `normativa_estructurada.sqlite` (norm_v2)."""
        uri = f"file:{self.norm_db.resolve().as_posix()}?mode=ro"
        norm_conn = sqlite3.connect(uri, uri=True)
        norm_conn.row_factory = sqlite3.Row
        try:
            unit_scores: Counter[str] = Counter()
            doc_scores_norm: Counter[str] = Counter()
            base_queries = list(plan.normative_queries or plan.lexical_queries)[:4]
            requested_articles = _extract_requested_articles([plan.raw_query, *base_queries])
            if self.dynamic_caps:
                requested_articles.update(_extract_requested_articles([plan.raw_query], lists=True))
            abbrev_queries = _expand_norm_abbreviations([plan.raw_query, *base_queries])
            all_queries = [*base_queries, *abbrev_queries[:2]]

            for q_idx, raw_q in enumerate(all_queries):
                for op, boost in (("AND", 2.0), ("OR", 1.0)):
                    fts_expr = sanitize_fts_query(raw_q, operator=op)
                    if not fts_expr:
                        continue
                    try:
                        rows = norm_conn.execute(
                            """
                            SELECT unit_id, doc_id,
                                   bm25(norm_units_fts, 0.0, 0.0, 3.0, 2.5, 1.0, 0.8) AS score
                            FROM norm_units_fts
                            WHERE norm_units_fts MATCH ?
                            ORDER BY score
                            LIMIT 40
                            """,
                            (fts_expr,),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        continue
                    for rank, row in enumerate(rows, 1):
                        delta = (boost / (15.0 + rank)) * (1.15 if q_idx == 0 else 1.0)
                        unit_scores[row["unit_id"]] += delta
                        doc_scores_norm[row["doc_id"]] += delta

            # Busca coincidencias directas por título/archivo en `norm_documents` (cubre nombres
            # sin espacios o abreviados como "AcuerdoSuperior_253", "AS 1 DE 1994", "RR 44946")
            # para priorizar la norma pedida sobre otras normas que solo la citan de paso.
            title_refs = _extract_norm_title_refs([plan.raw_query, *base_queries])
            direct_norm_docs: set[str] = set()
            by_norm = _articles_by_norm(plan.raw_query) if self.dynamic_caps else {}
            exact_articles: dict[str, set[str]] = defaultdict(set)
            if title_refs:
                all_norm_docs = norm_conn.execute(
                    """
                    SELECT doc_id, titulo_original_bd, titulo_completo, numero_norma, anio
                    FROM norm_documents
                    WHERE is_latest = 1 AND catalog_validity != 'superseded'
                    """
                ).fetchall()
                for kind, num, yr in title_refs:
                    num_pat = re.compile(rf"(?<!\d)0*{re.escape(num)}(?!\d)")
                    mod_pat = re.compile(
                        rf"\b(?:modifica\w*|reglament\w*|adicion\w*)\b[^\n]{{0,45}}\b0*{re.escape(num)}\b"
                    )
                    for dr in all_norm_docs:
                        orig_title = dr["titulo_original_bd"] or ""
                        norm_title = re.sub(r"[_+\-./]+", " ", fold_ascii(orig_title).lower())
                        if not num_pat.search(norm_title) and str(dr["numero_norma"] or "") != num:
                            continue
                        if mod_pat.search(norm_title):
                            continue
                        kind_ok = False
                        if kind == "acuerdo_superior":
                            kind_ok = bool(
                                re.search(r"\b(?:acuerdo\s*superior|as|a\s*s)\b", norm_title)
                                or "acuerdosuperior" in norm_title
                            )
                        elif kind == "resolucion_rectoral":
                            kind_ok = bool(
                                re.search(r"\b(?:resolucion\s*rectoral|rr)\b", norm_title)
                            )
                        elif kind == "acuerdo_facultad":
                            kind_ok = "consejo de facultad" in norm_title or "acuerdo" in norm_title
                        elif kind == "ley":
                            kind_ok = bool(re.search(rf"\bley\s+0*{re.escape(num)}\b", norm_title))
                        if not kind_ok:
                            continue
                        yr_match = bool(yr and (yr in norm_title or str(dr["anio"] or "") == yr))
                        yr_bonus = 0.6 if yr_match else 0.0
                        doc_scores_norm[dr["doc_id"]] += 2.4 + yr_bonus
                        direct_norm_docs.add(dr["doc_id"])
                        if not yr or yr_match:
                            exact_articles[dr["doc_id"]].update(by_norm.get((kind, num, yr), ()))

            # Cuando la consulta pide explícitamente un número de artículo (p. ej. "artículo 1"),
            # inyecta las unidades exactas de ese artículo desde los documentos normativos top.
            if requested_articles and doc_scores_norm:
                top_norm_docs = [did for did, _ in doc_scores_norm.most_common(12)]
                for did in direct_norm_docs:
                    if did not in top_norm_docs:
                        top_norm_docs.append(did)
                d_ph = ",".join("?" for _ in top_norm_docs)
                a_list = sorted(requested_articles)
                a_ph = ",".join("?" for _ in a_list)
                for ar in norm_conn.execute(
                    f"""
                    SELECT unit_id, doc_id
                    FROM norm_units
                    WHERE doc_id IN ({d_ph})
                      AND LOWER(TRIM(article_number)) IN ({a_ph})
                    """,
                    [*top_norm_docs, *a_list],
                ):
                    uid, did = ar["unit_id"], ar["doc_id"]
                    base_d = doc_scores_norm[did]
                    boosted = base_d * (2.2 if did in direct_norm_docs else 1.5) + 0.50
                    if boosted > unit_scores[uid]:
                        unit_scores[uid] = boosted

            if not unit_scores:
                return []

            top_uids = [uid for uid, _ in unit_scores.most_common(120)]
            return self._materialize_units(
                norm_conn,
                master_conn,
                top_uids,
                unit_scores,
                direct_norm_docs=direct_norm_docs,
                requested_articles=requested_articles,
                exact_articles=exact_articles,
                allowed_collections=allowed_collections,
                case_id=case_id,
                input_sha=input_sha,
            )
        finally:
            norm_conn.close()

    def _materialize_units(
        self,
        norm_conn,
        master_conn,
        top_uids,
        unit_scores,
        *,
        direct_norm_docs,
        requested_articles,
        exact_articles,
        allowed_collections,
        case_id,
        input_sha,
    ):
        ph = ",".join("?" for _ in top_uids)

        # Recupera las unidades candidatas desde norm_v2 y revalida TODOS los permisos,
        # colección vigente, is_latest, vigencia y restricciones por expediente contra
        # `corpus_master.sqlite` (fuente viva de verdad sin requerir reconstruir norm_v2).
        sql = f"""
            SELECT u.unit_id, u.doc_id, u.article_number, u.article_status,
                   u.article_status_evidence, u.citation_label, u.breadcrumb,
                   u.any_segment_needs_review,
                   d.document_id, d.version, d.sha256,
                   CASE
                       WHEN d.titulo_completo IS NOT NULL
                        AND d.titulo_completo != ''
                        AND d.titulo_completo NOT LIKE '%None%'
                       THEN d.titulo_completo
                       ELSE d.titulo_original_bd
                   END AS title,
                   d.categoria AS category,
                   d.catalog_validity, d.is_latest, d.extraction_status,
                   d.extraction_revision, d.inferred_doc_status, d.norm_role,
                   d.effective_period_start, d.effective_period_end
            FROM norm_units u
            JOIN norm_documents d ON d.doc_id = u.doc_id
            WHERE u.unit_id IN ({ph})
              AND d.is_latest = 1
              AND COALESCE(d.catalog_validity, 'unknown') != 'superseded'
        """
        params: list[Any] = [*top_uids]
        if input_sha:
            sql += " AND d.sha256 != ?"
            params.append(input_sha)

        unit_rows: dict[str, dict[str, Any]] = {}
        for r in norm_conn.execute(sql, params):
            uid = r["unit_id"]
            if uid not in unit_rows:
                unit_rows[uid] = dict(r)
        if not unit_rows:
            return []

        candidate_master_ids = {uinfo["doc_id"] for uinfo in unit_rows.values()}

        authorized_master = self._authorize_doc_ids(
            master_conn,
            candidate_master_ids,
            allowed_collections=allowed_collections,
            case_id=case_id,
            input_sha=input_sha,
        )
        if not authorized_master:
            return []

        candidates: list[dict[str, Any]] = []
        for uid, uinfo in unit_rows.items():
            auth = authorized_master.get(uinfo["doc_id"])
            if auth is None or uinfo["document_id"] not in (None, "", auth["doc_id"]):
                continue
            if not uinfo.get("sha256") or auth.get("sha256") != uinfo["sha256"]:
                continue
            segs = norm_conn.execute(
                """
                SELECT seq, source_id, page, line_start, line_end, method,
                       needs_review, literal_text
                FROM norm_unit_segments
                WHERE unit_id = ?
                ORDER BY seq
                """,
                (uid,),
            ).fetchall()
            if not segs or any(s["source_id"] != auth["doc_id"] for s in segs):
                continue
            # Conserva solo segmentos contiguos en la primera página para que
            # `page:line_start:line_end` coincida bit a bit con `document_pages`.
            first = segs[0]
            contiguous = [first]
            for seg in segs[1:]:
                if (
                    seg["page"] == first["page"]
                    and int(seg["line_start"]) == int(contiguous[-1]["line_end"]) + 1
                ):
                    contiguous.append(seg)
                else:
                    break
            raw_joined = "".join(s["literal_text"] for s in contiguous)
            literal_quote = "\n".join(raw_joined.splitlines())
            if not literal_quote.strip():
                continue
            l_start = int(contiguous[0]["line_start"])
            l_end = int(contiguous[-1]["line_end"])
            score = float(unit_scores[uid])
            if uinfo["inferred_doc_status"] == "vigente_inferida":
                score *= 1.15
            elif uinfo["inferred_doc_status"] == "derogada_o_sustituida":
                score *= 0.72
            if uinfo["article_status"] == "derogado":
                score *= 0.70

            art_norm = (
                fold_ascii(str(uinfo["article_number"])).lower().strip()
                if uinfo["article_number"] is not None
                else None
            )
            if uinfo["doc_id"] in direct_norm_docs:
                score *= 1.45
            if requested_articles:
                if art_norm and art_norm in requested_articles:
                    score *= 2.1
                elif art_norm is None:
                    score *= 0.45

            method_val = first["method"] if first["method"] in {"native", "ocr"} else "native"
            needs_rev = bool(
                uinfo["any_segment_needs_review"] or first["needs_review"] or auth["needs_review"]
            )
            # Prefiere copias digitales nativas sobre copias OCR cuando existan ambas.
            score *= 0.80 if (method_val == "ocr" or needs_rev) else 1.25

            src_id = str(auth["doc_id"])
            real_fname = str(auth.get("original_filename") or f"{uinfo['title']}.pdf")
            real_ext = str(auth.get("ext") or ".pdf").lower()
            candidates.append(
                {
                    "id": src_id,
                    "source_id": src_id,
                    "document_id": src_id,
                    "version": int(uinfo["version"] or 1),
                    "sha256": auth["sha256"],
                    "chunk_id": f"{src_id}:{first['page']}:{l_start}:{l_end}",
                    "title": uinfo["title"],
                    "filename": real_fname,
                    "category": _normalize_norm_category(uinfo["category"], uinfo["title"]),
                    "collection_id": auth["collection_id"],
                    "case_id": auth.get("case_id"),
                    "validity": auth.get("catalog_validity") or "unknown",
                    "review_status": "pending",
                    "is_latest": bool(auth.get("is_latest")),
                    "extraction_status": (
                        auth.get("extract_status") or uinfo["extraction_status"] or "ready"
                    ),
                    "extraction_revision": uinfo["extraction_revision"] or "norm_v2",
                    "location_kind": "page" if real_ext == ".pdf" else "section",
                    "page": int(first["page"]),
                    "line_start": l_start,
                    "line_end": l_end,
                    "quote": literal_quote,
                    "method": method_val,
                    "needs_review": needs_rev,
                    "retrieval_channel": "N_v2",
                    "retrieval_score": round(score, 5),
                    "retrieval_metadata": {
                        "lane": "normative",
                        "unit_id": uid,
                        "direct_norm_match": uinfo["doc_id"] in direct_norm_docs,
                        "explicit_article": art_norm in exact_articles.get(uinfo["doc_id"], ()),
                        "citation_label": uinfo["citation_label"],
                        "breadcrumb": uinfo["breadcrumb"],
                        "article_number": uinfo["article_number"],
                        "article_status": uinfo["article_status"],
                        "article_status_evidence": uinfo["article_status_evidence"],
                        "inferred_doc_status": uinfo["inferred_doc_status"],
                        "norm_role": uinfo["norm_role"],
                        "effective_period_start": uinfo["effective_period_start"],
                        "effective_period_end": uinfo["effective_period_end"],
                    },
                }
            )
        candidates.sort(key=lambda c: (-c["retrieval_score"], c["chunk_id"]))
        return self._verified_unit_quotes(candidates)

    def _verified_unit_quotes(self, candidates):
        """Una clave normativa puede agrupar ediciones. Citar solo la página de la copia exacta."""
        if not candidates or not self.text_db.is_file():
            return []
        checked = []
        pages = {}
        with closing(open_corpus_text(self.text_db, readonly=True)) as text:
            for candidate in candidates:
                key = (candidate["source_id"], candidate["sha256"], candidate["page"])
                if key not in pages:
                    row = text.execute(
                        """
                        SELECT p.literal_text FROM document_pages p
                        JOIN document_text_meta m ON m.doc_id=p.doc_id
                        WHERE p.doc_id=? AND m.sha256=? AND p.page_no=?
                        """,
                        key,
                    ).fetchone()
                    pages[key] = row["literal_text"].splitlines() if row else []
                lines = pages[key]
                start, end = candidate["line_start"], candidate["line_end"]
                if (
                    1 <= start <= end <= len(lines)
                    and "\n".join(lines[start - 1 : end]) == candidate["quote"]
                ):
                    checked.append(candidate)
        return checked

    def _search_tabular(
        self,
        master_conn: sqlite3.Connection,
        plan: QueryPlan,
        *,
        dossier: DossierQuery | None,
        allowed_collections: frozenset[str],
        case_id: str | None,
        input_sha: str | None,
    ) -> list[dict[str, Any]]:
        """Recupera filas exactas de Excel/CSV desde `tabular_store.sqlite`."""
        tab_conn = open_tabular_store(self.tabular_db, readonly=True)
        try:
            sheet_boost: Counter[str] = Counter()
            row_scores: Counter[tuple[str, int]] = Counter()
            row_to_doc: dict[tuple[str, int], str] = {}

            from .unified_vector_candidates import _allowed_ids

            allowed = _allowed_ids(
                master_conn, allowed_collections, case_id, input_sha,
                ("tabular",), allow_norms=False,
            )
            if not allowed:
                return []
            execution = {}
            suggested = (
                suggested_rows(master_conn, tab_conn, plan.raw_query, allowed, execution=execution)
                if not dossier else {}
            )
            for key, (did, score, _) in suggested.items():
                row_to_doc[key] = did
                row_scores[key] = 2.5 if key in execution else 0.45 + min(0.85, score / 85)

            queries = plan.tabular_queries or plan.lexical_queries
            # Paso 1: Identifica hojas relevantes por nombre/archivo/columnas (`sheets_fts`).
            sheet_to_doc: dict[str, str] = {}
            for raw_q in queries[:3]:
                for try_op, boost in (("AND", 2.8), ("OR", 1.0)):
                    fts_expr = sanitize_fts_query(raw_q, operator=try_op)
                    if not fts_expr:
                        continue
                    try:
                        s_matches = tab_conn.execute(
                            """
                            SELECT sheet_id, doc_id,
                                   bm25(sheets_fts, 0.0, 0.0, 3.0, 2.5, 2.5, 1.0) AS score
                            FROM sheets_fts
                            WHERE sheets_fts MATCH ?
                            ORDER BY score
                            LIMIT 25
                            """,
                            (fts_expr,),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        continue
                    for rank, srow in enumerate(s_matches, 1):
                        if srow["doc_id"] not in allowed:
                            continue
                        sid = srow["sheet_id"]
                        sheet_to_doc[sid] = srow["doc_id"]
                        sheet_boost[sid] += boost / (15.0 + rank)
                    if s_matches and try_op == "AND":
                        break

            # Paso 2: Busca filas exactas (`rows_fts`) por entidades exactas + consultas tabulares.
            from .retrieval_local import tabular_identifiers

            identifiers = tabular_identifiers(dossier)
            row_search_inputs = identifiers or (
                [val for _et, val in plan.exact_entities[:6]] + list(queries[:3])
            )
            row_ops = (("AND", 2.2),) if identifiers else (("AND", 2.2), ("OR", 1.0))
            for idx, raw_q in enumerate(row_search_inputs):
                for try_op, boost in row_ops:
                    fts_expr = sanitize_fts_query(raw_q, operator=try_op)
                    if not fts_expr:
                        continue
                    try:
                        matches = tab_conn.execute(
                            """
                            SELECT sheet_id, doc_id, excel_row_num, bm25(rows_fts) AS score
                            FROM rows_fts
                            WHERE rows_fts MATCH ?
                            ORDER BY score
                            LIMIT 30
                            """,
                            (fts_expr,),
                        ).fetchall()
                    except sqlite3.OperationalError:
                        continue
                    for rank, mrow in enumerate(matches, 1):
                        if mrow["doc_id"] not in allowed:
                            continue
                        key = (mrow["sheet_id"], int(mrow["excel_row_num"]))
                        row_to_doc[key] = mrow["doc_id"]
                        row_scores[key] += (boost / (15.0 + rank)) * (
                            1.5 if idx < len(plan.exact_entities) else 1.0
                        )
                    if matches and try_op == "AND":
                        break

            # Paso 2b: Cuando la consulta nombra un archivo/hoja exacto (p. ej. PPTO_CGR_407 o
            # CESET-ED-002), incluye filas representativas de las hojas mejor puntuadas aunque
            # sus celdas internas no repitan el nombre del archivo.
            if sheet_boost:
                rows_per_sheet = Counter(sid for sid, _ in row_scores)
                for sid, sscore in sheet_boost.most_common(4):
                    if rows_per_sheet[sid] >= 3:
                        continue
                    did = sheet_to_doc.get(sid)
                    if not did:
                        continue
                    sample_rows = tab_conn.execute(
                        """
                        SELECT excel_row_num
                        FROM sheet_rows
                        WHERE sheet_id = ?
                        ORDER BY excel_row_num
                        LIMIT 5
                        """,
                        (sid,),
                    ).fetchall()
                    for idx_r, srec in enumerate(sample_rows):
                        key = (sid, int(srec["excel_row_num"]))
                        row_to_doc[key] = did
                        row_scores[key] = max(row_scores[key], sscore * (0.95 - 0.05 * idx_r))

            if not row_scores:
                return []

            auth_docs = self._authorize_doc_ids(
                master_conn,
                set(row_to_doc.values()),
                allowed_collections=allowed_collections,
                case_id=case_id,
                input_sha=input_sha,
            )
            if not auth_docs:
                return []

            ranked: list[tuple[float, tuple[str, int]]] = []
            for key, rscore in row_scores.items():
                did = row_to_doc[key]
                meta = auth_docs.get(did)
                if meta is None:
                    continue
                matrix_bonus = 0.25 if meta["sensitivity"] == "control_matrix" else 0.0
                s_bonus = sheet_boost.get(key[0], 0.0) * 0.5
                ranked.append((rscore + matrix_bonus + s_bonus, key))

            ranked.sort(key=lambda x: (-x[0], x[1]))
            top_items = ranked[:35]

            candidates = self._materialize_rows(tab_conn, top_items, auth_docs, dossier)
            for candidate in candidates:
                meta = candidate["retrieval_metadata"]
                suggestion = suggested.get((meta["sheet_id"], meta["excel_row_num"]))
                if suggestion:
                    meta["routed_fields"] = suggestion[2]
                    meta["row_example"] = True
                    key = meta["sheet_id"], meta["excel_row_num"]
                    if key in execution:
                        meta["execution_purpose"] = execution[key]
            return candidates
        finally:
            tab_conn.close()

    @staticmethod
    def _materialize_rows(tab_conn, top_items, auth_docs, dossier):
        sheet_ids = sorted({k[0] for _, k in top_items})
        sh_ph = ",".join("?" for _ in sheet_ids)
        sheet_info = {
            r["sheet_id"]: dict(r)
            for r in tab_conn.execute(
                f"""
                SELECT sheet_id, doc_id, sheet_index, sheet_name, header_row_num, row_count
                FROM workbook_sheets
                WHERE sheet_id IN ({sh_ph})
                """,
                sheet_ids,
            )
        }

        keys = [
            (sid, num) for _, (sid, num) in top_items
            if sid in sheet_info and sheet_info[sid]["doc_id"] in auth_docs
        ]
        if not keys:
            return []
        # Hasta 35 pares. Buscar por la clave compuesta para no recorrer la hoja.
        values = ",".join("(?,?)" for _ in keys)
        records = {
            (r["sheet_id"], r["excel_row_num"]): r
            for r in tab_conn.execute(
                f"WITH wanted(sid, num) AS (VALUES {values}) "
                "SELECT sheet_id, excel_row_num, row_json, row_text "
                "FROM wanted CROSS JOIN sheet_rows ON sheet_id=sid AND excel_row_num=num",
                [value for key in keys for value in key],
            )
        }
        candidates: list[dict[str, Any]] = []
        for sc, (sid, rnum) in top_items:
            row_rec = records.get((sid, rnum))
            if not row_rec:
                continue
            sinfo = sheet_info[sid]
            did = sinfo["doc_id"]
            meta = auth_docs[did]
            evidence = dossier.inspect(meta, row_rec["row_text"]) if dossier else {}
            if evidence is None:
                continue
            quote = f"Hoja: {sinfo['sheet_name']} (fila Excel {rnum})\n{row_rec['row_text']}"
            candidates.append(
                {
                    "id": did,
                    "source_id": did,
                    "document_id": did,
                    "version": 1,
                    "sha256": meta["sha256"],
                    "chunk_id": f"{did}:s{sinfo['sheet_index']}:r{rnum}",
                    "title": meta["title"],
                    "filename": meta["original_filename"],
                    "category": "historical_attachment",
                    "collection_id": meta["collection_id"],
                    "case_id": meta["case_id"],
                    "validity": meta["catalog_validity"],
                    "review_status": "pending",
                    "is_latest": bool(meta["is_latest"]),
                    "extraction_status": meta["extract_status"],
                    "extraction_revision": meta["extractor_version"] or "corpus_tabular_v1.0",
                    "location_kind": "section",
                    "page": int(sinfo["sheet_index"]),
                    "line_start": rnum,
                    "line_end": rnum,
                    "quote": quote,
                    "method": "native",
                    "needs_review": bool(meta["needs_review"]),
                    "retrieval_channel": "T_v2",
                    "retrieval_score": round(sc, 5),
                    "retrieval_metadata": {
                        "lane": "tabular",
                        "doc_family": meta.get("doc_family"),
                        **evidence,
                        "sheet_id": sid,
                        "sheet_name": sinfo["sheet_name"],
                        "excel_row_num": rnum,
                        "header_row_num": sinfo["header_row_num"],
                        "sheet_total_rows": sinfo["row_count"],
                        "logical_path": meta["logical_path"],
                        "dossiers": meta.get("dossiers", []),
                        "row_data": json.loads(row_rec["row_json"]),
                    },
                }
            )
        return candidates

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
            if c["retrieval_metadata"].get("act_heading"):
                add_candidate(c, reserve=True)

        if self.dynamic_caps and not _extract_requested_articles([plan.raw_query]):
            from .article_context import academic_topics

            for topic in academic_topics(fold_ascii(plan.raw_query).lower())[:2]:
                if len(selected) >= min(result_limit, pool_limit):
                    break
                for c in lane_candidates.get("documental", ()):
                    info = c["retrieval_metadata"]
                    if (info.get("lane") == "normative" and
                            topic in fold_ascii(str(info.get("heading") or "")).lower()
                            and add_candidate(c, reserve=True)):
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
            supports = [c for c in lane_candidates["tabular"]
                        if c["retrieval_metadata"].get("execution_purpose")]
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
            examples = distinct + versions + [
                c for c in lane_candidates["tabular"]
                if not c["retrieval_metadata"].get("execution_purpose")
            ]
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

    def query_tabular_sheet(
        self,
        sheet_id: str,
        *,
        allowed_collection_ids: Iterable[str] | None = None,
        case_id: str | None = None,
        equals_filters: dict[str, str] | None = None,
        contains_filters: dict[str, str] | None = None,
        sum_column: str | None = None,
        input_sha: str | None = None,
        sum_columns: list[str] | None = None,
        group_by: list[str] | None = None,
        distinct_by: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        start_column: str | None = None,
        end_column: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Consulta toda la hoja autorizada. El límite solo regula la vista de detalle."""
        from .tabular_engine import query_sheet

        return query_sheet(
            self,
            sheet_id,
            case_id=case_id,
            allowed_collection_ids=allowed_collection_ids,
            input_sha=input_sha,
            equals_filters=equals_filters,
            contains_filters=contains_filters,
            sum_column=sum_column,
            sum_columns=sum_columns,
            group_by=group_by,
            distinct_by=distinct_by,
            date_from=date_from,
            date_to=date_to,
            start_column=start_column,
            end_column=end_column,
            limit=limit,
        )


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
            planner = OpenAIQueryPlanner(settings.api_key, settings.model)
            reranker = OpenAIReranker(settings.api_key, settings.model)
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
