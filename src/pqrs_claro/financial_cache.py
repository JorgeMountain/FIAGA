"""Caché local acotada de conciliaciones, sin textos de las peticiones ni de los libros."""

from collections import OrderedDict
from threading import RLock
from time import monotonic

from .corpus_vectors import _stamp


def version(path):
    st = path.stat()
    return st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino


def scope_key(folder, scope):
    return (
        str(folder.resolve()),
        _stamp(folder),
        scope["case_id"],
        scope.get("input_sha"),
        tuple(sorted(scope["allowed_collection_ids"])),
    )


class VerifiedCache:
    """Compartir cálculos solo con la misma versión, expediente, alcance y entradas."""

    def __init__(self, limit=12, ttl=180):
        self.limit = limit
        self.ttl = ttl
        self.entries = OrderedDict()
        self.lock = RLock()

    def get(self, key):
        with self.lock:
            found = self.entries.pop(key, None)
            if not found:
                return None
            until, files, value = found
            try:
                if monotonic() >= until or any(version(f) != stamp for f, stamp in files.items()):
                    return None
            except OSError:
                return None
            self.entries[key] = found
            return value

    def put(self, key, files, value):
        with self.lock:
            self.entries[key] = (monotonic() + self.ttl, {p: version(p) for p in files if p}, value)
            self.entries.move_to_end(key)
            while len(self.entries) > self.limit:
                self.entries.popitem(last=False)
