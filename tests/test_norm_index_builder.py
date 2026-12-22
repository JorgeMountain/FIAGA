"""Pruebas unitarias e integración del constructor atómico normativo v2 (PR 1)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from pqrs_claro.corpus_norm_bridge import build_normative_index_from_corpus
from pqrs_claro.norm_index_builder import (
    ALLOWED_OCR_TIERS,
    ALLOWED_TEXT_ORIGINS,
    BuildConfig,
    NormIndexVerificationError,
    build_normative_index,
    inspect_noise,
    main,
    verify_normative_index,
)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_synthetic_library(db_path: Path) -> Path:
    """Crea una biblioteca.sqlite mínima y ficticia que ejercita todos los invariantes PR-1."""
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE sources (
            id TEXT PRIMARY KEY,
            document_id TEXT,
            version INTEGER,
            body TEXT NOT NULL,
            pages TEXT NOT NULL
        );
        CREATE TABLE source_sector_labels (
            source_id TEXT PRIMARY KEY,
            issuer TEXT
        );
        """
    )

    def add_source(
        sid: str,
        *,
        title: str,
        category: str = "institutional_norm",
        collection_id: str | None = "consejo-superior-20261007",
        validity: str = "unknown",
        case_id: str | None = None,
        pages: list[dict],
        document_id: str | None = None,
        version: int = 1,
        issuer: str | None = None,
    ) -> None:
        body = {
            "id": sid,
            "document_id": document_id or f"doc-{sid}",
            "version": version,
            "sha256": hashlib.sha256((sid + title).encode()).hexdigest(),
            "title": title,
            "category": category,
            "collection_id": collection_id,
            "case_id": case_id,
            "validity": validity,
            "extraction_status": "ready",
            "extraction_revision": "test-rev-1",
            "is_latest": True,
        }
        conn.execute(
            "INSERT INTO sources (id, document_id, version, body, pages) VALUES (?, ?, ?, ?, ?)",
            (sid, body["document_id"], version, json.dumps(body), json.dumps(pages)),
        )
        if issuer:
            conn.execute(
                "INSERT INTO source_sector_labels (source_id, issuer) VALUES (?, ?)",
                (sid, issuer),
            )

    # 1a. Edición corta en carpeta ad-hoc del Estatuto de prueba (AS 10/1994)
    add_source(
        "statute_short_001",
        title="Acuerdo Superior 0010 · 1994/03/05 · Por el cual se expide el Estatuto de Prueba",
        collection_id="drive-pqrs-fuentes",
        pages=[
            {
                "number": 1,
                "method": "native",
                "needs_review": False,
                "text": (
                    "ACUERDO SUPERIOR 10\n"
                    "5 de marzo de 1994\n"
                    "Por el cual se expide el Estatuto de Prueba de la Universidad.\n"
                    "EL CONSEJO SUPERIOR\n"
                    "ACUERDA:\n"
                    "Artículo 1. Objeto. Regula el régimen de antigüedad y formación bilingüe.\n"
                ),
            }
        ],
    )

    # 1b. Edición consolidada oficial del mismo Estatuto (AS 10/1994) con concordancias,
    # artículo multi-página, artículo derogado interno, ligaduras PDF, firma y auditoría IP.
    add_source(
        "statute_full_002",
        title="Acuerdo Superior 0010 · 1994/03/05 · Por el cual se expide el Estatuto de Prueba",
        collection_id="consejo-superior-20261007",
        validity="unknown",
        issuer="Consejo Superior",
        pages=[
            {
                "number": 1,
                "method": "native",
                "needs_review": False,
                "text": (
                    "ACUERDO SUPERIOR 10\n"
                    "5 de marzo de 1994\n"
                    "Por el cual se expide el Estatuto de Prueba de la Universidad.\n"
                    "EL CONSEJO SUPERIOR\n"
                    "ACUERDA:\n"
                    "TÍTULO I\n"
                    "DISPOSICIONES GENERALES\n"
                    "Artículo 1. Objeto y ﬁnalidad. Regula la antigüedad y el plurilingüismo.\n"
                    "Concordancias:\n"
                    "AS 200/2005 - reforma parcial de disposiciones generales.\n"
                    "Artículo 2. Trámite multi-página. Primera parte del procedimiento de\n"
                    "evaluación en la página uno.\n"
                ),
            },
            {
                "number": 2,
                "method": "native",
                "needs_review": False,
                "text": (
                    "Continuación exacta del trámite de evaluación en la página dos.\n"
                    "Artículo 30. Régimen transitorio. (Artículo derogado por el Acuerdo Superior "
                    "200 de 2005).\n"
                    "Artículo 31. Vigencia. Este acuerdo rige a partir de su publicación.\n"
                    "PUBLÍQUESE Y CÚMPLASE\n"
                    "Nombre Ficticio Uno\n"
                    "Presidente\n"
                    "Nombre Ficticio Dos\n"
                    "Secretaria General\n"
                ),
            },
            {
                "number": 3,
                "method": "native",
                "needs_review": False,
                "text": (
                    "Informe de auditoría final\n"
                    "Adobe Acrobat Sign\n"
                    "Dirección IP: 198.51.100.42\n"
                    "Id de transacción: txn-0001\n"
                ),
            },
        ],
    )

    # 2. Acuerdo antiguo (AA 153/1999) que será derogado en página 2 por AA 609/2023
    add_source(
        "aa_153_1999_old",
        title=(
            "Acuerdo Académico 0153 · 1999/10/27 · Por el cual se reglamenta "
            "la distinción académica"
        ),
        collection_id="consejo-academico-20261009",
        validity="unknown",
        pages=[
            {
                "number": 1,
                "method": "native",
                "needs_review": False,
                "text": (
                    "ACUERDO ACADÉMICO 153\n"
                    "27 de octubre de 1999\n"
                    "Por el cual se reglamenta la distinción académica.\n"
                    "EL CONSEJO ACADÉMICO\n"
                    "ACUERDA:\n"
                    "Artículo 1. Creación. Créase la distinción académica anual.\n"
                ),
            }
        ],
    )

    # 3. Acuerdo posterior (AA 609/2023) cuya derogación aparece en la página 2 (Artículo 7)
    add_source(
        "aa_609_2023_new",
        title=(
            "Acuerdo Académico 609 · 2023/12/11 · Por el cual se reglamenta "
            "la distinción Excelencia Docente"
        ),
        collection_id="consejo-academico-20261009",
        validity="current",
        pages=[
            {
                "number": 1,
                "method": "native",
                "needs_review": False,
                "text": (
                    "ACUERDO ACADÉMICO 609\n"
                    "11 de diciembre de 2023\n"
                    "Por el cual se reglamenta la distinción Excelencia Docente.\n"
                    "EL CONSEJO ACADÉMICO\n"
                    "ACUERDA:\n"
                    "Artículo 1. Objeto. Se reglamenta la distinción Excelencia Docente.\n"
                ),
            },
            {
                "number": 2,
                "method": "native",
                "needs_review": False,
                "text": (
                    "Artículo 7. Vigencia y derogatorias. El presente acuerdo rige a partir de "
                    "su publicación y deroga el Acuerdo Académico 153 de 1999.\n"
                ),
            },
        ],
    )

    # 4. Acuerdo con fecha mal formada `2017x02x09` (recuperación estilo AA 517/2017)
    add_source(
        "aa_517_2017_fix",
        title=(
            "Acuerdo Académico 0517 · 2017x02x09 · Por el cual se crea una asignatura electiva"
        ),
        collection_id="consejo-academico-20261009",
        validity="unknown",
        pages=[
            {
                "number": 1,
                "method": "native",
                "needs_review": False,
                "text": (
                    "ACUERDO ACADÉMICO 517\n"
                    "9 de febrero de 2017\n"
                    "Por el cual se crea una asignatura electiva.\n"
                    "EL CONSEJO ACADÉMICO\n"
                    "ACUERDA:\n"
                    "Artículo 1. Aprobar la asignatura electiva de laboratorio.\n"
                ),
            }
        ],
    )

    # 5. Presupuesto anual para probar extracción de effective_period_start/end
    add_source(
        "budget_2025_as",
        title=(
            "Acuerdo Superior 0490 · 2024/11/26 · Por el cual se aprueba el Presupuesto "
            "General de la Universidad de Antioquia para la vigencia fiscal 2025"
        ),
        collection_id="consejo-superior-20261007",
        validity="unknown",
        pages=[
            {
                "number": 1,
                "method": "native",
                "needs_review": False,
                "text": (
                    "ACUERDO SUPERIOR 490\n"
                    "26 de noviembre de 2024\n"
                    "Por el cual se aprueba el Presupuesto General de la Universidad de Antioquia "
                    "para la vigencia fiscal 2025.\n"
                    "EL CONSEJO SUPERIOR\n"
                    "ACUERDA:\n"
                    "Artículo 1. Aprobar el presupuesto de ingresos y gastos para la vigencia "
                    "fiscal 2025.\n"
                ),
            }
        ],
    )

    # 6. Documento vacío sin texto en origen -> debe quedar con pending_reason
    add_source(
        "empty_1992_doc",
        title="Acuerdo Superior 0212 · 1992/05/04 · Documento histórico sin texto extraído",
        collection_id="consejo-superior-20261007",
        validity="unknown",
        pages=[{"number": 1, "method": "native", "needs_review": True, "text": "   \n  "}],
    )

    # 7. Documento OCR Oleada 1 limpio (2021) con needs_review=True en página 2
    ocr_p1 = (
        "ACUERDO ACADÉMICO 590\n"
        "15 de junio de 2021\n"
        "Por el cual se adopta el reglamento de prácticas académicas.\n"
        "EL CONSEJO ACADÉMICO\n"
        "ACUERDA:\n"
        "Artículo 1. Definición de práctica académica. La práctica académica constituye una "
        "actividad formativa orientada a integrar conocimientos teóricos y aplicados en "
        "escenarios institucionales y sociales debidamente convenidos por la unidad académica "
        "correspondiente conforme a las directrices vigentes.\n"
    )
    ocr_p2 = (
        "Artículo 2. Evaluación y seguimiento de prácticas. Cada facultad designará un asesor "
        "encargado de acompañar el desarrollo de la práctica académica, verificar el plan de "
        "trabajo concertado con la entidad cooperante y emitir la calificación definitiva al "
        "cierre del período académico respectivo conforme al reglamento estudiantil.\n"
    )
    add_source(
        "ocr_wave1_2021_ok",
        title=(
            "Acuerdo Académico 590 · 2021/06/15 · Por el cual se adopta el reglamento "
            "de prácticas académicas"
        ),
        collection_id="consejo-academico-20261009",
        validity="unknown",
        pages=[
            {"number": 1, "method": "ocr", "needs_review": False, "text": ocr_p1},
            {"number": 2, "method": "ocr", "needs_review": True, "text": ocr_p2},
        ],
    )

    # 8. Documento OCR degradado (Tier C) -> debe ser excluido en Oleada 1
    add_source(
        "ocr_tier_c_bad",
        title="Acuerdo Superior 0020 · 2018/01/10 · Documento OCR corrupto",
        collection_id="consejo-superior-20261007",
        pages=[
            {
                "number": 1,
                "method": "ocr",
                "needs_review": True,
                "text": "x q z w k j m n p @ # $ % ^ & * ~ a b c d e f g h i j",
            }
        ],
    )

    # 9. Norma adjunta a un expediente puntual (case_id != NULL) -> debe excluirse
    add_source(
        "private_case_norm",
        title="Acuerdo Superior 0999 · 2024/01/01 · Copia cargada dentro de un expediente",
        collection_id="consejo-superior-20261007",
        case_id="case-priv-001",
        pages=[
            {
                "number": 1,
                "method": "native",
                "needs_review": False,
                "text": "Artículo 1. Contenido de prueba en expediente puntual.\n",
            }
        ],
    )

    # 10. Colección de archivo de peticiones históricas -> debe excluirse automáticamente
    add_source(
        "hist_petition_row",
        title="Petición histórica de prueba",
        category="historical_petition",
        collection_id="archivo-peticiones-demo",
        pages=[{"number": 1, "method": "native", "needs_review": False, "text": "Solicitud."}],
    )
    add_source(
        "hist_petition_norm_copy",
        title="Anexo 1. Acuerdo Superior 0888 · 2022/03/03 · Norma anexada en archivo histórico",
        category="institutional_norm",
        collection_id="archivo-peticiones-demo",
        pages=[
            {
                "number": 1,
                "method": "native",
                "needs_review": False,
                "text": "Artículo 1. Norma perteneciente a colección de peticiones históricas.\n",
            }
        ],
    )

    conn.commit()
    conn.close()
    return db_path


@pytest.mark.parametrize("only_official", [False, True])
def test_multiple_collections_and_prefix_collisions_preserve_citations(
    tmp_path: Path, only_official: bool
) -> None:
    master, text, out = (tmp_path / name for name in ("master.db", "text.db", "norm.db"))
    first, second, legacy = "doc_abcdef1111", "doc_abcdef2222", "doc_9999993333"
    sources = {first: "Alfa", second: "Beta", legacy: "Gamma"}
    official = "consejo-superior-oficial"
    m, t = sqlite3.connect(master), sqlite3.connect(text)
    try:
        m.executescript("""
            CREATE TABLE documents(doc_id,sha256,title,unit_or_issuer,catalog_validity,
                is_latest,extract_status,extractor_version,lane,sensitivity,case_id);
            CREATE TABLE document_locations(doc_id,loc_id,collection_id,logical_path,
                original_filename,is_active);
        """)
        t.execute("CREATE TABLE document_pages(doc_id,page_no,method,needs_review,literal_text)")
        for did, name in sources.items():
            # Varias partes obligan a mantener la relación entre unidades padre e hijas.
            literal = f"Guía {name}\nArtículo 1. Objeto.\n" + f"Disposición {name}.\n" * 250
            m.execute(
                "INSERT INTO documents VALUES(?,?,?,NULL,'current',1,'ready','v1',"
                "'normative','public_norm',NULL)",
                (did, hashlib.sha256(literal.encode()).hexdigest(), f"Guía {name}"),
            )
            t.execute("INSERT INTO document_pages VALUES(?,1,'native',0,?)", (did, literal))
            m.execute(
                "INSERT INTO document_locations VALUES(?,1,'archivo','archivo','guia.pdf',1)",
                (did,),
            )
        # La colección ganadora es el alias, pero las citas deben usar el ID del maestro.
        m.execute(
            "INSERT INTO document_locations VALUES(?,2,?,'oficial','guia.pdf',1)",
            (first, official),
        )
        m.commit()
        t.commit()
    finally:
        m.close()
        t.close()
    config = BuildConfig(include_collections=(official,) if only_official else ())
    report = build_normative_index_from_corpus(master, text, out, config=config)
    assert report["norm_v2_report"]["verification"]["passed"]
    assert report["staging_export"] == {"unique_normative_docs": 3, "exported_sources": 4}
    conn = sqlite3.connect(out)
    try:
        docs = dict(conn.execute("SELECT doc_id,coleccion_origen FROM norm_documents"))
        assert docs.keys() == ({first} if only_official else set(sources))
        assert docs[first] == official
        editions = conn.execute(
            "SELECT canonical_doc_id,source_id_origen,collection_id FROM norm_document_editions "
            "WHERE document_id=? ORDER BY source_id_origen",
            (first,),
        ).fetchall()
        expected = [(first, first + "__col_2", official)]
        if not only_official:
            expected.insert(0, (first, first, "archivo"))
        assert editions == expected
        parts = conn.execute("""
            SELECT u.doc_id, u.unit_id, p.doc_id, n.doc_id, s.source_id, s.literal_text, f.doc_id
            FROM norm_units u
            JOIN norm_units p ON p.unit_id=u.parent_unit_id
            JOIN norm_structure_nodes n ON n.node_id=u.node_id
            JOIN norm_unit_segments s ON s.unit_id=u.unit_id
            JOIN norm_units_fts f ON f.unit_id=u.unit_id
        """).fetchall()
        assert {row[0] for row in parts} == docs.keys()
        for doc, uid, parent, node, origin, literal, fts in parts:
            assert doc == parent == node == origin == fts
            assert sources[doc] in literal
            prefix = doc[:10] if only_official or doc == legacy else doc
            assert uid.startswith(prefix + ":u")
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        conn.close()


def test_spanish_diaeresis_not_penalized_as_ocr_noise() -> None:
    ns = inspect_noise(
        "El régimen de antigüedad, formación bilingüe y plurilingüismo en educación superior."
    )
    assert ns["umlauts"] == 0
    assert ns["ocr_score"] == 0.0


def test_build_and_verify_all_pr1_invariants(tmp_path: Path) -> None:
    src_db = _create_synthetic_library(tmp_path / "biblioteca.sqlite")
    src_sha_before = _sha256_file(src_db)
    out_db = tmp_path / "normativa_estructurada.sqlite"

    summary = build_normative_index(src_db, out_db, BuildConfig(include_ocr_wave1=True))

    # 1. biblioteca.sqlite permanece intacta byte a byte (solo lectura)
    assert _sha256_file(src_db) == src_sha_before
    assert summary["verification"]["passed"] is True
    assert summary["verification"]["failures"] == []
    assert out_db.exists()
    assert not out_db.with_suffix(".sqlite.tmp").exists()

    conn = sqlite3.connect(f"file:///{out_db.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        docs = {r["doc_id"]: dict(r) for r in conn.execute("SELECT * FROM norm_documents")}

        # 2. Exclusión de expedientes, archivo de peticiones y OCR degradado
        assert "private_case_norm" not in docs
        assert "hist_petition_norm_copy" not in docs
        assert "ocr_tier_c_bad" not in docs

        # 3. Selección de edición consolidada y registro completo de ediciones
        assert "statute_full_002" in docs
        assert "statute_short_001" not in docs
        editions = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM norm_document_editions WHERE canonical_doc_id = ?",
                ("statute_full_002",),
            )
        ]
        assert len(editions) == 2
        sec = [e for e in editions if e["source_id_origen"] == "statute_short_001"][0]
        assert sec["edition_role"] == "secondary_edition"
        assert sec["differs_collection_from_canonical"] == 1

        # 4. Separación catalog_validity vs inferred_doc_status + derogación en pág. 2
        assert docs["aa_153_1999_old"]["catalog_validity"] == "unknown"
        assert docs["aa_153_1999_old"]["inferred_doc_status"] == "derogada_o_sustituida"
        assert "609" in (docs["aa_153_1999_old"]["inferred_status_evidence"] or "")
        assert docs["aa_609_2023_new"]["catalog_validity"] == "current"
        assert docs["aa_609_2023_new"]["inferred_doc_status"] == "vigente_inferida"
        assert docs["statute_full_002"]["catalog_validity"] == "unknown"

        # 5. Vigencia a nivel de artículo dentro de norma vigente
        art30 = conn.execute(
            "SELECT article_status, article_status_evidence FROM norm_units "
            "WHERE doc_id = ? AND article_number = '30'",
            ("statute_full_002",),
        ).fetchone()
        assert art30 is not None
        assert art30["article_status"] == "derogado_o_suprimido"
        assert "derogado" in (art30["article_status_evidence"] or "").lower()

        # 6. Segmentos literales multi-página sin prefijo sintético y sin ligaduras en clean_text
        art2 = conn.execute(
            "SELECT unit_id, clean_text, search_text, page_start, page_end FROM norm_units "
            "WHERE doc_id = ? AND article_number = '2'",
            ("statute_full_002",),
        ).fetchone()
        assert art2["page_start"] == 1
        assert art2["page_end"] == 2
        assert art2["search_text"].startswith("[")
        segs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM norm_unit_segments WHERE unit_id = ? ORDER BY seq",
                (art2["unit_id"],),
            )
        ]
        assert [s["page"] for s in segs] == [1, 2]
        assert not segs[0]["literal_text"].startswith("[")

        art1 = conn.execute(
            "SELECT clean_text FROM norm_units WHERE doc_id = ? AND article_number = '1'",
            ("statute_full_002",),
        ).fetchone()
        assert "ﬁ" not in art1["clean_text"]
        assert "finalidad" in art1["clean_text"]

        # 7. Cero fugas de IP / auditoría electrónica / firmas en unidades, segmentos y FTS5
        for tbl, col in (
            ("norm_units", "clean_text"),
            ("norm_units", "search_text"),
            ("norm_unit_segments", "literal_text"),
            ("norm_units_fts", "clean_text"),
        ):
            hits = conn.execute(
                f"SELECT COUNT(*) FROM {tbl} WHERE {col} LIKE '%198.51.100.42%' "
                f"OR {col} LIKE '%Informe de auditor%' OR {col} LIKE '%Nombre Ficticio%'"
            ).fetchone()[0]
            assert hits == 0, f"Fuga detectada en {tbl}.{col}"

        # 8. Recuperación de fecha mal formada 2017x02x09
        assert docs["aa_517_2017_fix"]["tipo_norma"] == "acuerdo_academico"
        assert docs["aa_517_2017_fix"]["numero_norma"] == "517"
        assert docs["aa_517_2017_fix"]["anio"] == 2017
        assert docs["aa_517_2017_fix"]["fecha_expedicion"] == "2017-02-09"

        # 9. Presupuesto anual con período fiscal
        assert docs["budget_2025_as"]["effective_period_start"] == "2025-01-01"
        assert docs["budget_2025_as"]["effective_period_end"] == "2025-12-31"

        # 10. Documento vacío registrado en pendiente
        assert docs["empty_1992_doc"]["unit_count"] == 0
        assert docs["empty_1992_doc"]["pending_reason"] == "documento_sin_texto_en_origen"

        # 11. Etiquetas OCR honestas + needs_review preservado por página/segmento
        ocr_doc = docs["ocr_wave1_2021_ok"]
        assert ocr_doc["text_origin"] == "ocr"
        assert ocr_doc["text_origin"] in ALLOWED_TEXT_ORIGINS
        assert ocr_doc["ocr_quality_tier"] in ALLOWED_OCR_TIERS - {"native"}
        assert "verificado" not in ocr_doc["ocr_quality_tier"]
        assert ocr_doc["any_page_needs_review"] == 1
        ocr_segs = [
            dict(r)
            for r in conn.execute(
                "SELECT page, method, needs_review FROM norm_unit_segments "
                "WHERE source_id = ? ORDER BY page",
                ("ocr_wave1_2021_ok",),
            )
        ]
        assert any(
            s["page"] == 2 and s["method"] == "ocr" and s["needs_review"] == 1 for s in ocr_segs
        )
    finally:
        conn.close()


def test_atomic_publish_rotation_and_rollback_on_verification_failure(tmp_path: Path) -> None:
    src_db = _create_synthetic_library(tmp_path / "biblioteca.sqlite")
    out_db = tmp_path / "normativa_estructurada.sqlite"
    prev_db = out_db.with_suffix(".prev.sqlite")

    # Primera publicación válida
    build_normative_index(src_db, out_db)
    first_sha = _sha256_file(out_db)

    # Segunda publicación fallida: debe abortar y conservar intacta la generación previa
    def failing_verifier(db_path: Path, src_db: Path | None = None) -> dict:
        return {"passed": False, "failures": ["simulated_check_failure"], "checks": {}}

    with pytest.raises(NormIndexVerificationError, match="simulated_check_failure"):
        build_normative_index(src_db, out_db, verifier=failing_verifier)

    assert _sha256_file(out_db) == first_sha
    assert not out_db.with_suffix(".sqlite.tmp").exists()
    assert not prev_db.exists()

    # Tercera publicación válida: rota la anterior a .prev.sqlite y publica la nueva
    build_normative_index(src_db, out_db, BuildConfig(include_ocr_wave1=False))
    assert prev_db.exists()
    assert _sha256_file(prev_db) == first_sha
    ver = verify_normative_index(out_db, src_db=src_db)
    assert ver["passed"] is True
    assert ver["checks"]["meta"]["total_docs"] == 6  # sin el doc OCR Wave 1


def test_cli_build_and_verify_only(tmp_path: Path) -> None:
    src_db = _create_synthetic_library(tmp_path / "biblioteca.sqlite")
    out_db = tmp_path / "normativa_cli.sqlite"

    rc_build = main(["--src-db", str(src_db), "--out-db", str(out_db)])
    assert rc_build == 0
    assert out_db.exists()

    rc_verify = main(["--verify-only", "--src-db", str(src_db), "--out-db", str(out_db)])
    assert rc_verify == 0
