"""Caché acotada de resultados reproducibles sobre bases publicadas."""

from collections import OrderedDict
from copy import deepcopy
from threading import RLock
from time import monotonic


class Versions:
    def __init__(self, limit=32, ttl=300):
        self._lock = RLock()
        self._items = OrderedDict()
        self._limit = limit
        self._ttl = ttl

    def get(self, key):
        if key is None:
            return None
        with self._lock:
            entry = self._items.pop(key, None)
            if entry is None or monotonic() - entry[0] >= self._ttl:
                return None
            self._items[key] = entry
        return deepcopy(entry[1])

    def store(self, key, result):
        if key is None:
            return
        value = deepcopy(result)
        with self._lock:
            self._items[key] = (monotonic(), value)
            self._items.move_to_end(key)
            while len(self._items) > self._limit:
                self._items.popitem(last=False)

    def discard(self, key):
        with self._lock:
            self._items.pop(key, None)
