"""Conectores enchufables e incrementales hacia corpus_master.sqlite.

Todos los conectores leen sus fuentes en modo estrictamente de solo lectura
(`?mode=ro` en SQLite, transacciones `READ ONLY` en PostgreSQL) y emiten
registros uniformes (`SourceRecord` / `ExternalRecord`) desacoplados del
almacenamiento físico de origen.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sqlite3
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

from .corpus_entities import (
    ExtractedDossier,
    ExtractedEntity,
    detect_role_in_dossier,
    infer_year,
    normalize_ext,
    normalize_sensitivity,
)
from .corpus_master import (
    CorpusCatalog,
    ExternalRecord,
    SourceRecord,
    verify_corpus_master,
)

_HASH_CHUNK_BYTES = 1024 * 1024
# Conserva el espejo institucional instalado cuando no se configura otro.
DEFAULT_MIRROR_ROOT = Path(os.environ.get("PQRS_CLARO_ARCHIVE_DIR") or "D:/fiaga_archivo")


def _win_long(path: Path) -> str:
    raw = os.path.abspath(str(path))
    if os.name == "nt" and not raw.startswith("\\\\?\\"):
        return "\\\\?\\" + raw
    return raw


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(_win_long(path), "rb") as fh:
        while chunk := fh.read(_HASH_CHUNK_BYTES):
            h.update(chunk)
    return h.hexdigest()


def _piloto_collection_and_hints(
    carpeta_bloque: str,
    origen: str,
    sensibilidad: str,
) -> tuple[str, str | None, str]:
    """Mapea bloque/origen/sensibilidad de catalogo.sqlite a colección y carril."""
    bloque = (carpeta_bloque or "").strip()
    orig = (origen or "").strip()
    sens = normalize_sensitivity(sensibilidad, bloque)
    if sens == "restricted_pii" or bloque == "05_z_faltantes_restringido_pii":
        return "restringido-pii", "excluded", "restricted_pii"
    if bloque == "fiaga_archivo/P1":
        return "normativa-z-p1", "normative", "public_norm"
    if bloque == "fiaga_archivo/P2":
        return "oficios-pqrs-z-p2", None, "institutional_general"
    if bloque == "fiaga_archivo/P3":
        return "actas-z-p3", None, "institutional_general"
    if bloque == "fiaga_archivo/sin_prioridad":
        return "archivo-z-general", None, "contractual_general"
    if bloque == "01_onbase":
        return "onbase-ingenieria", None, sens
    if bloque == "02_secop":
        return "secop-ingenieria", None, sens
    if bloque == "04_z_faltantes_contractual":
        return "z-faltantes-contractual", None, "contractual_general"
    if bloque == "06_matrices_y_controles":
        return "matrices-y-controles", None, "control_matrix"

    origin_map = {
        "archivo_frio_ascon_2023_2026": "dependencias-ascon",
        "archivo_frio_buppe": "dependencias-buppe",
        "sharepoint_ceset_asesoria": "dependencias-ceset-asesoria",
        "sharepoint_ceset_educacion_continua": "dependencias-ceset-ec",
        "sharepoint_gestion_ealv": "dependencias-gestion-ealv",
        "sharepoint_viaticos": "dependencias-viaticos",
        "dependencias_onedrive": "dependencias-apoyo-varios",
        "archivo_frio_pqrs_varios": "dependencias-apoyo-varios",
    }
    return origin_map.get(orig, "dependencias-apoyo-varios"), None, sens


def _relative_under_root(abs_path_str: str | None, root: Path) -> str | None:
    if not abs_path_str:
        return None
    try:
        rel = Path(abs_path_str).resolve().relative_to(root.resolve())
        return rel.as_posix()
    except ValueError:
        normalized = abs_path_str.replace("\\", "/")
        prefix = root.as_posix().rstrip("/") + "/"
        if normalized.lower().startswith(prefix.lower()):
            return normalized[len(prefix) :]
        return None


def ingest_piloto_catalog(
    catalog: CorpusCatalog,
    piloto_root: Path,
    *,
    mirror_root: Path = DEFAULT_MIRROR_ROOT,
    root_id: str = "piloto_d",
    mirror_root_id: str = "espejo_z_d",
    include_espejo_refs: bool = True,
) -> dict:
    """Ingiere D:\\fiaga_piloto_fuentes\\catalogo.sqlite en modo estrictamente solo lectura."""
    piloto_root = Path(piloto_root)
    src_db = piloto_root / "catalogo.sqlite"
    if not src_db.is_file():
        raise FileNotFoundError(f"No se encontró catalogo.sqlite en {piloto_root}")

    catalog.register_root(
        root_id=root_id,
        label="Fuentes complementarias FIAGA (piloto_fuentes)",
        connector_type="piloto_sqlite",
        base_path=str(piloto_root),
        is_readonly=True,
        config={"catalog_db": str(src_db)},
    )
    if include_espejo_refs:
        catalog.register_root(
            root_id=mirror_root_id,
            label=f"Espejo Unidad Z ({mirror_root})",
            connector_type="espejo_z_pg",
            base_path=str(mirror_root),
            is_readonly=True,
        )

    uri = f"file:{src_db.resolve().as_posix()}?mode=ro"
    src_conn = sqlite3.connect(uri, uri=True)
    src_conn.row_factory = sqlite3.Row
    try:
        piloto_records: list[SourceRecord] = []
        mirror_records: list[SourceRecord] = []

        rows = src_conn.execute(
            """
            SELECT id, sha256, ubicacion, carpeta_bloque, ruta_relativa, ruta_absoluta,
                   extension, bytes, origen, sensibilidad, matrices, referencia,
                   etiquetas, nombre_original
            FROM documentos
            ORDER BY id
            """
        )
        for row in rows:
            ubicacion = (row["ubicacion"] or "").strip()
            bloque = row["carpeta_bloque"] or ""
            origen = row["origen"] or ""
            sens_raw = row["sensibilidad"] or ""
            ruta_rel = (row["ruta_relativa"] or "").replace("\\", "/").strip()
            ruta_abs = row["ruta_absoluta"] or ""
            nombre = row["nombre_original"] or Path(ruta_rel).name
            col_id, lane_hint, norm_sens = _piloto_collection_and_hints(
                bloque, origen, sens_raw
            )

            tags = {
                "carpeta_bloque": bloque,
                "origen": origen,
                "ubicacion": ubicacion,
                "matrices": row["matrices"] or "",
                "etiquetas": row["etiquetas"] or "",
            }

            if ubicacion == "piloto_complemento":
                storage_rel = _relative_under_root(ruta_abs, piloto_root) or ruta_rel
                piloto_records.append(
                    SourceRecord(
                        sha256=row["sha256"],
                        bytes=int(row["bytes"] or 0),
                        ext=row["extension"] or "",
                        logical_path=ruta_rel,
                        storage_path=storage_rel,
                        original_filename=nombre,
                        collection_id=col_id,
                        sensitivity=norm_sens,
                        lane_hint=lane_hint,
                        external_id=f"catalogo:{row['id']}",
                        reference=row["referencia"] or "",
                        source_tags=tags,
                    )
                )
            elif ubicacion == "espejo_z" and include_espejo_refs:
                storage_rel = _relative_under_root(ruta_abs, mirror_root)
                # Prefijo dedicado para no colisionar con las rutas Z:\ reales de PostgreSQL.
                logical_ref = f"catalogo_ref/{origen}/{ruta_rel}".replace("//", "/")
                mirror_records.append(
                    SourceRecord(
                        sha256=row["sha256"],
                        bytes=int(row["bytes"] or 0),
                        ext=row["extension"] or "",
                        logical_path=logical_ref,
                        storage_path=storage_rel,
                        original_filename=nombre,
                        collection_id=col_id,
                        sensitivity=norm_sens,
                        lane_hint=lane_hint,
                        external_id=f"catalogo_zref:{row['id']}",
                        reference=row["referencia"] or "",
                        source_tags=tags,
                    )
                )

        run_piloto = catalog.start_ingest_run(root_id)
        try:
            piloto_stats = catalog.upsert_records(
                root_id=root_id,
                run_id=run_piloto,
                records=piloto_records,
                deactivate_missing=False,
            )
            catalog.finish_ingest_run(run_piloto, root_id, piloto_stats, status="completed")
        except Exception:
            catalog.finish_ingest_run(run_piloto, root_id, {"errors_count": 1}, status="failed")
            raise

        mirror_stats: dict = {}
        if include_espejo_refs and mirror_records:
            run_mirror = catalog.start_ingest_run(mirror_root_id)
            try:
                mirror_stats = catalog.upsert_records(
                    root_id=mirror_root_id,
                    run_id=run_mirror,
                    records=mirror_records,
                    deactivate_missing=False,
                )
                catalog.finish_ingest_run(
                    run_mirror, mirror_root_id, mirror_stats, status="completed"
                )
            except Exception:
                catalog.finish_ingest_run(
                    run_mirror, mirror_root_id, {"errors_count": 1}, status="failed"
                )
                raise

        ext_records = list(_iter_piloto_external_records(src_conn))
        external_stats = catalog.upsert_external_records(ext_records)
        return {
            "piloto": piloto_stats,
            "mirror_refs": mirror_stats,
            "external": external_stats,
        }
    finally:
        src_conn.close()


def _iter_piloto_external_records(src_conn: sqlite3.Connection) -> Iterator[ExternalRecord]:
    tables = {
        r[0]
        for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if "onbase_metadatos" in tables:
        for row in src_conn.execute(
            """
            SELECT id, pedido, tipo, documento, codigo, formato, creacion, folio,
                   sha256, sugerido, presente_en_espejo_z, presente_en_piloto
            FROM onbase_metadatos
            """
        ):
            pedido = (row["pedido"] or "").strip()
            codigo = (row["codigo"] or "").strip()
            tipo = (row["tipo"] or "").strip()
            documento = (row["documento"] or "").strip()
            creacion = (row["creacion"] or "").strip()
            year = infer_year(f"{creacion} {codigo}")
            entities: list[ExtractedEntity] = []
            dossiers: list[ExtractedDossier] = []
            if pedido:
                entities.append(
                    ExtractedEntity("order_no", pedido, pedido, evidence_source="metadata")
                )
                dossiers.append(
                    ExtractedDossier(
                        dossier_type="contract_order",
                        dossier_key=pedido,
                        title=f"Pedido OnBase {pedido}",
                        year=year,
                        unit="OnBase Ingeniería",
                        role_in_dossier=detect_role_in_dossier(documento, documento, hint=tipo),
                    )
                )
            if codigo:
                entities.append(
                    ExtractedEntity("onbase_code", codigo, codigo, evidence_source="metadata")
                )
            yield ExternalRecord(
                source_system="onbase",
                external_key=f"onbase:{row['id']}",
                sha256=row["sha256"],
                payload={
                    "pedido": pedido,
                    "tipo": tipo,
                    "documento": documento,
                    "codigo": codigo,
                    "formato": row["formato"],
                    "creacion": creacion,
                    "folio": row["folio"],
                    "sugerido": row["sugerido"],
                },
                extra_entities=tuple(entities),
                extra_dossiers=tuple(dossiers),
            )

    if "secop_enlaces" in tables:
        for row in src_conn.execute("SELECT url, fuentes FROM secop_enlaces"):
            url = (row["url"] or "").strip()
            if not url:
                continue
            yield ExternalRecord(
                source_system="secop",
                external_key=url,
                sha256=None,
                payload={"url": url, "fuentes": row["fuentes"] or ""},
            )


def _load_localpg_module(fase2_dir: Path):
    module_path = fase2_dir / "localpg.py"
    if not module_path.is_file():
        raise FileNotFoundError(f"No se encontró localpg.py en {fase2_dir}")
    fase2_str = str(fase2_dir)
    if fase2_str not in sys.path:
        sys.path.insert(0, fase2_str)
    spec = importlib.util.spec_from_file_location("_fiaga_localpg_ro", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"No se pudo cargar el módulo localpg desde {module_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _espejo_priority_mapping(prioridad: int) -> tuple[str, str | None, str]:
    if prioridad == 1:
        return "normativa-z-p1", "normative", "public_norm"
    if prioridad == 2:
        return "oficios-pqrs-z-p2", None, "institutional_general"
    if prioridad == 3:
        return "actas-z-p3", None, "institutional_general"
    return "archivo-z-general", None, "contractual_general"


def ingest_espejo_z(
    catalog: CorpusCatalog,
    *,
    priorities: tuple[int, ...] = (1,),
    mirror_root: Path = DEFAULT_MIRROR_ROOT,
    fase2_dir: Path = Path(r"C:\Users\Soportedrai\Inventario_Z_20261214\fase2"),
    root_id: str = "espejo_z_d",
    limit: int | None = None,
    stop_pg_if_started: bool = True,
) -> dict:
    """Ingiere bloques seleccionados (P1/P2/P3/4) desde PostgreSQL `archivo_universitario` RO."""
    if not priorities or any(p not in {1, 2, 3, 4} for p in priorities):
        raise ValueError("priorities debe contener valores entre 1 y 4.")

    mirror_root = Path(mirror_root)
    catalog.register_root(
        root_id=root_id,
        label=f"Espejo Unidad Z ({mirror_root})",
        connector_type="espejo_z_pg",
        base_path=str(mirror_root),
        is_readonly=True,
        config={"fase2_dir": str(fase2_dir), "priorities_loaded": sorted(set(priorities))},
    )

    localpg = _load_localpg_module(Path(fase2_dir))
    was_running = False
    try:
        with localpg.connect(True, True):
            was_running = True
    except Exception:
        was_running = False

    if not was_running:
        localpg.start(instalar=False)

    run_id = catalog.start_ingest_run(root_id)
    try:
        records: list[SourceRecord] = []
        with localpg.connect(False, False) as pg_conn:
            pg_conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            sql = """
                SELECT id, sha256, ruta_original, prioridad, extension, bytes,
                       dependencia_en_ruta, coleccion_en_ruta, anios_en_ruta,
                       estado, ruta_destino
                FROM procedencias
                WHERE prioridad = ANY(%s)
                  AND sha256 IS NOT NULL
                  AND estado IN ('copiado', 'duplicado')
                ORDER BY prioridad, id
            """
            params: list = [list(priorities)]
            if limit is not None and limit > 0:
                sql += " LIMIT %s"
                params.append(int(limit))

            with pg_conn.cursor() as cur:
                cur.execute(sql, params)
                for row in cur:
                    (
                        rid,
                        sha,
                        ruta_original,
                        prioridad,
                        ext,
                        size_b,
                        dep,
                        col_ruta,
                        anios,
                        estado,
                        ruta_destino,
                    ) = row
                    col_id, lane_hint, sens = _espejo_priority_mapping(int(prioridad))
                    logical = (ruta_original or "").replace("\\", "/").strip()
                    filename = Path(logical).name or f"{sha}.{ext}"
                    storage_rel = _relative_under_root(ruta_destino, mirror_root)
                    year = max((int(a) for a in (anios or []) if str(a).isdigit()), default=None)
                    records.append(
                        SourceRecord(
                            sha256=sha,
                            bytes=int(size_b or 0),
                            ext=ext or "",
                            logical_path=logical,
                            storage_path=storage_rel,
                            original_filename=filename,
                            collection_id=col_id,
                            sensitivity=sens,
                            lane_hint=lane_hint,
                            unit_or_issuer=dep or None,
                            year=year,
                            external_id=f"z_pg:{rid}",
                            source_tags={
                                "prioridad": int(prioridad),
                                "estado_espejo": estado,
                                "coleccion_en_ruta": col_ruta or "",
                            },
                        )
                    )

        stats = catalog.upsert_records(
            root_id=root_id,
            run_id=run_id,
            records=records,
            deactivate_missing=False,
        )
        stats["priorities"] = list(priorities)
        catalog.finish_ingest_run(run_id, root_id, stats, status="completed")
        return stats
    except Exception:
        catalog.finish_ingest_run(run_id, root_id, {"errors_count": 1}, status="failed")
        raise
    finally:
        if not was_running and stop_pg_if_started:
            try:
                localpg.pgcmd("pg_ctl", ["-D", localpg.DATA, "-m", "smart", "-w", "stop"])
            except Exception:
                pass


def ingest_local_folder(
    catalog: CorpusCatalog,
    folder_path: Path,
    *,
    root_id: str,
    label: str,
    collection_id: str,
    sensitivity: str = "institutional_general",
    lane_hint: str | None = None,
    deactivate_missing: bool = True,
) -> dict:
    """Conector genérico e incremental para cualquier carpeta local futura."""
    folder = Path(folder_path).resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f"La carpeta no existe: {folder}")

    catalog.register_root(
        root_id=root_id,
        label=label,
        connector_type="local_folder",
        base_path=str(folder),
        is_readonly=True,
        config={"collection_id": collection_id, "sensitivity": sensitivity},
    )
    catalog.ensure_collection(
        collection_id,
        title=label,
        domain_lane=lane_hint or "documental",
        default_sensitivity=sensitivity,
    )

    def _scan() -> Iterator[SourceRecord]:
        for dirpath, _dirnames, filenames in os.walk(_win_long(folder)):
            base_dir = Path(dirpath.removeprefix("\\\\?\\"))
            for fname in sorted(filenames):
                fp = base_dir / fname
                try:
                    st = os.stat(_win_long(fp))
                except OSError:
                    continue
                rel = fp.relative_to(folder).as_posix()
                digest = sha256_file(fp) if st.st_size > 0 else hashlib.sha256(b"").hexdigest()
                mtime_iso = _epoch_to_iso(st.st_mtime)
                yield SourceRecord(
                    sha256=digest,
                    bytes=int(st.st_size),
                    ext=normalize_ext("", fname),
                    logical_path=rel,
                    storage_path=rel,
                    original_filename=fname,
                    collection_id=collection_id,
                    sensitivity=sensitivity,
                    lane_hint=lane_hint,
                    source_updated_at=mtime_iso,
                    source_tags={"connector": "local_folder"},
                )

    run_id = catalog.start_ingest_run(root_id)
    try:
        stats = catalog.upsert_records(
            root_id=root_id,
            run_id=run_id,
            records=_scan(),
            deactivate_missing=deactivate_missing,
        )
        catalog.finish_ingest_run(run_id, root_id, stats, status="completed")
        return stats
    except Exception:
        catalog.finish_ingest_run(run_id, root_id, {"errors_count": 1}, status="failed")
        raise


def ingest_biblioteca_sqlite(
    catalog: CorpusCatalog,
    biblioteca_db: Path,
    *,
    root_id: str = "biblioteca_legacy",
    label: str = "Biblioteca FIAGA (biblioteca.sqlite)",
    default_collection_id: str = "normativa-biblioteca",
    include_case_private: bool = False,
) -> dict:
    """Conector solo lectura para absorber cualquier `biblioteca.sqlite` futura o histórica."""
    db_path = Path(biblioteca_db).resolve()
    if not db_path.is_file():
        raise FileNotFoundError(f"No se encontró biblioteca.sqlite en {db_path}")

    catalog.register_root(
        root_id=root_id,
        label=label,
        connector_type="biblioteca_sqlite",
        base_path=str(db_path.parent),
        is_readonly=True,
        config={"db_path": str(db_path)},
    )
    catalog.ensure_collection(
        default_collection_id,
        title=label,
        domain_lane="normative",
        default_sensitivity="public_norm",
    )

    uri = f"file:{db_path.as_posix()}?mode=ro"
    src_conn = sqlite3.connect(uri, uri=True)
    try:
        rows = list(
            src_conn.execute("SELECT id, document_id, version, body FROM sources").fetchall()
        )
        max_version_by_doc: dict[str, int] = {}
        for sid, doc_id, version, _ in rows:
            key = str(doc_id or sid)
            ver = int(version or 1)
            if ver > max_version_by_doc.get(key, -1):
                max_version_by_doc[key] = ver

        records: list[SourceRecord] = []
        for sid, doc_id, version, body_raw in rows:
            body = json.loads(body_raw)
            case_id = body.get("case_id")
            if case_id and not include_case_private:
                continue
            category = body.get("category") or ""
            is_norm = category in {"national_norm", "institutional_norm"}
            col_id = body.get("collection_id") or default_collection_id
            filename = body.get("filename") or f"{sid}.pdf"
            ext = normalize_ext(Path(filename).suffix, filename) or ".pdf"
            sha = body.get("sha256") or ""
            key = str(doc_id or sid)
            ver = int(version or 1)
            computed_latest = ver == max_version_by_doc.get(key, ver)
            if "is_latest" in body:
                computed_latest = bool(body["is_latest"]) and computed_latest
            records.append(
                SourceRecord(
                    sha256=sha,
                    bytes=int(body.get("size_bytes") or body.get("bytes") or 1),
                    ext=ext,
                    logical_path=f"biblioteca/{col_id}/{sid}/{filename}",
                    storage_path=f"library/{sid}/original{ext}",
                    original_filename=filename,
                    collection_id=col_id,
                    title=body.get("title") or filename,
                    sensitivity="case_private" if case_id else (
                        "public_norm" if is_norm else "institutional_general"
                    ),
                    lane_hint="normative" if is_norm else None,
                    doc_family_hint="norm" if is_norm else None,
                    catalog_validity=body.get("validity") or "unknown",
                    is_latest=computed_latest,
                    case_id=case_id,
                    external_id=f"biblioteca:{sid}",
                    source_tags={
                        "document_id": doc_id,
                        "version": version,
                        "category": category,
                        "extraction_status": body.get("extraction_status"),
                    },
                )
            )

        run_id = catalog.start_ingest_run(root_id)
        try:
            stats = catalog.upsert_records(
                root_id=root_id,
                run_id=run_id,
                records=records,
                deactivate_missing=False,
            )
            catalog.finish_ingest_run(run_id, root_id, stats, status="completed")
            return stats
        except Exception:
            catalog.finish_ingest_run(run_id, root_id, {"errors_count": 1}, status="failed")
            raise
    finally:
        src_conn.close()


def ingest_otrs_tickets(
    catalog: CorpusCatalog,
    tickets: Iterable[dict],
    *,
    root_id: str = "otrs_udea",
    label: str = "OTRS · PQRS Facultad de Ingeniería",
    base_url: str = "https://atencionciudadano.udea.edu.co/otrs",
    collection_id: str = "otrs-pqrs",
    attachments_root: Path | None = None,
    sync_cursor_after: str | None = None,
) -> dict:
    """Contrato incremental para ingerir tickets, artículos y adjuntos de la API OTRS.

    Acepta tanto claves estándar de OTRS GenericInterface (`TicketNumber`, `TicketID`,
    `Title`, `Queue`, `State`, `Created`, `Changed`, `Article`, `Attachment`) como
    claves snake_case normalizadas. Los adjuntos con `sha256` se deduplican
    automáticamente contra el resto del corpus (`D:`, carpetas, etc.).
    """
    catalog.register_root(
        root_id=root_id,
        label=label,
        connector_type="otrs_api",
        base_path=str(attachments_root) if attachments_root else base_url,
        is_readonly=True,
        config={"base_url": base_url, "collection_id": collection_id},
    )
    catalog.ensure_collection(
        collection_id,
        title=label,
        domain_lane="documental",
        default_sensitivity="case_private",
    )

    records: list[SourceRecord] = []
    ext_records: list[ExternalRecord] = []
    latest_cursor = sync_cursor_after

    for raw_ticket in tickets:
        ticket_id = str(raw_ticket.get("TicketID") or raw_ticket.get("ticket_id") or "").strip()
        ticket_number = str(
            raw_ticket.get("TicketNumber") or raw_ticket.get("ticket_number") or ticket_id
        ).strip()
        if not ticket_number:
            continue

        title = str(raw_ticket.get("Title") or raw_ticket.get("title") or f"Ticket {ticket_number}")
        queue = str(raw_ticket.get("Queue") or raw_ticket.get("queue") or "OTRS")
        state = str(raw_ticket.get("State") or raw_ticket.get("state") or "")
        created = str(raw_ticket.get("Created") or raw_ticket.get("created") or "")
        changed = str(raw_ticket.get("Changed") or raw_ticket.get("changed") or created)
        if changed and (latest_cursor is None or changed > latest_cursor):
            latest_cursor = changed

        ticket_year = infer_year(f"{created} {changed} {ticket_number}")
        dossier_key = f"OTRS-{ticket_number}"
        ticket_dossier = ExtractedDossier(
            dossier_type="otrs_ticket",
            dossier_key=dossier_key,
            title=title[:240],
            year=ticket_year,
            unit=queue,
            role_in_dossier="peticion_pqrs",
        )
        ticket_entity = ExtractedEntity(
            entity_type="otrs_ticket",
            value_norm=ticket_number,
            raw_value=ticket_number,
            evidence_source="metadata",
        )

        ext_records.append(
            ExternalRecord(
                source_system="otrs",
                external_key=f"ticket:{ticket_id or ticket_number}",
                payload={
                    "ticket_id": ticket_id,
                    "ticket_number": ticket_number,
                    "title": title,
                    "queue": queue,
                    "state": state,
                    "created": created,
                    "changed": changed,
                },
            )
        )

        ticket_case_id = str(
            raw_ticket.get("case_id") or raw_ticket.get("CaseID") or f"otrs:{ticket_number}"
        ).strip()
        articles = raw_ticket.get("Article") or raw_ticket.get("articles") or []
        if isinstance(articles, dict):
            articles = [articles]
        for idx, art in enumerate(articles, 1):
            art_id = str(art.get("ArticleID") or art.get("article_id") or idx)
            subject = str(art.get("Subject") or art.get("subject") or title)
            body_text = str(art.get("Body") or art.get("body") or "").strip()
            art_created = str(art.get("CreateTime") or art.get("created_at") or created)
            sender_type = str(art.get("SenderType") or art.get("sender_type") or "")
            art_sens = str(
                art.get("sensitivity") or raw_ticket.get("sensitivity") or "case_private"
            )
            art_case_id = str(art.get("case_id") or ticket_case_id).strip()

            if body_text:
                canonical_text = f"Asunto: {subject}\n\n{body_text}"
                art_sha = hashlib.sha256(canonical_text.encode("utf-8")).hexdigest()
                art_role = "oficio_comunicacion" if sender_type == "agent" else "peticion_pqrs"
                art_dossier = ExtractedDossier(
                    dossier_type="otrs_ticket",
                    dossier_key=dossier_key,
                    title=title[:240],
                    year=ticket_year,
                    unit=queue,
                    role_in_dossier=art_role,
                )
                records.append(
                    SourceRecord(
                        sha256=art_sha,
                        bytes=len(canonical_text.encode("utf-8")),
                        ext=".txt",
                        logical_path=f"otrs/{queue}/{ticket_number}/article_{art_id}.txt",
                        storage_path=None,
                        original_filename=f"ticket_{ticket_number}_article_{art_id}.txt",
                        collection_id=collection_id,
                        title=subject,
                        sensitivity=art_sens,
                        doc_family_hint="ticket_article",
                        unit_or_issuer=queue,
                        doc_date=art_created or None,
                        year=ticket_year,
                        case_id=art_case_id,
                        external_id=f"otrs:{ticket_id or ticket_number}:art:{art_id}",
                        role_hint="ticket_article",
                        source_tags={
                            "ticket_number": ticket_number,
                            "article_id": art_id,
                            "sender_type": sender_type,
                            "state": state,
                            "origin_case_id": art_case_id,
                        },
                        source_updated_at=art_created or changed or None,
                        inline_text=canonical_text,
                        extra_entities=(ticket_entity,),
                        extra_dossiers=(art_dossier,),
                    )
                )

            attachments = art.get("Attachment") or art.get("attachments") or []
            if isinstance(attachments, dict):
                attachments = [attachments]
            for att_idx, att in enumerate(attachments, 1):
                fname = str(att.get("Filename") or att.get("filename") or f"adjunto_{att_idx}")
                att_sha = str(att.get("sha256") or "").strip().lower()
                att_bytes = int(att.get("FilesizeRaw") or att.get("bytes") or 0)
                storage_rel = att.get("storage_path")
                if not att_sha and att.get("local_path"):
                    lp = Path(att["local_path"])
                    if lp.is_file():
                        att_sha = sha256_file(lp)
                        att_bytes = lp.stat().st_size
                        if attachments_root:
                            storage_rel = _relative_under_root(str(lp), attachments_root)
                if not att_sha:
                    continue
                att_sens = str(att.get("sensitivity") or art_sens)
                att_case_id = str(att.get("case_id") or art_case_id).strip()
                att_dossier = ExtractedDossier(
                    dossier_type="otrs_ticket",
                    dossier_key=dossier_key,
                    title=title[:240],
                    year=ticket_year,
                    unit=queue,
                    role_in_dossier=detect_role_in_dossier(fname, fname, hint="ticket_attachment"),
                )
                records.append(
                    SourceRecord(
                        sha256=att_sha,
                        bytes=att_bytes,
                        ext=normalize_ext("", fname),
                        logical_path=(
                            f"otrs/{queue}/{ticket_number}/article_{art_id}/{att_idx}_{fname}"
                        ),
                        storage_path=storage_rel,
                        original_filename=fname,
                        collection_id=collection_id,
                        sensitivity=att_sens,
                        doc_family_hint="ticket_attachment",
                        unit_or_issuer=queue,
                        doc_date=art_created or None,
                        year=ticket_year,
                        case_id=att_case_id,
                        external_id=f"otrs:{ticket_id or ticket_number}:art:{art_id}:att:{att_idx}",
                        role_hint="ticket_attachment",
                        source_tags={
                            "ticket_number": ticket_number,
                            "article_id": art_id,
                            "state": state,
                            "origin_case_id": att_case_id,
                        },
                        source_updated_at=art_created or changed or None,
                        extra_entities=(ticket_entity,),
                        extra_dossiers=(att_dossier or ticket_dossier,),
                    )
                )

    run_id = catalog.start_ingest_run(root_id)
    try:
        stats = catalog.upsert_records(
            root_id=root_id,
            run_id=run_id,
            records=records,
            deactivate_missing=False,
        )
        ext_stats = catalog.upsert_external_records(ext_records)
        stats["external"] = ext_stats
        catalog.finish_ingest_run(
            run_id,
            root_id,
            stats,
            status="completed",
            sync_cursor_after=latest_cursor,
        )
        return stats
    except Exception:
        catalog.finish_ingest_run(run_id, root_id, {"errors_count": 1}, status="failed")
        raise


def _epoch_to_iso(ts: float) -> str:
    import datetime as dt

    return dt.datetime.fromtimestamp(ts, tz=dt.UTC).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="CLI de gestión e ingesta incremental para corpus_master.sqlite."
    )
    parser.add_argument(
        "--corpus-db",
        type=Path,
        default=Path(r"D:\fiaga_corpus\corpus_master.sqlite"),
        help="Ruta de corpus_master.sqlite (por defecto D:\\fiaga_corpus\\corpus_master.sqlite).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="Inicializa corpus_master.sqlite vacío.")

    p_piloto = sub.add_parser("ingest-piloto", help="Ingiere D:\\fiaga_piloto_fuentes.")
    p_piloto.add_argument(
        "--piloto-root", type=Path, default=Path(r"D:\fiaga_piloto_fuentes")
    )
    p_piloto.add_argument(
        "--mirror-root", type=Path, default=DEFAULT_MIRROR_ROOT
    )

    p_z = sub.add_parser("ingest-espejo-z", help="Ingiere prioridades desde espejo Z (PG RO).")
    p_z.add_argument("--priorities", default="1", help="Lista separada por comas (ej. 1 o 2,3).")
    p_z.add_argument("--mirror-root", type=Path, default=DEFAULT_MIRROR_ROOT)
    p_z.add_argument(
        "--fase2-dir",
        type=Path,
        default=Path(r"C:\Users\Soportedrai\Inventario_Z_20261214\fase2"),
    )
    p_z.add_argument("--limit", type=int, default=None)

    p_folder = sub.add_parser("ingest-folder", help="Ingiere cualquier carpeta local futura.")
    p_folder.add_argument("--folder", type=Path, required=True)
    p_folder.add_argument("--root-id", required=True)
    p_folder.add_argument("--label", required=True)
    p_folder.add_argument("--collection-id", required=True)
    p_folder.add_argument("--sensitivity", default="institutional_general")
    p_folder.add_argument("--lane-hint", default=None)

    sub.add_parser("verify", help="Audita integridad, PII y estadísticas de corpus_master.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.command == "verify":
        report = verify_corpus_master(args.corpus_db)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    with CorpusCatalog(args.corpus_db) as catalog:
        if args.command == "init":
            result = {"initialized": str(args.corpus_db)}
        elif args.command == "ingest-piloto":
            result = ingest_piloto_catalog(
                catalog,
                args.piloto_root,
                mirror_root=args.mirror_root,
            )
        elif args.command == "ingest-espejo-z":
            priorities = tuple(int(x.strip()) for x in args.priorities.split(",") if x.strip())
            result = ingest_espejo_z(
                catalog,
                priorities=priorities,
                mirror_root=args.mirror_root,
                fase2_dir=args.fase2_dir,
                limit=args.limit,
            )
        elif args.command == "ingest-folder":
            result = ingest_local_folder(
                catalog,
                args.folder,
                root_id=args.root_id,
                label=args.label,
                collection_id=args.collection_id,
                sensitivity=args.sensitivity,
                lane_hint=args.lane_hint,
            )
        else:
            raise ValueError(f"Comando desconocido: {args.command}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
