"""Localización de artículos y ventanas en pasajes normativos ya autorizados."""

import re
from array import array
from functools import lru_cache

import numpy as np
import Stemmer
from bm25s.tokenization import STOPWORDS_SPANISH

_SECTION = re.compile(r"(?im)(?=^[ \t]*(?:art[ií]culos?|art\.|par[aá]grafos?|cap[ií]tulos?)\s+)")
_WORDS = re.compile(r"[a-záéíóúüñ]{2,}|\d+")
_STOPWORDS = frozenset(STOPWORDS_SPANISH)
_ACCENTS = str.maketrans("áéíóúü", "aeiouu")
_WINDOW = 64
_LIMIT = 256


def _analyzer():
    # El analizador de construcción vive solo hasta terminar el índice. Cada consulta
    # usa su propio stemmer para no compartir estado entre trabajadores.
    stemmer = Stemmer.Stemmer("spanish")

    @lru_cache(maxsize=80_000)
    def stem(token):
        return stemmer.stemWord(token).translate(_ACCENTS)

    def analyze(text):
        return [stem(t) for t in _WORDS.findall(text.lower()) if t not in _STOPWORDS]

    return analyze


def _normalize(values, groups):
    result = np.zeros_like(values, dtype=np.float32)
    for group in groups:
        if len(group):
            scores = values[group]
            maximum = scores.max()
            if maximum > 0:
                result[group] = scores / maximum
    return result


def _top(values, indices):
    scores = values[indices]
    if len(scores) > _LIMIT:
        # Incluir todos los empates del corte antes de ordenar por posición de origen.
        threshold = np.partition(scores, -_LIMIT)[-_LIMIT]
        indices = indices[scores >= threshold]
    indices = indices[values[indices] > 0]
    return indices[np.argsort(-values[indices], kind="stable")[:_LIMIT]]


class PassageIndex:
    """Índice auxiliar en memoria sobre N y P, agrupado por fuente y sin texto original."""

    def __init__(self, rows, channels):
        analyze = _analyzer()
        self._size = len(rows)
        self._vocab = {}
        documents = {}
        row_ids, doc_ids, kinds = array("i"), array("i"), array("B")
        starts, lengths, terms, following = (array("i") for _ in range(4))
        for i, (row, channel) in enumerate(zip(rows, channels, strict=True)):
            if channel not in ("N", "P"):
                continue
            row_ids.append(i)
            doc_ids.append(documents.setdefault(row["source_id"], len(documents)))
            kinds.append(ord(channel))
            starts.append(len(lengths))
            for section in _SECTION.split(row["quote"]):
                tokens = analyze(section)
                for offset in range(0, len(tokens), _WINDOW):
                    unit = tokens[offset : offset + _WINDOW]
                    ids = [self._vocab.setdefault(t, len(self._vocab)) for t in unit]
                    lengths.append(len(ids))
                    terms.extend(ids)
                    following.extend(ids[1:])
                    following.append(-1)
            if len(lengths) == starts[-1]:
                lengths.append(0)

        self._rows = np.asarray(row_ids)
        self._docs = np.asarray(doc_ids)
        self._n_docs = len(documents)
        self._starts = np.asarray(starts)
        self._first = np.flatnonzero(np.diff(self._docs, prepend=-1))
        if not np.array_equal(self._docs[self._first], np.arange(self._n_docs)):
            raise ValueError("Los pasajes deben estar agrupados por fuente.")
        kinds = np.asarray(kinds)
        doc_kinds = kinds[self._first]
        if not np.array_equal(kinds, doc_kinds[self._docs]):
            raise ValueError("Una fuente no puede tener varios canales de búsqueda.")
        self._by_channel = {k: np.flatnonzero(kinds == ord(k)) for k in "NP"}
        self._doc_groups = tuple(np.flatnonzero(doc_kinds == ord(k)) for k in "NP")

        # Índice invertido estable. El sucesor -1 impide formar pares entre dos ventanas.
        terms = np.asarray(terms)
        lengths = np.asarray(lengths)
        order = np.argsort(terms, kind="stable").astype(np.int32)
        self._positions = np.repeat(np.arange(len(lengths), dtype=np.int32), lengths)[order]
        self._following = np.asarray(following)[order]
        self._ptr = np.cumsum(np.r_[0, np.bincount(terms)], dtype=np.int32)
        self._scale = (1 / (0.82 + 0.18 * np.sqrt(lengths / _WINDOW))).astype(np.float32)

    def _matches(self, term, following):
        i = self._vocab.get(term)
        if i is None:
            return None
        block = slice(self._ptr[i], self._ptr[i + 1])
        positions = self._positions[block]
        if following is not None:
            j = self._vocab.get(following)
            if j is None:
                return None
            positions = positions[self._following[block] == j]
        if not len(positions):
            return None
        # La frecuencia de documento inversa se calcula sobre unidades distintas.
        return positions[np.r_[True, positions[1:] != positions[:-1]]]

    def _score(self, title, description):
        analyze = _analyzer()
        weights = {}
        for text, weight in [(description, 1.0), *((t, 2.0) for t in title.split(" · ") if t)]:
            tokens = analyze(text)
            for t in tokens:
                weights[t, None] = max(weight, weights.get((t, None), 0))
            for a, b in zip(tokens, tokens[1:]):
                if a != b:
                    weights[a, b] = max(weight * 1.6, weights.get((a, b), 0))
        scores = np.zeros(len(self._scale), dtype=np.float32)
        for (term, following), weight in weights.items():
            matches = self._matches(term, following)
            if matches is not None:
                idf = min(7.0, np.log1p(len(scores) / len(matches))) ** 0.5
                if term.isdigit() or (following and following.isdigit()):
                    weight *= 0.6
                scores[matches] += weight * idf
        scores *= self._scale
        return np.maximum.reduceat(scores, self._starts), scores

    def _best_three(self, local):
        active = local.copy()
        totals = np.zeros(self._n_docs, dtype=np.float32)
        for weight in (1.0, 0.50, 0.25):
            maxima = np.maximum.reduceat(active, self._first)
            totals += weight * maxima
            if weight > 0.25:
                # Retirar una sola aparición por documento, incluso si hay empate.
                positions = np.flatnonzero(active == maxima[self._docs])
                ids = self._docs[positions]
                active[positions[np.r_[True, ids[1:] != ids[:-1]]]] = 0
        return _normalize(totals, self._doc_groups)

    def written_support(self, scores):
        """Acumula el mejor BM25 por fuente para cada petición del escrito."""
        support = np.zeros(self._n_docs, dtype=np.float32)
        for values in scores:
            if values.shape != (self._size,):
                raise ValueError("Los puntajes BM25 no corresponden a los pasajes.")
            maxima = np.maximum.reduceat(values[self._rows], self._first)
            support += _normalize(maxima, self._doc_groups) ** 3
        return _normalize(support, self._doc_groups)

    def propose(self, title: str, description: str, support):
        """Devuelve por canal la fila original y el desglose de cada coincidencia local."""
        if support.shape != (self._n_docs,):
            raise ValueError("El apoyo del escrito no corresponde a las fuentes del índice.")
        candidates = {"N": [], "P": []}
        if not self._vocab:
            return candidates
        local, scores = self._score(title, description)
        unit = _normalize(local, self._by_channel.values())
        document = self._best_three(local)
        combined = 0.55 * unit + 0.18 * document[self._docs] + 0.27 * support[self._docs]
        combined[local <= 0] = 0
        for channel, rows in self._by_channel.items():
            for i in _top(combined, rows):
                start = self._starts[i]
                stop = self._starts[i + 1] if i + 1 < len(self._starts) else len(scores)
                best = int(np.argmax(scores[start:stop]))
                d = self._docs[i]
                details = dict(
                    valor=float(combined[i]),
                    unidad=float(unit[i]),
                    documento=float(document[d]),
                    escrito=float(support[d]),
                    unidad_en_pasaje=best + 1,
                )
                candidates[channel].append((int(self._rows[i]), details))
        return candidates
