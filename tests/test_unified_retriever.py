"""Pruebas unitarias e integración de corpus_norm_bridge y UnifiedRetriever (Fase 3)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.corpus_norm_bridge import build_normative_index_from_corpus
from pqrs_claro.corpus_tabular import extract_corpus_tabular
from pqrs_claro.corpus_text import extract_corpus_text
from pqrs_claro.source_passages import resolve_passages
from pqrs_claro.unified_retriever import QueryPlan, UnifiedRetriever
from tests.test_corpus_extraction import _make_minimal_xlsx, _make_text_pdf


def _build_full_synthetic_corpus(tmp_path: Path) -> Path:
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    master_db = corpus_dir / "corpus_master.sqlite"
    text_db = corpus_dir / "corpus_text.sqlite"
    tab_db = corpus_dir / "tabular_store.sqlite"
    norm_db = corpus_dir / "normativa_estructurada.sqlite"

    # 1. Normativa P1
    norm_src = tmp_path / "src_norm"
    norm_src.mkdir()
    _make_text_pdf(
        norm_src / "Acuerdo_Superior_10_de_1994.pdf",
        [
            "ACUERDO SUPERIOR 10\n"
            "5 de marzo de 1994\n"
            "Por el cual se expide el Estatuto de Contratación Académica.\n"
            "EL CONSEJO SUPERIOR\n"
            "ACUERDA:\n"
            "TÍTULO I\n"
            "DISPOSICIONES GENERALES\n"
            "Artículo 1. Objeto. Este estatuto regula las reglas de contratación y prórrogas.\n"
            "Artículo 2. Plazo máximo. Las prórrogas deben constar por escrito "
            "antes del vencimiento.",
        ],
    )

    # 2. Dossier contractual ASCON25-734 + pedido 4500134128 + documento PII con el mismo número.
    ascon_src = tmp_path / "src_ascon"
    proj_dir = ascon_src / "ASCON25-734 CORNARE"
    proj_dir.mkdir(parents=True)
    _make_text_pdf(
        proj_dir / "Minuta_4500134128_ASCON25-734.pdf",
        [
            "MINUTA CONTRACTUAL PEDIDO 4500134128\n"
            "Proyecto ASCON25-734 Red de Monitoreo Hidrogeológico CORNARE.\n"
            "Contratista: Consorcio Hidrología SAS.\n"
            "Valor inicial pactado: $125.000.000 COP."
        ],
    )
    _make_text_pdf(
        proj_dir / "Prorroga_1_ASCON25-734.pdf",
        [
            "OTROSÍ Y PRÓRROGA No. 1\n"
            "Se amplía el plazo de ejecución del proyecto hasta el 30 de junio de 2026.\n"
            "Firmado por el Decano de la Facultad de Ingeniería."
        ],
    )
    pii_dir = ascon_src / "restringido_pii"
    pii_dir.mkdir()
    _make_text_pdf(
        pii_dir / "Nomina_4500134128.pdf",
        ["PAGO PERSONAL CONFIDENCIAL 4500134128 CEDULA 1000000000"],
    )

    # 3. Matrices Excel
    mat_src = tmp_path / "src_matrices"
    mat_src.mkdir()
    _make_minimal_xlsx(mat_src / "01_Matriz_1_Ingenieria.xlsx")

    with CorpusCatalog(master_db) as catalog:
        ingest_local_folder(
            catalog,
            norm_src,
            root_id="root_norm",
            label="Normativa P1",
            collection_id="normativa-z-p1",
            sensitivity="public_norm",
            lane_hint="normative",
        )
        ingest_local_folder(
            catalog,
            ascon_src,
            root_id="root_ascon",
            label="ASCON",
            collection_id="dependencias-ascon",
            sensitivity="contractual_general",
        )
        ingest_local_folder(
            catalog,
            mat_src,
            root_id="root_mat",
            label="Matrices",
            collection_id="matrices-y-controles",
            sensitivity="control_matrix",
        )

    extract_corpus_text(master_db, text_db, workers=1)
    extract_corpus_tabular(master_db, tab_db, workers=1)
    norm_res = build_normative_index_from_corpus(master_db, text_db, norm_db)
    assert norm_res["norm_v2_report"]["verification"]["passed"] is True
    return corpus_dir


def test_unified_retriever_all_three_lanes_and_source_passages_compat(tmp_path: Path):
    corpus_dir = _build_full_synthetic_corpus(tmp_path)

    with UnifiedRetriever(corpus_dir) as retriever:
        # 1. Consulta contractual + tabular (pedido exacto + proyecto ASCON).
        res_contract = retriever.retrieve(
            "Informe el valor, contratista y prórroga del pedido 4500134128 en ASCON25-734",
            limit=12,
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        channels = {c["retrieval_channel"] for c in res_contract.candidates}
        assert "H_v2" in channels
        assert "T_v2" in channels
        titles = " | ".join(c["title"] for c in res_contract.candidates)
        assert "Minuta_4500134128_ASCON25-734" in titles
        assert "Prorroga_1_ASCON25-734" in titles
        assert "01_Matriz_1_Ingenieria" in titles
        assert "Nomina_4500134128" not in titles

        # 2. Consulta normativa -> carril norm_v2.
        res_norm = retriever.retrieve(
            "¿Qué establece el Artículo 1 del Acuerdo Superior 10 de 1994 sobre prórrogas?",
            limit=10,
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        norm_cands = [c for c in res_norm.candidates if c["retrieval_channel"] == "N_v2"]
        assert len(norm_cands) >= 1
        assert norm_cands[0]["validity"] == "unknown"
        assert "Acuerdo" in norm_cands[0]["title"] or "Estatuto" in norm_cands[0]["quote"]

        # 3. Compatibilidad directa con `source_passages.resolve_passages`.
        pick = norm_cands[0]
        by_id = {pick["chunk_id"]: pick}
        fake_selection = SimpleNamespace(
            model_dump=lambda: {
                "supports": [{"chunk_id": pick["chunk_id"], "role": "rule", "reason": "ok"}],
                "coverage": [
                    {
                        "aspect": "Objeto del estatuto",
                        "citations": [
                            {"chunk_id": pick["chunk_id"], "line_start": 1, "line_end": 1}
                        ],
                    }
                ],
                "declared_checks": [],
            }
        )
        resolved, locations, errors = resolve_passages(fake_selection, by_id)
        assert errors == []
        assert len(locations) == 1
        assert resolved["coverage"][0]["citations"][0]["quote"].strip() != ""


def test_strict_collection_scope_input_sha_and_pii_isolation(tmp_path: Path):
    corpus_dir = _build_full_synthetic_corpus(tmp_path)

    with UnifiedRetriever(corpus_dir) as retriever:
        # Solo permite normativa-z-p1 -> 0 fugas de ASCON o Matrices.
        res_scoped = retriever.retrieve(
            "4500134128 ASCON25-734 Acuerdo Superior 10 de 1994",
            allowed_collection_ids=["normativa-z-p1"],
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        assert res_scoped.candidates
        assert all(c["collection_id"] == "normativa-z-p1" for c in res_scoped.candidates)

        # Excluye el propio escrito de entrada por `input_sha`.
        first_sha = res_scoped.candidates[0]["sha256"]
        res_excl = retriever.retrieve(
            "Acuerdo Superior 10 de 1994",
            allowed_collection_ids=["normativa-z-p1"],
            input_sha=first_sha,
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        assert all(c["sha256"] != first_sha for c in res_excl.candidates)

        # Aunque el caller intente pasar `restringido-pii`, jamás retorna PII.
        res_pii = retriever.retrieve(
            "PAGO PERSONAL CONFIDENCIAL 4500134128",
            allowed_collection_ids=["restringido-pii"],
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        assert res_pii.candidates == []


def test_tabular_sheet_analytical_query_and_permissions(tmp_path: Path):
    corpus_dir = _build_full_synthetic_corpus(tmp_path)

    with UnifiedRetriever(corpus_dir) as retriever:
        res = retriever.retrieve(
            "Matriz 1 pedido 4500134128 valor contratista",
            lanes=("tabular",),
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        assert res.candidates
        sheet_id = res.candidates[0]["retrieval_metadata"]["sheet_id"]

        # Suma total exacta sobre toda la hoja (125.000.000 + 84.500.000 = 209.500.000).
        agg_all = retriever.query_tabular_sheet(
            sheet_id,
            allowed_collection_ids=["matrices-y-controles"],
            sum_column="Valor",
        )
        assert agg_all["matched_count"] == 2
        assert agg_all["sum_total"] == 209_500_000.0

        # Filtro exacto por contratista sin tildes.
        agg_one = retriever.query_tabular_sheet(
            sheet_id,
            allowed_collection_ids=["matrices-y-controles"],
            contains_filters={"Contratista": "hidrologia"},
            sum_column="Valor",
        )
        assert agg_one["matched_count"] == 1
        assert agg_one["sum_total"] == 125_000_000.0

        # Colección no autorizada -> PermissionError.
        with pytest.raises(PermissionError):
            retriever.query_tabular_sheet(
                sheet_id,
                allowed_collection_ids=["normativa-z-p1"],
            )


def test_ai_planner_and_reranker_hooks_reject_forged_chunk_ids(tmp_path: Path):
    corpus_dir = _build_full_synthetic_corpus(tmp_path)

    class StubPlanner:
        def close(self) -> None:
            pass

        def plan(self, query_text: str, base_plan: QueryPlan) -> QueryPlan:
            return QueryPlan(
                raw_query=query_text,
                exact_entities=base_plan.exact_entities,
                lanes=("documental", "tabular", "normative"),
                lexical_queries=("prorroga ampliacion plazo", "4500134128"),
                tabular_queries=("4500134128",),
                normative_queries=("prorrogas vencimiento estatuto",),
                year_hints=base_plan.year_hints,
                planner_used="openai",
            )

    class StubReranker:
        def close(self) -> None:
            pass

        def rerank(self, query_text: str, candidates: list[dict], *, limit: int):
            valid_last = candidates[-1]
            # Simula un intento de devolver un chunk_id inexistente + uno válido al final.
            by_id = {c["chunk_id"]: c for c in candidates}
            ordered = []
            for cid in ["forged_chunk:99:1:2", valid_last["chunk_id"]]:
                if cid in by_id:
                    ordered.append(by_id[cid])
            return ordered[:limit], True

    with UnifiedRetriever(
        corpus_dir,
        planner=StubPlanner(),
        reranker=StubReranker(),
    ) as retriever:
        res = retriever.retrieve(
            "¿Hasta cuándo se extendió el término del proyecto?",
            limit=5,
            use_ai_planner=True,
            use_ai_reranker=True,
        )
        assert res.diagnostics["planner_used"] == "openai"
        assert res.diagnostics["ai_reranked"] is True
        assert len(res.candidates) == 1
        assert res.candidates[0]["chunk_id"] != "forged_chunk:99:1:2"


def test_tabular_backfills_rows_when_query_names_workbook_or_sheet(tmp_path: Path):
    corpus_dir = _build_full_synthetic_corpus(tmp_path)

    with UnifiedRetriever(corpus_dir) as retriever:
        res = retriever.retrieve(
            "Matriz_Contratos_2025 hoja Contratos_2025",
            lanes=("tabular",),
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        assert res.candidates
        assert all(c["retrieval_channel"] == "T_v2" for c in res.candidates)
        assert any("Contratos_2025" in c["quote"] for c in res.candidates)


def test_normative_explicit_article_boost_ranks_exact_article_above_header(tmp_path: Path):
    corpus_dir = _build_full_synthetic_corpus(tmp_path)

    with UnifiedRetriever(corpus_dir) as retriever:
        res = retriever.retrieve(
            "Acuerdo Superior 10 de 1994 artículo 2 requisitos de prórroga",
            lanes=("normative",),
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        assert res.candidates
        top = res.candidates[0]
        assert top["retrieval_channel"] == "N_v2"
        assert top["retrieval_metadata"]["article_number"] == "2"
        assert "artículo 2" in top["quote"].lower() or "articulo 2" in top["quote"].lower()


def test_normative_revalidates_collection_move_and_validity_against_corpus_master(tmp_path: Path):
    """Hallazgo #03: mover, dar de baja o sustituir una norma en corpus_master surte efecto
    inmediato sin reconstruir normativa_estructurada.sqlite."""
    import sqlite3

    corpus_dir = _build_full_synthetic_corpus(tmp_path)
    master_db = corpus_dir / "corpus_master.sqlite"

    # Mueve la norma de normativa-z-p1 a otra colección sin tocar norm_v2.
    with CorpusCatalog(master_db) as cat:
        cat.ensure_collection(
            "normativa-archivo-b",
            title="Colección B",
            domain_lane="normative",
            default_sensitivity="public_norm",
        )
        cat.conn.execute(
            "UPDATE document_locations SET collection_id = 'normativa-archivo-b' "
            "WHERE collection_id = 'normativa-z-p1'"
        )
        cat.conn.commit()

    with UnifiedRetriever(corpus_dir) as retriever:
        in_old = retriever.retrieve(
            "Acuerdo Superior 10 de 1994 prórrogas",
            allowed_collection_ids={"normativa-z-p1"},
            lanes=("normative",),
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        assert in_old.candidates == []

        in_new = retriever.retrieve(
            "Acuerdo Superior 10 de 1994 prórrogas",
            allowed_collection_ids={"normativa-archivo-b"},
            lanes=("normative",),
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        assert in_new.candidates
        assert all(c["collection_id"] == "normativa-archivo-b" for c in in_new.candidates)

    # Marcar como superseded en corpus_master también la retira de inmediato.
    conn = sqlite3.connect(str(master_db))
    conn.execute("UPDATE documents SET catalog_validity = 'superseded' WHERE lane = 'normative'")
    conn.commit()
    conn.close()

    with UnifiedRetriever(corpus_dir) as retriever:
        after_sup = retriever.retrieve(
            "Acuerdo Superior 10 de 1994 prórrogas",
            allowed_collection_ids={"normativa-archivo-b"},
            lanes=("normative",),
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        assert after_sup.candidates == []


def test_otrs_preserves_origin_case_and_exposes_public_as_antecedent_only(tmp_path: Path):
    """Hallazgo #01: OTRS conserva `case_id`; lo privado queda aislado y lo público de A
    se consulta desde B marcado como antecedente histórico con `origin_case_id`."""
    from pqrs_claro.corpus_connectors import ingest_otrs_tickets

    corpus_dir = tmp_path / "otrs_corpus"
    corpus_dir.mkdir()
    master_db = corpus_dir / "corpus_master.sqlite"
    text_db = corpus_dir / "corpus_text.sqlite"

    tickets = [
        {
            "TicketID": "9001",
            "TicketNumber": "20261219-A",
            "Title": "Contrato hidraulica importe 120 millones",
            "Queue": "Ingenieria",
            "State": "closed",
            "case_id": "caso-A",
            "Article": [
                {
                    "ArticleID": "1",
                    "SenderType": "agent",
                    "Subject": "Respuesta pública contrato hidráulica",
                    "Body": "Antecedente público del caso A: el importe pactado fue 120 millones.",
                    "sensitivity": "institutional_general",
                },
                {
                    "ArticleID": "2",
                    "SenderType": "customer",
                    "Subject": "Nota privada caso A",
                    "Body": "Secreto privado del caso A: clave interna 777888.",
                    "sensitivity": "case_private",
                },
            ],
        }
    ]
    with CorpusCatalog(master_db) as catalog:
        ingest_otrs_tickets(catalog, tickets)
    extract_corpus_text(master_db, text_db, workers=1)

    with UnifiedRetriever(corpus_dir) as retriever:
        res_b = retriever.retrieve(
            "importe pactado contrato hidráulica 120 millones clave interna 777888",
            allowed_collection_ids={"otrs-pqrs"},
            case_id="caso-B",
            lanes=("documental",),
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        quotes = " ".join(c["quote"] for c in res_b.candidates)
        assert "777888" not in quotes
        assert "120 millones" in quotes
        pub = next(c for c in res_b.candidates if "120 millones" in c["quote"])
        assert pub["origin_case_id"] == "caso-A"
        assert pub["category"] == "historical_response"
        assert pub["retrieval_metadata"]["is_external_case_antecedent"] is True


def test_documental_permission_filter_applies_before_fts_limit(tmp_path: Path):
    """Hallazgo #17: 55 coincidencias fuera del ámbito no deben ocultar la única autorizada."""
    src_denied = tmp_path / "privada"
    src_allowed = tmp_path / "permitida"
    src_denied.mkdir()
    src_allowed.mkdir()
    for i in range(55):
        (src_denied / f"fuera_{i:02d}.txt").write_text(
            f"Documento {i} sobre hidrometria hidrometria hidrometria cuenca baja especial.",
            encoding="utf-8",
        )
    (src_allowed / "autorizado.txt").write_text(
        "Informe autorizado de hidrometria de la cuenca baja con valor oficial 42.",
        encoding="utf-8",
    )
    corpus_dir = tmp_path / "scope_limit_corpus"
    corpus_dir.mkdir()
    master_db = corpus_dir / "corpus_master.sqlite"
    text_db = corpus_dir / "corpus_text.sqlite"
    with CorpusCatalog(master_db) as catalog:
        ingest_local_folder(
            catalog,
            src_denied,
            root_id="r_denied",
            label="Privada",
            collection_id="coleccion-bloqueada",
        )
        ingest_local_folder(
            catalog,
            src_allowed,
            root_id="r_allowed",
            label="Permitida",
            collection_id="coleccion-permitida",
        )
    extract_corpus_text(master_db, text_db, workers=1)

    with UnifiedRetriever(corpus_dir) as retriever:
        res = retriever.retrieve(
            "hidrometria cuenca baja",
            allowed_collection_ids={"coleccion-permitida"},
            lanes=("documental",),
            use_ai_planner=False,
            use_ai_reranker=False,
        )
        assert res.candidates
        assert all(c["collection_id"] == "coleccion-permitida" for c in res.candidates)
        assert any("valor oficial 42" in c["quote"] for c in res.candidates)
