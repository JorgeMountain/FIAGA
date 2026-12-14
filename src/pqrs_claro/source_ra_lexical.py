"""Postings y estadísticas BM25 de las filas autorizadas del índice RA."""

from array import array
from collections import Counter
from hashlib import sha256
from math import log1p

import bm25s
import numpy as np
import Stemmer

from .source_ra_incremental import Postings, merge_postings
from .source_semantic import _document_text

TERMS_VERSION = "ra-bm25s-es-1"


def terms_key(chunk):
    return sha256((TERMS_VERSION + "\n" + _document_text(chunk)).encode("utf-8")).hexdigest()


def _tokenize(texts):
    return bm25s.tokenize(
        texts,
        stopwords="es",
        stemmer=Stemmer.Stemmer("spanish"),
        show_progress=False,
        return_ids=False,
    )


def tokenize(text):
    return _tokenize([text])[0]


def _counts(rows, prepared, diagnostics):
    # Limitar el vocabulario transitorio y la lista de tokens al lote actual.
    for start in range(0, len(rows), 1024):
        batch = rows[start : start + 1024]
        terms = prepared(batch) if callable(prepared) else prepared
        cached = [terms.get(terms_key(row)) if terms else None for row in batch]
        missing = [_document_text(row) for row, value in zip(batch, cached) if value is None]
        diagnostics["computed"] += len(missing)
        diagnostics["prepared_hits"] += len(batch) - len(missing)
        tokens = iter(_tokenize(missing)) if missing else iter(())
        for value in cached:
            yield Counter(next(tokens)) if value is None else value


def _build(rows, prepared_terms, diagnostics):
    vocab = {}
    ids, positions, frequencies = (array("i") for _ in range(3))
    lengths = np.zeros(len(rows), dtype=np.int32)
    for i, counts in enumerate(_counts(rows, prepared_terms, diagnostics)):
        lengths[i] = sum(counts.values())
        for word, n in counts.items():
            ids.append(vocab.setdefault(word, len(vocab)))
            positions.append(i)
            frequencies.append(n)
    terms = np.asarray(ids)
    order = np.argsort(terms, kind="stable").astype(np.int32)
    offsets = np.cumsum(np.r_[0, np.bincount(terms)], dtype=np.int32)
    # Retener el conteo exacto (por lo general un byte), nunca deducirlo de
    # pesos redondeados: al cambiar el corpus cambian el IDF y la media.
    freq = np.asarray(frequencies)
    dtype = np.min_scalar_type(int(freq.max(initial=0)))
    positions = np.asarray(positions)[order]
    return lengths, Postings(vocab, offsets, positions, freq.astype(dtype)[order])


class BM25:
    def __init__(self, rows, prepared_terms=None, *, previous=None, reuse=None):
        self.diagnostics = {"computed": 0, "prepared_hits": 0, "reused": 0}
        self.size = len(rows)
        if previous is None:
            self._lengths, self._postings = _build(rows, prepared_terms, self.diagnostics)
        elif np.array_equal(reuse, np.arange(previous.size)):
            # Al revisar solo metadatos, todas las estadísticas siguen vigentes.
            self.diagnostics["reused"] = self.size
            self._lengths, self._postings = previous._lengths, previous._postings
            self.vocab, self.offsets, self.positions, _ = self._postings
            self.weights = previous.weights
            return
        else:
            retained = np.flatnonzero(reuse >= 0)
            changed = np.flatnonzero(reuse < 0)
            self.diagnostics["reused"] = len(retained)
            lengths, added = _build([rows[i] for i in changed], prepared_terms, self.diagnostics)
            self._lengths = np.empty(self.size, dtype=np.int32)
            self._lengths[retained] = previous._lengths[reuse[retained]]
            self._lengths[changed] = lengths
            old_map = np.full(previous.size, -1, dtype=np.int32)
            old_map[reuse[retained]] = retained
            self._postings = merge_postings(previous._postings, added, old_map, changed)
        self.vocab, self.offsets, self.positions, frequencies = self._postings
        lengths = self._lengths
        dfs = np.diff(self.offsets)
        # Una entrada por término y fila. Las filas de cada posting conservan su orden.
        idf = np.array(
            [log1p((self.size - df + 0.5) / (df + 0.5)) for df in dfs.tolist()], dtype=np.float32
        )
        mean = float(lengths.sum()) / max(self.size, 1) or 1.0
        factor = (1.5 * (0.25 + 0.75 * lengths / mean)).astype(np.float32)
        self.weights = np.repeat(idf, dfs)
        # Acotar los temporales al coexistir el índice anterior y el nuevo.
        for start in range(0, len(self.positions), 131072):
            part = slice(start, start + 131072)
            tf = frequencies[part].astype(np.float32)
            self.weights[part] *= tf
            self.weights[part] /= tf + factor[self.positions[part]]

    def score(self, words):
        scores = np.zeros(self.size, dtype=np.float32)
        for token, count in words.items():
            i = self.vocab.get(token)
            if i is not None:
                part = slice(self.offsets[i], self.offsets[i + 1])
                scores[self.positions[part]] += count * self.weights[part]
        return scores
