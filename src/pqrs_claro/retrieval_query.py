"""Plan determinista de consulta y expresiones compartidas por los carriles de FIAGA."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from .corpus_entities import extract_entities_and_dossiers, fold_ascii
from .field_routing import route
from .retrieval_local import synonym_query
from .source_scope import _STOPWORDS as SCOPE_STOPWORDS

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
