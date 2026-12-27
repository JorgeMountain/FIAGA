"""Un contrato sin número en la petición puede orientar el cotejo de sus anexos."""

import shutil
import sqlite3
from contextlib import closing

import pytest

from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.corpus_text import extract_corpus_text
from pqrs_claro.document_links import FILENAME, _anchors, build
from pqrs_claro.evidence_selection import reader_fields
from tests.test_contract_copies import QUERY, primary, search
from tests.test_corpus_extraction import _make_text_pdf

COURSE = "Programa denominado Escuelas rurales verdes saberes locales sobre plantas nativas."
REQUEST = QUERY + " El programa tiene 25 participantes."


@pytest.fixture(scope="module")
def original(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("copy_links")
    root = tmp_path / "corpus"
    master = root / "corpus_master.sqlite"
    folder = tmp_path / "fuentes"
    folder.mkdir()
    root.mkdir()
    pages = {
        "Convenio firmado": [
            "CONVENIO ENTRE BOSQUES VERDES Y LA UNIVERSIDAD PARA EL VIVERO DE ENCINAR.",
            "CLAUSULA PRIMERA. Objeto: establecer el vivero de Encinar.\n" + COURSE,
            "Las partes suscriben este convenio bajo el identificador BV23-402.",
        ],
        "Factura": ["Factura asociada al convenio BV23-402 de la universidad, aprobada."],
        "Otrosi": ["OTROSI al convenio BV23-402. Firmado el 12 de junio de 2023.\n" + COURSE],
        "Informe": ["INFORME de actividades del convenio BV23-402.\n" + COURSE],
        "Informe BV23-403 firmado": ["INFORME de ejecución del convenio BV23-402.\n" + COURSE],
        "Informe alterno": ["INFORME de seguimiento parcial del convenio BV23-402."],
        "Acta inicio": ["ACTA DE INICIO del convenio BV23-402. Las partes suscriben."],
        "Plan actividades": [COURSE, "El taller está dirigido a 25 participantes de la zona."],
        "Plan actividades firmado": [COURSE, "Este plan corresponde a otro convenio BV23-403."],
        "Plan actividades global firmado": [COURSE + "\nConvenios BV23-402 y BV23-403."],
        "Otrosi distinto": ["OTROSI al convenio BV23-403, para otra zona.\n" + COURSE],
    }
    for name, body in pages.items():
        _make_text_pdf(folder / f"{name}.pdf", body)
    with CorpusCatalog(master) as catalog:
        ingest_local_folder(
            catalog, folder, root_id="test", label="Prueba",
            collection_id="proyectos-contractual", sensitivity="contractual_general",
        )
    extract_corpus_text(master, root / "corpus_text.sqlite", workers=1)
    with closing(sqlite3.connect(master)) as db:
        # Un informe puede haberse clasificado como pieza del expediente contractual.
        db.execute("UPDATE documents SET doc_family='contract_record' WHERE title LIKE 'Informe%'")
        db.commit()
    return root


@pytest.fixture
def corpus(original, tmp_path):
    snapshot = shutil.copytree(original, tmp_path / "corpus")
    build(snapshot)
    return (snapshot,)


def linked(corpus, query=REQUEST, **options):
    return [
        reader_fields(x) for x in primary(search(corpus, query, **options))
        if x["retrieval_metadata"].get("related_key")
    ]


def test_copy_reserves_object_and_distinct_roles_without_asserting_identity(corpus):
    results = primary(search(corpus, REQUEST))
    assert [x["page"] for x in results if x["title"] == "Convenio firmado"] == [1, 2, 3]
    items = linked(corpus)
    assert [x["title"] for x in items] == [
        "Otrosi", "Informe", "Plan actividades", "Plan actividades"
    ]
    assert [x["retrieval_metadata"]["related_role"] for x in items] == [
        "modification", "report", "plan", "plan"
    ]
    assert all(x["retrieval_metadata"]["related_key"] == "literal" for x in items)
    assert all("contract_match" not in x["retrieval_metadata"] for x in results)
    assert "25 participantes" in items[-1]["quote"]
    assert all(x["line_start"] > 0 and x["line_end"] >= x["line_start"] for x in items)
    assert "BV23-402" in items[0]["quote"] and "BV23-402" in items[1]["quote"]
    assert not linked(corpus, scope="externa")
    assert all(x["title"] != "Otrosi" for x in linked(corpus, input_sha=items[0]["sha256"]))
    assert len(linked(corpus, max_per_doc=1)) <= 3


@pytest.mark.parametrize(
    "assignment",
    ["catalog_validity='superseded'", "is_latest=0", "case_id='ajeno'",
     "sensitivity='restricted_pii'", "doc_date='2030-12-31'"],
)
def test_linked_documents_require_their_own_authorization_and_date(corpus, assignment):
    with closing(sqlite3.connect(corpus[0] / "corpus_master.sqlite")) as db:
        db.execute(f"UPDATE documents SET {assignment} WHERE title='Otrosi'")
        db.commit()
    build(corpus[0])
    found = linked(corpus, reference_date="2029-01-01")
    assert any(x["title"] == "Informe" for x in found)
    assert all(x["title"] != "Otrosi" for x in found)


def test_tampered_locator_cannot_serve_as_a_contract_match(corpus):
    with closing(sqlite3.connect(corpus[0] / FILENAME)) as db:
        db.execute("UPDATE links SET literal='mismatch' WHERE kind='code'")
        db.commit()
    assert {x["title"] for x in linked(corpus)} == {"Plan actividades"}


def test_signature_after_cutoff_and_course_named_in_the_request(corpus):
    query = REQUEST + " " + COURSE
    before = linked(corpus, query, reference_date="2023-06-11")
    after = linked(corpus, query, reference_date="2023-06-12")
    assert all(x["title"] != "Otrosi" for x in before)
    assert any(x["title"] == "Otrosi" for x in after)
    assert any(x["retrieval_metadata"]["related_role"] == "report" for x in before)
    assert all("403" not in x["title"] for x in before + after)


def test_ambiguous_or_indirect_anchors_do_not_expand():
    meta = dict(doc_family="contract_record", coverage_priority=True)
    a = dict(source_id="a", quote="Convenio BV23-402", retrieval_metadata=meta)
    b = dict(source_id="b", quote=COURSE, retrieval_metadata=meta)
    assert _anchors(QUERY, [a])
    assert not _anchors(QUERY, [a, b])
    assert not _anchors(QUERY, [a, dict(a, quote="Convenio BV23-403")])
    assert not _anchors(QUERY, [dict(a, quote=COURSE + " Convenios BV23-402 y BV23-403.")])
    assert not _anchors(QUERY, [dict(a, retrieval_metadata=dict(meta, related_key="literal"))])
