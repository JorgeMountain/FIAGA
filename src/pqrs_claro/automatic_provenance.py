"""Cotejo mecánico de pasajes institucionales con los binarios que los originaron.

La constancia solo reemplaza la tarea genérica de procedencia del catálogo. En
cada lectura se vuelven a comprobar permisos, metadatos, binarios y la cita del
índice. La caché evita abrir y procesar otra vez el PDF para una cita idéntica.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import pymupdf

from .corpus_bridge import _check_library_version
from .corpus_master import doc_id_from_sha256, open_corpus_master
from .corpus_text import _split_text_to_virtual_pages, open_corpus_text
from .text_trust import is_verified_ocr, localized_clean_pages

_PDF_LOCK = threading.Lock()
_LIMIT = 64 * 1024 * 1024
_FIELDS = (
    "document_id",
    "version",
    "sha256",
    "collection_id",
    "category",
    "is_latest",
    "validity",
    "extraction_revision",
    "filename",
    "location_kind",
    "extraction_status",
    "case_id",
    "origin_case_id",
)


def _read(path, size, expected, *, allow_unknown_size=False):
    actual = path.stat().st_size
    if allow_unknown_size and size == 1:
        if not 0 < actual <= _LIMIT:
            raise ValueError("Tamaño del documento inválido.")
        limit = actual
    else:
        if not 0 < size <= _LIMIT or actual != size:
            raise ValueError("Tamaño del documento inválido.")
        limit = size
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) != limit or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("El archivo ya no corresponde al catálogo.")
    return raw


def _resolve_root_and_path(bridge, rec):
    base = Path(rec["base_path"])
    rel = Path(rec["storage_path"])
    if rel.anchor or ".." in rel.parts:
        return None, None
    if rec["connector_type"] == "biblioteca_sqlite":
        # Igual que UnifiedCorpusBridge._original_path: solo suplir una ausencia
        # tras traslado, nunca ocultar un fichero alterado en la raíz original.
        if bridge.library_data_dir is not None and not (base / rel).exists():
            base = Path(bridge.library_data_dir)
    root = base.resolve(strict=True)
    path = (root / rel).resolve(strict=True)
    if not path.is_relative_to(root) or path.suffix.lower() != rec["ext"]:
        return None, None
    return root, path


def _pdf_origin(rec, tags, config, root, path):
    """Cadenas admitidas de incorporación. Nunca se infiere confianza del título."""
    connector = rec["connector_type"]
    if connector == "piloto_sqlite" and rec["sensitivity"] == "contractual_general":
        catalog = (root / "catalogo.sqlite").resolve(strict=True)
        if not catalog.is_relative_to(root) or Path(config["catalog_db"]).resolve() != catalog:
            return None
        with closing(sqlite3.connect(catalog.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                """SELECT ruta_absoluta, ruta_relativa FROM documentos
                   WHERE sha256=? AND bytes=? AND verificado_sha256=1
                     AND sensibilidad='contractual_y_general' AND origen=? AND ubicacion=?""",
                (rec["sha256"], rec["bytes"], tags["origen"], tags["ubicacion"]),
            )
            if any(
                Path(name).resolve() == path and Path(rel) == Path(rec["storage_path"])
                for name, rel in rows
            ):
                return "inventory"
    elif connector == "espejo_z_pg" and tags.get("ubicacion") == "espejo_z":
        sha = rec["sha256"]
        if path in [
            root / part / sha[:2] / (sha + ".pdf") for part in ("P1", "P3", "sin_prioridad")
        ]:
            return "archive"
    elif connector == "local_folder" and rec["sensitivity"] == "public_norm":
        parsed = urlsplit(tags["url"])
        if (
            rec["lane"] == "normative"
            and tags["url"] == config["url"]
            and tags["edition"]
            and tags["edition"] == config["edition"]
            and parsed.scheme == "https"
            and (parsed.hostname or "").endswith(".udea.edu.co")
            and parsed.port in (None, 443)
            and not parsed.username
            and not parsed.password
        ):
            return "institutional_edition"
    elif connector == "biblioteca_sqlite":
        body = _check_library_version(root, rec)
        if body.get("document_status") == "draft":
            return None
        return "library_catalog"
    return None


def _registered_original(db, sha, size, original):
    """El manifiesto identifica el PDF. Solo el catálogo autoriza su ubicación."""
    if not original.is_absolute() or type(size) is not int:
        return None
    original = original.resolve(strict=True)
    rows = db.execute(
        """SELECT r.base_path, l.storage_path FROM documents d
           JOIN document_locations l ON l.doc_id=d.doc_id AND l.is_active=1
           JOIN storage_roots r ON r.root_id=l.root_id AND r.is_readonly=1
           WHERE d.sha256=? AND d.doc_id=? AND d.bytes=? AND d.ext='.pdf'
             AND d.case_id IS NULL AND r.connector_type='espejo_z_pg'""",
        (sha, doc_id_from_sha256(sha), size),
    )
    for base, storage in rows:
        rel = Path(storage or "")
        if rel.anchor or ".." in rel.parts or rel.suffix.lower() != ".pdf":
            continue
        if not base or not Path(base).is_absolute():
            continue
        try:
            archive = Path(base).resolve(strict=True)
            path = (archive / rel).resolve(strict=True)
        except (OSError, RuntimeError):
            continue  # Una copia ausente no invalida otra ubicación activa.
        if path == original and path.is_relative_to(archive) and path.suffix.lower() == ".pdf":
            return _read(path, size, sha)
    return None


def _projection(db, rec, root, tags):
    """Reconstruir el vínculo del extracto al PDF sin exponer la ruta del archivo."""
    if (
        rec["doc_family"] != "institutional_act"
        or rec["connector_type"] != "local_folder"
        or rec["sensitivity"] != "institutional_general"
        or tags.get("scope") not in {"appointment", "possession"}
    ):
        return None
    sha = tags["original_sha256"]
    if not re.fullmatch(r"[a-f0-9]{64}", sha):
        return None
    inventory = root.with_suffix(".jsonl")
    records = [
        row
        for line in inventory.read_text("utf-8-sig").splitlines()
        if line and (row := json.loads(line))["filename"] == rec["storage_path"]
    ]
    if len(records) != 1:
        return None
    row = records[0]
    if (
        row["sha256"] != rec["sha256"]
        or row["doc_date"] != rec["doc_date"]
        or any(row[k] != tags[k] for k in ("original_sha256", "scope", "ranges", "pages"))
    ):
        return None
    return _registered_original(db, sha, row["original_bytes"], Path(row["original_path"]))


def _matches_projection(text, tags, pdf):
    values = [
        line
        for line in text.splitlines()
        if line.strip() and line.strip() != "[…]" and not re.fullmatch(r"\[Extracto [^\]]+\]", line)
    ]
    if not values or len(values) != len(tags["ranges"]):
        return False
    for value, span in zip(values, tags["ranges"], strict=True):
        page = span["page"]
        if page not in tags["pages"] or not 1 <= page <= len(pdf):
            return False
        lines = pdf[page - 1].get_text().splitlines()
        start, end = span["line_start"], span["line_end"]
        if not 1 <= start <= end <= len(lines):
            return False
        literal = " ".join(" ".join(lines[start - 1 : end]).split())
        # No permitir reordenar palabras o combinar hechos de distintos rangos.
        parts = [" ".join(p.split()) for p in value.split("[…]") if p.strip()]
        if not parts:
            return False
        for part in parts:
            _, found, literal = literal.partition(part)
            if not found:
                return False
    return True


def _matches_page(original, projected, tags, number, indexed, *, allow_unsorted=False):
    with _PDF_LOCK, pymupdf.open(stream=original, filetype="pdf") as pdf:
        if pdf.needs_pass:
            return False
        if projected is None:
            if not 1 <= number <= len(pdf):
                return False
            page = pdf[number - 1]
            if page.get_text("text", sort=True).splitlines() == indexed:
                return True
            if allow_unsorted:
                return (page.get_text("text") or "").splitlines() == indexed
            return False
        text = projected.decode("utf-8-sig")
        pages = _split_text_to_virtual_pages(text)
        return (
            1 <= number <= len(pages)
            and pages[number - 1].literal_text.splitlines() == indexed
            and _matches_projection(text, tags, pdf)
        )


def _pdf_has_page(original, number):
    with _PDF_LOCK, pymupdf.open(stream=original, filetype="pdf") as pdf:
        return not pdf.needs_pass and 1 <= number <= len(pdf)


def _verify(library, case_id, source):
    bridge = library.corpus
    sid, collection = source["source_id"], source["collection_id"]
    number, start, end = source["page"], source["line_start"], source["line_end"]
    ocr_verified = is_verified_ocr(source)
    native_clean = source.get("method") == "native" and source.get("needs_review") is False
    if (
        not sid.startswith("doc_")
        or not (native_clean or ocr_verified)
        or not source["quote"].strip()
        or any(type(n) is not int or n <= 0 for n in (number, start, end))
        or source["chunk_id"] != f"{sid}:{number}:{start}:{end}"
        or source.get("retrieval_metadata", {}).get("review_only")
    ):
        return None
    with closing(open_corpus_master(bridge.master_db, readonly=True)) as db:
        rec = bridge._query_doc_record(db, sid, case_id=case_id, allowed_collections=[collection])
        if (
            not rec
            or rec["case_id"]
            or not rec["is_readonly"]
            or rec["ext"] not in {".txt", ".pdf"}
            or rec["catalog_validity"] not in ("current", "unknown")
            or rec["sensitivity"]
            not in {"contractual_general", "institutional_general", "public_norm"}
            or rec["doc_family"] in {"institutional_locator", "historical_reply", "letter_pqrs"}
            or rec["lane"] not in {"documental", "normative"}
            or sid != doc_id_from_sha256(rec["sha256"])
        ):
            return None
        if rec["ext"] == ".txt":
            if ocr_verified or rec["needs_review"] or rec["extract_status"] != "ready":
                return None
        elif rec["extract_status"] not in {"ready", "partial"}:
            return None
        metadata = bridge._to_source_body(rec, current_case_id=case_id)
        if (
            not isinstance(source.get("title"), str)
            or not source["title"].strip()
            or any(source.get(field) != metadata[field] for field in _FIELDS)
        ):
            return None
        root, path = _resolve_root_and_path(bridge, rec)
        if root is None or path is None:
            return None
        tags = json.loads(rec["source_tags_json"])
        config = json.loads(rec["config_json"])
        projected = None
        if rec["ext"] == ".txt":
            original = _projection(db, rec, root, tags)
            if not original:
                return None
            projected = _read(path, rec["bytes"], rec["sha256"])
            origin = "institutional_extract"
        else:
            origin = _pdf_origin(rec, tags, config, root, path)
            if not origin:
                return None
            original = _read(
                path,
                rec["bytes"],
                rec["sha256"],
                allow_unknown_size=origin == "library_catalog",
            )
    with closing(open_corpus_text(bridge.text_db, readonly=True)) as tx:
        if ocr_verified:
            page = tx.execute(
                "SELECT literal_text FROM document_pages WHERE doc_id=? AND page_no=? "
                "AND method='ocr'",
                (sid, number),
            ).fetchone()
        else:
            if rec["needs_review"] and (sid, number) not in localized_clean_pages(tx, {sid: rec}):
                return None
            page = tx.execute(
                "SELECT literal_text FROM document_pages WHERE doc_id=? AND page_no=? "
                "AND method='native' AND needs_review=0",
                (sid, number),
            ).fetchone()
    if not page:
        return None
    lines = page[0].splitlines()
    if not start <= end <= len(lines) or "\n".join(lines[start - 1 : end]) != source["quote"]:
        return None
    # Solo la huella de una comparación positiva se persiste. Identidad,
    # versión, ubicación, ámbito, pasaje y procedencia forman parte de la clave.
    if ocr_verified:
        audit = source["ocr_verification"]
        payload = (
            "ocr-vision-v1",
            rec,
            source["chunk_id"],
            audit.get("quote_sha256"),
            audit.get("cache_key"),
            page[0],
        )
        key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        with library.connect() as conn:
            cached = conn.execute(
                "SELECT 1 FROM source_provenance_cache WHERE receipt=?", (key,)
            ).fetchone()
            if not cached:
                if not _pdf_has_page(original, number):
                    return None
                conn.execute("INSERT OR IGNORE INTO source_provenance_cache VALUES (?)", (key,))
        return {"method": "ocr-vision-v1", "origin": origin, "digest": key}
    payload = ("native-v1", pymupdf.VersionBind, rec, source["chunk_id"], page[0])
    key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    with library.connect() as conn:
        cached = conn.execute(
            "SELECT 1 FROM source_provenance_cache WHERE receipt=?", (key,)
        ).fetchone()
        if not cached:
            if not _matches_page(
                original,
                projected,
                tags,
                number,
                lines,
                allow_unsorted=origin == "library_catalog",
            ):
                return None
            conn.execute("INSERT OR IGNORE INTO source_provenance_cache VALUES (?)", (key,))
    return {"method": "native-v1", "origin": origin, "digest": key}


def verify(library, case_id, source):
    try:
        return _verify(library, case_id, source)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, sqlite3.Error):
        # La falta de constancia conserva el pendiente en el flujo ordinario.
        return None
