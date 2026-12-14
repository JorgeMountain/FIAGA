"""Localización de artículos y ventanas en pasajes normativos ya autorizados."""

import re
from array import array
from functools import lru_cache

import numpy as np
import Stemmer
from bm25s.tokenization import STOPWORDS_SPANISH

from .source_ra_incremental import Postings, merge_postings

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


def _build(rows, selected):
    analyze = _analyzer()
    vocab = {}
    starts, lengths, terms, following = (array("i") for _ in range(4))
    for pos in selected:
        starts.append(len(lengths))
        for section in _SECTION.split(rows[pos]["quote"]):
            tokens = analyze(section)
            for offset in range(0, len(tokens), _WINDOW):
                unit = tokens[offset : offset + _WINDOW]
                ids = [vocab.setdefault(t, len(vocab)) for t in unit]
                lengths.append(len(ids))
                terms.extend(ids)
                following.extend(ids[1:])
                following.append(-1)
        if len(lengths) == starts[-1]:
            lengths.append(0)

    # Índice invertido estable. El sucesor -1 impide formar pares entre dos ventanas.
    terms = np.asarray(terms)
    lengths = np.asarray(lengths)
    order = np.argsort(terms, kind="stable").astype(np.int32)
    positions = np.repeat(np.arange(len(lengths), dtype=np.int32), lengths)[order]
    ptr = np.cumsum(np.r_[0, np.bincount(terms)], dtype=np.int32)
    scale = (1 / (0.82 + 0.18 * np.sqrt(lengths / _WINDOW))).astype(np.float32)
    return np.asarray(starts), scale, Postings(vocab, ptr, positions, np.asarray(following)[order])


def _unit_map(starts, lengths, target):
    # La traslación de una ventana se aplica a todas las ventanas de su pasaje.
    mapped = np.arange(lengths.sum(), dtype=np.int32)
    mapped += np.repeat(target - starts, lengths)
    mapped[np.repeat(target < 0, lengths)] = -1
    return mapped


def _increment(rows, selected, previous, reuse):
    # Una fila que acaba de pasar a N o P no tenía ventanas en el índice anterior.
    lookup = np.full(previous._size + 1, -1, dtype=np.int32)
    lookup[previous._rows] = np.arange(len(previous._rows))
    prior = lookup[reuse[selected]]
    if np.array_equal(prior, np.arange(len(previous._rows))):
        return previous._starts, previous._scale, previous._postings
    keep = prior >= 0
    new_starts, new_scale, added = _build(rows, selected[~keep])
    new_lengths = np.diff(np.r_[new_starts, len(new_scale)])
    old_lengths = np.diff(np.r_[previous._starts, len(previous._scale)])
    lengths = np.empty(len(selected), dtype=np.int32)
    lengths[keep] = old_lengths[prior[keep]]
    lengths[~keep] = new_lengths
    starts = np.cumsum(lengths, dtype=np.int32) - lengths

    target = np.full(len(previous._starts), -1, dtype=np.int32)
    target[prior[keep]] = starts[keep]
    old_map = _unit_map(previous._starts, old_lengths, target)
    added_map = _unit_map(new_starts, new_lengths, starts[~keep])
    valid = old_map >= 0
    scale = np.empty(lengths.sum(), dtype=np.float32)
    scale[old_map[valid]] = previous._scale[valid]
    scale[added_map] = new_scale
    postings = merge_postings(previous._postings, added, old_map, added_map, successors=True)
    return starts, scale, postings


class PassageIndex:
    """Índice auxiliar en memoria sobre N y P, agrupado por fuente y sin texto original."""

    def __init__(self, rows, channels, *, previous=None, reuse=None):
        self._size = len(rows)
        documents = {}
        row_ids, doc_ids, kinds = array("i"), array("i"), array("B")
        for i, (row, channel) in enumerate(zip(rows, channels, strict=True)):
            if channel not in ("N", "P"):
                continue
            row_ids.append(i)
            doc_ids.append(documents.setdefault(row["source_id"], len(documents)))
            kinds.append(ord(channel))

        self._rows = np.asarray(row_ids)
        self._docs = np.asarray(doc_ids)
        self._n_docs = len(documents)
        self._first = np.flatnonzero(np.diff(self._docs, prepend=-1))
        if not np.array_equal(self._docs[self._first], np.arange(self._n_docs)):
            raise ValueError("Los pasajes deben estar agrupados por fuente.")
        kinds = np.asarray(kinds)
        doc_kinds = kinds[self._first]
        if not np.array_equal(kinds, doc_kinds[self._docs]):
            raise ValueError("Una fuente no puede tener varios canales de búsqueda.")
        self._by_channel = {k: np.flatnonzero(kinds == ord(k)) for k in "NP"}
        self._doc_groups = tuple(np.flatnonzero(doc_kinds == ord(k)) for k in "NP")

        if previous is None:
            self._starts, self._scale, self._postings = _build(rows, self._rows)
        else:
            self._starts, self._scale, self._postings = _increment(
                rows, self._rows, previous, reuse
            )
        self._vocab, self._ptr, self._positions, self._following = self._postings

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

    def phrase_rows(self, pair, *, limit=256):
        """Posiciones físicas de una frase breve, sin recorrer las fuentes por consulta."""
        units = self._matches(*pair)
        if units is None or len(units) > limit:
            return ()
        indexes = np.searchsorted(self._starts, units, side="right") - 1
        return self._rows[indexes[np.r_[True, indexes[1:] != indexes[:-1]]]].tolist()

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

    def _candidates(self, title, description, support):
        if support.shape != (self._n_docs,):
            raise ValueError("El apoyo del escrito no corresponde a las fuentes del índice.")
        if not self._vocab:
            return
        local, scores = self._score(title, description)
        unit = _normalize(local, self._by_channel.values())
        document = self._best_three(local)
        combined = 0.55 * unit + 0.18 * document[self._docs] + 0.27 * support[self._docs]
        combined[local <= 0] = 0
        for channel, rows in self._by_channel.items():
            yield channel, _top(combined, rows), unit, document, combined, scores

    def bonuses(self, title: str, description: str, support):
        """Solo los valores usados al ordenar. Mismo orden de operaciones en doble precisión."""
        result = {}
        for channel, ids, unit, document, _, _ in self._candidates(title, description, support):
            docs = self._docs[ids]
            values = (
                0.20 * unit[ids].astype(np.float64)
                + 0.10 * document[docs].astype(np.float64)
                + 0.15 * support[docs].astype(np.float64)
            )
            result[channel] = self._rows[ids], values
        return result

    def propose(self, title: str, description: str, support):
        """Desglose para diagnóstico. Solo aquí se localiza la ventana dentro de cada pasaje."""
        candidates = {"N": [], "P": []}
        for channel, ids, unit, document, combined, scores in self._candidates(
            title, description, support
        ):
            for i in ids:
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
