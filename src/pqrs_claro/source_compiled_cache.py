"""Dos índices locales de ámbitos compartidos. Sin citas ni estado de consultas."""

import hashlib
import os
import re
import struct
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np

from .source_ra import RAIndex, channel
from .source_ra_incremental import Postings
from .source_ra_lexical import TERMS_VERSION
from .source_scope import _EVIDENCE_CATEGORIES, HISTORICAL_CATEGORIES

_FILE = "compiled.ra"
# Nombres fijos, ajenos al expediente. La primera ranura conserva el formato anterior.
_FILES = (_FILE, "compiled-2.ra")
MAX_FILE_BYTES = 512 * 1024**2
_MAGIC = b"FIAGA-RA-1\0" + TERMS_VERSION.encode("ascii")
_LENGTH = struct.Struct("<Q")
_TERM = re.compile(r"\w+")


def _require(ok):
    if not ok:
        raise ValueError("Índice RA incompatible")


def _header(key):
    _require(isinstance(key, str) and key)
    return _MAGIC + hashlib.sha256(key.encode()).digest()


def _scope(rows, compiled=None):
    """El llamador autoriza las filas. Un índice nunca puede ampliar esa selección."""
    signature = hashlib.sha256()
    size = 0
    selected = []
    if compiled is not None:
        _require(len(rows) == compiled.lexical.size == compiled.passages._size)
    for i, row in enumerate(rows):
        category = row["category"]
        kind = channel(row)
        _require(row.get("case_id") is None and kind != "E" and category in _EVIDENCE_CATEGORIES)
        _require(category not in HISTORICAL_CATEGORIES or row.get("collection_id"))
        _require(row.get("is_latest", True) and row.get("validity") != "superseded")
        _require(row.get("extraction_status", "ready") in ("ready", "partial"))
        title, quote = row.get("title", ""), row["quote"]
        if compiled is not None:
            _require(title == compiled._titles[i] and quote == compiled._quotes[i])
            _require(compiled.labels[i] == kind)
        if kind in ("N", "P"):
            selected.append(i)
        # Longitudes explícitas separan campos aun con saltos de línea o NUL en el texto.
        meta = repr(
            (
                row["source_id"],
                row["chunk_id"],
                row.get("page"),
                row.get("line_start"),
                row.get("line_end"),
                row.get("collection_id"),
                row.get("version"),
                row.get("sha256"),
                category,
                kind,
                title,
            )
        ).encode()
        text = quote.encode()
        for value in (meta, text):
            signature.update(_LENGTH.pack(len(value)))
            signature.update(value)
            size += len(value)
    return signature.digest(), max(size, 1), np.asarray(selected, dtype=np.int32)


def _blocks(compiled):
    lexical, passages = compiled.lexical, compiled.passages
    yield lexical._lengths
    yield lexical.weights
    yield passages._starts
    yield passages._scale
    for vocab, offsets, positions, values in (lexical._postings, passages._postings):
        # No aceptar frases, espacios ni separadores de un diccionario externo.
        _require(all(i == j and _TERM.fullmatch(t) for i, (t, j) in enumerate(vocab.items())))
        yield "\n".join(vocab).encode()
        yield offsets
        yield positions
        yield values


def _slots(directory, *, multiple):
    for name in (_FILES if multiple else (_FILE,)):
        path = directory / name
        try:
            if not path.is_symlink():
                yield path
        except OSError:
            continue


def _destination(directory, header, *, multiple):
    # La consulta de cabecera solo sirve para elegir qué archivo reemplazar.
    # El lector siempre comprueba el contenido completo y todas las filas.
    options = []
    for path in _slots(directory, multiple=multiple):
        if not path.exists():
            options.append((-1, path))
        elif path.is_file():
            with path.open("rb") as stream:
                if stream.read(len(header)) == header:
                    return path
                info = os.fstat(stream.fileno())
                age = info.st_mtime_ns if len(header) < info.st_size <= MAX_FILE_BYTES else -1
                options.append((age, path))
    return min(options, key=lambda item: item[0])[1]


def _touch(path):
    # No depender de atime, normalmente desactivado en Windows.
    try:
        if not path.is_symlink():
            os.utime(path, None)
    except OSError:
        pass


def touch_compiled(directory: Path, key: str):
    """Un acierto en RAM cuenta también para la expulsión LRU en el próximo guardado."""
    header = _header(key)
    try:
        for path in _slots(directory, multiple=True):
            if path.is_file():
                with path.open("rb") as stream:
                    if stream.read(len(header)) != header:
                        continue
                _touch(path)
                break
    except OSError:
        pass


def save_compiled(directory: Path, key: str, compiled: RAIndex, *, multiple=False) -> bool:
    """Publicar atómicamente. El modo de un archivo se conserva para exportaciones."""
    temporary = None
    try:
        header = _header(key)
        scope, _, _ = _scope(compiled.rows, compiled)
        directory.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with NamedTemporaryFile(dir=directory, prefix=".ra-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(header + scope)
            digest.update(header + scope)
            for block in _blocks(compiled):
                if isinstance(block, np.ndarray):
                    _require(block.dtype.str in ("<i4", "<f4", "|u1", "<u2", "<u4"))
                data = memoryview(block).cast("B")
                length = _LENGTH.pack(len(data))
                _require(stream.tell() + len(length) + len(data) + digest.digest_size
                         <= MAX_FILE_BYTES)
                stream.write(length)
                stream.write(data)
                digest.update(length)
                digest.update(data)
            stream.write(digest.digest())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, _destination(directory, header, multiple=multiple))
        temporary = None
        return True
    except (OSError, ValueError, TypeError, KeyError, IndexError, MemoryError, OverflowError):
        return False
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _read(stream, key, rows):
    header = _header(key)
    _require(stream.read(len(header)) == header)
    scope, limit, selected = _scope(rows)
    _require(stream.read(len(scope)) == scope)
    digest = hashlib.sha256(header + scope)
    end = os.fstat(stream.fileno()).st_size - digest.digest_size

    def block():
        prefix = stream.read(_LENGTH.size)
        _require(len(prefix) == _LENGTH.size)
        (size,) = _LENGTH.unpack(prefix)
        # Limitar cada lectura por los datos autorizados, nunca por la cabecera sola.
        _require(size <= 8 * limit and stream.tell() + size <= end)
        data = stream.read(size)
        _require(len(data) == size)
        digest.update(prefix)
        digest.update(data)
        return data

    def numbers(dtype="<i4"):
        # Formato cerrado. Solo vectores numéricos, sin tipos de objeto ni pickle.
        return np.frombuffer(block(), dtype=dtype)

    def postings(count, *, successors=False):
        text = block().decode()
        words = text.split("\n") if text else []
        vocab = {term: i for i, term in enumerate(words)}
        _require(len(words) == len(vocab) and all(_TERM.fullmatch(t) for t in words))
        offsets, positions = numbers(), numbers()
        _require(len(offsets) == len(words) + 1 and offsets[0] == 0)
        _require(offsets[-1] == len(positions) and np.all(offsets[1:] > offsets[:-1]))
        _require(np.all(positions >= 0) and np.all(positions < count))
        if successors:
            values = numbers()
            _require(np.all(values >= -1) and np.all(values < len(vocab)))
        else:
            raw = block()
            width = len(raw) // len(positions) if len(positions) else 1
            _require(width in (1, 2, 4))
            values = np.frombuffer(raw, dtype=f"<u{width}")
            _require(np.all(values > 0))
        _require(len(positions) == len(values))
        return Postings(vocab, offsets, positions, values)

    lengths, weights = numbers(), numbers("<f4")
    starts, scale = numbers(), numbers("<f4")
    _require(len(lengths) == len(rows) and np.all(lengths >= 0))
    _require(len(starts) == len(selected) and bool(len(starts)) == bool(len(scale)))
    if len(starts):
        _require(starts[0] == 0 and starts[-1] < len(scale) and np.all(starts[1:] > starts[:-1]))
    _require(np.isfinite(scale).all() and np.all(scale > 0))
    lexical = postings(len(rows))
    passages = postings(len(scale), successors=True)
    _require(len(weights) == len(lexical.values) and np.isfinite(weights).all())
    _require(stream.read(digest.digest_size) == digest.digest() and not stream.read(1))

    # Usar la ruta incremental para regenerar canales, agrupaciones y metadatos
    # exclusivamente desde las citas actuales. El índice en disco solo aporta números.
    seed = RAIndex([])
    seed.rows = rows
    seed._titles = tuple(r.get("title", "") for r in rows)
    seed._quotes = tuple(r["quote"] for r in rows)
    seed.lexical.size = seed.passages._size = len(rows)
    seed.lexical._lengths, seed.lexical.weights, seed.lexical._postings = lengths, weights, lexical
    seed.passages._rows = selected
    seed.passages._starts, seed.passages._scale, seed.passages._postings = starts, scale, passages
    restored = RAIndex(rows, previous=seed)
    _require(restored.lexical.diagnostics["reused"] == len(rows))
    return restored


def load_compiled(directory: Path, key: str, rows: list) -> RAIndex | None:
    """La ausencia, incompatibilidad o corrupción de la copia permite construir en frío."""
    for path in _slots(directory, multiple=True):
        try:
            if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
                continue
            with path.open("rb") as stream:
                restored = _read(stream, key, rows)
            _touch(path)
            return restored
        except (OSError, ValueError, TypeError, KeyError, IndexError, MemoryError, OverflowError):
            continue
    return None
