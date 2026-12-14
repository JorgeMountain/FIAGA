"""Fusión de índices invertidos sin conservar términos ni filas que salgan del ámbito."""

from typing import NamedTuple

import numpy as np


class Postings(NamedTuple):
    vocab: dict
    offsets: np.ndarray
    positions: np.ndarray
    values: np.ndarray  # Frecuencia BM25 o id del término siguiente en una ventana.


def _ordered(offsets, positions, values):
    # Las listas anteriores y las altas ya suelen venir ordenadas. Solo corregir
    # las listas con inserciones en medio o cambios en el orden físico del catálogo.
    unordered = positions[1:] < positions[:-1]
    unordered[offsets[1:-1] - 1] = False
    for term in np.unique(np.searchsorted(offsets, np.flatnonzero(unordered), side="right") - 1):
        part = slice(offsets[term], offsets[term + 1])
        order = np.argsort(positions[part], kind="stable")
        positions[part] = positions[part][order]
        values[part] = values[part][order]


def merge_postings(old, added, old_map, added_map, *, successors=False):
    """Trasladar filas o ventanas a su posición nueva. El -1 excluye la unidad completa."""
    moved = old_map[old.positions]
    retained = moved >= 0
    counts = np.add.reduceat(retained, old.offsets[:-1], dtype=np.int32)
    # Solo las palabras presentes en las filas retenidas conservan una entrada.
    vocab = {}
    for term, index in old.vocab.items():
        if counts[index]:
            vocab[term] = len(vocab)
    new_ids = np.empty(len(added.vocab), dtype=np.int32)
    for term, index in added.vocab.items():
        new_ids[index] = vocab.setdefault(term, len(vocab))

    sizes = np.zeros(len(vocab), dtype=np.int32)
    sizes[: np.count_nonzero(counts)] = counts[counts > 0]
    extra = np.diff(added.offsets)
    sizes[new_ids] += extra
    offsets = np.cumsum(np.r_[0, sizes], dtype=np.int32)

    # Reservar los últimos lugares de cada lista para las altas. Sin reconstruir
    # ni ordenar un vector global de identificadores por cada ocurrencia.
    dest = np.arange(len(added.positions), dtype=np.int32)
    dest += np.repeat(offsets[new_ids + 1] - added.offsets[1:], extra)
    kept = np.ones(offsets[-1], dtype=bool)
    kept[dest] = False
    positions = np.empty(len(kept), dtype=np.int32)
    positions[kept] = moved[retained]
    positions[dest] = added_map[added.positions]
    del moved

    values = np.empty(len(kept), dtype=np.result_type(old.values, added.values))
    if successors:
        # El término siguiente pertenece a la misma ventana, que se retiene
        # completa. Al remapear el vocabulario se conserva el centinela -1.
        old_ids = np.cumsum(counts > 0, dtype=np.int32) - 1
        values[kept] = np.r_[old_ids, -1][old.values[retained]]
        values[dest] = np.r_[new_ids, -1][added.values]
    else:
        values[kept] = old.values[retained]
        values[dest] = added.values
    _ordered(offsets, positions, values)
    return Postings(vocab, offsets, positions, values)
