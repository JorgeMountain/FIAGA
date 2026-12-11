"""Incorporación idempotente de archivos históricos; ningún original se altera."""

import hashlib
import json
from pathlib import Path
from uuid import uuid4

from .models import DomainError
from .storage import now, write_original

HISTORICAL_CATEGORIES = {
    "historical_response",
    "historical_petition",
    "historical_attachment",
    "archive_only",
    "national_norm",
    "institutional_norm",
}


def matched_originals(conn, collection_id, hashes, *, reject_other_collections):
    """Recognize exact originals at their current location or their recorded import origin."""
    rows = conn.execute(
        """SELECT s.id,json_extract(s.body,'$.sha256'),json_extract(s.body,'$.case_id'),
                  json_extract(s.body,'$.collection_id'),a.original_collection_id,a.archive_collection_id
             FROM sources s LEFT JOIN source_archive_origins a ON a.source_id=s.id
            WHERE json_extract(s.body,'$.sha256') IN (SELECT value FROM json_each(?))
            ORDER BY s.rowid""",
        (json.dumps(list(hashes)),),
    )
    found = {}
    moved = set()
    for sid, sha, owner, current, original, archive in rows:
        from_parent = original == collection_id and current == archive
        if owner is None and (current == collection_id or from_parent):
            if sha in found and (from_parent or sha in moved):
                raise DomainError(
                    "La huella identifica más de una fuente entre la colección y su archivo. "
                    "Concilia el inventario."
                )
            # Los importadores anteriores elegían la primera fila física de una colección.
            found.setdefault(sha, sid)
            if from_parent:
                moved.add(sha)
        elif reject_other_collections:
            raise DomainError(
                "Un original ya pertenece a otra colección. "
                "Concilia su procedencia antes de importar."
            )
    return found


class HistoryImporter:
    def __init__(
        self, library, collection_id, *, verification_context=None, reject_other_collections=False
    ):
        self.library = library
        self.collection_id = collection_id
        self.verification_context = verification_context
        self.reject_other_collections = reject_other_collections
        if collection_id not in {c["id"] for c in library.collections()}:
            raise DomainError("Crea la colección antes de incorporar sus archivos.")

    def add(self, data, metadata, extraction, *, expected_sha256):
        """Conserva incluso archivos sin lector y todas las procedencias de un duplicado."""
        sha = hashlib.sha256(data).hexdigest()
        if sha != expected_sha256:
            raise DomainError("El archivo cambió desde el inventario. Revisa antes de importarlo.")
        with self.library.lock, self.library.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = matched_originals(
                conn,
                self.collection_id,
                [sha],
                reject_other_collections=self.reject_other_collections,
            )
            if sha in existing:
                return self._merge_provenance(conn, existing[sha], metadata), False
            return self._create(conn, data, metadata, extraction, sha), True

    def _merge_provenance(self, conn, source_id, metadata):
        body, latest = conn.execute(
            "SELECT body,version=(SELECT max(v.version) FROM sources v "
            "WHERE v.document_id=s.document_id) "
            "FROM sources s WHERE id=?",
            (source_id,),
        ).fetchone()
        original = json.loads(body)
        self.library.original(source_id)
        aliases = original.get("aliases", []) + metadata.get("aliases", [])
        unique = {json.dumps(a, sort_keys=True, ensure_ascii=False): a for a in aliases}
        changed = {**original, "aliases": list(unique.values())}
        for key in ("historical_groups", "radicados", "office_numbers"):
            changed[key] = sorted(set(original.get(key, []) + metadata.get(key, [])))
        changed["import_notes"] = list(
            dict.fromkeys(original.get("import_notes", []) + metadata.get("notes", []))
        )
        if changed != original:
            conn.execute("UPDATE sources SET body=? WHERE id=?", (json.dumps(changed), source_id))
        return {**changed, "is_latest": bool(latest)}

    def _create(self, conn, data, metadata, extraction, sha):
        category = metadata["category"]
        if category not in HISTORICAL_CATEGORIES:
            raise DomainError("El tipo de documento histórico no está reconocido.")
        filename = Path(metadata["filename"].replace("\\", "/")).name
        if not filename:
            raise DomainError("El documento histórico requiere un nombre.")
        pages = extraction.get("pages", [])
        if [p["number"] for p in pages] != list(range(1, len(pages) + 1)):
            raise DomainError(
                "La lectura histórica debe conservar páginas o secciones consecutivas."
            )
        source_id = uuid4().hex
        source = dict(
            id=source_id,
            document_id=source_id,
            version=1,
            filename=filename,
            title=metadata.get("title") or filename,
            category=category,
            case_id=None,
            origin=metadata["origin"],
            sha256=sha,
            created_at=now(),
            review_status="pending",
            validity="unknown" if category.endswith("norm") else "not_applicable",
            reviewed_by=None,
            review_note=None,
            reviewed_at=None,
            page_count=len(pages),
            location_kind=extraction.get("location_kind", "section"),
            collection_id=self.collection_id,
            historical_group=metadata.get("historical_group", "Sin clasificar"),
            historical_groups=metadata.get("historical_groups", []),
            radicados=metadata.get("radicados", []),
            primary_radicado=metadata.get("primary_radicado"),
            identifier_evidence=metadata.get("identifier_evidence", []),
            office_numbers=metadata.get("office_numbers", []),
            document_status=metadata.get("document_status", "unknown"),
            document_date_text=metadata.get("date_text"),
            verification_status="pending",
            verification_note=self.verification_context
            or (
                "El usuario informó que algunas respuestas de esta colección habían sido "
                "verificadas previamente. No se ha identificado el alcance ni el responsable "
                "de esa verificación para este archivo."
            ),
            extraction_status=extraction.get("extraction_status", "unsupported"),
            extraction_note=extraction.get("extraction_note", ""),
            related_source_ids=[],
            aliases=metadata.get("aliases", []),
            import_notes=metadata.get("notes", []),
            classification_basis=metadata.get("classification_basis", ""),
        )
        folder = self.library.root / source_id
        folder.mkdir()
        path = folder / ("original" + Path(filename).suffix.lower())
        write_original(path, data)
        # Si la base falla, el original se conserva para recuperar la incorporación.
        conn.execute(
            "INSERT INTO sources VALUES (?,?,?,?,?)",
            (source_id, source_id, 1, json.dumps(source), json.dumps(pages)),
        )
        return {**source, "is_latest": True}

    def relate(self, source_id, related_ids, *, basis):
        """Agrupación documental explícita; una relación no declara corroboración probatoria."""
        with self.library.lock, self.library.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            source = self.library.get(source_id)["source"]
            if (
                source.get("collection_id") != self.collection_id
                or source.get("case_id") is not None
            ):
                raise DomainError("La relación no pertenece a esta colección.")
            related_ids = sorted(set(related_ids) - {source_id})
            previous = set(source.get("related_source_ids", []))
            own_ids = {
                r[0]
                for r in conn.execute(
                    "SELECT id FROM sources WHERE id IN (SELECT value FROM json_each(?)) "
                    "AND json_extract(body,'$.case_id') IS NULL "
                    "AND json_extract(body,'$.collection_id')=?",
                    (json.dumps(sorted(previous.union(related_ids))), self.collection_id),
                )
            }
            if not set(related_ids) <= own_ids:
                raise DomainError("No se pueden mezclar colecciones al organizar antecedentes.")
            source.update(
                related_source_ids=sorted(set(related_ids) | (previous - own_ids)),
                relationship_basis=basis,
            )
            conn.execute("UPDATE sources SET body=? WHERE id=?", (json.dumps(source), source_id))
            conn.executemany(
                "INSERT INTO source_relationships VALUES (?,?,?,?) "
                "ON CONFLICT(source_id,target_id,kind) DO UPDATE SET body=excluded.body",
                [
                    (source_id, related, "shared_provenance", json.dumps({"basis": basis}))
                    for related in related_ids
                ],
            )
        return source
