"""LRU del material RA autorizado. El servicio protege la publicación con library.lock."""

from dataclasses import dataclass, replace
from sys import getsizeof

from .source_library import digest
from .source_ra import RAIndex, dense_bytes
from .source_search import DenseCache

MAX_ENTRIES = 2
# Presupuesto de material residente, no del RSS ni de los temporales de una búsqueda.
MAX_RESIDENT_BYTES = 4 * 1024**3


def corpus_key(state):
    # Nunca sustituir la generación del expediente ni sus checkpoints por esta clave.
    # Los tokens de propietarios privados y el ámbito completo siguen en la clave.
    return digest({k: v for k, v in state.items() if k != "case_id"})


def estimate_text_bytes(sources, chunks, compiled):
    """Calcular solo en frío. Se cobran filas compartidas a cada ámbito por separado."""
    # Los pasajes copian superficialmente los metadatos de su fuente. Añadir
    # holgura por las referencias de agrupación, huellas y tablas auxiliares.
    total = sum(getsizeof(s) + sum(map(getsizeof, s.values())) for s in sources)
    total += sum(getsizeof(c) + getsizeof(c["quote"]) + getsizeof(c["chunk_id"]) + 512
                 for c in chunks)
    bm, passages = compiled.lexical, compiled.passages
    for vocab, offsets, positions, values in (bm._postings, passages._postings):
        total += getsizeof(vocab) + sum(map(getsizeof, vocab)) + 32 * len(vocab)
        total += offsets.nbytes + positions.nbytes + values.nbytes
    return (total + bm._lengths.nbytes + bm.weights.nbytes
            + passages._starts.nbytes + passages._scale.nbytes)


@dataclass(frozen=True)
class PreparedCorpus:
    """Material documental, sin preguntas, lecturas ni decisiones del expediente."""

    generation: str
    key: str
    namespace: str
    revision: tuple
    sources: list
    chunks: list
    excluded: str | None
    compiled: RAIndex
    vectors: dict | None
    dense: DenseCache
    shared: bool
    partial_keys: tuple | None
    scope: tuple
    text_bytes: int
    matrix_reserved: bool = True

    def compatible(self, state):
        if self.generation == digest(state):
            return True
        return self.shared and self.key == corpus_key(state)

    def footprint(self):
        if not self.vectors:
            return self.text_bytes, 0
        # FAISS puede crearse después de publicar, en la primera consulta.
        width = next(iter(self.vectors.values())).nbytes
        vectors = getsizeof(self.vectors) + len(self.vectors) * (width + 256)
        matrix = dense_bytes(len(self.compiled.rows), width) if self.matrix_reserved else 0
        return self.text_bytes + vectors, matrix


class ResidentIndexes:
    """El primero se ha utilizado más recientemente. Solo se promueven usos verificados."""

    def __init__(self):
        self.entries = ()

    @property
    def latest(self):
        return self.entries[0] if self.entries else None

    def match(self, state, *, exclusion=None, snapshot=False):
        # La instantánea aún contiene todos los originales. La exclusión del
        # escrito se exige siempre antes de entregar un índice a una búsqueda.
        return next((e for e in self.entries if (snapshot or e.excluded == exclusion)
                     and e.compatible(state)), None)

    def publish(self, entry, matrix_budget):
        # No retener soportes privados de un expediente anterior ni dos
        # revisiones de la misma proyección. No mutar una sesión en curso.
        keep = []
        budget = MAX_RESIDENT_BYTES
        for i, item in enumerate((entry, *self.entries)):
            if i and (
                not item.shared or item.namespace != entry.namespace
                or item.revision[0] != entry.revision[0]
                or (item.scope, item.excluded) == (entry.scope, entry.excluded)
            ):
                continue
            size, matrix = item.footprint()
            if size > budget or item.revision != entry.revision:
                # Un cambio de vectores no invalida los índices léxicos de otros ámbitos.
                item = replace(item, vectors=None, dense=DenseCache())
                size, matrix = item.text_bytes, 0
            elif size + matrix > budget or matrix > matrix_budget:
                # Soltar solo FAISS si los vectores completos verificados aún caben.
                # Una sesión en curso conserva su propia referencia a la matriz.
                item = replace(item, dense=DenseCache(), matrix_reserved=False)
                matrix = 0
            if size > budget:
                continue
            keep.append(item)
            budget -= size + matrix
            matrix_budget -= matrix
            if len(keep) == MAX_ENTRIES:
                break
        self.entries = tuple(keep)

    def discard(self, generation):
        self.entries = tuple(e for e in self.entries if e.generation != generation)

    def clear(self):
        self.entries = ()
