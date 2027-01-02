"""Búsqueda anticipada por escrito, independiente de la concurrencia de lectura."""

from collections import OrderedDict
from concurrent.futures import CancelledError
from copy import deepcopy
from threading import Condition

from .performance_metrics import submit_context

MAX_PARALLEL_SEARCHES = 6


def _inputs(request):
    # El grafo clasifica la intención para el lector después de construir la sesión.
    return {k: v for k, v in request.items() if k != "request_intent"}


class ParallelSearch:
    """Comparte solo el ejecutor entre expedientes. Los futuros son de este escrito.

    El grafo puede recuperar todos los resultados de sus checkpoints. Solo la primera
    llamada a get pone en marcha la cola. Cada búsqueda terminada libera otro turno,
    aunque un lector esté esperando la respuesta de su proveedor.

    locate comprueba los permisos antes y después de buscar. check_scope comprueba
    que sigan vigentes al entregar los pasajes, incluso si ya estaban disponibles.
    """

    def __init__(self, executor, requests, locate, *, check_scope=None, generation=None):
        self._executor = executor
        self._locate = locate
        self._check_scope = check_scope
        self._requests = {}
        scope = None
        for request in requests:
            key = request["id"]
            current = request.get("case_id"), frozenset(request.get("allowed_collection_ids", ()))
            if key in self._requests or (scope is not None and scope != current):
                raise ValueError("Solicitudes repetidas o con permisos diferentes.")
            scope = current
            self._requests[key] = deepcopy(_inputs(request))
        self._pending = OrderedDict.fromkeys(self._requests)
        self._futures = {}
        self._generation = generation
        self._directed = {}
        self._condition = Condition()
        self._active = 0
        self._closed = False

    def _fill(self):
        # Se llama con la condición adquirida. Si los seis turnos están ocupados,
        # un lector puede pedir prioridad para la siguiente consulta que necesite.
        while not self._closed and self._pending and self._active < MAX_PARALLEL_SEARCHES:
            key, _ = self._pending.popitem(last=False)
            try:
                self._futures[key] = submit_context(self._executor, self._run, key)
            except RuntimeError:
                self._closed = True
                self._condition.notify_all()
                raise
            self._active += 1
        self._condition.notify_all()

    def _verify(self):
        if self._check_scope is not None:
            try:
                self._check_scope()
            except Exception:
                self._stop()
                raise

    def _run(self, key):
        with self._condition:
            if self._closed:
                raise CancelledError()
        try:
            return self._locate(deepcopy(self._requests[key]))
        except Exception:
            # Una revocación detiene todo el escrito. El resto de los errores
            # se propagan solo al lector de la solicitud afectada.
            self._verify()
            raise
        finally:
            with self._condition:
                self._active -= 1
                self._fill()

    def _validate(self, key, request):
        if self._closed:
            raise CancelledError()
        if self._requests.get(key) != _inputs(request):
            raise ValueError("La solicitud no corresponde a este escrito.")

    def get(self, request, _chunks=None):
        key = request["id"]
        with self._condition:
            self._validate(key, request)
            if key in self._pending:
                self._pending.move_to_end(key, last=False)
                self._fill()
            self._condition.wait_for(lambda: self._closed or key in self._futures)
            if self._closed:
                raise CancelledError()
            future = self._futures[key]
        result = deepcopy(future.result())
        self._verify()
        with self._condition:
            self._validate(key, request)
        return result

    def followup(self, request, query, *, local_only=False):
        """Una pista posterior no debe recibir el futuro de la consulta inicial."""
        rid = request["id"]
        key = (rid, 2, query, local_only, request.get("case_id"),
               tuple(request.get("allowed_collection_ids", ())), self._generation)
        self._verify()
        with self._condition:
            self._validate(rid, request)
            if key not in self._directed:
                self._directed[key] = submit_context(
                    self._executor, self._locate, deepcopy(self._requests[rid]), query,
                    **({"local_only": True} if local_only else {}),
                )
            future = self._directed[key]
        selected = deepcopy(future.result())
        self._verify()
        with self._condition:
            self._validate(rid, request)
        return selected

    def _stop(self):
        with self._condition:
            self._closed = True
            self._pending.clear()
            self._condition.notify_all()
            futures = [*self._futures.values(), *self._directed.values()]
        for future in futures:
            future.cancel()
        return futures

    def close(self):
        # Drenar fuera del bloqueo. El ejecutor sigue atendiendo otros escritos.
        for future in self._stop():
            try:
                future.exception()
            except CancelledError:
                pass
        with self._condition:
            self._futures.clear()
            self._directed.clear()
            self._requests.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
