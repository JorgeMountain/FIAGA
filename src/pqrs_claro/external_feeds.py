"""Vínculos locales autorizados por expediente antes de abrir el catálogo de lectura."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import uuid4

from pydantic import Field, ValidationError

from .case_lifecycle import case_busy
from .external_delta import sync_delta
from .models import StrictModel
from .source_library import digest
from .storage import Conflict


class Feed(StrictModel):
    request_id: str = Field(min_length=1)
    system: Literal["onbase", "otrs"]
    instance: str
    reference: str
    export: Path


class Binding(StrictModel):
    case_id: str
    version: int
    sha256: str
    feed: Feed

    @property
    def filename(self):
        # La referencia no se publica en el nombre del archivo.
        return digest(self.feed.model_dump(exclude={"export"}))[:32] + ".json"


class ExternalFeeds:
    def __init__(self, cases, library, services=()):
        self.cases, self.library, self.services = cases, library, services

    def _folder(self, case_id):
        return self.cases.root / "files" / case_id / "entradas"

    def configured(self, case_id):
        folder = self._folder(case_id)
        return folder.is_dir() and any(folder.glob("*.json"))

    def _check(self, binding):
        cid = binding.case_id
        self.cases.assert_visible(cid)
        self.cases.assert_open(cid)
        case = self.cases.get(cid)
        if (case["status"] != "confirmed" or case["version"] != binding.version
                or case["sha256"] != binding.sha256
                or not binding.feed.export.is_absolute()
                or binding.feed.request_id not in {
                    req["id"] for req in case["identification"]["requests"]
                }):
            raise Conflict("Revisa el vínculo externo y la versión de las peticiones confirmadas.")
        if case_busy(cid, self.services):
            raise Conflict("Hay una operación activa en este expediente. Reintenta al terminar.")

    def register(self, case_id, feed, *, bind=False):
        """Solo desde administración local. El proceso web nunca recibe rutas del cliente."""
        case = self.cases.get(case_id)
        item = Binding(case_id=case["id"], version=case["version"], sha256=case["sha256"],
                       feed=feed)
        self._check(item)
        result = self._read(item)
        if bind:
            self._check(item)
            folder = self._folder(item.case_id)
            folder.mkdir(exist_ok=True)
            path = folder / item.filename
            existing = list(folder.glob("*.json"))
            if path not in existing:
                if len(existing) >= 8:
                    raise Conflict("El expediente ya tiene ocho vínculos.")
                # Publicar solo un archivo completo y nunca reemplazar otro vínculo.
                with NamedTemporaryFile(dir=folder, delete_on_close=False) as output:
                    output.write(item.model_dump_json().encode())
                    output.close()
                    try:
                        os.link(output.name, path)
                    except FileExistsError:
                        # Otro proceso publicó primero. Cotejar su vínculo al salir.
                        pass
            if self._load(path) != item:
                raise Conflict("Ya existe un vínculo distinto. Revisa su versión y ruta.")
        return result

    def unbind(self, case_id, feed):
        """Desactivar sin eliminar ni despublicar evidencias, incluso tras una revisión."""
        case = self.cases.get(case_id)
        cid = case["id"]
        self.cases.assert_open(cid)
        item = Binding(case_id=cid, version=case["version"], sha256=case["sha256"], feed=feed)
        path = self._folder(cid) / item.filename
        previous = self._load(path)
        if previous.case_id != cid or previous.feed != feed:
            raise Conflict("El vínculo no coincide con la entrada que se quiere desactivar.")
        path.rename(path.with_name(f"{uuid4().hex}.inactivo"))
        return {"bound": False}

    @staticmethod
    def _load(path):
        try:
            item = Binding.model_validate_json(path.read_bytes())
        except (OSError, ValidationError):
            raise Conflict("Revisa la configuración de las entradas externas.") from None
        if path.name != item.filename:
            raise Conflict("Se modificó la identidad del vínculo externo.")
        return item

    def _read(self, item, **options):
        return sync_delta(self.library, case_id=item.case_id,
                          **item.feed.model_dump(exclude={"request_id"}), **options)

    def sync(self, case_id, version, targets, check):
        """Dos pasadas. Cada referencia se publica en un lote atómico e idempotente."""
        paths = sorted(self._folder(case_id).glob("*.json"))
        if not paths or len(paths) > 8:
            raise Conflict("Revisa el número de vínculos externos del expediente.")
        pending = []
        counts = dict(feeds=0, published=0, unchanged=0, stale=0)
        for path in paths:
            item = self._load(path)
            if item.case_id != case_id:
                raise Conflict("El vínculo externo pertenece a otro expediente.")
            if targets is not None and item.feed.request_id not in targets:
                continue
            if item.version != version:
                raise Conflict("El vínculo externo pertenece a otra versión de las peticiones.")

            def guard(binding=item, config=path):
                check()
                self._check(binding)
                if self._load(config) != binding:
                    raise Conflict("El vínculo cambió durante la preparación.")

            guard()
            try:
                preview = self._read(item)
            except (OSError, ValueError):
                raise Conflict("No se pudo validar la exportación local. Revisa el lote.") from None
            pending.append((item, preview, guard))

        for item, result, guard in pending:
            if result["new"] or result["updated"]:
                try:
                    result = self._read(item, apply=True, guard=guard,
                                        expected_manifest=result["manifest_sha256"])
                except (OSError, ValueError):
                    raise Conflict("No se pudo publicar el lote externo. Revísalo.") from None
            counts["feeds"] += 1
            for key in ("published", "unchanged", "stale"):
                counts[key] += result[key]
        return counts
