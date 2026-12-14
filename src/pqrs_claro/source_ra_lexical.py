"""Postings y estadísticas BM25 de las filas autorizadas del índice RA."""

from array import array
from collections import Counter
from hashlib import sha256
from math import log1p

import bm25s
import numpy as np
import Stemmer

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
        cached = [prepared.get(terms_key(row)) if prepared else None for row in batch]
        missing = [_document_text(row) for row, value in zip(batch, cached) if value is None]
        diagnostics["computed"] += len(missing)
        diagnostics["prepared_hits"] += len(batch) - len(missing)
        tokens = iter(_tokenize(missing)) if missing else iter(())
        for value in cached:
            yield Counter(next(tokens)) if value is None else value


class BM25:
    def __init__(self, rows, prepared_terms=None):
        self.diagnostics = {"computed": 0, "prepared_hits": 0}
        self.size = len(rows)
        self.vocab = {}
        ids, positions, frequencies = (array("i") for _ in range(3))
        lengths = np.zeros(self.size, dtype=np.int32)
        for i, counts in enumerate(_counts(rows, prepared_terms, self.diagnostics)):
            lengths[i] = sum(counts.values())
            for word, n in counts.items():
                ids.append(self.vocab.setdefault(word, len(self.vocab)))
                positions.append(i)
                frequencies.append(n)
        terms = np.asarray(ids)
        order = np.argsort(terms, kind="stable").astype(np.int32)
        self.positions = np.asarray(positions)[order]
        tf = np.asarray(frequencies)[order].astype(np.float32)
        dfs = np.bincount(terms)
        self.offsets = np.cumsum(np.r_[0, dfs], dtype=np.int32)
        # Una entrada por término y fila. Las filas de cada posting conservan su orden.
        idf = np.array(
            [log1p((self.size - df + 0.5) / (df + 0.5)) for df in dfs.tolist()], dtype=np.float32
        )
        mean = float(lengths.sum()) / max(self.size, 1) or 1.0
        factor = (1.5 * (0.25 + 0.75 * lengths / mean)).astype(np.float32)
        self.weights = np.repeat(idf, dfs) * tf / (tf + factor[self.positions])

    def score(self, words):
        scores = np.zeros(self.size, dtype=np.float32)
        for token, count in words.items():
            i = self.vocab.get(token)
            if i is not None:
                part = slice(self.offsets[i], self.offsets[i + 1])
                scores[self.positions[part]] += count * self.weights[part]
        return scores
