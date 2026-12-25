"""Selección de copias sin número de contrato en un corpus completamente sintético."""

import sqlite3
from contextlib import closing

import pytest

from pqrs_claro.contract_copies import copy_clues
from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.corpus_text import extract_corpus_text
from pqrs_claro.unified_retriever import UnifiedRetriever
from tests.test_corpus_extraction import _make_text_pdf

QUERY = "Solicito copia del convenio suscrito con Bosques Verdes para el vivero de Encinar."


@pytest.fixture
def corpus(tmp_path):
    folder = tmp_path / "fuentes"
    folder.mkdir()
    root = tmp_path / "corpus"
    root.mkdir()
    path = folder / "Convenio Encinar firmado.pdf"
    _make_text_pdf(
        path,
        [
            "CONVENIO DE COOPERACION ENTRE BOSQUES VERDES Y LA INSTITUCION\n"
            "Los dos equipos acuerdan ejecutar el programa y designar al responsable.",
            "CLAUSULA PRIMERA. Objeto.\nCrear el vivero comunal de Encinar con especies nativas.",
            "Firmado el 12 de junio de 2023.\nInstrumento BV23-402. Los intervinientes suscriben.",
        ],
    )
    for name, body in (
        ("Convenio Encinar borrador", "CONVENIO entre Bosques Verdes para el vivero de Encinar."),
        ("Convenio Encinar propuesta", "PROPUESTA DE CONVENIO Bosques Verdes en Encinar."),
        ("Convenio Encinar segunda copia", "CONVENIO entre Bosques Verdes para otro municipio."),
        ("Convenio Encinar Bosques Verdes", "CONVENIO de otra empresa en Encinar."),
        ("Convenio Encinar historial", "INFORME DEL CONVENIO entre Bosques Verdes y Encinar."),
    ):
        _make_text_pdf(folder / f"{name}.pdf", [body + "\nTexto complementario para extracción."])
    master = root / "corpus_master.sqlite"
    with CorpusCatalog(master) as catalog:
        ingest_local_folder(
            catalog,
            folder,
            root_id="test",
            label="Prueba",
            collection_id="proyectos-contractual",
            sensitivity="contractual_general",
        )
    extract_corpus_text(master, root / "corpus_text.sqlite", workers=1)
    with closing(sqlite3.connect(master)) as db:
        doc, sha = db.execute(
            "SELECT doc_id,sha256 FROM documents WHERE title LIKE '%firmado%'"
        ).fetchone()
    return root, doc, sha


def search(corpus, query=QUERY, scope="proyectos-contractual", **options):
    with UnifiedRetriever(corpus[0], use_vectors=False) as engine:
        return engine.retrieve(
            query,
            allowed_collection_ids={scope},
            case_id="propio",
            lanes=("documental",),
            use_ai_planner=False,
            use_ai_reranker=False,
            **options,
        ).candidates


def primary(results):
    return [x for x in results if x["retrieval_metadata"].get("coverage_priority")]


def test_authorized_original_with_clues_on_separate_pages(corpus):
    reserved = primary(search(corpus, reference_date="2023-06-13"))
    assert [row["page"] for row in reserved] == [1, 2, 3]
    assert {row["source_id"] for row in reserved} == {corpus[1]}
    assert all("contract_match" not in row["retrieval_metadata"] for row in reserved)
    assert len(primary(search(corpus, max_per_doc=1))) == 1
    assert len(search(corpus, limit=1)) == 1


def test_excluded_input_and_scope_never_recover_a_copy(corpus):
    assert not search(corpus, scope="externa")
    results = search(corpus, input_sha=corpus[2])
    assert not primary(results)
    assert all(x["source_id"] != corpus[1] for x in results)


def test_second_clue_can_be_missing_from_the_metadata(corpus):
    with closing(sqlite3.connect(corpus[0] / "corpus_text.sqlite")) as db:
        db.execute(
            "UPDATE docs_fts SET title='',logical_paths='',header_excerpt='Bosques Verdes',"
            "entities_text='',ai_summary='',dossier_text='' WHERE doc_id=?",
            (corpus[1],),
        )
        db.commit()
    assert [x["page"] for x in primary(search(corpus))] == [1, 2, 3]


@pytest.mark.parametrize(
    "assignment",
    [
        "sensitivity='restricted_pii'",
        "case_id='ajeno', sensitivity='case_private'",
        "catalog_validity='superseded'",
        "is_latest=0",
    ],
)
def test_primary_references_respect_authorization(corpus, assignment):
    with closing(sqlite3.connect(corpus[0] / "corpus_master.sqlite")) as db:
        db.execute(f"UPDATE documents SET {assignment} WHERE doc_id=?", (corpus[1],))
        db.commit()
    results = search(corpus)
    assert not primary(results)
    assert all(x["source_id"] != corpus[1] for x in results)


def test_future_dated_source_cannot_get_priority(corpus):
    assert not primary(search(corpus, reference_date="2023-06-11"))
    assert not primary(search(corpus, QUERY + " Con corte al 10 de junio de 2023."))


@pytest.mark.parametrize(
    "request_text",
    [
        "Copia del contrato con Bosques Verdes.",
        "Copia del contrato para Encinar.",
        "El plan de Bosques Verdes para Encinar.",
        "Copia del contrato número 102304 con Bosques Verdes para Encinar.",
        "Copia del convenio con Bosques Verdes para Encinar, CO1.PCCNTR.1234567.",
        "Copia del convenio con Bosques Verdes para Encinar, BV23-402.",
        "Copia del convenio con Bosques Verdes y Bosques Verdes.",
        "Copia del acta de inicio del convenio con Bosques Verdes para Encinar.",
    ],
)
def test_other_queries_do_not_add_a_reservation(request_text):
    assert copy_clues(request_text) == []
