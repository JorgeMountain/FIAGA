"""Pruebas unitarias e integración del catálogo maestro unificado (Fase 1)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from pqrs_claro.config import Settings
from pqrs_claro.corpus_connectors import (
    ingest_biblioteca_sqlite,
    ingest_local_folder,
    ingest_otrs_tickets,
    ingest_piloto_catalog,
)
from pqrs_claro.corpus_master import (
    CorpusCatalog,
    CorpusVerificationError,
    SourceRecord,
    open_corpus_master,
    verify_corpus_master,
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_schema_init_and_settings_corpus_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "corpus_master.sqlite"
    with CorpusCatalog(db_path):
        pass
    report = verify_corpus_master(db_path)
    assert report["integrity"] == "ok"
    assert report["pii_leaks"] == 0
    assert report["total_documents"] == 0

    custom_dir = tmp_path / "mi_corpus"
    monkeypatch.setattr("pqrs_claro.config.ROOT", tmp_path)
    monkeypatch.setenv("PQRS_CLARO_CORPUS_DIR", str(custom_dir))
    monkeypatch.setenv("PQRS_CLARO_DATA_DIR", str(tmp_path / "data"))
    settings = Settings.load()
    assert settings.corpus_dir == custom_dir
    assert settings.resolved_corpus_dir == custom_dir

    monkeypatch.delenv("PQRS_CLARO_CORPUS_DIR")
    settings_default = Settings.load()
    assert settings_default.corpus_dir is None
    assert settings_default.resolved_corpus_dir == (tmp_path / "data" / "corpus")


def test_global_dedup_and_fail_closed_pii_promotion(tmp_path: Path):
    db_path = tmp_path / "corpus_master.sqlite"
    shared_sha = _sha("contrato-personal-oculto")

    with CorpusCatalog(db_path) as catalog:
        catalog.register_root(
            root_id="root_a",
            label="Origen A",
            connector_type="local_folder",
            base_path=str(tmp_path / "a"),
        )
        run1 = catalog.start_ingest_run("root_a")
        s1 = catalog.upsert_records(
            root_id="root_a",
            run_id=run1,
            records=[
                SourceRecord(
                    sha256=shared_sha,
                    bytes=12345,
                    ext=".pdf",
                    logical_path="03_Matriz_3/ASCON/ASCON25-734/A07022.pdf",
                    storage_path="03_Matriz_3/ASCON/ASCON25-734/A07022.pdf",
                    original_filename="A07022.pdf",
                    collection_id="dependencias-ascon",
                    sensitivity="contractual_y_general",
                )
            ],
        )
        catalog.finish_ingest_run(run1, "root_a", s1)
        assert s1["docs_new"] == 1
        assert s1["pii_excluded"] == 0

        # Antes de detectar PII, tenía entidad y dossier ASCON-25-734.
        ent_before = catalog.conn.execute("SELECT COUNT(*) FROM document_entities").fetchone()[0]
        assert ent_before >= 1

        # Llega el mismo SHA-256 desde una ruta/marca restringido_pii -> promoción fail-closed.
        catalog.register_root(
            root_id="root_b",
            label="Origen B",
            connector_type="local_folder",
            base_path=str(tmp_path / "b"),
        )
        run2 = catalog.start_ingest_run("root_b")
        s2 = catalog.upsert_records(
            root_id="root_b",
            run_id=run2,
            records=[
                SourceRecord(
                    sha256=shared_sha,
                    bytes=12345,
                    ext=".pdf",
                    logical_path="REGISTROS/PERSONAL/CONTRATOS/PS_persona.pdf",
                    storage_path="REGISTROS/PERSONAL/CONTRATOS/PS_persona.pdf",
                    original_filename="PS_persona.pdf",
                    collection_id="restringido-pii",
                    sensitivity="restringido_pii",
                )
            ],
        )
        catalog.finish_ingest_run(run2, "root_b", s2)
        assert s2["docs_dedup"] == 1
        assert s2["pii_promoted"] == 1

    report = verify_corpus_master(db_path)
    assert report["total_documents"] == 1
    assert report["total_locations"] == 2
    assert report["by_lane"] == {"excluded": {"docs": 1, "gb": 0.0}}
    assert report["by_extract_status"] == {"excluded_pii": 1}
    assert report["total_entities"] == 0
    assert report["total_dossiers"] == 0


def test_format_and_lane_routing(tmp_path: Path):
    db_path = tmp_path / "corpus_master.sqlite"
    with CorpusCatalog(db_path) as catalog:
        catalog.register_root(
            root_id="r1",
            label="Prueba formatos",
            connector_type="local_folder",
            base_path=str(tmp_path),
        )
        run = catalog.start_ingest_run("r1")
        stats = catalog.upsert_records(
            root_id="r1",
            run_id=run,
            records=[
                SourceRecord(
                    sha256=_sha("norm-1"),
                    bytes=5000,
                    ext=".pdf",
                    logical_path="P1/Acuerdo Superior 10 de 1994.pdf",
                    original_filename="Acuerdo Superior 10 de 1994.pdf",
                    collection_id="normativa-z-p1",
                    sensitivity="public_norm",
                    lane_hint="normative",
                ),
                SourceRecord(
                    sha256=_sha("excel-1"),
                    bytes=9000,
                    ext=".xlsx",
                    logical_path="06_matrices_y_controles/01_Matriz_1_Ingenieria.xlsx",
                    original_filename="01_Matriz_1_Ingenieria.xlsx",
                    collection_id="matrices-y-controles",
                    sensitivity="control_matrix",
                ),
                SourceRecord(
                    sha256=_sha("legacy-doc"),
                    bytes=4000,
                    ext=".doc",
                    logical_path="P2/Oficio_2018_001.doc",
                    original_filename="Oficio_2018_001.doc",
                    collection_id="oficios-pqrs-z-p2",
                    sensitivity="institutional_general",
                ),
                SourceRecord(
                    sha256=_sha("video-1"),
                    bytes=90_000_000,
                    ext=".mp4",
                    logical_path="reunion.mp4",
                    original_filename="reunion.mp4",
                    collection_id="dependencias-apoyo-varios",
                    sensitivity="institutional_general",
                ),
                SourceRecord(
                    sha256=_sha("empty-1"),
                    bytes=0,
                    ext=".pdf",
                    logical_path="vacio.pdf",
                    original_filename="vacio.pdf",
                    collection_id="dependencias-apoyo-varios",
                    sensitivity="institutional_general",
                ),
            ],
        )
        catalog.finish_ingest_run(run, "r1", stats)

    report = verify_corpus_master(db_path)
    assert report["by_lane"]["normative"]["docs"] == 1
    assert report["by_lane"]["tabular"]["docs"] == 1
    assert report["by_lane"]["documental"]["docs"] == 1
    assert report["by_lane"]["excluded"]["docs"] == 2
    assert report["by_extract_status"]["pending"] == 2
    assert report["by_extract_status"]["pending_conversion"] == 1
    assert report["by_extract_status"]["excluded_format"] == 1
    assert report["by_extract_status"]["empty_file"] == 1
    assert report["by_dossier_type"]["norm_canonical"] == 1
    assert report["by_entity_type"]["agreement_no"] == 1


def test_piloto_catalog_connector_with_onbase_and_secop(tmp_path: Path):
    piloto_root = tmp_path / "piloto"
    piloto_root.mkdir()
    mirror_root = tmp_path / "mirror"
    mirror_root.mkdir()
    src_db = piloto_root / "catalogo.sqlite"

    sha_onbase = _sha("estudio-4500134128")
    sha_ascon = _sha("minuta-ascon-25-734")
    sha_pii = _sha("hoja-de-vida-pii")
    sha_zref = _sha("contrato-en-z")

    conn = sqlite3.connect(src_db)
    conn.executescript(
        """
        CREATE TABLE documentos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sha256 TEXT, ubicacion TEXT, carpeta_bloque TEXT,
            ruta_relativa TEXT, ruta_absoluta TEXT, extension TEXT,
            bytes INTEGER, origen TEXT, sensibilidad TEXT,
            matrices TEXT, referencia TEXT, etiquetas TEXT,
            nombre_original TEXT, presente_en_espejo_z INTEGER, verificado_sha256 INTEGER
        );
        CREATE TABLE onbase_metadatos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pedido TEXT, tipo TEXT, documento TEXT, codigo TEXT,
            formato TEXT, creacion TEXT, folio TEXT, sha256 TEXT,
            sugerido TEXT, presente_en_espejo_z INTEGER, presente_en_piloto INTEGER
        );
        CREATE TABLE secop_enlaces (url TEXT, fuentes TEXT);
        """
    )
    conn.executemany(
        """
        INSERT INTO documentos
            (sha256, ubicacion, carpeta_bloque, ruta_relativa, ruta_absoluta, extension,
             bytes, origen, sensibilidad, matrices, referencia, etiquetas, nombre_original,
             presente_en_espejo_z, verificado_sha256)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        """,
        [
            (
                sha_onbase,
                "piloto_complemento",
                "01_onbase",
                "01_onbase/4500134128/ESTUDIO_PREVIO.pdf",
                str(piloto_root / "01_onbase" / "4500134128" / "ESTUDIO_PREVIO.pdf"),
                ".pdf",
                20480,
                "onbase",
                "contractual_y_general",
                "M1",
                "4500134128",
                "OnBase",
                "ESTUDIO_PREVIO_4500134128.pdf",
                0,
            ),
            (
                sha_ascon,
                "piloto_complemento",
                "03_dependencias_onedrive",
                (
                    "03_dependencias_onedrive/ascon_2023_2026_curado/REGISTROS/"
                    "4. PROYECTOS 2025/ASCON25-734 CORNARE/Minuta_21340005-0042-2025.docx"
                ),
                str(
                    piloto_root
                    / "03_dependencias_onedrive"
                    / "ascon_2023_2026_curado"
                    / "Minuta_21340005-0042-2025.docx"
                ),
                ".docx",
                30720,
                "archivo_frio_ascon_2023_2026",
                "contractual_y_general",
                "M3",
                "",
                "ASCON",
                "Minuta_21340005-0042-2025.docx",
                0,
            ),
            (
                sha_pii,
                "piloto_complemento",
                "05_z_faltantes_restringido_pii",
                "05_z_faltantes_restringido_pii/Hoja_de_vida.pdf",
                str(piloto_root / "05_z_faltantes_restringido_pii" / "Hoja_de_vida.pdf"),
                ".pdf",
                10240,
                "unidad_z",
                "restringido_pii",
                "M2",
                "",
                "PII",
                "Hoja_de_vida.pdf",
                0,
            ),
            (
                sha_zref,
                "espejo_z",
                "fiaga_archivo/sin_prioridad",
                "01_Matriz_1/P91_Contratos/4500125487_Contrato.pdf",
                str(mirror_root / "sin_prioridad" / sha_zref[:2] / f"{sha_zref}.pdf"),
                ".pdf",
                40960,
                "unidad_z",
                "contractual_y_general",
                "M1",
                "4500125487",
                "Contrato Z",
                "4500125487_Contrato.pdf",
                1,
            ),
        ],
    )
    conn.execute(
        """
        INSERT INTO onbase_metadatos
            (pedido, tipo, documento, codigo, formato, creacion, folio, sha256,
             sugerido, presente_en_espejo_z, presente_en_piloto)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1)
        """,
        (
            "4500134128",
            "estudio",
            "ESTUDIO_PREVIO_CONVENIENCIA_4500134128",
            "12300-08-13-2025-00918",
            "PDF",
            "1/11/2024",
            "13",
            sha_onbase,
            "ok",
        ),
    )
    conn.execute(
        "INSERT INTO secop_enlaces (url, fuentes) VALUES (?, ?)",
        ("https://community.secop.gov.co/Public/Archive/123", "anexos24.json"),
    )
    conn.commit()
    conn.close()

    src_sha_before = _file_sha(src_db)
    out_db = tmp_path / "corpus_master.sqlite"
    with CorpusCatalog(out_db) as catalog:
        res1 = ingest_piloto_catalog(catalog, piloto_root, mirror_root=mirror_root)
        # Segunda ejecución idempotente.
        res2 = ingest_piloto_catalog(catalog, piloto_root, mirror_root=mirror_root)

    assert _file_sha(src_db) == src_sha_before
    assert res1["piloto"]["docs_new"] == 3
    assert res1["mirror_refs"]["docs_new"] == 1
    assert res1["external"]["external_linked"] == 1
    assert res2["piloto"]["docs_new"] == 0
    assert res2["mirror_refs"]["docs_new"] == 0

    report = verify_corpus_master(out_db)
    assert report["total_documents"] == 4
    assert report["by_sensitivity"]["restricted_pii"] == 1
    assert report["by_external_system"]["onbase"] == {"total": 1, "linked": 1}
    assert report["by_external_system"]["secop"] == {"total": 1, "linked": 0}
    assert report["by_dossier_type"]["project_ascon"] == 1
    assert report["by_dossier_type"]["contract_order"] == 2
    assert report["by_entity_type"]["onbase_code"] == 1


def test_local_folder_connector_incremental_and_soft_deactivate(tmp_path: Path):
    db_path = tmp_path / "corpus_master.sqlite"
    folder = tmp_path / "nueva_fuente_sharepoint"
    folder.mkdir()
    f1 = folder / "Acta_15_de_2026.pdf"
    f2 = folder / "Presupuesto_2026.xlsx"
    f1.write_bytes(b"%PDF-1.4 contenido acta 15")
    f2.write_bytes(b"PK\x03\x04 contenido excel")

    with CorpusCatalog(db_path) as catalog:
        s1 = ingest_local_folder(
            catalog,
            folder,
            root_id="sp_nuevo_2026",
            label="Nueva descarga SharePoint 2026",
            collection_id="actas-facultad-2026",
        )
        assert s1["docs_new"] == 2
        assert s1["locations_deactivated"] == 0

        # Borramos f2 y agregamos f3 (copia exacta de f1 en otra subcarpeta) + f4 nueva.
        f2.unlink()
        sub = folder / "copias"
        sub.mkdir()
        (sub / "Acta_15_copia.pdf").write_bytes(b"%PDF-1.4 contenido acta 15")
        (folder / "Oficio_PQRS_11305703.txt").write_text("Respuesta oficial", encoding="utf-8")

        s2 = ingest_local_folder(
            catalog,
            folder,
            root_id="sp_nuevo_2026",
            label="Nueva descarga SharePoint 2026",
            collection_id="actas-facultad-2026",
        )
        assert s2["docs_new"] == 1
        assert s2["docs_dedup"] == 2
        assert s2["locations_deactivated"] == 1

    report = verify_corpus_master(db_path)
    assert report["total_documents"] == 3
    assert report["active_locations"] == 3
    assert report["total_locations"] == 4
    assert report["by_dossier_type"]["pqrs_case"] == 1


def test_otrs_ticket_connector_incremental_and_attachment_dedup(tmp_path: Path):
    db_path = tmp_path / "corpus_master.sqlite"
    att_file = tmp_path / "Minuta_4500126163.pdf"
    att_file.write_bytes(b"%PDF-1.4 minuta compartida")
    att_sha = _file_sha(att_file)

    tickets = [
        {
            "TicketID": "90123",
            "TicketNumber": "20261219100045",
            "Title": "Derecho de petición contrato 4500126163",
            "Queue": "Ingeniería::Decanatura",
            "State": "open",
            "Created": "2026-12-19 10:00:00",
            "Changed": "2026-12-19 15:30:00",
            "Article": [
                {
                    "ArticleID": "501",
                    "SenderType": "customer",
                    "Subject": "Solicitud copia de minuta 4500126163",
                    "Body": "Solicito copia del contrato y acta de inicio del pedido 4500126163.",
                    "CreateTime": "2026-12-19 10:00:00",
                },
                {
                    "ArticleID": "502",
                    "SenderType": "agent",
                    "Subject": "Re: Solicitud copia de minuta 4500126163",
                    "Body": "Se adjunta la minuta solicitada para su revisión.",
                    "CreateTime": "2026-12-19 15:30:00",
                    "Attachment": [
                        {
                            "Filename": "Minuta_4500126163.pdf",
                            "local_path": str(att_file),
                        }
                    ],
                },
            ],
        }
    ]

    with CorpusCatalog(db_path) as catalog:
        # Precargamos el mismo PDF desde otro origen para comprobar deduplicación global.
        catalog.register_root(
            root_id="existing_d",
            label="Disco D",
            connector_type="local_folder",
            base_path=str(tmp_path),
        )
        r0 = catalog.start_ingest_run("existing_d")
        catalog.upsert_records(
            root_id="existing_d",
            run_id=r0,
            records=[
                SourceRecord(
                    sha256=att_sha,
                    bytes=att_file.stat().st_size,
                    ext=".pdf",
                    logical_path="contratos/Minuta_4500126163.pdf",
                    original_filename="Minuta_4500126163.pdf",
                    collection_id="onbase-ingenieria",
                    sensitivity="contractual_general",
                )
            ],
        )
        catalog.finish_ingest_run(r0, "existing_d", {"files_seen": 1, "docs_new": 1})

        s1 = ingest_otrs_tickets(catalog, tickets, attachments_root=tmp_path)
        assert s1["docs_new"] == 2  # 2 artículos inline
        assert s1["docs_dedup"] == 1  # adjunto deduplicado por SHA-256
        assert catalog.get_sync_cursor("otrs_udea") == "2026-12-19 15:30:00"

        # Re-ingesta idempotente del mismo ticket.
        s2 = ingest_otrs_tickets(catalog, tickets, attachments_root=tmp_path)
        assert s2["docs_new"] == 0
        assert s2["docs_dedup"] == 3

    report = verify_corpus_master(db_path)
    assert report["total_documents"] == 3
    assert report["by_dossier_type"]["otrs_ticket"] == 1
    assert report["by_entity_type"]["otrs_ticket"] == 3
    assert report["by_external_system"]["otrs"] == {"total": 1, "linked": 0}


def test_biblioteca_sqlite_connector_preserves_validity(tmp_path: Path):
    bib_db = tmp_path / "biblioteca.sqlite"
    conn = sqlite3.connect(bib_db)
    conn.execute(
        """
        CREATE TABLE sources (
            id TEXT PRIMARY KEY,
            document_id TEXT,
            version INTEGER,
            body TEXT NOT NULL,
            pages TEXT NOT NULL
        )
        """
    )
    norm_body = {
        "id": "src_norm_1",
        "document_id": "doc_norm_1",
        "version": 1,
        "sha256": _sha("acuerdo-superior-432-2014"),
        "filename": "Acuerdo_Superior_432_de_2014.pdf",
        "title": "Acuerdo Superior 432 de 2014 · Estatuto de Contratación",
        "category": "institutional_norm",
        "collection_id": "consejo-superior",
        "validity": "unknown",
        "is_latest": True,
        "size_bytes": 54321,
    }
    case_body = {
        "id": "src_case_1",
        "document_id": "doc_case_1",
        "version": 1,
        "sha256": _sha("soporte-privado-expediente"),
        "filename": "soporte_caso.pdf",
        "title": "Soporte privado",
        "category": "case_evidence",
        "case_id": "case-99",
        "validity": "unknown",
        "is_latest": True,
        "size_bytes": 1000,
    }
    conn.execute(
        "INSERT INTO sources VALUES (?, ?, ?, ?, ?)",
        ("src_norm_1", "doc_norm_1", 1, json.dumps(norm_body), "[]"),
    )
    conn.execute(
        "INSERT INTO sources VALUES (?, ?, ?, ?, ?)",
        ("src_case_1", "doc_case_1", 1, json.dumps(case_body), "[]"),
    )
    conn.commit()
    conn.close()

    out_db = tmp_path / "corpus_master.sqlite"
    with CorpusCatalog(out_db) as catalog:
        stats = ingest_biblioteca_sqlite(catalog, bib_db)
    assert stats["docs_new"] == 1  # excluyó case_id por defecto

    report = verify_corpus_master(out_db)
    assert report["by_lane"]["normative"]["docs"] == 1
    with open_corpus_master(out_db, readonly=True) as check:
        val = check.execute("SELECT catalog_validity FROM documents").fetchone()[0]
    assert val == "unknown"


def test_verify_catches_pii_leak_tampering(tmp_path: Path):
    db_path = tmp_path / "corpus_master.sqlite"
    with CorpusCatalog(db_path) as catalog:
        catalog.register_root(
            root_id="r_pii",
            label="Test PII",
            connector_type="local_folder",
            base_path=str(tmp_path),
        )
        run = catalog.start_ingest_run("r_pii")
        catalog.upsert_records(
            root_id="r_pii",
            run_id=run,
            records=[
                SourceRecord(
                    sha256=_sha("pii-secret"),
                    bytes=1024,
                    ext=".pdf",
                    logical_path="restringido_pii/nomina.pdf",
                    original_filename="nomina.pdf",
                    collection_id="restringido-pii",
                    sensitivity="restringido_pii",
                )
            ],
        )
        catalog.conn.execute(
            "UPDATE documents SET lane = 'documental' WHERE sensitivity = 'restricted_pii'"
        )
        catalog.conn.commit()

    with pytest.raises(CorpusVerificationError, match="Fuga crítica"):
        verify_corpus_master(db_path)


def test_biblioteca_import_computes_is_latest_initially_and_on_resync(tmp_path: Path):
    """Hallazgo #12: solo la última versión por document_id queda is_latest=1."""
    bib_db = tmp_path / "biblioteca.sqlite"
    conn = sqlite3.connect(bib_db)
    conn.execute(
        "CREATE TABLE sources (id TEXT, document_id TEXT, version INTEGER, body TEXT, pages TEXT)"
    )
    sha_v1 = _sha("norma-v1")
    sha_v2 = _sha("norma-v2")
    body_v1 = {
        "title": "Acuerdo 10",
        "filename": "acuerdo_10_v1.pdf",
        "category": "institutional_norm",
        "collection_id": "normativa-z-p1",
        "sha256": sha_v1,
        "validity": "current",
        "size_bytes": 100,
    }
    conn.execute(
        "INSERT INTO sources VALUES (?, ?, ?, ?, ?)",
        ("src_v1", "doc_acuerdo_10", 1, json.dumps(body_v1), "[]"),
    )
    conn.commit()

    out_db = tmp_path / "corpus_master.sqlite"
    with CorpusCatalog(out_db) as catalog:
        ingest_biblioteca_sqlite(catalog, bib_db)
    with open_corpus_master(out_db, readonly=True) as check:
        rows1 = dict(check.execute("SELECT sha256, is_latest FROM documents").fetchall())
    assert rows1 == {sha_v1: 1}

    # Llega v2 para el mismo document_id y se resincroniza: v1 debe pasar a is_latest=0.
    body_v2 = {**body_v1, "filename": "acuerdo_10_v2.pdf", "sha256": sha_v2}
    conn.execute(
        "INSERT INTO sources VALUES (?, ?, ?, ?, ?)",
        ("src_v2", "doc_acuerdo_10", 2, json.dumps(body_v2), "[]"),
    )
    conn.commit()
    conn.close()

    with CorpusCatalog(out_db) as catalog:
        ingest_biblioteca_sqlite(catalog, bib_db)
    with open_corpus_master(out_db, readonly=True) as check:
        rows2 = dict(check.execute("SELECT sha256, is_latest FROM documents").fetchall())
    assert rows2 == {sha_v1: 0, sha_v2: 1}
