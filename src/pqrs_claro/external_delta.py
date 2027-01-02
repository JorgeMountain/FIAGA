"""Altas incrementales desde exportaciones locales, limitadas a un expediente.

La versión publicada en la biblioteca es el punto de reanudación. Cada lote se
prepara fuera del catálogo y se publica de una vez, con sus originales intactos.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import stat
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath

from .image_ocr import IMAGE_FORMATS
from .models import DomainError
from .source_library import MAX_SOURCE_BYTES, digest
from .storage import Conflict

_MANIFESTS = {"onbase": "documentos.jsonl", "otrs": "articulos.jsonl"}
_MAX_MANIFEST = 8 * 1024 * 1024
_MAX_ENTRIES = 64
_MAX_BYTES = 64 * 1024 * 1024


def _require(test, message):
    if not test:
        raise DomainError(message)


def _id(value):
    if type(value) is int:
        value = str(value)
    _require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", value),
             "Identificador externo inválido.")
    return value


def _label(value):
    _require(isinstance(value, str) and len(value) <= 150 and (not value or value.isprintable()),
             "Metadato documental inválido.")
    return value


def _sha(row):
    value = row.get("sha256")
    _require(isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value),
             "Falta la huella SHA-256 del original.")
    return value


def _regular(path, *, directory=False):
    info = path.lstat()
    _require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
             and (stat.S_ISDIR(info.st_mode) if directory
                  else stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
             "No se admiten rutas redirigidas ni archivos especiales.")
    return info.st_size


def _bytes(path, limit):
    _require(0 < _regular(path) <= limit, "El archivo está vacío o excede el tamaño permitido.")
    with path.open("rb") as f:
        data = f.read(limit + 1)
    _require(0 < len(data) <= limit, "El archivo cambió durante la lectura.")
    return data


def _child(root, name):
    _require(isinstance(name, str) and 0 < len(name) <= 512, "Falta la ruta del original.")
    path = root
    parts = re.split(r"[/\\]", name)
    for index, part in enumerate(parts):
        _require(part and not part.endswith((" ", ".")) and not PureWindowsPath(part).is_reserved()
                 and not re.search(r'[\x00-\x1f<>:"|?*]', part), "Ruta relativa inválida.")
        path /= part
        if index < len(parts) - 1:
            _regular(path, directory=True)
    return path


def _object(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs), "El manifiesto contiene campos duplicados.")
    return obj


@dataclass(frozen=True)
class _Entry:
    key: str
    metadata: dict
    title: str
    sha: str
    suffix: str
    path: Path | None = None
    body: bytes | None = None


def _entries(root, raw, scope):
    # Solo la referencia solicitada puede autorizar la apertura de sus archivos.
    system = scope["system"]
    rows = [s for s in raw.decode("utf-8-sig").split("\n") if s.strip()]
    _require(len(rows) <= 10_000, "Divida el manifiesto en lotes de hasta 10.000 filas.")
    entries = {}
    matched = 0

    def add(item, identity, title, *, message=False, members=None):
        _require(all(item.get(k, v) == v for k, v in scope.items()),
                 "El registro no pertenece al expediente, la instancia o la referencia.")
        _require(item.get("version", version) == version
                 and type(item.get("version", version)) is int,
                 "Los adjuntos deben pertenecer a la misma versión del artículo.")
        path = _child(root, item["path"]) if "path" in item else None
        suffix = path.suffix.lower() if path else (".pdf" if system == "onbase" else ".txt")
        body = None
        if system == "onbase":
            _require(suffix == ".pdf" and item.get("formato") in ("PDF", "PDF/A"),
                     "Se requiere un original de OnBase en PDF.")
            if path:
                _require(all(part == scope["reference"] or not re.fullmatch("[0-9]{10}", part)
                             for part in path.relative_to(root).parts[:-1]),
                         "El PDF se encuentra en la carpeta de otro pedido.")
        elif message:
            _require(suffix == ".txt" and (path is not None) != ("body" in item),
                     "Indique el texto del artículo o su ruta TXT, una sola opción.")
            if not path:
                _require(isinstance(item["body"], str), "El artículo debe ser texto UTF-8.")
                body = item["body"].encode("utf-8")
        else:
            _require(path and suffix in {".pdf", ".txt", ".docx", *IMAGE_FORMATS},
                     "Formato de adjunto no admitido.")
        key = digest([scope, identity])[:32]
        meta = dict(**scope, identity=identity, version=version)
        if members is not None:
            meta["attachments"] = members
        entry = _Entry(key, meta, title, _sha(item), suffix, path, body)
        _require(key not in entries or entries[key] == entry,
                 "El lote declara dos valores para un mismo documento externo.")
        entries[key] = entry
        _require(len(entries) <= _MAX_ENTRIES, "Seleccione un lote de hasta 64 originales.")

    for line in rows:
        row = json.loads(line, object_pairs_hook=_object)
        _require(isinstance(row, dict), "Fila de manifiesto inválida.")
        reference = _id(row.get("pedido" if system == "onbase" else "ticket_id"))
        if reference != scope["reference"]:
            continue
        matched += 1
        version = row.get("version", 1)
        _require(type(version) is int and 1 <= version < 2**63, "La versión debe ser positiva.")
        if system == "onbase":
            code = _id(row.get("codigo"))
            name = _label(row.get("documento", ""))
            folio = _label(row.get("folio", ""))
            identity = ({"document_id": _id(row["document_id"])} if "document_id" in row
                        else dict(codigo=code, documento=name, folio=folio))
            add(row, identity, f"OnBase · Pedido {reference} · {code} · {name}".strip(" ·"))
        else:
            article = _id(row.get("article_id"))
            attachments = row.get("attachments", [])
            _require(isinstance(attachments, list) and len(attachments) < _MAX_ENTRIES
                     and all(isinstance(a, dict) for a in attachments),
                     "Adjuntos de OTRS inválidos o demasiado numerosos.")
            ids = [_id(a.get("attachment_id")) for a in attachments]
            _require(len(set(ids)) == len(ids), "Adjunto duplicado en un artículo.")
            title = f"OTRS · Ticket {reference} · Artículo {article}"
            add(row, dict(article_id=article), title, message=True, members=sorted(ids))
            for key, item in zip(ids, attachments, strict=True):
                _require(_id(item.get("article_id", article)) == article
                         and _id(item.get("ticket_id", reference)) == reference,
                         "El adjunto pertenece a otro ticket o artículo.")
                add(item, dict(article_id=article, attachment_id=key), f"{title} · Adjunto {key}")
    _require(entries, "No se encontró la referencia seleccionada.")
    return list(entries.values()), matched, len(rows) - matched


def _onbase_files(root, reference, wanted):
    """Las exportaciones heredadas solo incluyen nombres sugeridos, no rutas de confianza."""
    files = {}
    if not wanted:
        return files
    seen = scanned = 0

    def fail(exc):
        raise exc

    for folder, dirs, names in root.walk(on_error=fail):
        seen += len(dirs) + len(names)
        _require(seen <= 50_000, "Divida la exportación de OnBase.")
        dirs[:] = [d for d in dirs if d == reference or not re.fullmatch("[0-9]{10}", d)]
        for name in dirs:
            _regular(folder / name, directory=True)
        for name in names:
            path = folder / name
            if path.suffix.lower() != ".pdf":
                continue
            scanned += _regular(path)
            _require(scanned <= 512 * 1024 * 1024, "Divida la exportación o indique rutas.")
            data = _bytes(path, MAX_SOURCE_BYTES)
            sha = hashlib.sha256(data).hexdigest()
            if sha in wanted:
                files[sha] = path
                if files.keys() == wanted:
                    return files
    raise DomainError("Falta un PDF de OnBase con la huella declarada.")


def _payloads(root, reference, entries):
    wanted = {e.sha for e in entries if not e.path and e.body is None}
    files = _onbase_files(root, reference, wanted)
    result = {}
    size = 0
    for e in entries:
        data = e.body if e.body is not None else _bytes(e.path or files[e.sha], MAX_SOURCE_BYTES)
        size += len(data)
        _require(size <= _MAX_BYTES, "El lote supera el límite de 64 MiB.")
        _require(data and hashlib.sha256(data).hexdigest() == e.sha,
                 "La huella del original no coincide con el manifiesto.")
        _require(e.suffix != ".pdf" or data.startswith(b"%PDF-"), "El original no es PDF.")
        result[e.key] = data
    return result


def _plan(library, case_id, entries):
    states = {}
    stale_articles = set()
    for e in entries:
        identity = e.metadata["identity"]
        if identity.get("article_id") in stale_articles:
            states[e.key] = ("stale", None)
            continue
        versions = library._versions(case_id, document_id=e.key)
        if not versions:
            states[e.key] = ("new", None)
            continue
        old = next((s for s in versions if s.get("is_latest")), None)
        meta = (old or {}).get("external_delta", {})
        _require(old and old["category"] == "case_evidence" and old["case_id"] == case_id
                 and not old.get("collection_id") and old["validity"] != "superseded"
                 and all(meta.get(k) == e.metadata[k]
                         for k in ("case_id", "system", "instance", "reference", "identity")),
                 "El original local cambió de origen, vigencia o alcance.")
        library.verify_originals([old])
        if meta["version"] > e.metadata["version"]:
            state = "stale"
            if "attachments" in e.metadata:
                stale_articles.add(identity["article_id"])
        elif meta["version"] == e.metadata["version"]:
            _require(old["sha256"] == e.sha and old["filename"].endswith(e.suffix)
                     and meta.get("attachments") == e.metadata.get("attachments"),
                     "La misma versión externa contiene originales distintos.")
            state = "unchanged"
        else:
            _require(set(meta.get("attachments", [])) <= set(e.metadata.get("attachments", [])),
                     "Una revisión omite adjuntos anteriores. Revise el cambio de alcance.")
            state = "updated"
        states[e.key] = state, old
    return states


def sync_delta(library, *, case_id, system, instance, export, reference, apply=False,
               expected_manifest=None, guard=None):
    """Revisar o incorporar el lote de una referencia autorizada en un único caso."""
    _require(type(apply) is bool and isinstance(system, str) and system in _MANIFESTS
             and isinstance(case_id, str)
             and isinstance(instance, str) and isinstance(reference, str),
             "Indique sistema, instancia, referencia y expediente.")
    scope = dict(case_id=_id(case_id), instance=_id(instance), reference=_id(reference),
                 system=system)
    _require(system != "onbase" or re.fullmatch("[0-9]{10}", reference),
             "El pedido de OnBase debe tener diez dígitos.")
    root = Path(export).absolute()
    _require(not root.drive.startswith("\\\\") and ".." not in root.parts,
             "La exportación debe estar en una carpeta local.")
    for folder in (*reversed(root.parents), root):
        _regular(folder, directory=True)
    manifest = root / _MANIFESTS[system]
    raw = _bytes(manifest, _MAX_MANIFEST)
    seal = hashlib.sha256(raw).hexdigest()
    if apply and seal != expected_manifest:
        raise Conflict("La huella del lote no coincide con la revisión.")
    entries, matched, ignored = _entries(root, raw, scope)
    data = _payloads(root, reference, entries)
    states = _plan(library, case_id, entries)
    staged = {}
    if apply:
        chars = 0
        for e in entries:
            action, prior = states[e.key]
            if action not in {"new", "updated"}:
                continue
            # Extraer fuera del bloqueo. El identificador estable hace efectiva la
            # restricción UNIQUE(document_id,version) incluso entre dos procesos.
            item = library.add(
                f"{system}-{e.key}{e.suffix}", data[e.key], case_id=case_id, title=e.title,
                origin=f"{e.title} · {instance} · Versión externa {e.metadata['version']}",
                category="case_evidence", _stage_only=True,
            )
            chars += sum(len(page["text"]) for page in item.pages)
            _require(chars <= 8_000_000, "Divida el lote de texto extraído.")
            source = dict(
                item.source, document_id=e.key, version=prior["version"] + 1 if prior else 1,
                external_delta=dict(e.metadata, manifest_sha256=seal),
            )
            staged[e.key] = replace(item, source=source)
    published = []
    with library.lock:
        if apply and guard:
            guard()
        if _bytes(manifest, _MAX_MANIFEST) != raw:
            raise Conflict("El manifiesto cambió durante la lectura.")
        if apply:
            current = _plan(library, case_id, entries)
            for key, (action, _) in current.items():
                if action in {"new", "updated"}:
                    if current[key] != states[key]:
                        raise Conflict("La biblioteca cambió. Revise de nuevo el lote.")
                    published.append(staged[key])
            states = current
            if published:
                try:
                    library.store_batch(published)
                except sqlite3.IntegrityError as exc:
                    raise Conflict("Otro proceso actualizó el lote. Vuelva a comprobarlo.") from exc
    return dict(
        manifest_sha256=seal, records=matched, ignored=ignored, unique=len(entries),
        **{name: sum(status == name for status, _ in states.values())
           for name in ("new", "updated", "stale", "unchanged")},
        published=len(published), source_ids=[i.source["id"] for i in published], dry_run=not apply,
    )
