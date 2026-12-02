"""Recuperación híbrida local; las coincidencias siempre conservan el texto original."""

from __future__ import annotations

import hashlib
import math
import re
import sys
import unicodedata
from array import array
from collections import Counter, OrderedDict, defaultdict
from functools import lru_cache
from types import SimpleNamespace
from typing import Any

from .periods import extract_periods as _extract_normalized_periods
from .request_requirements import build_requirements
from .source_context import _scope_quotes
from .source_documents import (
    NORM_DOCUMENT_KINDS,
    document_matches,
    named_document_candidates,
    numbered_document_references,
    referenced_document,
    requested_document_number,
)

# Las palabras de trámite suelen aparecer en todas las peticiones y no discriminan
# documentos. Se conservan negaciones, números y términos propios del asunto.
_STOPWORDS = frozenset(
    "a al algo ante asi bajo cada como con cual cuales cuando de del desde donde el ella "
    "ellos en entre era es esa ese esta este estos estas fue ha hasta hay la las le les "
    "lo los me mi mis o para por que quien se ser si sobre son su sus un una uno unos "
    "unas y ya yo solicitud solicitudes solicito solicitar solicitan favor porfavor "
    "atentamente cordialmente informar indique indicar informacion "
    "respetuosamente".split()
)
HISTORICAL_CATEGORIES = frozenset(
    {"historical_response", "historical_petition", "historical_attachment"}
)
_EVIDENCE_CATEGORIES = (
    frozenset({"national_norm", "institutional_norm", "case_evidence"}) | HISTORICAL_CATEGORIES
)
# Preserve every Unicode character whose combining class is zero.
_COMBINING_MARKS = dict.fromkeys(
    code for code in range(0x110000) if unicodedata.combining(chr(code))
)
_COMMON_MARKS = re.compile("[" + "".join(
    chr(code) for code in range(0x300, 0x370) if code in _COMBINING_MARKS
) + "]")
_NON_ASCII_RUNS = re.compile(r"[^\x00-\x7f]+")
_LEXICAL_RUNS = re.compile(r"[a-z]+|[0-9]+")


def _strip_run_marks(match):
    return match[0].translate(_COMBINING_MARKS)


def _plain_lexical_text(text):
    normalized = unicodedata.normalize("NFKD", text.casefold())
    if normalized.isascii():
        return normalized
    # Strip the common accent block first. Other scripts and non-ASCII
    # punctuation still use the complete combining-class table.
    plain = _COMMON_MARKS.sub("", normalized)
    return plain if plain.isascii() else _NON_ASCII_RUNS.sub(_strip_run_marks, plain)


def source_in_scope(request: dict[str, Any], source: dict[str, Any]) -> bool:
    """Una colección histórica solo es visible tras vincularla al expediente.

    El filtro también cubre normas guardadas en una colección. Ausencia de case_id
    en una fuente histórica nunca la convierte en una fuente pública compartida.
    """
    collection_id = source.get("collection_id")
    allowed = request.get("allowed_collection_ids", [])
    if not isinstance(allowed, (list, tuple, set, frozenset)):
        allowed = []
    if collection_id and collection_id not in allowed:
        return False
    if source.get("category") in HISTORICAL_CATEGORIES and not collection_id:
        return False
    return "case_id" not in request or source.get("case_id") in (None, request["case_id"])


def tokenize(text: str) -> list[str]:
    """Normaliza mayúsculas y tildes; no simula comprensión semántica."""
    # The two alternatives directly split at the same ASCII letter/digit boundaries.
    return [
        token for token in _LEXICAL_RUNS.findall(_plain_lexical_text(text))
        if token not in _STOPWORDS and (len(token) > 1 or token.isdigit())
    ]


TERMS_VERSION = "lexical-nfkd-v1"
DEFAULT_CONTEXT_CACHE_BYTES = 64 * 1024 * 1024
DEFAULT_BODY_STATISTICS_CACHE_BYTES = 64 * 1024 * 1024
_ANSWER_CACHE_ENTRIES = 4096
_ANSWER_CACHE_QUOTE_BYTES = 8192


def terms_key(chunk):
    text = f"{chunk.get('title', '')} {chunk['quote']}"
    return hashlib.sha256((TERMS_VERSION + "\n" + text).encode("utf-8")).hexdigest()


def _build_statistics(rows, document_terms):
    # Posting positions refer to this exact sequence of rows.
    lengths, postings = [], {}
    for position, row in enumerate(rows):
        document = document_terms(row)
        lengths.append(sum(document.values()))
        for term, count in document.items():
            entry = postings.get(term)
            if entry is None:
                entry = postings[term] = (array("I"), array("I"))
            entry[0].append(position)
            entry[1].append(count)
    return lengths, sum(lengths) / max(1, len(lengths)) or 1, postings


def _body_statistics_bytes(quotes, statistics):
    lengths, average, postings = statistics
    # Include referenced strings and numbers even if shared by other entries.
    return (256 + sys.getsizeof(quotes) + sum(map(sys.getsizeof, quotes))
            + sys.getsizeof(statistics) + sys.getsizeof(lengths) + sum(map(sys.getsizeof, lengths))
            + sys.getsizeof(average) + sys.getsizeof(postings)
            + sum(sys.getsizeof(term) + sys.getsizeof(entry) + sys.getsizeof(entry[0])
                  + sys.getsizeof(entry[1]) for term, entry in postings.items()))


class RetrievalIndex:
    """Reutiliza estadísticas por alcance, sin mezclar colecciones ni expedientes."""

    def __init__(self, chunks, *, prepared_terms=None,
                 context_cache_bytes=DEFAULT_CONTEXT_CACHE_BYTES,
                 body_statistics_cache_bytes=DEFAULT_BODY_STATISTICS_CACHE_BYTES):
        self.chunks = chunks
        self._statistics = {}
        self._body_statistics = OrderedDict()
        self._body_statistics_budget = max(0, body_statistics_cache_bytes)
        self._identities = {}
        self._calendar = {}
        # Keys are exact text, values are relative line offsets. Coordinates and
        # document identity are read from the current authorized rows every time.
        self._answer_line_cache = lru_cache(maxsize=_ANSWER_CACHE_ENTRIES)(_answer_line_offset)
        self._context = OrderedDict()
        self._context_budget = max(0, context_cache_bytes)
        self._prepared_terms = prepared_terms or {}
        self.diagnostics = {"prepared_hits": 0, "computed": 0,
                            "context_hits": 0, "context_computed": 0,
                            "context_cache_bytes": 0,
                            "context_body_prepared_hits": 0, "context_body_computed": 0,
                            "body_statistics_builds": 0, "body_statistics_hits": 0,
                            "body_statistics_oversized": 0, "body_statistics_evictions": 0,
                            "body_statistics_cache_bytes": 0}

    def normalized_text(self, text):
        """Prepare context on demand, after scope filtering; never cache metadata."""
        cached = self._context.get(text)
        if cached is not None:
            self._context.move_to_end(text)
            self.diagnostics["context_hits"] += 1
            return cached[:2]
        normalized = _search_words(text)
        terms = Counter(tokenize(normalized))
        self.diagnostics["context_computed"] += 1
        # Conservative estimate includes the original key even if the corpus
        # already owns it, plus token/count objects and an LRU entry allowance.
        size = (sys.getsizeof(text) + sys.getsizeof(normalized) + sys.getsizeof(terms)
                + sum(sys.getsizeof(k) + sys.getsizeof(v) for k, v in terms.items()) + 256)
        if size <= self._context_budget:
            while (self._context and
                   self.diagnostics["context_cache_bytes"] + size > self._context_budget):
                _, (_, _, old_size) = self._context.popitem(last=False)
                self.diagnostics["context_cache_bytes"] -= old_size
            self._context[text] = normalized, terms, size
            self.diagnostics["context_cache_bytes"] += size
        return normalized, terms

    def calendar_features(self, quote):
        """Share only date features of identical text, never source metadata."""
        if quote not in self._calendar:
            self._calendar[quote] = _calendar_features(quote)
        return self._calendar[quote]

    def body_context_terms(self, row):
        """Derive normalized body counts from the content-keyed lexical index."""
        document = self._prepared_terms.get(terms_key(row))
        if document is None:
            document = Counter(tokenize(row["quote"]))
            title = {}
            self.diagnostics["context_body_computed"] += 1
        else:
            title = Counter(tokenize(str(row.get("title", ""))))
            self.diagnostics["context_body_prepared_hits"] += 1
        terms = Counter()
        for word, count in document.items():
            frequency = count - title.get(word, 0)
            if frequency > 0:
                # _search_words transforms each lexical token independently.
                # The second tokenization also removes any resulting stopword.
                for normalized in _calendar_word_tokens(word):
                    terms[normalized] += frequency
        return terms

    def identity(self, request, chunk, kind, number):
        if not kind or kind == "documento":
            return 0
        query_key = (request.get("title", ""), request.get("description", ""))
        identities = self._identities.setdefault(query_key, {})
        key = chunk["chunk_id"]
        title, filename, quote = chunk.get("title", ""), chunk.get("filename", ""), chunk["quote"]
        cached = identities.get(key)
        if cached and cached[0] == title and cached[1] == filename and cached[2] == quote:
            return cached[3]
        identity = document_matches(request, chunk, kind, document_number=number)
        named = bool(identity and number and re.search(
            rf"(?<!\d){re.escape(number)}(?!\d)", f"{title} {filename}",
        ))
        rank = int(identity) + int(named)
        identities[key] = (title, filename, quote, rank)
        return rank

    def _document_terms(self, chunk):
        document = self._prepared_terms.get(terms_key(chunk))
        if document is None:
            self.diagnostics["computed"] += 1
            return Counter(tokenize(f"{chunk.get('title', '')} {chunk['quote']}"))
        self.diagnostics["prepared_hits"] += 1
        return document

    def statistics(self, eligible):
        key = tuple((str(chunk["chunk_id"]), chunk.get("title", ""), chunk["quote"])
                    for chunk in eligible)
        statistics = self._statistics.get(key)
        if statistics is None:
            statistics = self._statistics[key] = _build_statistics(eligible, self._document_terms)
        return statistics

    def body_statistics(self, rows):
        """Reuse numeric postings for an ordered sequence of normalized bodies."""
        # Ranking reads identifiers and citations from the current rows. For
        # body-only BM25, identical ordered quotes yield identical frequencies.
        budget = self._body_statistics_budget
        quotes = tuple(row["quote"] for row in rows) if budget else ()
        entry = self._body_statistics.get(quotes)
        if entry is not None:
            self._body_statistics.move_to_end(quotes)
            self.diagnostics["body_statistics_hits"] += 1
            return entry[0]
        self.diagnostics["body_statistics_builds"] += 1
        statistics = _build_statistics(rows, self.body_context_terms)
        if not budget:
            return statistics
        size = _body_statistics_bytes(quotes, statistics)
        if size > budget:
            self.diagnostics["body_statistics_oversized"] += 1
            return statistics
        while self.diagnostics["body_statistics_cache_bytes"] + size > budget:
            _, evicted = self._body_statistics.popitem(last=False)
            self.diagnostics["body_statistics_cache_bytes"] -= evicted[1]
            self.diagnostics["body_statistics_evictions"] += 1
        self._body_statistics[quotes] = (statistics, size)
        self.diagnostics["body_statistics_cache_bytes"] += size
        return statistics


def _rank(request, eligible, *, index=None, query=None, statistics=None):
    """BM25 con estadísticas del corpus autorizado y consultas independientes."""
    if not eligible:
        return []
    if query is None:
        query = " ".join(str(request.get(key) or "") for key in ("title", "description"))
    query_terms = set(tokenize(query))
    document_kind = referenced_document(request)
    document_number = (
        requested_document_number(request, "oficio" if document_kind == "correo" else document_kind)
        if document_kind
        else None
    )
    if not query_terms:
        return []
    index = index or RetrievalIndex(eligible)
    if statistics is None:
        statistics = index.statistics(eligible)
    lengths, average_length, postings = statistics
    scores = Counter()
    matches = {}
    for term in sorted(query_terms):
        occurrences = postings.get(term)
        if occurrences is None:
            continue
        positions, counts = occurrences
        inverse_frequency = math.log1p(
            (len(eligible) - len(positions) + 0.5) / (len(positions) + 0.5)
        )
        for position, count in zip(positions, counts):
            scores[position] += inverse_frequency * count * 2.5 / (
                count + 1.5 * (0.25 + 0.75 * lengths[position] / average_length)
            )
            matches.setdefault(position, []).append(term)
    check_identity = bool(document_kind and document_kind != "documento")
    ranked: list[dict[str, Any]] = []
    for position, score in scores.items():
        chunk = eligible[position]
        matched = matches[position]
        if score > 0:
            # Una petición repetida en un correo puede coincidir con más palabras
            # que el archivo pedido. Reservamos prioridad para indicios del objeto
            # y su número, sin atribuirle autenticidad, entrega ni revisión.
            identity_rank = (
                index.identity(request, chunk, document_kind, document_number)
                if check_identity
                else 0
            )
            ranked.append(
                {
                    **chunk,
                    "score": round(score, 8),
                    "matched_terms": matched,
                    "document_identity_rank": identity_rank,
                }
            )
    ranked.sort(
        key=lambda chunk: (
            -chunk["document_identity_rank"],
            -chunk["score"],
            str(chunk["chunk_id"]),
        )
    )
    return ranked


_ANSWER_START = re.compile(
    r"damos\s+respuesta\s+a\s+su\s+solicitud|"
    r"respondemos\s+a\s+su\s+solicitud|"
    r"se\s+permite\s+dar\s+respuesta\s+en\s+los\s+siguientes|"
    r"procede\s+a\s+dar\s+respuesta\s+en\s+los\s+siguientes|"
    r"permitimos\s+responder\s+de\s+fondo\s+a\s+sus\s+solicitudes\s+"
    r"en\s+los\s+siguientes",
    re.IGNORECASE,
)
_REPRODUCED_REQUEST = re.compile(
    r"\s*(?:En\s+el\s+numeral\b[^\n]*?usted\s+solicita|"
    r"Frente\s+a\s+la\s+solicitud\s+contenida|Se\s+solicita\s+cordial)",
    re.IGNORECASE,
)


def _eligible_chunks(request, chunks):
    return [row for row in chunks if row.get("category") in _EVIDENCE_CATEGORIES
            and row.get("validity") != "superseded" and str(row.get("quote") or "").strip()
            and source_in_scope(request, row)]


_SPANISH_MONTH_NUM = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4,
    "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}
_FULL_DATE_ES_RE = re.compile(
    r"\b(\d{1,2})\s+de\s+(enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|setiembre|octubre|noviembre|diciembre)\s+(?:de|del)\s+((?:19|20|21)\d{2})\b"
)
_FULL_DATE_ISO_RE = re.compile(
    r"(?<!\d)((?:19|20|21)\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)"
)
_FULL_DATE_DMY_RE = re.compile(
    r"(?<!\d)(\d{1,2})[-/.](\d{1,2})[-/.]((?:19|20|21)\d{2})(?!\d)"
)
_DAY_MONTH_ES_RE = re.compile(
    r"\b(\d{1,2})\s+de\s+(enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|setiembre|octubre|noviembre|diciembre)\b"
)
_EXPLICIT_DAY_RE = re.compile(r"\bdia\s+(\d{1,2})\b")


def _extract_full_dates(text: str) -> frozenset[tuple[int, int, int]]:
    if not text:
        return frozenset()
    plain = _plain_lexical_text(str(text).replace("+", " ").replace("_", " "))
    found: set[tuple[int, int, int]] = set()
    for day_s, month_name, year_s in _FULL_DATE_ES_RE.findall(plain):
        day, year = int(day_s), int(year_s)
        if 1 <= day <= 31:
            found.add((year, _SPANISH_MONTH_NUM[month_name], day))
    for year_s, month_s, day_s in _FULL_DATE_ISO_RE.findall(plain):
        year, month, day = int(year_s), int(month_s), int(day_s)
        if 1 <= month <= 12 and 1 <= day <= 31:
            found.add((year, month, day))
    for day_s, month_s, year_s in _FULL_DATE_DMY_RE.findall(plain):
        day, month, year = int(day_s), int(month_s), int(year_s)
        if 1 <= month <= 12 and 1 <= day <= 31:
            found.add((year, month, day))
    return frozenset(found)


def _row_explicit_dates(row) -> frozenset[tuple[int, int, int]]:
    meta = " ".join(
        str(row.get(key) or "")
        for key in ("document_date_text", "title", "filename", "historical_group")
    )
    return _extract_full_dates(meta)


def _row_explicit_periods(row) -> frozenset[str]:
    sector = row.get("sector")
    sector_period = (
        row.get("sector_period")
        or (sector.get("period") if isinstance(sector, dict) else None)
        or row.get("period")
        or ""
    )
    meta = " ".join(
        str(row.get(key) or "")
        for key in ("title", "filename", "historical_group", "document_date_text")
    )
    return _extract_normalized_periods(f"{sector_period} {meta}")


_KNOWN_ISSUER_PATTERNS = (
    ("consejo academico", re.compile(r"\bconsejo\s+academico\b")),
    ("consejo superior", re.compile(r"\bconsejo\s+superior(?:\s+universitario)?\b")),
    ("consejo de facultad", re.compile(r"\bconsejo\s+de\s+facultad\b")),
    ("consejo de instituto", re.compile(r"\bconsejo\s+de\s+instituto\b")),
    ("consejo de escuela", re.compile(r"\bconsejo\s+de\s+escuela\b")),
    ("consejo de sede", re.compile(r"\bconsejo\s+de\s+sede\b")),
    ("rectoria", re.compile(r"\brectoria\b")),
    ("vicerrectoria academica", re.compile(r"\bvicerrectoria\s+academica\b")),
    ("vicerrectoria de docencia", re.compile(r"\bvicerrectoria\s+de\s+docencia\b")),
    ("vicerrectoria de extension", re.compile(r"\bvicerrectoria\s+de\s+extension\b")),
    ("vicerrectoria de investigacion", re.compile(r"\bvicerrectoria\s+de\s+investigacion\b")),
    ("vicerrectoria administrativa", re.compile(r"\bvicerrectoria\s+administrativa\b")),
    ("vicerrectoria general", re.compile(r"\bvicerrectoria\s+general\b")),
    ("secretaria general", re.compile(r"\bsecretaria\s+general\b")),
    ("decanatura", re.compile(r"\bdecanatura\b")),
    ("comite de admision", re.compile(r"\bcomite\s+de\s+admision(?:es)?\b")),
    ("comite de posgrado", re.compile(r"\bcomite\s+de\s+posgrado(?:s)?\b")),
    (
        "departamento de admisiones y registro",
        re.compile(r"\bdepartamento\s+de\s+admisiones\s+y\s+registro\b"),
    ),
    ("direccion de admisiones", re.compile(r"\bdireccion\s+de\s+admisiones\b")),
    (
        "ministerio de educacion",
        re.compile(r"\bministerio\s+de\s+educacion(?:\s+nacional)?\b"),
    ),
    ("corte constitucional", re.compile(r"\bcorte\s+constitucional\b")),
    ("consejo de estado", re.compile(r"\bconsejo\s+de\s+estado\b")),
)


def _normalize_issuer(text: str) -> str:
    norm = " ".join(_plain_lexical_text(str(text or "")).split())
    if norm == "consejo superior universitario":
        return "consejo superior"
    if norm == "ministerio de educacion nacional":
        return "ministerio de educacion"
    return norm


def _extract_known_issuers(text: str) -> frozenset[str]:
    if not text:
        return frozenset()
    plain = _plain_lexical_text(str(text).replace("+", " ").replace("_", " "))
    return frozenset(name for name, pattern in _KNOWN_ISSUER_PATTERNS if pattern.search(plain))


def _row_explicit_issuer(row) -> str:
    sector = row.get("sector")
    raw_issuer = (
        row.get("sector_issuer")
        or (sector.get("issuer") if isinstance(sector, dict) else None)
        or row.get("issuer")
        or ""
    )
    normalized = _normalize_issuer(raw_issuer)
    if normalized:
        return normalized
    meta = " ".join(
        str(row.get(key) or "") for key in ("title", "filename", "historical_group")
    )
    found = _extract_known_issuers(meta)
    return next(iter(found)) if len(found) == 1 else ""


class _PassageGroups:
    """Rows of one authorized request, grouped in input order by source version."""

    def __init__(self, eligible, *, sector_labels=None):
        self.rows = eligible
        self.by_id = {}
        self.by_source = defaultdict(list)
        self.historical = []
        self._ordered = {}
        self.sector_labels = sector_labels or {}
        self._source_periods = {}
        self._cover_periods = {}
        self._source_issuer = {}
        self._source_dates = {}
        self._catalog_issuers = None
        # Only lexical rankings for bodies actually searched in this request.
        self.body_rankings = {}
        for row in eligible:
            self.by_id[row["chunk_id"]] = row
            self.by_source[row["source_id"]].append(row)
            if row.get("category") == "historical_response":
                self.historical.append(row)

    def known_catalog_issuers(self):
        if self._catalog_issuers is None:
            found = set()
            for entry in self.sector_labels.values():
                if isinstance(entry, dict) and entry.get("issuer"):
                    norm = _normalize_issuer(entry["issuer"])
                    if len(norm) >= 4:
                        found.add(norm)
            self._catalog_issuers = frozenset(found)
        return self._catalog_issuers

    def source_issuer(self, source_id):
        if source_id not in self._source_issuer:
            label = self.sector_labels.get(source_id)
            label_issuer = (
                _normalize_issuer(label.get("issuer") or "")
                if isinstance(label, dict)
                else ""
            )
            if label_issuer:
                self._source_issuer[source_id] = label_issuer
            else:
                group = self.by_source.get(source_id) or ()
                explicit = _row_explicit_issuer(group[0]) if group else ""
                if explicit:
                    self._source_issuer[source_id] = explicit
                else:
                    cover_found = set()
                    for row in group:
                        if row.get("page") == 1:
                            cover_found.update(_extract_known_issuers(row.get("quote") or ""))
                    self._source_issuer[source_id] = (
                        next(iter(cover_found)) if len(cover_found) == 1 else ""
                    )
        return self._source_issuer[source_id]

    def cover_periods(self, source_id):
        if source_id not in self._cover_periods:
            group = self.by_source.get(source_id) or ()
            found = set()
            for row in group:
                if row.get("page") == 1:
                    found.update(_extract_normalized_periods(row.get("quote") or ""))
            self._cover_periods[source_id] = frozenset(found)
        return self._cover_periods[source_id]

    def source_periods(self, source_id):
        if source_id not in self._source_periods:
            label = self.sector_labels.get(source_id)
            label_period = label.get("period") if isinstance(label, dict) else None
            explicit = _extract_normalized_periods(label_period or "")
            group = self.by_source.get(source_id) or ()
            if not explicit and group:
                explicit = _row_explicit_periods(group[0])
            if explicit:
                self._source_periods[source_id] = explicit
            else:
                cover = self.cover_periods(source_id)
                self._source_periods[source_id] = cover if len(cover) == 1 else frozenset()
        return self._source_periods[source_id]

    def source_dates(self, source_id):
        if source_id not in self._source_dates:
            group = self.by_source.get(source_id) or ()
            explicit = _row_explicit_dates(group[0]) if group else frozenset()
            if explicit:
                self._source_dates[source_id] = explicit
            else:
                cover_dates = set()
                for row in group:
                    if row.get("page") == 1:
                        cover_dates.update(_extract_full_dates(row.get("quote") or ""))
                self._source_dates[source_id] = (
                    frozenset(cover_dates) if len(cover_dates) == 1 else frozenset()
                )
        return self._source_dates[source_id]

    def following(self, anchor, limit):
        source = anchor["source_id"]
        if source not in self._ordered:
            # Stable sort retains input order when PDF coordinates coincide.
            ordered = sorted(self.by_source[source], key=lambda row: (
                int(row.get("page", 0)), int(row.get("line_start", 1))))
            positions = {}
            for position, row in enumerate(ordered):
                positions.setdefault(row["chunk_id"], position)
            self._ordered[source] = ordered, positions
        ordered, positions = self._ordered[source]
        start = positions[anchor["chunk_id"]] + 1
        return ordered[start:start + limit]


def _answer_line_offset(quote):
    match = _ANSWER_START.search(quote)
    return quote.count("\n", 0, match.start()) if match else -1


def _answer_chunks(
    eligible: list[dict[str, Any]], *, historical=None, index=None,
) -> list[dict[str, Any]]:
    """Detecta un inicio literal de contestación; no infiere por posición final."""
    offset_for = getattr(index, "_answer_line_cache", _answer_line_offset)
    boundaries: dict[str, tuple[int, int]] = {}
    if historical is None:
        historical = (row for row in eligible if row.get("category") == "historical_response")
    for chunk in historical:
        quote = chunk["quote"]
        # Scan oversized imports directly to keep retained text bounded.
        offset = (offset_for(quote) if sys.getsizeof(quote) <= _ANSWER_CACHE_QUOTE_BYTES
                  else _answer_line_offset(quote))
        if offset < 0:
            continue
        position = (
            int(chunk.get("page", 0)),
            int(chunk.get("line_start", 1)) + offset,
        )
        document_id = str(chunk["document_id"])
        boundaries[document_id] = min(position, boundaries.get(document_id, position))
    if not boundaries:
        return []
    return [
        chunk for chunk in eligible
        if str(chunk["document_id"]) in boundaries
        and (int(chunk.get("page", 0)), int(chunk.get("line_end", 1)))
        >= boundaries[str(chunk["document_id"])]
        and not _REPRODUCED_REQUEST.match(chunk["quote"])
    ]


def _document_budget(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    counts: Counter[str] = Counter()
    results = []
    for chunk in rows:
        document_id = str(chunk["document_id"])
        if counts[document_id] >= 3:
            continue
        results.append(chunk)
        counts[document_id] += 1
        if len(results) == limit:
            break
    return results


def _baseline(
    request: dict[str, Any], chunks: list[dict[str, Any]], limit: int = 24, *, index=None,
    ranked=None, passages=None,
) -> list[dict[str, Any]]:
    """Combina búsqueda general y contestaciones, hasta 24 fragmentos originales.

    Filtra alcance antes de ambas búsquedas. Conserva prioridad del documento o
    correo pedido, reserva espacio a contestaciones tras un marcador explícito y
    limita repeticiones a dos fragmentos por documento, o tres para el objeto
    identificado que se solicita. Un límite explícito menor se respeta. Los
    indicadores de estructura no prueban hechos ni autenticidad;
    no encontrar coincidencias tampoco certifica inexistencia institucional.
    """
    if limit <= 0:
        return []
    limit = min(limit, 24)
    if passages is None:
        passages = _PassageGroups(_eligible_chunks(request, chunks))
    eligible = passages.rows
    general = _document_budget(
        ranked if ranked is not None else _rank(request, eligible, index=index), max(32, limit)
    )
    answer_chunks = _answer_chunks(eligible, historical=passages.historical, index=index)
    answers = _document_budget(_rank(request, answer_chunks, index=index), max(32, limit))
    selected: list[dict[str, Any]] = []
    requested_documents = {
        str(row["document_id"]) for row in general
        if row.get("document_identity_rank", 0) > 0
    }
    counts: Counter[str] = Counter()
    seen: set[str] = set()
    terms: list[tuple[set[str], frozenset[str], str, frozenset[tuple[int, int, int]]]] = []

    def add(row, deduplicate=True):
        document_id, chunk_id = str(row["document_id"]), str(row["chunk_id"])
        document_limit = 3 if document_id in requested_documents else 2
        if (
            len(selected) >= limit or chunk_id in seen
            or counts[document_id] >= document_limit
        ):
            return False
        words = set(tokenize(row["quote"]))
        row_periods = passages.source_periods(row["source_id"])
        row_issuer = passages.source_issuer(row["source_id"])
        row_dates = passages.source_dates(row["source_id"])
        if deduplicate and any(
            prev_periods == row_periods
            and prev_issuer == row_issuer
            and prev_dates == row_dates
            and len(words & previous) / max(1, len(words | previous)) >= .82
            for previous, prev_periods, prev_issuer, prev_dates in terms
        ):
            return False
        selected.append(row)
        counts[document_id] += 1
        seen.add(chunk_id)
        terms.append((words, row_periods, row_issuer, row_dates))
        return True

    for row in general:
        if row.get("document_identity_rank", 0) <= 0:
            break
        add(row, deduplicate=False)
        if len(selected) >= min(4, limit):
            break
    answer_budget = min(12, limit - len(selected))
    answer_count = 0
    for row in answers:
        answer_count += add(row)
        if answer_count >= answer_budget:
            break
    for row in general:
        add(row)
    # Si no hay suficientes pasajes distintos, mantener el límite explícito no
    # exige perder coincidencias útiles; se conserva el máximo por documento.
    for row in general:
        add(row, deduplicate=False)
    return selected


_QUESTION = re.compile(
    r"^\s*(?:(?:\(?[a-z]\)|\d+[.)])\s*(?:¿|copias?\b|entrega\b|solicit\w*\b)|"
    r"¿)",
    re.IGNORECASE,
)
_SECTION = re.compile(
    r"^\s*(?:PRIMERO|SEGUNDO|TERCERO|CUARTO|QUINTO|SEXTO|S[ÉE]PTIMO|OCTAVO)\s*:",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}")


def _topic_variant(word):
    """Keep the phrase pattern and its finite vocabulary together."""
    if re.fullmatch(r"constancias?|certificados?|certificaciones?|certificacion", word):
        return (r"(?:constancias?|certificados?|certificacion(?:es)?)",
                ("constancia", "constancias", "certificado", "certificados",
                 "certificacion", "certificaciones"))
    if word.endswith(("ica", "ico", "icas", "icos")):
        stem = re.sub(r"ic[oa]s?$", "", word)
        return (re.escape(stem) + r"ic[oa]s?",
                tuple(stem + ending for ending in ("ica", "ico", "icas", "icos")))
    if len(word) > 4 and word.endswith(("as", "os")):
        return re.escape(word[:-1]) + "s?", (word[:-1], word)
    return re.escape(word), (word,)


def _topic_passages(
    request, eligible, *, index=None, postings=None, originals=None, passages=None
):
    """Busca el tema breve en el cuerpo, sin que el título del archivo lo suplante.

    Las variantes sólo amplían candidatos. No acreditan equivalencia jurídica,
    pertinencia, vigencia ni identidad del documento solicitado.
    """
    generic = {"tramite", "obtener", "pasos", "seguir", "necesarios", "necesarias",
               "solicitante", "persona", "identificar", "explicar", "solicitud",
               "presentar", "realizar", "efectuar", "hacer", "consultar", "conocer",
               "saber", "recibir", "enviar", "entregar", "pedir", "revisar", "verificar"}
    words = [word for word in tokenize(str(request.get("title") or ""))
             if word not in generic]
    if len(words) < 2:
        return []

    variants = {word: _topic_variant(word) for word in words}
    pairs = list(zip(words, words[1:]))[:4]
    patterns = [re.compile(r"\b" + variants[left][0] + r"\b(?:\W+\w+){0,3}\W+\b"
                           + variants[right][0] + r"\b") for left, right in pairs]
    combined_pattern = re.compile("|".join(f"(?:{pattern.pattern})" for pattern in patterns))
    word_patterns = [re.compile(r"\b" + variants[word][0] + r"\b") for word in words]
    candidates = eligible
    if index is not None:
        required = dict.fromkeys(word for pair in pairs for word in pair)
        # A true phrase match contains both ASCII words as whole tokens in the
        # same normalized body. The lexical index also includes titles and splits
        # letters/digits: these can only add false positives, which the unchanged
        # phrase regex below rejects. If tokenization ever drops a variant (for
        # example a stopword), fall back to scanning rather than lose that match.
        if all(tokenize(form) == [form] for word in required for form in variants[word][1]):
            if postings is None:
                postings = index.statistics(eligible)[2]
            positions = {}
            for word in required:
                positions[word] = set()
                for form in variants[word][1]:
                    entry = postings.get(form)
                    if entry is not None:
                        positions[word].update(entry[0])
            selected = set()
            for left, right in pairs:
                selected.update(positions[left].intersection(positions[right]))
            # Original order matters when equal normalized bodies are deduplicated.
            candidates = (eligible[position] for position in sorted(selected))
    matches, expanded, seen = [], set(words), set()
    for row in candidates:
        body = _plain_lexical_text(row["quote"])
        if combined_pattern.search(body):
            normalized = " ".join(body.split())
            period_key = (
                passages.source_periods(row["source_id"])
                if passages is not None
                else _row_explicit_periods(row)
            )
            issuer_key = (
                passages.source_issuer(row["source_id"])
                if passages is not None
                else _row_explicit_issuer(row)
            )
            date_key = (
                passages.source_dates(row["source_id"])
                if passages is not None
                else _row_explicit_dates(row)
            )
            dedup_key = (normalized, period_key, issuer_key, date_key)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            # Las formas que activaron la coincidencia también deben puntuar;
            # «certificados académicos» no contiene literalmente «constancia académica».
            for pattern in word_patterns:
                expanded.update(pattern.findall(body))
            # Puntuar el contenido del pasaje; un nombre largo no añade evidencia.
            matches.append({**row, "title": ""})
    if not matches:
        return []
    if originals is None:
        originals = {row["chunk_id"]: row for row in eligible}
    description_terms = set(tokenize(str(request.get("description") or ""))) - generic
    ranking_query = " ".join(sorted(expanded | description_terms))
    ranked = _rank({}, matches, query=ranking_query)
    period_query = _calendar_scope_query(request)
    ranked.sort(
        key=lambda row: (
            _period_concordance(period_query, originals[row["chunk_id"]], passages=passages),
            _full_date_concordance(period_query, originals[row["chunk_id"]], passages=passages),
            _issuer_concordance(period_query, originals[row["chunk_id"]], passages=passages),
            row["score"],
            originals[row["chunk_id"]].get("category") not in HISTORICAL_CATEGORIES,
            originals[row["chunk_id"]].get("review_status") == "reviewed",
        ),
        reverse=True,
    )
    return [originals[row["chunk_id"]] for row in _document_budget(ranked, 12)]


def _adjacent_answer(anchor, eligible, *, passages=None):
    """Una pregunta explícita en un oficio y su contestación contigua, sin sintetizar.

    Los párrafos DOCX pueden ser secciones distintas. PDF conserva cada fragmento
    con su página y líneas. Nunca se salta a otra fuente ni a otra pregunta.
    """
    if anchor.get("category") != "historical_response" or not _QUESTION.match(anchor["quote"]):
        return []
    if passages is None:
        passages = _PassageGroups(eligible)
    result, size = [anchor], len(anchor["quote"])
    for following in passages.following(anchor, 7):
        if _QUESTION.match(following["quote"]) or _SECTION.match(following["quote"]):
            break
        # Los números solo sirven como coordenadas; no saltar páginas omitidas.
        if int(following.get("page", 0)) > int(result[-1].get("page", 0)) + 1:
            break
        if size + len(following["quote"]) > 6500:
            break
        result.append(following)
        size += len(following["quote"])
    return result if len(result) > 1 else []


def _source_continuation(anchor, passages):
    """One adjacent original passage; never synthesize a larger citation.

    A conditional instruction or the end of a list need not repeat the query.
    Coordinates and source/version/hash must agree, and missing page/line ranges
    cannot be silently bridged. New chapter headings are not continuations.
    """
    if anchor.get("category") not in {"national_norm", "institutional_norm", "case_evidence"}:
        return []
    for row in passages.following(anchor, 1):
        if any(row.get(key) != anchor.get(key) for key in
               ("source_id", "document_id", "version", "sha256")):
            return []
        page, start = int(row.get("page", 0)), int(row.get("line_start", 1))
        anchor_page, end = int(anchor.get("page", 0)), int(anchor.get("line_end", 1))
        contiguous = ((page == anchor_page and start <= end + 1
                       and int(row.get("line_end", 1)) > end)
                      or (page == anchor_page + 1 and start == 1))
        if (contiguous and len(row["quote"]) <= 6500
                and not re.match(r"^\s*(?:cap[ií]tulo|t[ií]tulo|secci[oó]n)\b",
                                 row["quote"], re.IGNORECASE)):
            return [{**row, "adjacent_to": anchor["chunk_id"]}]
    return []


def _targeted_passages(request, eligible, *, index, passages=None):
    """Prioriza una ubicación explícita de un archivo nombrado, con citas intactas.

    Solo resuelve una referencia documental inequívoca en la pregunta atómica.
    Las páginas/literales no se propagan a otros oficios mencionados en contexto.
    Un encabezado se devuelve como otro fragmento del mismo archivo, nunca se
    concatena con la respuesta ni acredita expedición o revisión institucional.
    """
    query = " ".join(str(request.get(key) or "") for key in ("title", "description"))
    plain = "".join(char for char in unicodedata.normalize("NFKD", query.casefold())
                    if not unicodedata.combining(char))
    references = numbered_document_references(query)
    if len(references) != 1:
        return []
    page = re.search(r"\b(?:pagina|pag\.)\s*(\d{1,4})\b", plain)
    literal = re.search(r"\bliteral\s+[\"'«]?([a-z])\b", plain)
    if not page and not literal:
        return []
    located = named_document_candidates(query, eligible)
    if not located:
        return []
    matching = [row for row in located if not page or row.get("page") == int(page[1])]
    marker = re.compile(
        rf"(?im)^\s*(?:\(\s*{re.escape(literal[1])}\s*\)|"
        rf"{re.escape(literal[1])}\s*[.)])\s+"
    ) if literal else None
    # Buscar el literal dentro del fragmento: un corte PDF puede comenzar en la
    # última frase del contexto y contener la pregunta y respuesta más adelante.
    literal_rows = [row for row in matching if marker and marker.search(row["quote"])]
    if literal and not page:
        matching = literal_rows
    ranking = {row["chunk_id"]: row for row in _rank(request, matching, index=index)}
    matching.sort(key=lambda row: (
        -int(row in literal_rows),
        -ranking.get(row["chunk_id"], {}).get("score", 0),
        int(row.get("page", 0)), int(row.get("line_start", 1)), row["chunk_id"],
    ))
    targets = matching[:4]
    if not targets:
        return []
    if passages is None:
        passages = _PassageGroups(eligible)
    result = [(row, "requested_passage") for row in targets]
    # Si el literal termina justo antes de «Respuesta», conservar su continuación
    # inmediata aunque no repita entidades y BM25 le dé pocos puntos.
    for anchor in targets[:1]:
        if not literal_rows or anchor not in literal_rows:
            continue
        for row in passages.following(anchor, 1):
            same_page = row.get("page") == anchor.get("page")
            next_page = int(row.get("page", 0)) == int(anchor.get("page", 0)) + 1
            near_line = int(row.get("line_start", 1)) <= int(anchor.get("line_end", 1)) + 1
            if ((same_page and near_line) or next_page) and not (
                _QUESTION.match(row["quote"]) or _SECTION.match(row["quote"])
            ):
                result.append(({**row, "adjacent_to": anchor["chunk_id"]}, "adjacent_answer"))
    kind, _ = references[0].split(" ", 1)
    identity_request = {"description": references[0]}
    target_sources = {row["source_id"] for row in targets}
    for source_id in sorted(target_sources)[:2]:
        siblings = passages.by_source[source_id]
        first_page = min(int(row.get("page", 0)) for row in siblings)
        headers = [row for row in siblings if int(row.get("page", 0)) == first_page
                   and document_matches(identity_request, row, kind)]
        if headers:
            header = min(headers, key=lambda row: (int(row.get("line_start", 1)), row["chunk_id"]))
            result.append((header, "document_identity"))
    return result


def _retrieve_base(
    request, chunks, limit=24, *, index=None, semantic=None, capture=None, sector_labels=None
):
    """Combina consulta atómica, contexto, identidad, entidades y significado.

    Conserva resultados léxicos útiles y abre espacio a fuentes complementarias.
    Un resultado es un candidato: sus canales y vecindad nunca prueban un hecho.
    El componente semántico es opcional y solo recibe el corpus ya autorizado.
    """
    if limit <= 0:
        return []
    limit = min(24, limit)
    eligible = _eligible_chunks(request, chunks)
    query = " ".join(str(request.get(k) or "") for k in ("title", "description"))
    if not tokenize(query) or not eligible:
        return []
    passages = _PassageGroups(eligible, sector_labels=sector_labels)
    index = index or RetrievalIndex(eligible)
    # These channels read the same ordered, permission-filtered rows. Resolve
    # their shared postings once. Subset rankings below resolve their own IDF.
    statistics = index.statistics(eligible)
    general = _rank(request, eligible, index=index, statistics=statistics)
    period_query = _calendar_scope_query(request)
    has_period = bool(_query_period_scope(period_query)[0])
    has_date = any(_query_date_scope(period_query))
    has_issuer = bool(_query_requested_issuers(period_query, passages=passages))
    if general and (has_period or has_date or has_issuer):
        # Only tie-break the top prefix (plus any equal-score tail) to keep retrieval fast.
        cut = min(len(general), 64)
        boundary = (general[cut - 1]["document_identity_rank"], general[cut - 1]["score"])
        while cut < len(general) and (
            general[cut]["document_identity_rank"], general[cut]["score"]
        ) == boundary:
            cut += 1
        general[:cut] = sorted(
            general[:cut],
            key=lambda chunk: (
                -chunk["document_identity_rank"],
                -chunk["score"],
                -_period_concordance(period_query, chunk, passages=passages) if has_period else 0,
                -_full_date_concordance(period_query, chunk, passages=passages) if has_date else 0,
                -_issuer_concordance(period_query, chunk, passages=passages) if has_issuer else 0,
                str(chunk["chunk_id"]),
            ),
        )
    baseline = _baseline(request, eligible, limit, index=index, ranked=general, passages=passages)
    channels = {"lexical": baseline}
    context_queries = request.get("retrieval_queries") or [request.get("retrieval_context", "")]
    if isinstance(context_queries, str):
        context_queries = [context_queries]
    context_rows = []
    for context_query in context_queries[:3]:
        if isinstance(context_query, str) and context_query.strip():
            context_rows.extend(_rank(request, eligible, index=index, query=context_query,
                                      statistics=statistics)[:24])
    channels["context"] = context_rows
    identity_text = query + " " + str(request.get("retrieval_context") or "")
    named = {c["chunk_id"] for c in named_document_candidates(identity_text, eligible)}
    channels["identifier"] = [c for c in general if c["chunk_id"] in named]
    # Un correo exacto ofrece un canal específico. Listas masivas de destinatarios
    # no deben desplazar automáticamente una asociación local nombre/cuenta.
    emails = set(_EMAIL.findall(query.casefold()))
    entities = []
    if emails:
        entity_query = " ".join(sorted(emails))
        entities = [c for c in _rank(request, eligible, index=index, query=entity_query,
                                     statistics=statistics)
                    if emails.intersection(_EMAIL.findall(c["quote"].casefold()))]
        entities.sort(key=lambda c: (
            len(set(_EMAIL.findall(c["quote"].casefold()))) > 4,
            -c["score"], c["chunk_id"],
        ))
    channels["entity"] = entities
    channels["semantic"] = semantic.rank(query, eligible, limit=40) if semantic else []
    # Revalida IDs e identidad del fragmento incluso para proveedores enchufables.
    authorized = passages.by_id
    channels = {name: [
        {**authorized[row["chunk_id"]], **{key: row[key] for key in (
            ("semantic_score",) if name == "semantic"
            else ("score", "matched_terms", "document_identity_rank")
        ) if key in row}}
        for row in rows if row["chunk_id"] in authorized
        and row["source_id"] == authorized[row["chunk_id"]]["source_id"]
        and row["quote"] == authorized[row["chunk_id"]]["quote"]
    ] for name, rows in channels.items()}
    if capture is not None:
        capture.update(passages=passages, index=index, channels=channels, statistics=statistics)
    selected, seen, counts = [], set(), Counter()
    requested_documents = {c["document_id"] for c in general
                           if c.get("document_identity_rank", 0)}

    def add(row, channel, *, expanded=False):
        if len(selected) >= limit or row["chunk_id"] in seen:
            return False
        document_limit = 8 if expanded else (
            6 if channel in {"document_content", "semantic"} else
            3 if row["document_id"] in requested_documents or channel != "lexical" else 2
        )
        if counts[row["document_id"]] >= document_limit:
            return False
        selected.append({**row, "retrieval_channel": channel})
        seen.add(row["chunk_id"])
        counts[row["document_id"]] += 1
        return True

    # Una ubicación explícita domina las coincidencias léxicas con otros numerales.
    # Cada elemento sigue siendo un candidato original, con su alcance y metadatos.
    for row, channel in _targeted_passages(request, eligible, index=index, passages=passages):
        add(row, channel, expanded=True)
    for row in baseline[:8]:
        if row.get("document_identity_rank", 0):
            add(row, "lexical")
    # Las preguntas por fechas necesitan pasajes con fechas explícitas, no solo
    # apartados que repitan "presentación", "calendario" o "convocatoria".
    for row in _date_passages(
        request, eligible, index=index, postings=statistics[2], passages=passages
    ):
        add(row, "calendar")
    ranked_by_id = {row["chunk_id"]: row for row in general}
    # Reserva el tema del título atómico antes del cupo de contestaciones previas.
    # Así las fórmulas genéricas de otros trámites no ocupan toda la selección.
    for row in _topic_passages(request, eligible, index=index, postings=statistics[2],
                               originals=authorized, passages=passages)[:6]:
        add(ranked_by_id.get(row["chunk_id"], row), "topic")
    # El asunto ayuda a localizar el documento; la pregunta atómica selecciona
    # su contenido. Una portada coincidente no sustituye el pasaje de respuesta.
    for row in _baseline_document_content(request, eligible, index=index, passages=passages):
        add(ranked_by_id.get(row["chunk_id"], row), "document_content")
    # Protege resultados ya útiles: equilibra líderes globales de BM25 y
    # contestaciones previas para que oficios históricos no desplacen la norma #1.
    global_added = 0
    for row in _document_budget(general, 12):
        if add(row, "lexical"):
            global_added += 1
            if global_added >= 4:
                break
    baseline_added = 0
    for row in baseline[:8]:
        if add(row, "lexical"):
            baseline_added += 1
            if baseline_added >= 4:
                break
    if len(selected) >= limit:
        return selected
    # Solo una pareja contigua por consulta: la pregunta atómica sigue dominando.
    # La prioridad de identidad localiza el archivo pedido; no debe esconder la
    # pregunta casi literal de un oficio cuando buscamos su contestación contigua.
    question_chunks = []
    for candidate in passages.historical:
        if _QUESTION.match(candidate["quote"]):
            # Puntuar la pregunta y no todas las respuestas diferentes que puedan
            # compartir su fragmento PDF. Solo se devuelve después el original.
            question_text = re.split(r"\?\s*|\n\s*\n|\bRespuesta\s*:", candidate["quote"],
                                     maxsplit=1, flags=re.IGNORECASE)[0][:900]
            question_chunks.append({**candidate, "quote": question_text})
    anchors = sorted(_rank(request, question_chunks, index=index),
                     key=lambda row: (-row["score"], row["chunk_id"]))
    # Preguntar quién figura en un plan y pedir su copia son objetivos distintos,
    # aunque compartan materia y semestre. Mantener esa intención en la vecindad.
    if re.search(r"\bcopias?\b", query, flags=re.IGNORECASE) and anchors:
        strongest = anchors[0]["score"]
        anchors.sort(key=lambda row: (
            -int(row["score"] >= strongest * .5 and bool(re.match(
                r"^\s*(?:\(?[a-z]\)|\d+[.)])\s*copias?\b", row["quote"], re.IGNORECASE
            ))), -row["score"], row["chunk_id"],
        ))
    query_term_count = max(1, len(set(tokenize(query))))
    top_global_score = general[0]["score"] if general else 0.0
    min_anchor_terms = 2 if query_term_count >= 3 else 1
    for candidate in anchors[:24]:
        matched_count = len(set(candidate.get("matched_terms") or ()))
        term_ratio = matched_count / query_term_count
        # Avoid letting a weakly matched historical Q&A consume up to 8/24 slots
        # when stronger global evidence exists.
        if matched_count < min_anchor_terms:
            continue
        if (
            top_global_score > 0
            and candidate["score"] < top_global_score * 0.35
            and term_ratio < 0.35
        ):
            continue
        anchor = authorized[candidate["chunk_id"]]
        adjacent = _adjacent_answer(anchor, eligible, passages=passages)
        if adjacent and len(adjacent) <= limit - len(selected) + int(anchor["chunk_id"] in seen):
            for row in adjacent:
                add({**row, "adjacent_to": anchor["chunk_id"]}, "adjacent_answer", expanded=True)
            break
    if len(selected) >= limit:
        return selected
    for name, quota in (("identifier", 2), ("entity", 2), ("semantic", 3), ("context", 2)):
        added = 0
        for row in channels[name]:
            added += add(row, name)
            if added >= quota:
                break
    if len(selected) >= limit:
        return selected
    # Fusión por rango: BM25 y coseno no se comparan como si fueran la misma escala.
    fusion, representatives = Counter(), {}
    for name, rows in channels.items():
        counted = set()
        for rank, row in enumerate(rows):
            key = row["chunk_id"]
            if key not in counted:
                fusion[key] += 1 / (60 + rank + 1)
                representatives.setdefault(key, (row, name))
                counted.add(key)
    for key in sorted(fusion, key=lambda key: (-fusion[key], key)):
        row, name = representatives[key]
        add(row, name)
    return selected


def retrieve(request, chunks, limit=24, *, index=None, semantic=None, sector_labels=None):
    """Recupera evidencia y busca pasajes omitidos en los documentos localizados."""
    query = " ".join(str(request.get(key) or "") for key in ("title", "description"))
    ranker = _DocumentPassageRanker(query, semantic, title=str(request.get("title") or ""))
    snapshot = {}
    baseline = _retrieve(
        request,
        chunks,
        limit,
        index=index,
        semantic=semantic,
        snapshot=snapshot,
        sector_labels=sector_labels,
    )
    if not snapshot or limit <= 0:
        return baseline
    passages, index, named_ids = (snapshot[key] for key in ("passages", "index", "named_ids"))
    located = named_ids | {row["source_id"] for row in baseline
                           if row.get("retrieval_channel") == "document_content"}
    # Reuse the exact body rankings of this query. Only rescue a passage the
    # four lexical leaders would miss, at most one per located source.
    sources = [key for key, hits in passages.body_rankings.items()
               if key in located and hits and len(passages.by_source[key]) > 4]
    lexical = [passages.body_rankings[key] for key in sources]
    groups = [passages.by_source[key] for key in sources]
    selected_ids = {row["chunk_id"] for row in baseline}
    bodies = []
    for hits, ranked in zip(lexical, ranker.rank(groups, lexical, index=index, limit=6)):
        seen = selected_ids | {row["chunk_id"] for row in hits[:4]}
        novel = next((row for row in ranked if row["chunk_id"] not in seen), None)
        if novel is not None:
            bodies.append(passages.by_id[novel["chunk_id"]])
    # The baseline already searched the entire calendar. Look for corroborating
    # dates only inside documents located for this authorized request.
    local_calendar = [row for source_id in sorted(located)
                      for row in passages.by_source[source_id]]
    proposals = [{**row, "retrieval_channel": "calendar"} for row in _date_passages(
        request, local_calendar, index=index, prefer_period=True, passages=passages)]
    proposals.extend({**row, "retrieval_channel": "document_content"} for row in bodies)
    promoted = _promote_passages(
        baseline,
        proposals,
        limit=min(24, limit),
        named_ids=named_ids,
        query=_calendar_scope_query(request),
        protected_ids=snapshot.get("protected_ids") or set(),
        passages=passages,
    )
    rescued = _rescue_uncovered_requirements(
        request,
        promoted,
        limit=min(24, limit),
        passages=passages,
        index=index,
        statistics=snapshot.get("statistics"),
        semantic=semantic,
        named_ids=named_ids,
        located=located,
        protected_ids=snapshot.get("protected_ids") or set(),
    )
    selected = _collapse_exact_duplicate_copies(
        rescued, passages=passages, query=_calendar_scope_query(request)
    )
    # These stages use retrieval's token and permission helpers.
    from .source_heading_evidence import aplicar as add_heading_evidence
    from .source_named_work_evidence import aplicar as add_named_work_evidence

    # A shared index can include other collections or the rest of a sector.
    # Only the rows of this retrieval may provide new candidates.
    scoped = _supplemental_corpus(index, chunks, passages.rows, snapshot["statistics"])
    selected = add_heading_evidence(request, selected, scoped, limit=limit)
    return add_named_work_evidence(request, selected, scoped, limit=limit)


def _supplemental_corpus(index, supplied, eligible, statistics):
    complete = (index.chunks is eligible or
                (index.chunks is supplied and isinstance(supplied, (list, tuple))
                 and len(supplied) == len(eligible)))
    if not complete:
        return SimpleNamespace(chunks=eligible)

    def location(row):
        return (row.get("source_id"), row.get("document_id"), row.get("version"), row.get("sha256"),
                row.get("page"), row.get("line_start"), row.get("line_end"))

    cached = getattr(index, "_supplemental_scope", None)
    # Statistics cover IDs, titles, quotes and order. Neighbor lookup also depends
    # on document identity and geometry. Handle callers that edit live row dicts.
    if cached is not None and cached.generation is statistics and all(
        old is row and key == location(row)
        for old, key, row in zip(cached.chunks, cached.locations, eligible, strict=True)
    ):
        return cached
    cached = SimpleNamespace(chunks=eligible, generation=statistics,
                             locations=tuple(map(location, eligible)))
    index._supplemental_scope = cached
    return cached


_REQUIREMENT_FILLER = frozenset({
    "explique", "explicar", "senale", "senalar", "precise", "precisar",
    "identifique", "identificar", "mencione", "mencionar", "detalle", "detallar",
    "aclare", "aclarar", "describa", "describir", "diga", "decir", "saber",
    "conocer", "favor", "respecto", "sobre", "acerca", "relativo", "relacion",
    "quien", "quienes", "cual", "cuales", "como", "cuando", "donde",
    "cuanto", "cuanta", "cuantos", "cuantas", "segun", "conforme", "acorde",
    "mediante", "vigente", "vigentes", "actual", "actuales",
    "establece", "establecen", "dispone", "disponen", "indica", "indican",
    "regula", "regulan", "aplica", "aplican",
    "previsto", "prevista", "previstos", "previstas",
    "puede", "pueden", "debe", "deben", "tiene", "tienen",
})
_REQUIREMENT_DOC_FRAMING = frozenset({
    "estatuto", "reglamento", "acuerdo", "resolucion", "decreto", "manual",
    "protocolo", "ley", "norma", "normativa", "guia", "general", "nacional",
    "institucional", "codigo", "circular", "instructivo",
})
_QUALIFIER_LINK = frozenset({"de", "del", "la", "el", "los", "las", "al"})
_LEADING_PERIOD_FRAMING = re.compile(
    r"^\s*(?:(?:para|en|durante|respecto\s+de(?:l)?)\s+)?"
    r"(?:(?:el|la)\s+)?(?:per[ií]odo|periodo|semestre|convocatoria|a[nñ]o)"
    r"(?:\s+acad[eé]mic[oa])?\s+(?:19|20)\d{2}(?:\s*[-–/]\s*[12])?\s*[,;:\-–]*\s*",
    re.IGNORECASE,
)
_INLINE_PERIOD_FRAMING = re.compile(
    r"\b(?:(?:para|en|durante|de|del)\s+)?(?:(?:el|la)\s+)?"
    r"(?:per[ií]odo|periodo|semestre|convocatoria)(?:\s+acad[eé]mic[oa])?\s+"
    r"(?:19|20)\d{2}(?:\s*[-–/]\s*[12])?\b|"
    r"\b(?:19|20)\d{2}\s*[-–/]\s*[12]\b",
    re.IGNORECASE,
)
_CALENDAR_QUERY_HINT = re.compile(
    r"\b(?:fecha|fechas|calendario|convocatoria|cu[aá]ndo|cronograma)\b",
    re.IGNORECASE,
)
_TEMPORAL_REQUEST = re.compile(
    r"\b(?:cu[aá]ndo|qu[eé]\s+fechas?|fechas?\s+(?:l[ií]mite|m[aá]xima|de\b)|"
    r"plazos?|(?<!en\s)t[eé]rmino|venc[ea]\w*|vigencias?|duraci[oó]n|caduc\w*|"
    r"anticipaci[oó]n|cu[aá]nt[oa]s?\s+(?:tiempo|d[ií]as?|mes(?:es)?|a[nñ]os?|"
    r"semanas?|horas?|semestres?)|d[ií]as?\s+(?:h[aá]biles|calendario))\b",
    re.IGNORECASE,
)
_MONETARY_REQUEST = re.compile(
    r"\b(?:tarifas?|valor(?:es)?|costos?|montos?|precios?|cuotas?|pesos|"
    r"descuentos?|recargos?|multas?|cu[aá]nto\s+(?:cuesta|vale|se\s+paga))\b",
    re.IGNORECASE,
)
_ACTOR_REQUEST = re.compile(
    r"\b(?:qui[eé]n(?:es)?|"
    r"qu[eé]\s+(?:autoridad|dependencia|[oó]rgano|instancia|funcionario|cargo|"
    r"persona|comit[eé]|consejo|entidad)|"
    r"a\s+cargo\s+de\s+qui[eé]n|responsable\s+de)\b",
    re.IGNORECASE,
)
_RECIPIENT_REQUEST = re.compile(
    r"\bante\s+(?:qui[eé]n(?:es)?|qu[eé]\s+(?:autoridad|dependencia|[oó]rgano|"
    r"instancia|funcionario|persona|entidad))\b|"
    r"\ba\s+qui[eé]n(?:es)?\b[^.;!?\n]{0,45}\b(?:dirig|present|envi|remit|entreg|radic)\w*",
    re.IGNORECASE,
)
_QUANTITY_REQUEST = re.compile(
    r"\b(?:cu[aá]nt[oa]s?|porcentajes?|m[ií]nim[oa]s?|m[aá]xim[oa]s?|"
    r"n[uú]mero\s+de|cantidad\s+de|l[ií]mites?)\b",
    re.IGNORECASE,
)
_TEMPORAL_SIGNAL = re.compile(
    r"\b\d+(?:\s*\(\d+\))?\s*(?:d[ií]as?|semanas?|mes(?:es)?|a[nñ]os?|horas?|"
    r"minutos?|semestres?|per[ií]odos?|periodos?)\b|"
    r"\(\d+\)\s*(?:d[ií]as?|semanas?|mes(?:es)?|a[nñ]os?|horas?|minutos?|"
    r"semestres?|per[ií]odos?|periodos?)\b|"
    r"\b(?:un[oa]?|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce|"
    r"trece|catorce|quince|veinte|treinta|cuarenta|cincuenta|sesenta|noventa|"
    r"cien(?:to)?)\s+(?:d[ií]as?|semanas?|mes(?:es)?|a[nñ]os?|horas?|minutos?|"
    r"semestres?|periodos?|per[ií]odos?)\b|"
    r"\b(?:plazo\s+de|t[eé]rmino\s+de|vigencia\s+de|duraci[oó]n\s+de|"
    r"dentro\s+de(?:\s+los)?)\s+(?:un[oa]?|\d+(?:[.,]\d+)?)\b|"
    r"\b\d{1,2}\s+de\s+(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|setiembre|octubre|noviembre|diciembre)\b|"
    r"\b(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|"
    r"octubre|noviembre|diciembre)\s+\d{1,2}\b|"
    r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b|"
    r"\b(?:el|los|del|al|hasta\s+el|desde\s+el|entre\s+el)\s+(?:d[ií]as?\s+)?\d{1,2}\b|"
    r"\b(?:cada\s+(?:a[nñ]o|mes|semestre|per[ií]odo|periodo|d[ií]a|semana)|"
    r"anual(?:mente)?|semestral(?:mente)?|mensual(?:mente)?|diari[oa](?:mente)?|"
    r"al\s+(?:a[nñ]o|mes|semestre|inicio|comienzo|finalizar|vencer)|"
    r"(?:primer[oa]?|segund[oa]?|tercer[oa]?|[uú]ltim[oa]?)\s+"
    r"(?:d[ií]a|semana|mes|semestre|per[ií]odo|periodo|a[nñ]o)|"
    r"antes\s+d(?:e|el)|despu[eé]s\s+d(?:e|el)|a\s+partir\s+d(?:e|el)|"
    r"v[ií]spera|inmediat[oa](?:mente)?|permanente|indefinid[oa]|"
    r"sin\s+l[ií]mite\s+de\s+tiempo|calendario\s+acad[eé]mic[oa]|"
    r"fechas?\s+(?:establecid|fijad|se[nñ]alad|programad|previst)\w*)\b",
    re.IGNORECASE,
)
_MONETARY_SIGNAL = re.compile(
    r"\$\s*\d|"
    r"\d+(?:[.,]\d+)?\s*%|"
    r"\bpor\s+ciento\b|"
    r"\b\d+(?:\s*\(\d+\))?\s*(?:pesos|smmlv|smlmv|uvt|salarios?)\b|"
    r"\(\d+\)\s*(?:pesos|salarios?|%)\b|"
    r"\b(?:un[oa]?|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce|"
    r"trece|catorce|quince|veinte|treinta|cuarenta|cincuenta|sesenta|noventa|"
    r"cien(?:to)?)\s+(?:pesos|salarios?|por\s+ciento)\b|"
    r"\b(?:gratuit[oa]s?|sin\s+costo|exent[oa]s?|exonerad[oa]s?)\b",
    re.IGNORECASE,
)
_ACTOR_SIGNAL = re.compile(
    r"\b(?:firmad|suscrit|rubricad|aprobad|autorizad|expedid|emitid|certificad|"
    r"ordenad|validad|decidid|resuelt|otorgad|concedid|designad|nombrad|"
    r"evaluad|verificad|revisad|refrendad|convocad|presidid|dirigid|elaborad|"
    r"sancionad|impuest|dictaminad|ejecutad|rendid|presentad|interpuest)\w*"
    r"\s+por\s+(?:el|la|los|las)\b|"
    r"\b(?:corresponde|compete|incumbe|pertenece)\s+a(?:l|\s+(?:el|la|los|las))?\b|"
    r"\b(?:a\s+cargo\s+de|bajo\s+(?:la\s+)?responsabilidad\s+de|"
    r"responsable\s+(?:es|ser[aá])|(?:es|son|ser[aá]n?)\s+responsables?\s+de|competencia\s+de|"
    r"potestad\s+de|atribuci[oó]n\s+de)\b|"
    r"\b(?:el|la|los|las)\s+(?!personas?\b|partes?\b)\w{3,}\s+responsables?\b|"
    r"(?<!\bse\s)\b(?:firman|firmar[aá]n?|suscribe[n]?|suscribir[aá]n?|"
    r"rubrica[n]?|autoriza[n]?|autorizar[aá]n?|aprueba[n]?|aprobar[aá]n?|"
    r"certifica[n]?|certificar[aá]n?|expide[n]?|expida[n]?|expedir[aá]n?|"
    r"emite[n]?|emita[n]?|emitir[aá]n?|decide[n]?|decida[n]?|decidir[aá]n?|"
    r"resuelve[n]?|resuelva[n]?|resolver[aá]n?|ordena[n]?|ordene[n]?|ordenar[aá]n?|"
    r"valida[n]?|valide[n]?|validar[aá]n?|avala[n]?|refrenda[n]?|"
    r"otorga[n]?|concede[n]?|designa[n]?|nombra[n]?|convoca[n]?|preside[n]?|"
    r"sanciona[n]?|impone[n]?|verifica[n]?|dictamina[n]?|concept[uú]a[n]?|"
    r"da[n]?\s+fe|dar[aá]n?\s+fe|"
    r"podr[aá]n?\s+(?:solicitar|apelar|interponer|presentar|inscribirse|"
    r"acceder|participar|recurrir)|tienen?\s+derecho)\b",
    re.IGNORECASE,
)
_RECIPIENT_SIGNAL = re.compile(
    r"\bante\s+(?:el|la|los|las)\s+\w{3,}\b|"
    r"\b(?:dirigi[rd]|presenta[rd]|envia[rd]|remiti[rd]|entrega[rd]|radica[rd])\w*\s+"
    r"(?:al|a\s+(?:el|la|los|las))\s+\w{3,}\b", re.IGNORECASE,
)
_UNKNOWN_ACTOR_CLAUSE = re.compile(
    r"¿[^?¿]*\?|\b(?:se\s+desconoce|no\s+se\s+(?:conoce|sabe|indica|especifica|identifica))\s+"
    r"(?:(?:ante|a)\s+)?qui[eé]n(?:es)?\b[^.,;:!?\n]*", re.IGNORECASE,
)
_SIGNATURE_WORD = re.compile(r"(?:(\b\w+)\s+)?\bfirma\b(?:\s+(\w+))?", re.IGNORECASE)
_NOT_A_SUBJECT = frozenset({
    "", "el", "la", "los", "las", "una", "su", "mi", "de", "sin", "con", "para", "por", "que",
    "requiere", "necesita", "falta", "pendiente",
})
_QUANTITY_SIGNAL = re.compile(
    r"\d+(?:[.,]\d+)?\s*%|"
    r"\bpor\s+ciento\b|"
    r"\b\d+(?:\s*\(\d+\))?\s*(?:d[ií]as?|semanas?|mes(?:es)?|a[nñ]os?|horas?|"
    r"minutos?|semestres?|per[ií]odos?|periodos?|cr[eé]ditos?|veces|puntos?|"
    r"libros?|ejemplares?|cupos?|asignaturas?|materias?|cursos?|intentos?|"
    r"oportunidades?|estudiantes?|aspirantes?|faltas?|fallas?)\b|"
    r"\(\d+\)\s*(?:d[ií]as?|semanas?|mes(?:es)?|a[nñ]os?|horas?|minutos?|"
    r"semestres?|per[ií]odos?|periodos?|cr[eé]ditos?|%|veces|puntos?)\b|"
    r"\b(?:un[oa]?|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce|"
    r"trece|catorce|quince|veinte|treinta|cuarenta|cincuenta|sesenta|noventa|"
    r"cien(?:to)?)\s+(?:d[ií]as?|semanas?|mes(?:es)?|a[nñ]os?|horas?|minutos?|"
    r"semestres?|periodos?|per[ií]odos?|cr[eé]ditos?|veces|por\s+ciento|puntos?|"
    r"libros?|ejemplares?|cupos?|asignaturas?|materias?|cursos?)\b|"
    r"\b(?:hasta|m[aá]ximo|m[ií]nimo|menos\s+de|m[aá]s\s+de|al\s+menos|entre|"
    r"superior\s+a|inferior\s+a|igual\s+a|mayor\s+(?:o\s+igual\s+)?a|"
    r"menor\s+(?:o\s+igual\s+)?a|nota\s+de|promedio\s+de|escala\s+de)\s+"
    r"(?:un[oa]?|\d+(?:[.,]\d+)?)\b|"
    r"\bsin\s+l[ií]mite\b",
    re.IGNORECASE,
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n+")


def _spanish_stem(word: str) -> str:
    """Lightweight Spanish inflection stem for coverage matching (never alters quotes)."""
    if len(word) < 5 or not word.isalpha():
        return word
    for suffix in (
        "amiento", "imiento", "aciones", "iciones", "acion", "icion",
        "ando", "iendo", "ados", "adas", "idos", "idas", "ado", "ada", "ido", "ida",
        "aran", "eran", "iran", "aria", "eria", "iria",
        "aron", "eron", "iron", "aban", "ian",
        "an", "en", "ar", "er", "ir",
    ):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    if len(word) >= 5 and word[-1] in "ae":
        return word[:-1]
    if len(word) >= 6 and word[-1] == "o":
        return word[:-1]
    return word


def _terms_matched(targets: set[str], words: set[str]) -> set[str]:
    if not targets or not words:
        return set()
    direct = targets & words
    if len(direct) == len(targets):
        return direct
    word_stems = {_spanish_stem(word) for word in words}
    return {
        term for term in targets
        if term in direct or _spanish_stem(term) in word_stems
    }


def _strip_period_framing(text: str, *, leading_only: bool = False) -> str:
    pattern = _LEADING_PERIOD_FRAMING if leading_only else _INLINE_PERIOD_FRAMING
    cleaned = pattern.sub(" ", str(text or "")).strip()
    return cleaned or str(text or "").strip()


def _requirement_substantive_terms(text: str) -> set[str]:
    cleaned = _strip_period_framing(text, leading_only=False)
    terms = {
        word
        for word in tokenize(_search_words(cleaned))
        if (
            (len(word) >= 3 and not (word.isdigit() and len(word) == 4
                                     and word[:2] in {"19", "20"}))
            or (word.isdigit() and len(word) >= 2 and not (len(word) == 4
                                                           and word[:2] in {"19", "20"}))
        )
        and word not in _REQUIREMENT_FILLER
    }
    if terms:
        return terms
    return {
        word
        for word in tokenize(_search_words(text))
        if len(word) >= 3 and word not in _REQUIREMENT_FILLER
    }


def _clause_head_qualifiers(
    text: str, terms: set[str], unique: set[str]
) -> list[tuple[str, str]]:
    """Extract (head, qualifier) pairs where a content noun takes a unique qualifier."""
    cleaned = _strip_period_framing(text, leading_only=False)
    raw = [word for word in re.findall(r"[a-z0-9]+", _plain_lexical_text(cleaned)) if word]
    pairs: list[tuple[str, str]] = []
    for idx, head_raw in enumerate(raw):
        head_norm = _search_words(head_raw)
        if not head_norm or head_norm not in terms or head_norm in _REQUIREMENT_FILLER:
            continue
        look = idx + 1
        skipped = 0
        while look < len(raw) and raw[look] in _QUALIFIER_LINK and skipped < 2:
            look += 1
            skipped += 1
        if look >= len(raw):
            continue
        qual_norm = _search_words(raw[look])
        if qual_norm and qual_norm in unique and qual_norm != head_norm:
            pairs.append((head_norm, qual_norm))
    return pairs


def _requirement_data_kinds(text: str) -> frozenset[str]:
    kinds = set()
    if _TEMPORAL_REQUEST.search(text):
        kinds.add("temporal")
    if _MONETARY_REQUEST.search(text):
        kinds.add("monetary")
    if _RECIPIENT_REQUEST.search(text):
        kinds.add("recipient")
    elif _ACTOR_REQUEST.search(text):
        kinds.add("actor")
    if not kinds and _QUANTITY_REQUEST.search(text):
        kinds.add("quantity")
    return frozenset(kinds)


def _signature_has_subject(text: str) -> bool:
    # «Firma» can be a field label, a noun or a verb with the subject on either side.
    for previous, following in _SIGNATURE_WORD.findall(text.casefold()):
        if previous != "se" and (
            previous not in _NOT_A_SUBJECT or following in {"el", "la", "los", "las"}
        ):
            return True
    return False


def _passage_signal_kinds(quote: str) -> frozenset[str]:
    kinds = set()
    if _TEMPORAL_SIGNAL.search(quote):
        kinds.add("temporal")
    if _MONETARY_SIGNAL.search(quote):
        kinds.add("monetary")
    identified = _UNKNOWN_ACTOR_CLAUSE.sub("", quote)
    if _ACTOR_SIGNAL.search(identified) or _signature_has_subject(identified):
        kinds.add("actor")
    if _RECIPIENT_SIGNAL.search(identified):
        kinds.add("recipient")
    if _QUANTITY_SIGNAL.search(quote):
        kinds.add("quantity")
    return frozenset(kinds)


def _coalesce_heading_parts(parts: list[str]) -> list[str]:
    """Attach tiny label/heading fragments (<=4 words) to the sentence they introduce."""
    merged: list[str] = []
    pending: list[str] = []
    for part in parts:
        is_short_heading = (
            len(part.split()) <= 4
            and not (_passage_signal_kinds(part) & {"temporal", "monetary", "actor", "recipient"})
        )
        if is_short_heading and len(pending) < 2:
            pending.append(part)
            continue
        if pending:
            merged.append(" ".join([*pending, part]))
            pending.clear()
        else:
            merged.append(part)
    if pending:
        if merged:
            merged[-1] = f"{merged[-1]} {' '.join(pending)}"
        else:
            merged.append(" ".join(pending))
    return merged


def _passage_data_windows(quote: str) -> list[tuple[set[str], frozenset[str]]]:
    raw_parts = [part.strip() for part in _SENTENCE_SPLIT.split(str(quote or "")) if part.strip()]
    parts = _coalesce_heading_parts(raw_parts)
    if len(parts) <= 2:
        joined = " ".join(parts)
        return [(set(tokenize(_search_words(joined))), _passage_signal_kinds(joined))]
    windows = []
    for idx in range(len(parts) - 1):
        pair = f"{parts[idx]} {parts[idx + 1]}"
        windows.append((set(tokenize(_search_words(pair))), _passage_signal_kinds(pair)))
    return windows


def _passage_has_local_data_for_terms(
    windows,
    focus: set[str],
    required_kinds: frozenset[str],
    *,
    required_qualifiers: frozenset[str] = frozenset(),
    other_unique: frozenset[str] = frozenset(),
) -> bool:
    for wterms, wkinds in windows:
        if not (required_kinds <= wkinds):
            continue
        if required_qualifiers and not _terms_matched(set(required_qualifiers), wterms):
            continue
        matched = _terms_matched(focus, wterms)
        if not matched:
            continue
        if required_kinds & {"actor", "recipient"} and len(focus) >= 2:
            needed = 2
            if other_unique and _terms_matched(set(other_unique), wterms):
                needed = max(2, math.ceil(len(focus) * 0.75))
            if len(matched) < min(needed, len(focus)):
                continue
        return True
    return False


def _requirement_covered(
    terms,
    unique,
    candidate_infos,
    *,
    required_kinds=frozenset(),
    required_qualifiers=frozenset(),
    other_unique=frozenset(),
):
    focus = unique or terms
    eligible_sets = [
        rterms
        for rterms, windows in candidate_infos
        if (
            not required_qualifiers
            or _terms_matched(set(required_qualifiers), rterms)
        )
        and (
            not required_kinds
            or _passage_has_local_data_for_terms(
                windows,
                focus,
                required_kinds,
                required_qualifiers=required_qualifiers,
                other_unique=other_unique,
            )
        )
    ]
    if not eligible_sets:
        return False
    if unique:
        needed = min(2, len(unique))
        for rterms in eligible_sets:
            matched = _terms_matched(unique, rterms)
            if other_unique and _terms_matched(set(other_unique), rterms):
                strict_needed = max(needed, math.ceil(len(unique) * 0.75))
                if len(matched) >= min(strict_needed, len(unique)):
                    return True
            elif len(matched) >= needed:
                return True
    return max(len(_terms_matched(terms, rterms)) / len(terms) for rterms in eligible_sets) >= 0.6


def _semantic_batch(semantic, queries, eligible, *, limit=20):
    if not semantic or not queries:
        return [[] for _ in queries]
    rank_many = getattr(semantic, "rank_many", None)
    if callable(rank_many):
        return rank_many(queries, eligible, limit=limit)
    rank = getattr(semantic, "rank", None)
    if callable(rank):
        return [rank(query, eligible, limit=limit) for query in queries]
    return [[] for _ in queries]


def _passage_info_pair(first_quote: str, second_quote: str) -> tuple[set[str], list]:
    combined = f"{first_quote}\n{second_quote}"
    return (
        set(tokenize(_search_words(combined))),
        _passage_data_windows(combined),
    )


def _selection_coverage_infos(rows, body_info, passages):
    """Include forward heading->rule continuation pairs already present in `rows`."""
    infos = [body_info[item["chunk_id"]] for item in rows if item["chunk_id"] in body_info]
    by_id = {item["chunk_id"]: item for item in rows}
    for item in rows:
        item_kinds = _passage_signal_kinds(item["quote"])
        for nxt in _source_continuation(item, passages):
            if nxt["chunk_id"] not in by_id:
                continue
            nxt_row = by_id[nxt["chunk_id"]]
            # A heading precedes its rule; never attach a previous section's
            # rule to a following page that introduces a new heading without new data.
            if _passage_signal_kinds(nxt_row["quote"]) - item_kinds:
                infos.append(_passage_info_pair(item["quote"], nxt_row["quote"]))
    return infos


def _is_rescue_replaceable(old, *, protected_ids, named_ids, anchor_ids=frozenset()):
    return (
        old.get("retrieval_channel") in {"lexical", "context", "semantic"}
        and old["chunk_id"] not in protected_ids
        and old["chunk_id"] not in anchor_ids
        and not old.get("document_identity_rank")
        and old["source_id"] not in named_ids
    )


def _rescue_uncovered_requirements(
    request,
    current,
    *,
    limit,
    passages,
    index,
    statistics,
    semantic,
    named_ids,
    located,
    protected_ids=frozenset(),
):
    """Adaptive per-requirement gap rescue without reserving fixed quotas upfront.

    Only activates when a multi-part request leaves one or more literal
    sub-requirements weakly covered in the already-selected passages. Reuses
    cached corpus statistics and batched semantic ranking; replaces weak
    lexical/context tails first (and non-protected semantic tails only if
    needed) without displacing named sources, targeted hits, continuations,
    protected top semantic hits, or the sole evidence covering another
    sub-requirement.
    """
    if limit < 4 or not current or not passages.rows:
        return current
    raw_reqs = request.get("request_requirements") or build_requirements(request)
    if not isinstance(raw_reqs, list) or len(raw_reqs) < 2:
        return current
    specs = []
    for position, item in enumerate(raw_reqs[:6], 1):
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        terms = _requirement_substantive_terms(text)
        if terms:
            specs.append((
                str(item.get("id") or f"R{position}"),
                text,
                terms,
                _requirement_data_kinds(text),
            ))
    if len(specs) < 2:
        return current

    named_title_terms = set()
    for sid in named_ids:
        siblings = passages.by_source.get(sid)
        if siblings:
            named_title_terms.update(tokenize(_search_words(str(siblings[0].get("title") or ""))))
    doc_framing = _REQUIREMENT_DOC_FRAMING | (named_title_terms & _REQUIREMENT_DOC_FRAMING)

    raw_enriched = []
    for i, (req_id, text, terms, req_kinds) in enumerate(specs):
        other_terms = set().union(*(t for j, (_, _, t, _) in enumerate(specs) if j != i))
        raw_unique = terms - other_terms
        non_doc = raw_unique - doc_framing
        unique = non_doc if non_doc else raw_unique
        raw_enriched.append((req_id, text, terms, unique, req_kinds))

    # Identify contrasting qualifiers on a shared head noun across clauses
    # (e.g., "Consejo de Facultad" vs "Consejo Académico", "plazo de X" vs "plazo de Y").
    head_qualifiers_by_req = [
        _clause_head_qualifiers(text, terms, unique)
        for _, text, terms, unique, _ in raw_enriched
    ]
    qualifiers_by_head: dict[str, set[str]] = defaultdict(set)
    for pairs in head_qualifiers_by_req:
        for head, qual in pairs:
            qualifiers_by_head[head].add(qual)

    enriched = []
    for i, (req_id, text, terms, unique, req_kinds) in enumerate(raw_enriched):
        req_qualifiers = frozenset(
            qual
            for head, qual in head_qualifiers_by_req[i]
            if len(qualifiers_by_head[head]) >= 2
        )
        other_unique = frozenset().union(
            *(u for j, (_, _, _, u, _) in enumerate(raw_enriched) if j != i)
        )
        enriched.append(
            (req_id, text, terms, unique, req_kinds, req_qualifiers, other_unique)
        )

    body_info = {
        row["chunk_id"]: (
            set(tokenize(_search_words(row["quote"]))),
            _passage_data_windows(row["quote"]),
        )
        for row in current
    }
    info_list = _selection_coverage_infos(current, body_info, passages)
    uncovered = []
    covered_specs = []
    for spec in enriched:
        req_id, text, terms, unique, req_kinds, req_quals, other_unique = spec
        if _requirement_covered(
            terms,
            unique,
            info_list,
            required_kinds=req_kinds,
            required_qualifiers=req_quals,
            other_unique=other_unique,
        ):
            covered_specs.append(spec)
        else:
            focus = unique or terms
            best_hits = max(
                (
                    len(_terms_matched(focus, rterms))
                    for rterms, windows in info_list
                    if not req_kinds
                    or _passage_has_local_data_for_terms(
                        windows,
                        focus,
                        req_kinds,
                        required_qualifiers=req_quals,
                        other_unique=other_unique,
                    )
                ),
                default=0,
            )
            uncovered.append((best_hits, spec))
    if not uncovered:
        return current
    if len(current) >= limit and not any(
        _is_rescue_replaceable(old, protected_ids=protected_ids, named_ids=named_ids)
        for old in current
    ):
        return current
    uncovered.sort(key=lambda pair: pair[0])
    targets = [spec for _, spec in uncovered[:4]]

    anchor_text = str(
        (request.get("context") or {}).get("subject") or request.get("title") or ""
    ).strip()
    anchor_tokens = tokenize(anchor_text) if anchor_text else []
    rescue_queries = []
    for _, text, terms, _, req_kinds, _, _ in targets:
        base_query = (
            _strip_period_framing(text, leading_only=True)
            if "temporal" not in req_kinds and not _CALENDAR_QUERY_HINT.search(text)
            else text
        )
        if len(terms) <= 4 and anchor_tokens:
            extra = [word for word in anchor_tokens if word not in terms][:8]
            rescue_queries.append(
                f"{base_query} {' '.join(extra)}".strip() if extra else base_query
            )
        else:
            rescue_queries.append(base_query)

    authorized = passages.by_id
    semantic_batches = _semantic_batch(semantic, rescue_queries, passages.rows, limit=20)
    period_query = _calendar_scope_query(request)
    current_seen = {row["chunk_id"] for row in current}
    per_requirement: list[list[dict[str, Any]]] = []

    for (
        req_id, _, terms, unique, req_kinds, req_quals, other_unique
    ), rescue_query, raw_semantic in zip(targets, rescue_queries, semantic_batches, strict=True):
        lexical_hits = _rank(
            {}, passages.rows, index=index, query=rescue_query, statistics=statistics
        )[:20]
        located_best_rank: dict[str, int] = {}
        located_top_anchors: list[dict[str, Any]] = []
        if located:
            search_query = _search_words(rescue_query, expand=True)
            for sid in sorted(located):
                group = passages.by_source.get(sid)
                if not group:
                    continue
                body = (
                    group
                    if index is not None
                    else [{**row, "title": "", "quote": _search_words(row["quote"])}
                          for row in group]
                )
                ranked_local = _rank_context(body, search_query, index, {}, body=True)[:6]
                for rank_pos, row in enumerate(ranked_local):
                    cid = row["chunk_id"]
                    if cid not in located_best_rank or rank_pos < located_best_rank[cid]:
                        located_best_rank[cid] = rank_pos
                    if rank_pos < 2:
                        located_top_anchors.append(authorized[cid])
        semantic_hits = [
            {**authorized[row["chunk_id"]], "semantic_score": row["semantic_score"]}
            for row in raw_semantic
            if row.get("chunk_id") in authorized
            and row.get("source_id") == authorized[row["chunk_id"]]["source_id"]
            and row.get("quote") == authorized[row["chunk_id"]]["quote"]
            and "semantic_score" in row
        ]
        semantic_top5 = {row["chunk_id"] for row in semantic_hits[:5]}
        fusion = Counter()
        for cid, rank_pos in located_best_rank.items():
            if cid not in current_seen:
                fusion[cid] += 1 / (60 + rank_pos + 1)
        for channel_rows in (lexical_hits, semantic_hits):
            counted = set()
            for rank_pos, row in enumerate(channel_rows):
                cid = row["chunk_id"]
                if cid not in counted and cid not in current_seen:
                    fusion[cid] += 1 / (60 + rank_pos + 1)
                    counted.add(cid)

        focus = unique or terms
        # Check immediate forward continuations for strong heading/intro anchors
        # (both already-selected and top rescue hits) that match the clause's topic
        # without carrying its required data/actor signal on the heading page itself.
        continuation_parent: dict[str, dict[str, Any]] = {}
        if req_kinds:
            anchor_pool: list[tuple[dict[str, Any], float]] = []
            seen_anchors: set[str] = set()
            for rank_pos, row in enumerate(lexical_hits[:5]):
                cid = row["chunk_id"]
                if cid not in seen_anchors:
                    anchor_pool.append((authorized[cid], 1 / (60 + rank_pos + 1)))
                    seen_anchors.add(cid)
            for rank_pos, row in enumerate(semantic_hits[:5]):
                cid = row["chunk_id"]
                if cid not in seen_anchors:
                    anchor_pool.append((authorized[cid], 1 / (60 + rank_pos + 1)))
                    seen_anchors.add(cid)
            for row in located_top_anchors:
                cid = row["chunk_id"]
                if cid not in seen_anchors:
                    anchor_pool.append((row, 1 / (60 + located_best_rank.get(cid, 5) + 1)))
                    seen_anchors.add(cid)
            for row in current:
                cid = row["chunk_id"]
                if cid not in seen_anchors:
                    anchor_pool.append((row, 1 / 64))
                    seen_anchors.add(cid)
            needed_anchor = min(2, len(focus))
            for anchor, base_rrf in anchor_pool:
                a_terms = set(tokenize(_search_words(anchor["quote"])))
                if req_quals and not _terms_matched(set(req_quals), a_terms):
                    continue
                if len(_terms_matched(focus, a_terms)) < needed_anchor:
                    continue
                a_windows = _passage_data_windows(anchor["quote"])
                if _passage_has_local_data_for_terms(
                    a_windows,
                    focus,
                    req_kinds,
                    required_qualifiers=req_quals,
                    other_unique=other_unique,
                ):
                    continue
                for nxt in _source_continuation(anchor, passages):
                    ncid = nxt["chunk_id"]
                    if ncid in current_seen or ncid not in authorized:
                        continue
                    nxt_row = authorized[ncid]
                    if not (req_kinds <= _passage_signal_kinds(nxt_row["quote"])):
                        continue
                    fusion[ncid] += base_rrf
                    continuation_parent.setdefault(ncid, anchor)

        cand_infos: dict[str, tuple[set[str], list]] = {}
        local_data_by_cid: dict[str, bool] = {}
        covers_by_cid: dict[str, bool] = {}
        focus_hits_by_cid: dict[str, int] = {}
        other_conflict_by_cid: dict[str, bool] = {}
        needed_focus = min(2, len(focus))
        for cid in fusion:
            row = authorized[cid]
            parent = continuation_parent.get(cid)
            if parent is not None:
                c_terms, c_windows = _passage_info_pair(parent["quote"], row["quote"])
            else:
                c_terms = set(tokenize(_search_words(row["quote"])))
                c_windows = _passage_data_windows(row["quote"])
            cand_infos[cid] = (c_terms, c_windows)
            matched_focus = _terms_matched(focus, c_terms)
            focus_hits_by_cid[cid] = len(matched_focus)
            local_ok = (
                _passage_has_local_data_for_terms(
                    c_windows,
                    focus,
                    req_kinds,
                    required_qualifiers=req_quals,
                    other_unique=other_unique,
                )
                if req_kinds
                else bool(matched_focus)
            )
            local_data_by_cid[cid] = local_ok
            covers_by_cid[cid] = _requirement_covered(
                terms,
                unique,
                [(c_terms, c_windows)],
                required_kinds=req_kinds,
                required_qualifiers=req_quals,
                other_unique=other_unique,
            )
            other_conflict_by_cid[cid] = bool(
                other_unique
                and _terms_matched(set(other_unique), c_terms)
                and (
                    (req_quals and not _terms_matched(set(req_quals), c_terms))
                    or len(matched_focus) < needed_focus
                )
            )

        chosen = []
        for cid in sorted(
            fusion,
            key=lambda key: (
                _period_concordance(period_query, authorized[key], passages=passages) < 0,
                not covers_by_cid[key],
                bool(req_kinds) and not local_data_by_cid[key],
                other_conflict_by_cid[key],
                authorized[key]["source_id"] not in located,
                -min(3, focus_hits_by_cid[key]),
                bool(_ANNEX_TITLE.match(str(authorized[key].get("title") or ""))),
                -fusion[key],
                authorized[key].get("method") == "ocr",
                key,
            ),
        ):
            row = authorized[cid]
            if req_kinds and not local_data_by_cid[cid] and cid not in semantic_top5:
                continue
            if not focus_hits_by_cid[cid] and cid not in semantic_top5:
                continue
            payload = {
                **row,
                "retrieval_channel": "requirement_rescue",
                "rescued_requirement_id": req_id,
            }
            parent = continuation_parent.get(cid)
            if parent is not None:
                child = (
                    set(tokenize(_search_words(row["quote"]))),
                    _passage_data_windows(row["quote"]),
                )
                if not _requirement_covered(
                    terms, unique, [child], required_kinds=req_kinds,
                    required_qualifiers=req_quals, other_unique=other_unique,
                ):
                    if not covers_by_cid[cid]:
                        continue
                    payload["adjacent_to"] = parent["chunk_id"]
            chosen.append(payload)
            if len(chosen) >= 2:
                break
        per_requirement.append(chosen)

    proposals = []
    for slot in range(2):
        for group in per_requirement:
            if slot < len(group):
                proposals.append(group[slot])
    if not proposals:
        return current

    result = list(current)
    seen = {row["chunk_id"] for row in result}
    rescue_anchors = {
        row["adjacent_to"] for row in (*current, *proposals) if row.get("adjacent_to")
    }
    added = 0
    for row in proposals:
        if row["chunk_id"] in seen:
            continue
        group = [row]
        parent_id = row.get("adjacent_to")
        if parent_id and parent_id not in seen:
            group.insert(0, {
                **authorized[parent_id],
                "retrieval_channel": "requirement_rescue",
                "rescued_requirement_id": row["rescued_requirement_id"],
            })
        document_count = sum(old["document_id"] == row["document_id"] for old in result)
        if added + len(group) > 3 or document_count + len(group) > 8:
            continue
        # Plan both displacements before changing the selection. A dependent rule
        # without its heading cannot establish which event or body the rule covers.
        remaining = list(result)
        while len(remaining) + len(group) > limit:
            removable = []
            for pos, old in enumerate(remaining):
                if not _is_rescue_replaceable(
                    old,
                    protected_ids=protected_ids,
                    named_ids=named_ids,
                    anchor_ids=rescue_anchors,
                ):
                    continue
                remaining_rows = [item for j, item in enumerate(remaining) if j != pos]
                remaining_infos = _selection_coverage_infos(remaining_rows, body_info, passages)
                if any(
                    not _requirement_covered(
                        t,
                        u,
                        remaining_infos,
                        required_kinds=rk,
                        required_qualifiers=rq,
                        other_unique=ou,
                    )
                    for _, _, t, u, rk, rq, ou in covered_specs
                ):
                    continue
                removable.append((pos, old))
            if not removable:
                break
            position, _ = max(
                removable,
                key=lambda pair: (
                    pair[1].get("retrieval_channel") in {"lexical", "context"},
                    pair[1].get("category") in HISTORICAL_CATEGORIES,
                    pair[0],
                ),
            )
            remaining.pop(position)
        if len(remaining) + len(group) > limit:
            continue
        result = remaining + group
        seen = {item["chunk_id"] for item in result}
        for item in group:
            body_info[item["chunk_id"]] = (
                set(tokenize(_search_words(item["quote"]))),
                _passage_data_windows(item["quote"]),
            )
        added += len(group)
    return result


_EXACT_COPY_MIN_CHARS = 240
_ANNEX_TITLE = re.compile(r"^\s*anexos?\b", re.IGNORECASE)
_COPY_ACT_REF = re.compile(
    r"\b(acuerdo|resolucion|decreto|ley|circular|oficio|acta|ordenanza|sentencia)\s+"
    r"(?:(?:[a-z]+\s+){0,4}?)?(?:no\.?|nro\.?|num\.?|numero|#)?\s*(\d+(?:-[a-z0-9]+)*)\b"
)
_COPY_SCOPE_TOKENS = frozenset({
    "pregrado", "posgrado", "postgrado", "maestria", "doctorado", "especializacion",
    "tecnologia", "tecnologico", "presencial", "virtual", "distancia", "semipresencial",
    "hibrido", "hibrida", "nuevos", "antiguos", "reingreso", "transferencia",
    "extranjeros", "egresados", "docentes", "empleados", "extension",
    "medellin", "regiones", "regional", "seccional", "uraba", "oriente", "suroeste",
    "cauca", "magdalena", "occidente", "nordeste", "norte", "apartado", "carmen",
    "andes", "caucasia", "amalfi", "yarumal", "sonson",
    "ingenieria", "derecho", "medicina", "educacion", "artes", "ciencias", "economia",
    "comunicaciones", "enfermeria", "odontologia", "salud", "agrarias",
    "farmaceuticas", "exactas", "sociales", "humanas",
})


def _exact_copy_key(row):
    normalized = " ".join(unicodedata.normalize("NFC", str(row.get("quote") or "")).split())
    return normalized if len(normalized) >= _EXACT_COPY_MIN_CHARS else None


def _is_explicitly_requested_copy(row):
    return bool(
        row.get("document_identity_rank")
        or row.get("retrieval_channel") in {"requested_passage", "document_identity"}
    )


def _copy_provenance(row):
    return {
        "source_id": row.get("source_id"),
        "document_id": row.get("document_id"),
        "title": row.get("title"),
        "page": row.get("page"),
        "line_start": row.get("line_start"),
        "line_end": row.get("line_end"),
        "method": row.get("method"),
    }


def _copy_metadata_signature(row, *, passages=None):
    raw_meta = " ".join(
        str(row.get(key) or "")
        for key in ("title", "filename", "historical_group", "document_date_text")
    )
    spaced = raw_meta.replace("+", " ").replace("_", " ")
    plain_meta = _plain_lexical_text(spaced)
    periods = _row_explicit_periods(row)
    cover_periods = frozenset()
    if passages is not None and row.get("source_id") is not None:
        source_p = passages.source_periods(row["source_id"])
        if source_p:
            periods = periods | source_p
        cover_periods = passages.cover_periods(row["source_id"])
        issuer = passages.source_issuer(row["source_id"])
        dates = passages.source_dates(row["source_id"])
    else:
        issuer = _row_explicit_issuer(row)
        dates = _row_explicit_dates(row)
    years = frozenset(_YEAR_RE.findall(spaced))
    acts = frozenset(
        (kind, num.lstrip("0") or "0") for kind, num in _COPY_ACT_REF.findall(plain_meta)
    )
    scope_tokens = frozenset(
        tok for tok in re.findall(r"[a-z]+", plain_meta) if tok in _COPY_SCOPE_TOKENS
    )
    doc_date = " ".join(_plain_lexical_text(str(row.get("document_date_text") or "")).split())
    return periods, cover_periods, issuer, dates, years, acts, scope_tokens, doc_date


def _same_document_copy_compatible(first, second, *, passages=None):
    """True only when FIAGA can prove both rows belong to the same document & scope.

    Sharing text, title, or an act number is never sufficient on its own to
    discard a page from a distinct file: only an identical ``document_id`` or
    byte-identical ``sha256`` (with compatible case, validity, period, issuer,
    full date, scope, and act metadata) may collapse. Distinct files keep both
    citations and are only ordered by concordance and quality.
    """
    doc_a, doc_b = first.get("document_id"), second.get("document_id")
    same_doc = bool(doc_a and doc_b and doc_a == doc_b)
    sha_a, sha_b = first.get("sha256"), second.get("sha256")
    same_sha = bool(sha_a and sha_b and sha_a == sha_b)
    if not (same_doc or same_sha):
        return False
    if first.get("case_id") != second.get("case_id"):
        return False
    val_a = str(first.get("validity") or "").lower()
    val_b = str(second.get("validity") or "").lower()
    strict_validities = {"current", "repealed", "superseded", "historical"}
    if val_a in strict_validities and val_b in strict_validities and val_a != val_b:
        return False
    if (first.get("validity_from"), first.get("validity_until")) != (
        second.get("validity_from"), second.get("validity_until")
    ):
        return False
    (
        periods_a, _cover_a, issuer_a, dates_a, years_a, acts_a, scope_a, date_a,
    ) = _copy_metadata_signature(first, passages=passages)
    (
        periods_b, _cover_b, issuer_b, dates_b, years_b, acts_b, scope_b, date_b,
    ) = _copy_metadata_signature(second, passages=passages)
    if periods_a != periods_b:
        return False
    if issuer_a != issuer_b and issuer_a and issuer_b:
        return False
    if dates_a != dates_b and dates_a and dates_b:
        return False
    if date_a and date_b and date_a != date_b:
        return False
    if years_a != years_b and years_a and years_b:
        return False
    if scope_a != scope_b and scope_a and scope_b:
        return False
    acts_by_kind_a = defaultdict(set)
    for kind, num in acts_a:
        acts_by_kind_a[kind].add(num)
    acts_by_kind_b = defaultdict(set)
    for kind, num in acts_b:
        acts_by_kind_b[kind].add(num)
    for kind in set(acts_by_kind_a) & set(acts_by_kind_b):
        if acts_by_kind_a[kind].isdisjoint(acts_by_kind_b[kind]):
            return False
    return True


def _exact_copy_quality(row, *, source_counts, query="", passages=None):
    title = str(row.get("title") or row.get("filename") or "")
    period_conc = _period_concordance(query, row, passages=passages) if query else 0
    date_conc = _full_date_concordance(query, row, passages=passages) if query else 0
    issuer_conc = _issuer_concordance(query, row, passages=passages) if query else 0
    return (
        period_conc,
        date_conc,
        issuer_conc,
        row.get("method") == "native" and not row.get("needs_review"),
        row.get("method") == "native",
        row.get("validity") == "current",
        row.get("review_status") == "reviewed",
        row.get("category") not in HISTORICAL_CATEGORIES,
        not bool(_ANNEX_TITLE.match(title)),
        source_counts.get(row.get("source_id"), 0),
    )


def _collapse_exact_duplicate_copies(rows, *, passages=None, query=""):
    """Collapse only proven same-document copies; order distinct-file duplicates safely.

    A page from a distinct file (different ``document_id`` and ``sha256``) is
    never discarded solely because it shares text, title, or an act number.
    Character-identical passages across distinct files keep all citations and
    are ordered in place so the best-matching/canonical source appears first.
    """
    source_counts = Counter(row.get("source_id") for row in rows)
    # A rule may depend on the immediately preceding page. Even identical
    # text elsewhere cannot replace either citation's original coordinates.
    linked_ids = set()
    for row in rows:
        parent = row.get("adjacent_to")
        if parent and parent != row["chunk_id"]:
            linked_ids.update((row["chunk_id"], parent))
    result = []
    by_exact: dict[str, list[int]] = {}
    canonical_for = {}
    for row in rows:
        keep_location = row["chunk_id"] in linked_ids or _is_explicitly_requested_copy(row)
        key = None if keep_location else _exact_copy_key(row)
        matched_index = None
        if key is not None and key in by_exact:
            for candidate_idx in by_exact[key]:
                existing = result[candidate_idx]
                if existing.get("document_id") == row.get("document_id"):
                    matched_index = candidate_idx
                    break
                if _same_document_copy_compatible(existing, row, passages=passages):
                    matched_index = candidate_idx
                    break
        if matched_index is None:
            entry = dict(row)
            if key is not None:
                by_exact.setdefault(key, []).append(len(result))
            result.append(entry)
            continue
        existing = result[matched_index]
        if existing.get("document_id") == row.get("document_id"):
            continue
        if _exact_copy_quality(
            row, source_counts=source_counts, query=query, passages=passages
        ) > _exact_copy_quality(
            existing, source_counts=source_counts, query=query, passages=passages
        ):
            prior_copies = list(existing.get("duplicate_exact_sources") or [])
            prior_copies.append(_copy_provenance(existing))
            canonical_for[existing.get("source_id")] = row.get("source_id")
            result[matched_index] = {**row, "duplicate_exact_sources": prior_copies}
        else:
            canonical_for[row.get("source_id")] = existing.get("source_id")
            existing.setdefault("duplicate_exact_sources", []).append(_copy_provenance(row))
    if canonical_for and passages is not None:
        # Unify remaining passages of a collapsed proven copy into the surviving
        # canonical copy whenever an exact character-identical counterpart exists.
        target_by_quote = {}
        for target_sid in set(canonical_for.values()):
            index_map = {}
            for candidate in passages.by_source.get(target_sid, ()):
                ckey = _exact_copy_key(candidate)
                if ckey is not None and ckey not in index_map:
                    index_map[ckey] = candidate
            target_by_quote[target_sid] = index_map
        used_chunk_ids = {row["chunk_id"] for row in result}
        unified = []
        for row in result:
            target_sid = canonical_for.get(row.get("source_id"))
            if (target_sid and row["chunk_id"] not in linked_ids
                    and not _is_explicitly_requested_copy(row)):
                ckey = _exact_copy_key(row)
                match = target_by_quote.get(target_sid, {}).get(ckey) if ckey else None
                if (
                    match is not None
                    and match["chunk_id"] not in used_chunk_ids
                    and _same_document_copy_compatible(row, match, passages=passages)
                ):
                    used_chunk_ids.discard(row["chunk_id"])
                    used_chunk_ids.add(match["chunk_id"])
                    copies = list(row.get("duplicate_exact_sources") or [])
                    copies.append(_copy_provenance(row))
                    swapped = {
                        **match,
                        "retrieval_channel": row.get("retrieval_channel"),
                        "duplicate_exact_sources": copies,
                    }
                    unified.append(swapped)
                    continue
            unified.append(row)
    else:
        unified = result
    # Order character-identical passages across distinct files by concordance and
    # copy quality in place without dropping any distinct file's citation.
    by_quote_positions: dict[str, list[int]] = defaultdict(list)
    for idx, row in enumerate(unified):
        if row["chunk_id"] in linked_ids:
            continue
        ckey = _exact_copy_key(row)
        if ckey is not None:
            by_quote_positions[ckey].append(idx)
    for positions in by_quote_positions.values():
        if len(positions) < 2:
            continue
        group = [unified[pos] for pos in positions]
        ordered = sorted(
            group,
            key=lambda item: (
                item.get("retrieval_channel") in {"requested_passage", "document_identity"},
                int(item.get("document_identity_rank") or 0),
                *_exact_copy_quality(
                    item, source_counts=source_counts, query=query, passages=passages
                ),
            ),
            reverse=True,
        )
        for pos, item in zip(positions, ordered):
            unified[pos] = item
    return unified


def _promote_passages(
    baseline, proposals, *, limit, named_ids, query, protected_ids=frozenset(), passages=None
):
    """Replace up to four weak rows, including calendar hits for another period."""
    result = list(baseline)
    seen = {row["chunk_id"] for row in result}
    counts = Counter(row["document_id"] for row in result)
    baseline_ids = set(seen)
    added = 0
    for row in proposals:
        if added >= 4 or row["chunk_id"] in seen or counts[row["document_id"]] >= 8:
            continue
        if len(result) >= limit:
            matches_period = (
                row.get("retrieval_channel") == "calendar"
                and _period_concordance(query, row, passages=passages) == 2
            )
            removable = [(i, old) for i, old in enumerate(result)
                         if old["chunk_id"] in baseline_ids
                         and old["chunk_id"] not in protected_ids
                         and not old.get("document_identity_rank")
                         and old["source_id"] not in named_ids
                         and (old.get("retrieval_channel") in {"lexical", "context"}
                              or (matches_period
                                  and old.get("retrieval_channel") in {"calendar", "topic"}
                                  and _period_concordance(query, old, passages=passages) < 0))]
            if not removable:
                continue
            position, replaced = max(removable, key=lambda pair: (
                pair[1].get("retrieval_channel") == "calendar",
                pair[1].get("category") in HISTORICAL_CATEGORIES, pair[0]))
            result.pop(position)
            seen.remove(replaced["chunk_id"])
            counts[replaced["document_id"]] -= 1
        result.append(row)
        seen.add(row["chunk_id"])
        counts[row["document_id"]] += 1
        added += 1
    return result


_BULLET_LINE = re.compile(r"^\s*(?:[-•●◦▪]|\d+[.)]|[a-z][.)])\s+\S")
_ARTICLE_HEADING_LINE = re.compile(
    r"^\s*(?:art[ií]culo|cap[ií]tulo|t[ií]tulo|secci[oó]n)\b", re.IGNORECASE
)
_NORMATIVE_CONTINUATION_LINE = re.compile(
    r"^\s*(?:par[aá]grafo(?:\s+(?:[uú]nico|\d+|transitorio))?\b|"
    r"(?:excepci[oó]n(?:es)?|excepto|salvo|no\s+obstante|sin\s+embargo|"
    r"sin\s+perjuicio|en\s+todo\s+caso|[uú]nicamente)\b|"
    r"(?:literal|numeral)\s+[a-z0-9]+\b)",
    re.IGNORECASE,
)


def _is_normative_continuation(lines):
    """True when a chunk opens with a Parágrafo/exception before any new article."""
    for line in lines[:10]:
        if _ARTICLE_HEADING_LINE.match(line):
            return False
        if _NORMATIVE_CONTINUATION_LINE.match(line):
            return True
    return False


def _retrieve(
    request, chunks, limit=24, *, index=None, semantic=None, snapshot=None, sector_labels=None
):
    context = request.get("context") or {}
    original = context.get("document_context") or {}
    baseline_request = request
    if original.get("origin") == "original_petition":
        related = [f"{entry.get('title') or ''} {entry.get('description') or ''}"
                   for name in ("ancestors", "children", "referenced_requests", "preceding_section")
                   for entry in context.get(name, [])]
        baseline_request = {**request, "retrieval_queries": related,
                            "retrieval_context": "\n".join(related)}
    capture = {}
    baseline = _retrieve_base(
        baseline_request,
        chunks,
        limit,
        index=index,
        semantic=semantic,
        capture=capture,
        sector_labels=sector_labels,
    )
    if not capture or limit <= 0:
        return baseline
    limit = min(24, limit)
    passages, index = capture["passages"], capture["index"]
    period_query = _calendar_scope_query(request)
    baseline = _collapse_exact_duplicate_copies(
        baseline, passages=passages, query=period_query
    )
    seen = {row["chunk_id"] for row in baseline}
    named_ids = _named_scope_sources(request, [rows[0] for rows in passages.by_source.values()])
    if snapshot is not None:
        snapshot.update(
            passages=passages,
            index=index,
            named_ids=named_ids,
            statistics=capture["statistics"],
            protected_ids=set(capture["channels"]["semantic"][:3][i]["chunk_id"]
                              for i in range(min(3, len(capture["channels"]["semantic"])))),
        )
    bodies = ([row for row in _document_content(request, passages.rows, index=index,
                                                passages=passages, named_ids=named_ids)
               if row["source_id"] in named_ids] if named_ids else [])
    deduped_bodies = _collapse_exact_duplicate_copies(
        bodies, passages=passages, query=period_query
    )
    missing_bodies = [
        row for row in deduped_bodies
        if row["chunk_id"] not in seen
        and (
            _is_explicitly_requested_copy(row)
            or not (
                (ckey := _exact_copy_key(row)) is not None
                and any(
                    not _is_explicitly_requested_copy(existing)
                    and _exact_copy_key(existing) == ckey
                    and _same_document_copy_compatible(existing, row, passages=passages)
                    for existing in baseline
                )
            )
        )
    ][:2]
    proposals = []
    semantic_rows = capture["channels"]["semantic"]
    quota = 1 if missing_bodies else 3
    top_semantic_ids = {row["chunk_id"] for row in semantic_rows[:quota]}
    semantic_count = sum(
        1 for row in baseline
        if row.get("retrieval_channel") == "semantic" or row["chunk_id"] in top_semantic_ids
    )
    if semantic_count < quota:
        proposals.extend({**row, "retrieval_channel": "semantic"}
                         for row in semantic_rows if row["chunk_id"] not in seen)
        proposals = proposals[:quota - semantic_count]
    proposals.extend({**row, "retrieval_channel": "document_content"} for row in missing_bodies)
    # The best body of a named policy precedes unrelated historical neighbours.
    # Consider one anchor per source, with both sides when a list or norm spans a cut.
    anchors, anchored = [], set()
    body_anchors = [row for row in baseline if row.get("retrieval_channel") == "document_content"]
    for row in [*bodies, *body_anchors, *baseline]:
        if (row["chunk_id"] in seen or row in missing_bodies) and row["source_id"] not in anchored:
            anchors.append(row)
            anchored.add(row["source_id"])
    neighbours, structural = [], set()
    for anchor in anchors:
        forward = _source_continuation(anchor, passages)
        anchor_lines = [line for line in anchor["quote"].splitlines() if line.strip()]
        anchor_end = anchor_lines[-12:]
        anchor_start = anchor_lines[:10]
        for row in forward:
            beginning = [line for line in row["quote"].splitlines() if line.strip()][:10]
            if (
                (any(_BULLET_LINE.match(line) for line in anchor_end)
                 and any(_BULLET_LINE.match(line) for line in beginning[:8]))
                or _is_normative_continuation(beginning)
            ):
                structural.add(row["chunk_id"])
        # following builds the same original-coordinate ordering used for both directions.
        passages.following(anchor, 1)
        ordered, positions = passages._ordered[anchor["source_id"]]
        position = positions[anchor["chunk_id"]]
        previous = ordered[position - 1] if position else None
        backward = []
        if previous and _source_continuation(previous, passages):
            following = _source_continuation(previous, passages)[0]
            if following["chunk_id"] == anchor["chunk_id"]:
                backward = [{**previous, "adjacent_to": anchor["chunk_id"]}]
                prev_end = [line for line in previous["quote"].splitlines() if line.strip()][-12:]
                if _is_normative_continuation(anchor_start) or (
                    bool(anchor_start)
                    and _BULLET_LINE.match(anchor_start[0])
                    and any(
                        _BULLET_LINE.match(line) or _ARTICLE_HEADING_LINE.match(line)
                        for line in prev_end
                    )
                ):
                    structural.add(previous["chunk_id"])
        options = [row for row in [*forward, *backward] if row["chunk_id"] not in seen]
        # Scope is never used to rank the neighbour's body, only the atomic question.
        query = " ".join(str(request.get(k) or "") for k in ("title", "description"))
        ranked = _rank({}, options, query=query) if options else []
        order = {row["chunk_id"]: i for i, row in enumerate(ranked)}
        options.sort(key=lambda row: order.get(row["chunk_id"], len(order)))
        neighbours.extend({**row, "retrieval_channel": "source_continuation"} for row in options)
    # An expressly named source still leads. A literal list continuing across a
    # cut then precedes generic neighbours, without changing the four-slot cap.
    neighbours.sort(key=lambda row: (row["source_id"] not in named_ids,
                                     row["chunk_id"] not in structural))
    proposals.extend(neighbours)
    result, counts = list(baseline), Counter(row["document_id"] for row in baseline)
    baseline_ids = set(seen)
    added = 0
    for row in proposals:
        if added >= 4 or row["chunk_id"] in seen or counts[row["document_id"]] >= 8:
            continue
        exact_key = None if _is_explicitly_requested_copy(row) else _exact_copy_key(row)
        if exact_key is not None and any(
            not _is_explicitly_requested_copy(existing)
            and _exact_copy_key(existing) == exact_key
            and _same_document_copy_compatible(existing, row, passages=passages)
            for existing in result
        ):
            continue
        if len(result) >= limit:
            removable = [(i, old) for i, old in enumerate(result)
                         if old["chunk_id"] in baseline_ids
                         and old["chunk_id"] not in top_semantic_ids
                         and old.get("retrieval_channel") in {"lexical", "context"}
                         and not old.get("document_identity_rank")
                         and old["source_id"] not in named_ids]
            if not removable:
                continue
            # Prefer replacing a historical lexical tail over an original norm.
            position, replaced = max(removable, key=lambda pair: (
                pair[1].get("category") in HISTORICAL_CATEGORIES, pair[0]))
            result.pop(position)
            seen.remove(replaced["chunk_id"])
            counts[replaced["document_id"]] -= 1
        result.append(row)
        seen.add(row["chunk_id"])
        counts[row["document_id"]] += 1
        added += 1
    return result


def _search_words(text, *, expand=False):
    """Variantes de consulta, nunca cambios al texto citado ni hechos nuevos."""
    words = tokenize(text)
    normalized = []
    for word in words:
        if word.endswith("iones"):
            word = word[:-2]
        elif len(word) > 4 and word.endswith(("as", "os")):
            word = word[:-1]
        normalized.append(word)
    # Equivalencias generales de preguntas informativas, sin respuestas de dominio.
    variants = {"tiempo": "duracion", "porcentaje": "ponderacion peso"}
    extra = [variants[w] for w in normalized if w in variants] if expand else []
    return " ".join(normalized + extra)


_EXPLICIT_DATE = re.compile(
    r"\b\d{1,2}\s+(?:y\s+\d{1,2}\s+)?de\s+"
    r"(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)\b"
    r"|\b\d{1,2}[/.-]\d{1,2}[/.-]\d{4}\b"
)
_EXPLICIT_DATE_CI = re.compile(
    r"\b\d{1,2}(?:\s+(?:y\s+\d{1,2}\s+)?de\s+"
    r"(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)"
    r"|[/.-]\d{1,2}[/.-]\d{4})\b",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"\w+")
_YEAR_RE = re.compile(r"(?<!\d)(?:19|20|21)\d{2}(?!\d)")
_NAMED_MAIL_RE = re.compile(r"\b(?:correo|gmail|fwd|remision|notificacion)\b")


@lru_cache(maxsize=8192)
def _calendar_word_tokens(word):
    """Reutiliza palabras, nunca permisos, resultados ni fragmentos de otro caso."""
    return tuple(tokenize(_search_words(word)))


@lru_cache(maxsize=16384)
def _title_token_counts(title: str) -> Counter[str]:
    return Counter(tokenize(title))


@lru_cache(maxsize=32768)
def _search_tokens_short(text: str) -> tuple[str, ...]:
    return tuple(tokenize(_search_words(text)))


def _search_tokens(text: str) -> tuple[str, ...]:
    return _search_tokens_short(text) if len(text) <= 256 else tuple(tokenize(_search_words(text)))


_TRIMMED_TO_STOPWORD = frozenset(
    word
    for stop in _STOPWORDS
    for word in (
        ((stop + "es",) if stop.endswith("ion") else ())
        + ((stop + "s",) if len(stop) >= 4 and stop.endswith(("a", "o")) else ())
    )
    if word not in _STOPWORDS and not _calendar_word_tokens(word)
)


def _calendar_features(quote):
    if not _EXPLICIT_DATE_CI.search(quote):
        return ()
    features = []
    for match in _EXPLICIT_DATE.finditer(quote.casefold()):
        offset = max(0, match.start() - 180)
        nearby = quote[offset:match.end() + 180]
        words = []
        for word in _WORD_RE.finditer(nearby):
            tokens = _calendar_word_tokens(word[0])
            if tokens:
                distance = max(0, match.start() - offset - word.end(),
                               offset + word.start() - match.end())
                words.append((tokens, distance))
        features.append(words)
    return features


def _calendar_candidates(event, eligible, index, postings=None):
    """A lexical superset of calendar hits, including clipped/raw Unicode words."""
    if index is None or any(word in stopword for word in event for stopword in _STOPWORDS):
        # Raw word boundaries and the 180-character window can expose part of a
        # stopword absent from the index: e.g. "infor" inside "informacion".
        return eligible
    if postings is None:
        postings = index.statistics(eligible)[2]
    positions = set()
    for term, (matches, _) in postings.items():
        # Calendar features split raw Unicode before normalizing and may clip a
        # word at either window edge. The resulting ASCII event (>3 characters)
        # is still a substring of a full lexical token, even when combining
        # marks join words, letters/digits split, or _search_words trims a suffix.
        # Exact-token lookup would lose those hits. Titles may add candidates;
        # unchanged date/window/proximity checks below decide actual relevance.
        if any(word in term for word in event):
            positions.update(matches)
    return (eligible[position] for position in sorted(positions))


def _normalized_passage(row, text, index, prepared, *, body=False):
    if index is None:
        return {**row, "title": "", "quote": _search_words(text)}
    if body:
        # Body statistics read the original title/content key to derive counts.
        return row
    normalized, terms = index.normalized_text(text)
    passage = {**row, "title": "", "quote": normalized}
    prepared[terms_key(passage)] = terms
    return passage


def _rank_context(rows, query, index, prepared, *, body=False):
    if not rows:
        return []
    if body and index is not None:
        return _rank({}, rows, query=query, index=index, statistics=index.body_statistics(rows))
    local = RetrievalIndex(rows, prepared_terms=prepared) if index is not None else None
    return _rank({}, rows, query=query, index=local)


def _calendar_scope_query(request):
    """Use one literal shared period only for calendar ordering and promotion.

    The atomic question wins. Aligned question ranges exclude siblings from the
    original's shared introduction; generated subjects are not original evidence
    of scope. Incomplete or ambiguous context cannot supply a missing period.
    """
    query = " ".join(str(request.get(key) or "") for key in ("title", "description"))
    if re.search(r"(?<!\d)(?:19|20|21)\d{2}(?!\d)", query):
        return query
    context = request.get("context") or {}
    original = context.get("document_context") or {}
    if (context.get("origin") != "same_petition"
            or context.get("target_request_id") != request.get("id")
            or original.get("origin") != "original_petition"
            or original.get("truncated")
            or original.get("unverified_request_reference_count")
            or not any(ref.get("request_id") == request.get("id")
                       for ref in original.get("question_ranges", []))):
        return query
    try:
        shared = "\n".join(_scope_quotes(original))
    except (KeyError, TypeError, AttributeError):
        return query
    periods = _extract_normalized_periods(shared)
    return query + " " + next(iter(periods)) if len(periods) == 1 else query


_TIMEBOUND_IDENTITY = re.compile(
    r"\b(?:calendarios?|cronogramas?|convocatorias?|programaciones?|programacion|"
    r"boletines?|boletin|comunicados?|oficios?|cartas?|correos?|memorandos?|"
    r"informes?|respuestas?|citaciones?|citacion|avisos?)\b"
)
_STANDING_NORM_IDENTITY = re.compile(
    r"\b(?:ley(?:es)?|decretos?|acuerdos?|resoluciones?|resolucion|reglamentos?|"
    r"estatutos?|constitucion|politicas?|manuales?|manual|lineamientos?|directivas?)\b"
)
_ACTA_IDENTITY = re.compile(r"\bactas?\b")


def _is_standing_general_norm(row):
    """A standing regulation can remain applicable years after its enactment.

    Historical artifacts, calendars/calls and session minutes (Actas) remain
    time-bound; a regulation citing its approving Acta in its title still counts
    as a standing norm.
    """
    if row.get("category") not in {"national_norm", "institutional_norm"}:
        return False
    identity = _plain_lexical_text(
        " ".join(str(row.get(key) or "") for key in ("title", "filename", "historical_group"))
    )
    if _TIMEBOUND_IDENTITY.search(identity):
        return False
    acta = _ACTA_IDENTITY.search(identity)
    if acta:
        norm = _STANDING_NORM_IDENTITY.search(identity)
        if not norm or norm.start() > acta.start():
            return False
    return True


@lru_cache(maxsize=256)
def _query_period_scope(query: str):
    requested = _extract_normalized_periods(query)
    requested_years = frozenset(_YEAR_RE.findall(query))
    requested_period_years = tuple(sorted({int(value[:4]) for value in requested}))
    return requested, requested_years, requested_period_years


@lru_cache(maxsize=256)
def _query_date_scope(query: str):
    if not query:
        return frozenset(), frozenset(), frozenset()
    full_dates = _extract_full_dates(query)
    if full_dates:
        return full_dates, frozenset(), frozenset()
    plain = _plain_lexical_text(str(query).replace("+", " ").replace("_", " "))
    day_months = frozenset(
        (_SPANISH_MONTH_NUM[month_name], int(day_s))
        for day_s, month_name in _DAY_MONTH_ES_RE.findall(plain)
        if 1 <= int(day_s) <= 31
    )
    if day_months:
        return frozenset(), day_months, frozenset()
    explicit_days = frozenset(
        int(day_s) for day_s in _EXPLICIT_DAY_RE.findall(plain) if 1 <= int(day_s) <= 31
    )
    return frozenset(), frozenset(), explicit_days


def _full_date_concordance(query: str, row, *, passages=None) -> int:
    """Literal full-date or day hint from title/cover/document_date_text; never drops undated."""
    q_full, q_dm, q_days = _query_date_scope(query)
    if not (q_full or q_dm or q_days):
        return 0
    observed = (
        passages.source_dates(row["source_id"])
        if passages is not None and row.get("source_id") is not None
        else _row_explicit_dates(row)
    )
    if not observed:
        return 0
    if q_full:
        return 2 if q_full.intersection(observed) else -1
    if q_dm:
        obs_dm = {(month, day) for _, month, day in observed}
        return 2 if q_dm.intersection(obs_dm) else -1
    obs_days = {day for _, _, day in observed}
    return 2 if q_days.intersection(obs_days) else -1


def _period_concordance(query, row, *, passages=None):
    """Literal scope hint, never an inference about which date applies.

    A qualified period takes precedence over isolated years (e.g. an act signed
    in one year can set dates for the following period). Standing general norms
    without a conflicting period are not demoted solely for their enactment year.
    Unknown scope remains eligible and the caller retains relevance tie-breaks.
    """
    requested, requested_years, requested_period_years = _query_period_scope(query)
    if not requested and not requested_years:
        return 0
    text = " ".join(str(row.get(key) or "") for key in (
        "title", "filename", "historical_group", "document_date_text", "quote"))
    observed = set(_extract_normalized_periods(text)) | set(_row_explicit_periods(row))
    if passages is not None and row.get("source_id") is not None:
        observed.update(passages.source_periods(row["source_id"]))
    if requested:
        if requested.intersection(observed):
            return 2
        if observed:
            return -1
        # Standing regulations remain applicable across later periods; only
        # demote distant bare years on time-bound or historical sources.
        if _is_standing_general_norm(row):
            return 0
        # A document dated strictly outside the requested period's era (e.g. an
        # act from decades earlier) should not tie with current-era sources.
        observed_years = {int(value) for value in _YEAR_RE.findall(text)}
        if observed_years and not any(
            abs(obs - req) <= 1 for obs in observed_years for req in requested_period_years
        ):
            return -1
        # A bare matching year cannot establish the requested qualified period.
        return 0
    observed_years = set(_YEAR_RE.findall(text))
    if requested_years.intersection(observed_years):
        return 1
    if observed:
        return -1
    if observed_years:
        return 0 if _is_standing_general_norm(row) else -1
    return 0


_ISSUER_GENERIC_WORDS = frozenset({
    "comision", "comite", "consejo", "departamento", "direccion", "facultad",
    "escuela", "instituto", "oficina", "unidad", "dependencia", "secretaria",
    "vicerrectoria", "rectoria", "decanatura", "grupo", "area", "division",
    "coordinacion", "centro", "programa", "sede", "universidad", "nacional",
    "institucional", "general", "academico", "academica", "superior",
    "universitario", "universitaria", "registro", "admision", "admisiones",
})


@lru_cache(maxsize=256)
def _query_known_issuers(query: str) -> tuple[str, frozenset[str]]:
    plain = _normalize_issuer(query)
    return plain, _extract_known_issuers(plain)


def _query_requested_issuers(query: str, *, passages=None) -> frozenset[str]:
    if not query:
        return frozenset()
    plain, known = _query_known_issuers(query)
    catalog_issuers = passages.known_catalog_issuers() if passages is not None else frozenset()
    if not catalog_issuers:
        if len(known) <= 1:
            return known
        return frozenset(
            item for item in known if not any(other != item and item in other for other in known)
        )
    found = set(known)
    catalog_matched = False
    for issuer in catalog_issuers:
        if re.search(rf"\b{re.escape(issuer)}\b", plain):
            found.add(issuer)
            catalog_matched = True
    if not catalog_matched:
        # Allow unambiguous short references to a labeled issuer (e.g. "Historia"
        # for "Comisión de Historia") using tokens unique among catalog issuers.
        plain_words = set(re.findall(r"[a-z]+", plain))
        distinctive_by_issuer: dict[str, set[str]] = {}
        word_counts: Counter[str] = Counter()
        for issuer in catalog_issuers:
            tokens = {
                word
                for word in re.findall(r"[a-z]+", issuer)
                if len(word) >= 4
                and word not in _STOPWORDS
                and word not in _ISSUER_GENERIC_WORDS
            }
            if tokens:
                distinctive_by_issuer[issuer] = tokens
                for word in tokens:
                    word_counts[word] += 1
        for issuer, tokens in distinctive_by_issuer.items():
            unique_tokens = {word for word in tokens if word_counts[word] == 1}
            if unique_tokens and tokens <= plain_words:
                found.add(issuer)
    if len(found) > 1:
        found = {
            item for item in found if not any(other != item and item in other for other in found)
        }
    return frozenset(found)


def _issuer_concordance(query: str, row, *, passages=None) -> int:
    """Literal issuer hint from catalog labels or title/cover; never excludes unknown issuers."""
    requested = _query_requested_issuers(query, passages=passages)
    if not requested:
        return 0
    observed = (
        passages.source_issuer(row["source_id"])
        if passages is not None and row.get("source_id") is not None
        else _row_explicit_issuer(row)
    )
    if observed:
        return 2 if observed in requested else -1
    meta = " ".join(str(row.get(key) or "") for key in ("title", "filename"))
    if requested.intersection(_extract_known_issuers(meta)):
        return 1
    return 0


def _inverse_calendar_query_words(query_terms):
    qterm_to_words = {}
    word_to_qterm = {}
    for term in query_terms:
        forms = []
        candidates = [term]
        if term.endswith("ion"):
            candidates.append(term + "es")
        if len(term) >= 4 and term.endswith(("a", "o")):
            candidates.append(term + "s")
        for form in candidates:
            if _calendar_word_tokens(form) == (term,):
                forms.append(form)
                word_to_qterm[form] = term
        qterm_to_words[term] = tuple(forms)
    return qterm_to_words, word_to_qterm


def _body_row_stats(row, index, qterm_to_words, sorted_query_terms):
    document = index._prepared_terms.get(terms_key(row))
    if document is not None:
        title_counts = _title_token_counts(str(row.get("title", "")))
        doc_len = sum(document.values()) - sum(
            min(document.get(word, 0), count) for word, count in title_counts.items()
        )
        for dropped in _TRIMMED_TO_STOPWORD:
            if dropped in document:
                diff = document[dropped] - title_counts.get(dropped, 0)
                if diff > 0:
                    doc_len -= diff
        tfs = {}
        for term in sorted_query_terms:
            total = 0
            for form in qterm_to_words[term]:
                count = document.get(form, 0)
                if count:
                    diff = count - title_counts.get(form, 0)
                    if diff > 0:
                        total += diff
            if total > 0:
                tfs[term] = total
        return doc_len, tfs
    terms = index.body_context_terms(row)
    return sum(terms.values()), {
        term: terms[term] for term in sorted_query_terms if term in terms
    }


def _select_top_date_passages(
    candidates,
    originals,
    proximity,
    period_query,
    query_text,
    index,
    prepared,
    prefer_period,
    *,
    passages=None,
):
    """Exact top-2 calendar selection avoiding full-vocabulary postings on large sets."""
    sorted_query_terms = sorted(set(tokenize(query_text)))
    if not candidates or not sorted_query_terms:
        return []
    qterm_to_words, word_to_qterm = _inverse_calendar_query_words(sorted_query_terms)

    def has_query_match(row):
        if index is None:
            return any(term in sorted_query_terms for term in tokenize(row["quote"]))
        document = index._prepared_terms.get(terms_key(row))
        if document is not None:
            title_counts = None
            for form in word_to_qterm:
                count = document.get(form, 0)
                if count:
                    if title_counts is None:
                        title_counts = _title_token_counts(str(row.get("title", "")))
                    if count > title_counts.get(form, 0):
                        return True
            return False
        terms = index.body_context_terms(row)
        return any(term in terms for term in sorted_query_terms)

    if prefer_period:
        req_periods, req_years, _ = _query_period_scope(period_query)
        max_conc = 2 if req_periods else (1 if req_years else 0)
    else:
        max_conc = 1

    ordered = sorted(candidates, key=lambda r: proximity[r["chunk_id"]], reverse=True)
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    max_conc_proxs: list[tuple[int, int]] = []
    cutoff_prox: tuple[int, int] | None = None
    for row in ordered:
        cid = row["chunk_id"]
        prox = proximity[cid]
        if cutoff_prox is not None and prox < cutoff_prox:
            break
        conc_raw = _period_concordance(period_query, originals[cid], passages=passages)
        conc_key = conc_raw if prefer_period else int(conc_raw >= 0)
        if not has_query_match(row):
            continue
        key = (conc_key, prox)
        groups.setdefault(key, []).append(row)
        if conc_key == max_conc:
            max_conc_proxs.append(prox)
            if len(max_conc_proxs) >= 2:
                # ordered iterates prox descending, so index 1 is always the 2nd highest.
                cutoff_prox = max_conc_proxs[1]
    if not groups:
        return []
    ordered_keys = sorted(groups, reverse=True)
    first_group = groups[ordered_keys[0]]
    second_group = groups[ordered_keys[1]] if len(ordered_keys) > 1 else []
    if len(first_group) == 1 and len(second_group) <= 1:
        winners = first_group + second_group
        return [originals[row["chunk_id"]] for row in winners]
    # Tie within top-2 (concordance, proximity): break ties with exact BM25 over all candidates.
    if index is None:
        ranked = _rank_context(candidates, query_text, index, prepared, body=True)
        ranked.sort(key=lambda r: (
            _period_concordance(period_query, originals[r["chunk_id"]], passages=passages)
            if prefer_period
            else int(
                _period_concordance(period_query, originals[r["chunk_id"]], passages=passages) >= 0
            ),
            proximity[r["chunk_id"]],
        ), reverse=True)
        return [originals[r["chunk_id"]] for r in ranked[:2]]

    tied_rows = first_group if len(first_group) >= 2 else second_group
    tied_ids = {row["chunk_id"] for row in tied_rows}
    df = Counter()
    total_length = 0
    tied_stats = {}
    for row in candidates:
        doc_len, tfs = _body_row_stats(row, index, qterm_to_words, sorted_query_terms)
        total_length += doc_len
        for term in tfs:
            df[term] += 1
        cid = row["chunk_id"]
        if cid in tied_ids:
            tied_stats[cid] = (doc_len, tfs)
    n_docs = len(candidates)
    average_length = total_length / max(1, n_docs) or 1
    idfs = {
        term: math.log1p((n_docs - df[term] + 0.5) / (df[term] + 0.5))
        for term in sorted_query_terms
        if df[term] > 0
    }

    def bm25_key(row):
        cid = row["chunk_id"]
        doc_len, tfs = tied_stats[cid]
        score = 0.0
        for term in sorted_query_terms:
            count = tfs.get(term, 0)
            if count:
                score += idfs[term] * count * 2.5 / (
                    count + 1.5 * (0.25 + 0.75 * doc_len / average_length)
                )
        return (-round(score, 8), str(cid))

    ranked_tied = sorted(tied_rows, key=bm25_key)
    winners = ranked_tied[:2] if len(first_group) >= 2 else [first_group[0], ranked_tied[0]]
    return [originals[row["chunk_id"]] for row in winners]


def _date_passages(
    request, eligible, *, index=None, postings=None, prefer_period=False, passages=None
):
    """Reserva dos candidatos fechados; no interpreta la fecha ni su vigencia.

    Los fragmentos ya están filtrados por permisos. Se exige una coincidencia
    del asunto de la pregunta cerca de la fecha y se conserva el texto original.
    """
    query = " ".join(str(request.get(k) or "") for k in ("title", "description"))
    period_query = _calendar_scope_query(request)
    words = set(tokenize(_search_words(query)))
    if not words.intersection({"fecha", "calendario"}) and not re.search(
        r"\bcu[aá]ndo\b", query, re.IGNORECASE
    ):
        return []
    generic = {"fecha", "calendario", "cuando", "prevista", "previsto", "previstas",
               "previstos", "presentacion", "informar", "dentro", "convocatoria",
               "periodo", "consulta", "programada", "programado", "solicita",
               "correspondiente", "conocer"}
    event = {w for w in words - generic if len(w) > 3 and not w.isdigit()}
    if not event:
        return []
    candidates, originals, proximity, prepared = [], {}, {}, {}
    for row in _calendar_candidates(event, eligible, index, postings):
        # Tokenizar toda la página diluye la relación. La ventana admite títulos
        # y celdas consecutivas en calendarios extraídos de PDF.
        relations = []
        features = (index.calendar_features(row["quote"]) if index is not None
                    else _calendar_features(row["quote"]))
        for words_near_date in features:
            hits = [
                (tokens[0], distance)
                for tokens, distance in words_near_date
                if (tokens[0] in event if len(tokens) == 1 else any(t in event for t in tokens))
            ]
            if hits:
                relations.append((len({word for word, distance in hits}),
                                  -min(distance for word, distance in hits)))
        if not relations:
            continue
        proximity[row["chunk_id"]] = max(relations)
        originals[row["chunk_id"]] = row
        candidates.append(_normalized_passage(row, row["quote"], index, prepared, body=True))
    return _select_top_date_passages(
        candidates,
        originals,
        proximity,
        period_query,
        _search_words(query, expand=True),
        index,
        prepared,
        prefer_period,
        passages=passages,
    )


def _named_scope_sources(request, rows):
    """Literal document-name clues, with atomic names preceding sibling mentions.

    This only opens a body search. A title mentioned elsewhere in the original
    does not make its rules applicable to the target request.
    """
    atomic = " ".join(str(request.get(key) or "") for key in ("title", "description"))
    original = (request.get("context") or {}).get("document_context") or {}
    scope = str(request.get("retrieval_context") or "")[:6000]
    if original.get("origin") == "original_petition":
        scope += "\n" + "\n".join(str(part.get("quote") or "")
                                   for part in original.get("excerpts", []))[:12000]
    kinds = NORM_DOCUMENT_KINDS | {"instructivo"}
    named_policies = {"reglamento", "estatuto", "manual", "guia", "instructivo"}
    atomic_general_policies = frozenset({
        ("estatuto", "general"),
        ("reglamento", "general"),
    })
    candidates = [row for row in rows if row.get("category") in {
        "national_norm", "institutional_norm", "historical_attachment", "case_evidence"}]

    def matches(text, *, allow_atomic_general=False):
        located = {row["source_id"] for row in named_document_candidates(text, candidates)}
        search_text = _search_words(text)
        present_kinds = kinds.intersection(search_text.split())
        if not present_kinds:
            return located
        words = " " + search_text + " "
        scores, best = {}, Counter()
        for row in candidates:
            names = [str(row.get(key) or "") for key in ("title", "filename")]
            if _NAMED_MAIL_RE.search(_plain_lexical_text(" ".join(names))):
                continue
            for name in names:
                tokens = _search_tokens(name)
                for start, kind in enumerate(tokens):
                    if kind not in present_kinds:
                        continue
                    identity = tokens[start:start + 8]
                    minimum = 1 if kind in named_policies else 2
                    for length in range(min(8, len(identity)), minimum, -1):
                        prefix = identity[:length]
                        distinctive = {w for w in prefix[1:] if w.isalpha()
                                       and w not in {"general", "institucional", "normativa"}}
                        explicit_general = (
                            allow_atomic_general
                            and tuple(prefix) in atomic_general_policies
                            and row.get("category") in {"national_norm", "institutional_norm"}
                        )
                        if (
                            (len(distinctive) >= minimum or explicit_general)
                            and " " + " ".join(prefix) + " " in words
                        ):
                            key = (row["source_id"], kind)
                            scores[key] = max(scores.get(key, 0), length)
                            best[kind] = max(best[kind], length)
                            break
        # A literal "Manual ayudas urbanas" outranks the shared prefix
        # "Manual ayudas" from a sibling rural manual.
        return located | {source for (source, kind), size in scores.items() if size == best[kind]}

    located = matches(atomic, allow_atomic_general=True) or matches(scope)
    if located or original.get("origin") != "original_petition":
        return located
    try:
        # Shared scope only: never combine a type/qualifier from unrelated sibling questions.
        shared = " ".join(_scope_quotes(original))[:12000]
    except (KeyError, TypeError, AttributeError):
        return set()
    shared_words, atomic_words = set(tokenize(_search_words(shared))), set(tokenize(
        _search_words(atomic)))
    requested_kinds = named_policies.intersection(shared_words | atomic_words)
    if {"norma", "normativa", "regla"}.intersection(shared_words | atomic_words):
        requested_kinds.update(named_policies)
    if not requested_kinds:
        return set()
    generic = {"general", "institucional", "normativa", "universitario", "academico",
               "superior", "vigente", "documento", "procedimiento", "pdf"}
    scored, strongest = {}, {}
    for row in candidates:
        for key in ("title", "filename"):
            tokens = _search_tokens(str(row.get(key) or ""))
            for position, kind in enumerate(tokens):
                if kind not in requested_kinds:
                    continue
                # A short qualifier next to the type, not institution names or a
                # long recital elsewhere in the act's title, defines this clue.
                qualifiers = {word for word in tokens[position + 1:position + 3]
                              if word.isalpha() and word not in generic and word not in kinds}
                score = (len(qualifiers & atomic_words), len(qualifiers & shared_words))
                if not any(score):
                    continue
                identity = (row["source_id"], kind)
                scored[identity] = max(scored.get(identity, (0, 0)), score)
                strongest[kind] = max(strongest.get(kind, (0, 0)), score)
    return {source for (source, kind), score in scored.items() if score == strongest[kind]}


class _DocumentPassageRanker:
    """Fuse local ranks without widening document or passage quotas.

    Two lexical leaders stay protected, and a focused-title leader gets one slot.
    Remaining slots use reciprocal ranks from the full question/title/semantics.
    Long descriptions cannot drown out the subject of the requested answer.
    All returned rows are current originals;
    an optional provider cannot inject a revoked, stale or altered citation.
    """

    def __init__(self, query, semantic, *, title=""):
        self.query, self.semantic, self.title = query, semantic, title

    def rank(self, groups, lexical, *, index=None, limit=4):
        originals = {row["chunk_id"]: row for group in groups for row in group}
        if not originals:
            return lexical
        rank = getattr(self.semantic, "rank_passages", None)
        try:
            semantic_rows = (rank(self.query, list(originals.values()), limit=len(originals))
                             if rank is not None else [])
        except Exception:
            # A document-only reranker is optional, just like the global semantic
            # channel. Never lose lexical evidence if its provider fails locally.
            semantic_rows = []
        semantic_by_source, seen = defaultdict(list), set()
        for hit in semantic_rows:
            key = hit.get("chunk_id")
            row = originals.get(key)
            if (row is None or key in seen or hit.get("source_id") != row["source_id"]
                    or hit.get("quote") != row["quote"]):
                continue
            semantic_by_source[row["source_id"]].append(row)
            seen.add(key)
        result = []
        title_query = _search_words(self.title, expand=True)
        focused = len(set(tokenize(title_query))) >= 2 and title_query != _search_words(
            self.query, expand=True)
        for group, body_hits in zip(groups, lexical):
            semantic_hits = semantic_by_source[group[0]["source_id"]] if group else []
            channels = [body_hits]
            title_hits = []
            if focused:
                title_body = group if index is not None else [
                    {**row, "title": "", "quote": _search_words(row["quote"])} for row in group]
                title_hits = _rank_context(title_body, title_query, index, {}, body=True)
                if title_hits:
                    channels.append(title_hits)
            if semantic_hits:
                channels.append(semantic_hits)
            if len(channels) == 1:
                result.append(body_hits[:4])
                continue
            selected = list(body_hits[:2])
            chosen = {row["chunk_id"] for row in selected}
            # Reserve the best focused hit before rank fusion: broad semantic
            # similarity must not drown the actual subject of the atomic title.
            if title_hits and title_hits[0]["chunk_id"] not in chosen:
                key = title_hits[0]["chunk_id"]
                selected.append(originals[key])
                chosen.add(key)
            fusion = Counter()
            for channel in channels:
                for position, row in enumerate(channel, 1):
                    fusion[row["chunk_id"]] += 1 / (10 + position)
            secondary_top = {
                row["chunk_id"] for channel in channels[1:] for row in channel[:4]
            }
            for key in sorted(fusion, key=lambda key: (-fusion[key], key)):
                if key not in chosen and (len(selected) < 4 or key in secondary_top):
                    selected.append(originals[key])
                    chosen.add(key)
                if len(selected) == limit:
                    break
            result.append(selected)
        return result


def _baseline_document_content(request, eligible, *, index=None, passages=None,
                                passage_ranker=None):
    """Recuperación acotada dentro de hasta tres documentos de tema coincidente.

    El corpus ya está filtrado por permisos y versión. El asunto solo localiza
    documentos, nunca se convierte en evidencia ni sustituye la pregunta. Se
    requieren dos términos discriminantes coincidentes en metadatos, y luego
    coincidencia en el cuerpo. Se devuelven las citas originales sin normalizar.
    """
    query = " ".join(str(request.get(k) or "") for k in ("title", "description"))
    subject = str((request.get("context") or {}).get("subject") or "")[:1200]
    if passages is None:
        passages = _PassageGroups(eligible)
    metadata, prepared = [], {}
    for siblings in passages.by_source.values():
        row = siblings[0]
        metadata.append(_normalized_passage(row, " ".join(
            str(row.get(key) or "") for key in ("title", "filename", "historical_group")
        ), index, prepared))
    topic = _search_words(subject or query)
    generic = {"universidad", "institucional", "documento", "respuesta", "consulta", "solicita"}
    terms = {w for w in tokenize(topic) if len(w) >= 3 and w not in generic}
    matches = [row for row in metadata
               if len(terms.intersection(prepared[terms_key(row)] if index is not None
                                         else tokenize(row["quote"]))) >= 2]
    if not matches:
        return []
    # No favorecer documentos largos por repetir su título en cada fragmento.
    ranked = _rank_context(matches, topic, index, prepared)
    period_query = _calendar_scope_query(request)
    has_period = bool(_query_period_scope(period_query)[0])
    has_date = any(_query_date_scope(period_query))
    has_issuer = bool(_query_requested_issuers(period_query, passages=passages))
    if ranked and (has_period or has_date or has_issuer):
        ranked.sort(
            key=lambda row: (
                (
                    -_issuer_concordance(
                        period_query, passages.by_id[row["chunk_id"]], passages=passages
                    )
                    if has_issuer
                    else 0
                ),
                (
                    -_full_date_concordance(
                        period_query, passages.by_id[row["chunk_id"]], passages=passages
                    )
                    if has_date
                    else 0
                ),
                -row["score"],
                (
                    -_period_concordance(
                        period_query, passages.by_id[row["chunk_id"]], passages=passages
                    )
                    if has_period
                    else 0
                ),
                str(row["chunk_id"]),
            )
        )
    documents = ranked[:3]
    result, groups, rankings = [], [], []
    for document in documents:
        body = passages.by_source[document["source_id"]]
        if index is None:
            body = [_normalized_passage(row, row["quote"], index, prepared, body=True)
                    for row in body]
        # Reservar más que los dos primeros: títulos de trámite y referencias
        # al portal pueden puntuar por encima del contenido de la respuesta.
        # El cupo semántico conserva espacio adicional dentro del mismo archivo.
        hits = _rank_context(body, _search_words(query, expand=True),
                             index, prepared, body=True)
        passages.body_rankings[document["source_id"]] = hits
        groups.append(passages.by_source[document["source_id"]])
        rankings.append(hits)
    if passage_ranker is not None:
        rankings = passage_ranker.rank(groups, rankings, index=index)
    for hits in rankings:
        for hit in hits[:4]:
            result.append(passages.by_id[hit["chunk_id"]])
    return result



def _document_content(request, eligible, *, index=None, passages=None, passage_ranker=None,
                       named_ids=None):
    """Recuperación acotada dentro de hasta tres documentos de tema coincidente.

    El corpus ya está filtrado por permisos y versión. El asunto solo localiza
    documentos, nunca se convierte en evidencia ni sustituye la pregunta. Se
    requieren coincidencias en metadatos y luego en el cuerpo. Una norma general
    puede tener solo un término del ámbito en su título; no exigir que su nombre
    enumere el trámite de cada artículo. Las citas se devuelven sin normalizar.
    """
    query = " ".join(str(request.get(k) or "") for k in ("title", "description"))
    subject = str((request.get("context") or {}).get("subject") or "")[:1200]
    if passages is None:
        passages = _PassageGroups(eligible)
    metadata, originals, prepared = [], [], {}
    for siblings in passages.by_source.values():
        row = siblings[0]
        originals.append(row)
        metadata.append(_normalized_passage(row, " ".join(
            str(row.get(key) or "") for key in ("title", "filename", "historical_group")
        ), index, prepared))
    # IDs/dates in a letterhead are not subject matter. Explicit numbered
    # document identities are handled separately rather than matching that year
    # against every act in the catalogue.
    context = " ".join(word for word in tokenize(_search_words(
        str(request.get("retrieval_context") or "")[:6000])) if word.isalpha())
    topic = _search_words(" ".join((subject, context, query)))
    generic = {"universidad", "institucional", "documento", "respuesta", "consulta", "solicita"}
    terms = {w for w in tokenize(topic) if len(w) >= 3 and w not in generic}
    norms = {"national_norm", "institutional_norm"}
    if named_ids is None:
        named_ids = _named_scope_sources(request, originals)
    matches = [row for row in metadata
               if row["source_id"] in named_ids
               or len(terms.intersection(prepared[terms_key(row)] if index is not None
                                         else tokenize(row["quote"])))
               >= (1 if row.get("category") in norms else 2)]
    if not matches:
        return []
    # No favorecer documentos largos por repetir su título en cada fragmento.
    ranked = _rank_context(matches, topic, index, prepared)
    period_query = _calendar_scope_query(request)
    has_period = bool(_query_period_scope(period_query)[0])
    has_date = any(_query_date_scope(period_query))
    has_issuer = bool(_query_requested_issuers(period_query, passages=passages))
    if ranked and (has_period or has_date or has_issuer):
        ranked.sort(
            key=lambda row: (
                (
                    -_issuer_concordance(
                        period_query, passages.by_id[row["chunk_id"]], passages=passages
                    )
                    if has_issuer
                    else 0
                ),
                (
                    -_full_date_concordance(
                        period_query, passages.by_id[row["chunk_id"]], passages=passages
                    )
                    if has_date
                    else 0
                ),
                -row["score"],
                (
                    -_period_concordance(
                        period_query, passages.by_id[row["chunk_id"]], passages=passages
                    )
                    if has_period
                    else 0
                ),
                str(row["chunk_id"]),
            )
        )
    ranked_ids = {row["source_id"] for row in ranked}
    ranked.extend(row for row in matches if row["source_id"] in named_ids - ranked_ids)
    rule_terms = {"reglamento", "estatuto", "norma", "normativa", "manual", "acuerdo",
                  "resolucion", "circular", "instructivo"}
    body_cache = {}

    def body_hits(document):
        source_id = document["source_id"]
        if source_id not in body_cache:
            body = passages.by_source[source_id]
            if index is None:
                body = [_normalized_passage(row, row["quote"], index, prepared, body=True)
                        for row in body]
            body_cache[source_id] = _rank_context(
                body, _search_words(query, expand=True), index, prepared, body=True)
        return body_cache[source_id]

    documents = [row for row in ranked if row["source_id"] in named_ids][:6]
    # A sibling's title with no atomic body match cannot consume a document slot.
    documents = [row for row in documents if body_hits(row)][:2]
    if terms.intersection(rule_terms):
        documents.extend(row for row in ranked if row.get("category") in norms
                         and all(row["source_id"] != d["source_id"] for d in documents))
        documents = documents[:2]
    for row in ranked:
        if all(row["source_id"] != selected["source_id"] for selected in documents):
            documents.append(row)
        if len(documents) == 3:
            break
    hits_by_document = []
    for document in documents:
        # Reservar más que los dos primeros: títulos de trámite y referencias
        # al portal pueden puntuar por encima del contenido de la respuesta.
        # El cupo semántico conserva espacio adicional dentro del mismo archivo.
        hits_by_document.append(body_hits(document))
        passages.body_rankings[document["source_id"]] = hits_by_document[-1]
    if passage_ranker is not None:
        hits_by_document = passage_ranker.rank(
            [passages.by_source[row["source_id"]] for row in documents], hits_by_document,
            index=index)
    # The first document cannot consume every body slot before another is read.
    return [passages.by_id[hits[position]["chunk_id"]] for position in range(4)
            for hits in hits_by_document if position < len(hits)]
