"""Ediciones equivalentes y citas con una fecha explícita cerca del evento consultado."""

import re
from collections import Counter, OrderedDict, defaultdict
from functools import cache
from itertools import islice
from threading import Lock

import numpy as np

from .periods import extract_periods
from .ra_titles import query_text
from .source_ra_lexical import BM25, _tokenize, tokenize
from .source_scope import _EVIDENCE_CATEGORIES, _plain_lexical_text, source_in_scope

_MONTHS = "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre"
_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_MONTH = r"(?:0?[1-9]|1[012])"
_YEAR = r"(?:19|20|21)\d{2}"
_DATE = re.compile(
    rf"\b(?:{_DAY}\s+de\s+(?:{'|'.join(_MONTHS.split())})"
    rf"|{_DAY}[/.-]{_MONTH}[/.-]{_YEAR}|{_YEAR}-{_MONTH}-{_DAY})\b",
    re.IGNORECASE,
)
_WHEN = re.compile(r"\b(?:fechas?|calendarios?|cuando)\b")
_BUDGET = 256
_DATES_PER_PASSAGE = 8
_WINDOW_WORDS = 65536
_WINDOW_ROWS = 4096


@cache
def _date_hints():
    return (*tokenize(_MONTHS), *map(str, range(1900, 2200)))


@cache
def _generic():
    return frozenset(tokenize(
        "fecha calendario cuándo prevista presentación presentar informar convocatoria "
        "periodo período consulta programada solicita correspondiente conocer indicar "
        "establecer realizar efectuar " + _MONTHS
    ))


def _copy_key(row):
    return row["category"], row.get("case_id"), row.get("title"), row["quote"]


def _eligible(request, row):
    return (
        source_in_scope(request, row)
        and row["category"] in _EVIDENCE_CATEGORIES
        and row.get("validity") != "superseded"
        and row.get("is_latest", True)
        and row.get("extraction_status", "ready") in ("ready", "partial")
    )


def _label(labels, row):
    return extract_periods((labels.get(row["source_id"]) or {}).get("period"))


class EditionIndex:
    """Compartir los postings de RA. El período se lee al consultar, jamás se infiere vigencia."""

    def __init__(self, rows, *, lexical=None):
        self.rows = rows
        self.lexical = lexical if lexical is not None else BM25(rows)
        self._copies = {}
        first = {}
        for row in rows:
            key = _copy_key(row)
            original = first.setdefault(key, row)
            if original is not row:
                self._copies.setdefault(key, [original]).append(row)
        # Prefiltro barato. Se confirma la fecha en el cuerpo, no en el título.
        self._dated = np.zeros(len(rows), dtype=np.bool_)
        for term in _date_hints():
            self._dated[self._positions(term)] = True
        self._windows = OrderedDict()
        self._words = 0
        self._lock = Lock()

    def _positions(self, term):
        i = self.lexical.vocab.get(term)
        if i is None:
            return self.lexical.positions[:0]
        start, stop = self.lexical.offsets[i:i + 2]
        return self.lexical.positions[start:stop]

    def _prefer_editions(self, request, result, periods, labels):
        from .source_ra import channel

        # Si ya está entre los 24, el desempate de source_search conserva ambas.
        present = {row["chunk_id"] for row in result}
        groups = defaultdict(list)
        for i, row in enumerate(result):
            key = _copy_key(row)
            if key in self._copies and row["retrieval_channel"] == f"ra_{channel(row)}":
                groups[key, row["retrieval_channel"]].append(i)
        for (key, route), positions in groups.items():
            if any(_label(labels, result[i]) == periods for i in positions):
                continue
            for row in self._copies[key]:
                if (row["chunk_id"] not in present and _label(labels, row) == periods
                        and _eligible(request, row) and route == f"ra_{channel(row)}"):
                    result[positions[0]] = {**row, "retrieval_channel": route}
                    present.add(row["chunk_id"])
                    break

    def _date_windows(self, quotes):
        """Solo rasgos del texto ya autorizado, sin preguntas, etiquetas ni puntuaciones."""
        known = {}
        with self._lock:
            for quote in quotes:
                if quote in self._windows:
                    known[quote] = self._windows[quote]
                    self._windows.move_to_end(quote)

        pending = {}
        windows = []
        for quote in quotes:
            if quote in known or quote in pending:
                continue
            start = len(windows)
            for match in islice(_DATE.finditer(quote), _DATES_PER_PASSAGE):
                windows.append(quote[max(0, match.start() - 100):match.end() + 100])
            pending[quote] = slice(start, len(windows))
        if not pending:
            return known
        # Tokenizar en grupo fuera del bloqueo. Cada sesión decide después qué
        # fechas coinciden con su evento y si el período de la fuente es apto.
        words = [frozenset(w) for w in _tokenize(windows)] if windows else []
        with self._lock:
            for quote, part in pending.items():
                known[quote] = features = tuple(words[part])
                if quote in self._windows:
                    continue
                self._windows[quote] = features
                self._words += sum(map(len, features))
                while self._words > _WINDOW_WORDS or len(self._windows) > _WINDOW_ROWS:
                    _, removed = self._windows.popitem(last=False)
                    self._words -= sum(map(len, removed))
        return known

    def _calendar(self, request, text, periods, labels):
        event = {w for w in tokenize(text) if len(w) > 2 and w.isalpha()} - _generic()
        if not event:
            return None
        # BM25 es positivo precisamente en las filas que contienen un término.
        # Reutilizar esa máscara evita reunir y ordenar de nuevo los postings.
        score = self.lexical.score(Counter(sorted(event)))
        ids = np.flatnonzero(self._dated & (score > 0))
        if not len(ids):
            return None
        # Solo se inspeccionan citas con términos del evento y algún indicio de fecha.
        if len(ids) > _BUDGET:
            values = score[ids]
            threshold = np.partition(values, -_BUDGET)[-_BUDGET]
            better = ids[values > threshold]
            tied = ids[values == threshold][:_BUDGET - len(better)]
            ids = np.concatenate((better, tied))
        ranked = ids[np.argsort(-score[ids], kind="stable")]
        candidates = []
        for i in ranked:
            row = self.rows[i]
            if not _eligible(request, row) or row["category"] == "historical_petition":
                continue
            explicit = _label(labels, row) or extract_periods(row.get("title"))
            if len(periods) == 1 and explicit and periods.isdisjoint(explicit):
                continue
            candidates.append((i, len(periods) == 1 and periods == explicit, row["quote"]))
        windows = self._date_windows([quote for _, _, quote in candidates])
        best = None
        for i, same_period, quote in candidates:
            hits = max((len(event & tokens) for tokens in windows[quote]), default=0)
            if hits:
                rank = same_period, hits, score[i], -int(i)
                if best is None or rank > best:
                    best = rank
        return self.rows[-best[-1]] if best else None

    def supplement(self, request, selected, sector_labels=None):
        from .source_ra import channel

        result = list(selected[:24])
        text = query_text(request)
        periods = extract_periods(text)
        if sector_labels and len(periods) == 1:
            self._prefer_editions(request, result, periods, sector_labels)
        if not _WHEN.search(_plain_lexical_text(text)):
            return result
        dated = self._calendar(request, text, periods, sector_labels or {})
        if not dated or any(row["chunk_id"] == dated["chunk_id"] for row in result):
            return result
        fresh = {**dated, "retrieval_channel": f"ra_{channel(dated)}_calendar"}
        if len(result) < 24:
            result.append(fresh)
        else:
            for i in range(23, 11, -1):
                route = result[i]["retrieval_channel"]
                if not route.endswith(("_reference", "_requirement", "_answer")):
                    result[i] = fresh
                    break
        return result
