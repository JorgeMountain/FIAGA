"""Preparación de constancias externas sin publicar versiones durante la lectura."""

import hashlib
import re
from dataclasses import replace

from .models import DomainError


def _safe_filename(provider_id: str, external_id: str) -> str:
    prov = re.sub(r"[^A-Za-z0-9_-]+", "_", provider_id.strip()).strip("_-").upper() or "EXT"
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", external_id.strip()).strip("._-") or "consulta"
    return f"{prov}_{slug[:80]}.txt"


def stage_record(library, case_id, provider_id, record):
    evidence_bytes = record["evidence_text"].encode("utf-8")
    safe_name = _safe_filename(provider_id, record["external_id"])
    existing_same = [
        s
        for s in library._versions(case_id, filename=safe_name)
        if s.get("case_id") == case_id
        and s.get("category") == "case_evidence"
        and s.get("filename") == safe_name
    ]
    prior_latest = max(existing_same, key=lambda s: s["version"]) if existing_same else None
    item = library.add(
        safe_name,
        evidence_bytes,
        _stage_only=True,
        title=record["title"],
        origin=(
            f"{record['provider_label']} · {record['url']} · Consultado: {record['queried_at']}"
        ),
        category="case_evidence",
        case_id=case_id,
        document_id=prior_latest["document_id"] if prior_latest else None,
    )
    if "listing" not in record:
        return item
    payload = record["payload"].encode("utf-8")
    meta = record["listing"]
    if hashlib.sha256(payload).hexdigest() != meta["inventory_sha256"]:
        raise DomainError("El inventario no corresponde a su constancia.")
    if item.duplicate:
        read_inventory(library, item.source, case_id)
        return item
    return replace(
        item,
        source={**item.source, "secop_inventory": meta, "secop_queried_at": record["queried_at"]},
        inventory=payload,
    )


def read_inventory(library, source, case_id):
    meta = source.get("secop_inventory")
    if (
        not meta
        or not case_id
        or source.get("case_id") != case_id
        or source.get("category") != "case_evidence"
    ):
        raise KeyError("Inventario no encontrado en el expediente.")
    from .secop_listing import summary_text

    original = library.original(source["id"], case_id)
    if original.read_bytes() != summary_text(meta).encode("utf-8"):
        raise DomainError("El resumen del inventario no coincide con su constancia.")
    path = original.parent / "secop-inventory.json"
    if not path.is_file() or path.is_symlink():
        raise DomainError("Falta el inventario de la constancia.")
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != meta["inventory_sha256"]:
        raise DomainError("El inventario cambió fuera de la biblioteca.")
    return payload
