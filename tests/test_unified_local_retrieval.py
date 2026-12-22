"""Recuperación local con fuentes ficticias y sin llamadas externas."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.corpus_norm_bridge import build_normative_index_from_corpus
from pqrs_claro.corpus_tabular import extract_corpus_tabular
from pqrs_claro.corpus_text import extract_corpus_text
from pqrs_claro.retrieval_local import DossierQuery
from pqrs_claro.unified_retriever import UnifiedRetriever, build_deterministic_plan
from tests.test_corpus_extraction import _make_text_pdf


@pytest.fixture(scope="module")
def corpus(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("local")
    db = root / "corpus"
    db.mkdir()
    master, text = db / "corpus_master.sqlite", db / "corpus_text.sqlite"
    norms, contracts = root / "norms", root / "contracts"
    project = contracts / "ASCON25-734"
    project.mkdir(parents=True)
    norms.mkdir()
    rules = [f"Artículo {i}. Regla ficticia de contratación número {i}." for i in range(1, 11)]
    _make_text_pdf(
        norms / "Acuerdo Superior 10 de 1994.pdf",
        ["ACUERDO SUPERIOR 10 DE 1994\nEL CONSEJO SUPERIOR\nACUERDA:\n" + "\n".join(rules)],
    )
    _make_text_pdf(
        norms / "Ley 30 de 1992.pdf",
        [
            "LEY 30 DE 1992\nEL CONGRESO DE COLOMBIA\nDECRETA:\n"
            "Artículo 1. Autonomía universitaria.\nArtículo 2. Educación superior."
        ],
    )
    docs = {
        "Minuta 4500134128": "El valor inicial del pedido 4500134128 es 1000.",
        "Otrosi 4500134128": "Adición por valor de 300. Suscrito el 1 de enero de 2025.",
        "Prorroga A 4500134128": (
            "Firmado el 10 de enero de 2025. Rige desde el 11 de enero de 2025.\n"
            "Se prorroga el plazo de ejecución hasta el 30 de diciembre de 2025."
        ),
        "Prorroga B 4500134128": "Firmado el 5 de enero de 2025. Rige desde el 1 de mayo de 2025.",
        "Prorroga C 4500134128": "Suscrito el 4 de mayo de 2025. Rige desde el 1 de abril de 2025.",
        "Prorroga 4500134199": "Pedido 4500134199. Plazo de tres años.",
        "Adicion sin pedido": "La adición corresponde al pedido 4500134199.",
        "Acta de inicio 4500134128": "Inicio del pedido 4500134128.",
        "Reinicio 4500134128": "Se reanuda la obra en el mes de marzo.",
        "Suspension 4500134128": "Se suspende la obra en el mes de febrero.",
        "Liquidacion ASCON25-734": "Sin identificación de pedido.",
    }
    for i in range(7):
        docs[f"Informe {i} 4500134128"] = f"Informe de avance {i} del pedido 4500134128."
    for filename, value in docs.items():
        _make_text_pdf(project / f"{filename}.pdf", [f"Constancia ficticia del proyecto.\n{value}"])
    repeated = "El contrato del pedido 4500134250 fue liquidado mediante acta de las partes."
    _make_text_pdf(
        contracts / "Acta 4500134250.pdf",
        [repeated, repeated, repeated.replace("fue", "no fue")],
    )
    (contracts / "Matriz de pedidos.csv").write_text(
        "Pedido,Proyecto,Valor\n4500134128,ASCON25-734,1300\n4500134199,ASCON25-734,6000\n",
        encoding="utf-8",
    )
    with CorpusCatalog(master) as catalog:
        for source, collection, sensitivity, lane in (
            (norms, "normativa-z-p1", "public_norm", "normative"),
            (contracts, "dependencias-ascon", "contractual_general", None),
        ):
            ingest_local_folder(
                catalog,
                source,
                root_id=source.name,
                label=source.name,
                collection_id=collection,
                sensitivity=sensitivity,
                lane_hint=lane,
            )
    extract_corpus_text(master, text, workers=1)
    extract_corpus_tabular(master, db / "tabular_store.sqlite", workers=1)
    build_normative_index_from_corpus(master, text, db / "normativa_estructurada.sqlite")
    return db


def test_synonyms_controlled_and_lanes_independent():
    q = "Ampliación del plazo del pedido 4500134128 según la norma"
    old = build_deterministic_plan(q, use_synonyms=False)
    new = build_deterministic_plan(q)
    assert (new.raw_query, new.exact_entities, new.tabular_queries) == (
        old.raw_query,
        old.exact_entities,
        old.tabular_queries,
    )
    assert new.lexical_queries[:-1] == old.lexical_queries
    assert "prórroga" in new.lexical_queries[-1] == new.normative_queries[-1]
    assert "ampliación" in build_deterministic_plan("prórroga").lexical_queries[-1]


def test_four_articles_plus_other_source_survive_reranking_and_resolve(corpus: Path):
    class Reverse:
        def rerank(self, query_text, candidates, *, limit):
            return candidates[::-1][:limit], True

        def close(self):
            pass

    q = "Artículos 1, 2, 3 y 4 del Acuerdo Superior 10 de 1994 y artículo 1 de la Ley 30 de 1992"
    with UnifiedRetriever(corpus, reranker=Reverse()) as retriever:
        hits = retriever.retrieve(q, limit=5).candidates
    articles = {(c["filename"].split()[0], c["retrieval_metadata"]["article_number"]) for c in hits}
    assert articles == {("Acuerdo", str(i)) for i in range(1, 5)} | {("Ley", "1")}
    _, materialized = UnifiedCorpusBridge(corpus).resolve_selected(
        [c["source_id"] for c in hits],
        None,
        ["normativa-z-p1"],
        chunk_ids=[c["chunk_id"] for c in hits],
        verify_sha=True,
    )
    assert {c["chunk_id"]: c["quote"] for c in hits} == {
        c["chunk_id"]: c["quote"] for c in materialized
    }


@pytest.mark.parametrize(
    ("enabled", "override", "expected"), [(False, None, 3), (True, None, 8), (True, 2, 2)]
)
def test_caps_and_rollback(corpus: Path, enabled, override, expected):
    with UnifiedRetriever(
        corpus, use_synonyms=False, dynamic_caps=enabled, related_documents=False
    ) as retriever:
        result = retriever.retrieve(
            "Artículos del 1 al 10 del Acuerdo Superior 10 de 1994", max_per_doc=override
        )
    assert result.diagnostics["local_features"] == {
        "use_synonyms": False,
        "dynamic_caps": enabled,
        "related_documents": False,
    }
    counts = Counter(c["filename"] for c in result.candidates)
    assert counts["Acuerdo Superior 10 de 1994.pdf"] == expected


def test_order_scope_dates_and_distinct_roles(corpus: Path):
    q = "Plazo y valor del pedido 4500134128 del proyecto ASCON25-734 al 30 de abril de 2025"
    with UnifiedRetriever(corpus) as retriever:
        result = retriever.retrieve(q, reference_date="2026-01-01", limit=24)
        doc_hits = [c for c in result.candidates if c["retrieval_metadata"]["lane"] == "documental"]
        top = {c["retrieval_metadata"]["dossier_role"] for c in doc_hits[:6]}
        assert top == {
            "adicion_otrosi",
            "prorroga",
            "minuta",
            "acta_inicio",
            "reinicio",
            "suspension",
        }
        assert all("4500134199" not in c["quote"] + c["filename"] for c in result.candidates)
        assert any(c["retrieval_channel"] == "T_v2" for c in result.candidates)
        extensions = [c for c in doc_hits if c["filename"].startswith("Prorroga")]
        assert [c["filename"] for c in extensions] == ["Prorroga A 4500134128.pdf"]
        meta = extensions[0]["retrieval_metadata"]
        assert meta["reference_date"] == "2025-04-30"
        assert meta["signed_date"] == "2025-01-10"
        assert meta["effective_date"] == "2025-01-11"
        assert meta["contract_match"] == "exact"
        weak = next(c for c in doc_hits if c["filename"].startswith("Liquidacion"))
        assert weak["retrieval_metadata"]["contract_match"] == "project_only"
        excluded = retriever.retrieve(q, input_sha=extensions[0]["sha256"])
        assert all(c["source_id"] != extensions[0]["source_id"] for c in excluded.candidates)
        scoped = retriever.retrieve(q, lanes=("documental",), allowed_collection_ids=["other"])
        assert not scoped.candidates


def test_no_future_document_and_no_inferred_expiry():
    query = DossierQuery.from_query("Valor del contrato CO1.PCCNTR.123456", "2025-02-28")
    assert query is not None
    meta = {"title": "Minuta CO1.PCCNTR.123456", "doc_date": "2025-03-05"}
    assert query.inspect(meta) is None
    meta["doc_date"] = "2025-02-28"
    assert query.inspect(meta, "Contrato CO1.PCCNTR.555555") is None
    assert query.inspect(meta, "El contrato vence el 31 de diciembre de 2025.")


def test_deduplicate_without_losing_conflicting_passage(corpus: Path):
    with UnifiedRetriever(corpus) as retriever:
        result = retriever.retrieve("¿Fue liquidado el pedido 4500134250?", lanes=("documental",))
    matches = [c["quote"] for c in result.candidates if c["filename"] == "Acta 4500134250.pdf"]
    assert len(matches) == 2
    assert any("no fue liquidado" in q for q in matches)
    assert any("4500134250 fue liquidado" in q for q in matches)


def test_separate_contracts_under_one_project_and_keep_sap_scope():
    query = DossierQuery.from_query("Contrato 123-2025 en ASCON25-734, con corte a 31/03/2025")
    assert query is not None and query.cutoff == "2025-03-31"
    assert query.inspect({"title": "ASCON25-734 Contrato 124-2025"}) is None
    assert query.inspect({"title": "ASCON25-734 Contrato 123-2025"})["contract_match"] == "exact"
    assert query.inspect({"title": "ASCON25-734"})["contract_match"] == "project_only"
