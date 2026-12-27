"""El lector recibe ambos bloques del acta sin convertir un proyecto en prueba de identidad."""

import sqlite3
from copy import deepcopy

import pytest

from pqrs_claro.act_passages import reserve_act_passages
from pqrs_claro.reading_budget import choose
from pqrs_claro.retrieval_documental import DocumentalLane
from pqrs_claro.retrieval_local import DossierQuery

CODE = "CO1.PCCNTR.321987"
QUERY = "Indique la fecha del acta de inicio y el convenio del proyecto ASCON24-842"


class Corpus(DocumentalLane):
    def __init__(self):
        self.header = f"ACTA DE INICIO\nConvenio {CODE}"
        self.field = "Fecha de suscripción del   17 de abril de 2024\nacta de inicio"
        self.context = f"El 17 de abril de 2024 se firmó el acta de inicio del convenio {CODE}."
        self.method = "native"
        self.sha = "a"
        self.docs = {}
        for did, family in [("a", "act"), ("b", "contract_record")]:
            title = f"{family} ASCON24-842 {CODE}"
            self.docs[did] = dict(
                title=title, original_filename=title, logical_path=title, sha256=did,
                doc_family=family, case_id=None, collection_id="test", lane="documental",
                catalog_validity="current", needs_review=False, is_latest=True,
                extract_status="ready", extractor_version="v1", ext=".pdf",
            )
        self.fused = [
            dict(source_id="control", chunk_id="ref", retrieval_metadata={
                "coverage_priority": True, "partial_extract": True}),
            *[dict(source_id=did, chunk_id=f"{did}:1:1:2", sha256=did, retrieval_metadata={
                "doc_family": doc["doc_family"], "contract_match": "project_only"})
              for did, doc in self.docs.items()],
        ]

    def _authorize_doc_ids(self, master, ids, *, allowed_collections, case_id, input_sha):
        assert set(ids) <= {"a", "b"}
        assert allowed_collections == {"test"} and case_id == "case" and input_sha == "original"
        return {did: doc for did, doc in self.docs.items() if did in ids}

    def _open_text(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE document_text_meta(doc_id,sha256);
            CREATE TABLE document_pages(doc_id,page_no,literal_text,method,needs_review);
            CREATE TABLE document_blocks(block_id,doc_id,page_no,line_start,line_end,heading,seq);
            INSERT INTO document_blocks VALUES ('a1','a',1,1,2,'',1), ('a2','a',1,3,4,'',2),
                ('b1','b',1,1,1,'',1);
        """)
        db.executemany("INSERT INTO document_text_meta VALUES (?,?)", [("a", self.sha), ("b", "b")])
        db.executemany("INSERT INTO document_pages VALUES (?,1,?,?,0)", [
            ("a", self.header + "\n" + self.field, self.method), ("b", self.context, "native")
        ])
        return db

    def reserve(self, query=QUERY, cap=None):
        dossier = DossierQuery.from_query(query, "2025-12-31")
        return reserve_act_passages(
            self, None, query, dossier, self.fused, {"test"}, "case", "original", 12, cap
        )


def test_originals_reserved_even_after_reordering_and_preserving_other_references():
    corpus = Corpus()
    original = deepcopy(corpus.fused)
    reserved = corpus.reserve()
    assert corpus.fused == original
    required = [r for r in reserved if r["retrieval_metadata"].get("coverage_priority")]
    assert [r["chunk_id"] for r in required] == ["ref", "a:1:1:2", "a:1:3:4", "b:1:1:1"]
    assert [r["quote"] for r in required[1:]] == [corpus.header, corpus.field, corpus.context]
    assert all(r["retrieval_metadata"]["contract_match"] == "project_only" for r in required[1:])
    rows = [{} for _ in range(16)] + list(reversed(reserved))
    assert all(r in choose({"description": QUERY}, rows) for r in required)


@pytest.mark.parametrize("change", [
    "wrong_project", "other_id", "sha", "ocr", "scope", "other_case", "conflict",
    "future", "other_heading", "cap", "ambiguous", "unrequested",
])
def test_no_reservation_on_unverified_or_unrelated_data(change):
    corpus = Corpus()
    query = QUERY
    if change == "wrong_project":
        corpus.docs["a"]["logical_path"] = "ASCON24-999"
    elif change == "other_id":
        corpus.header += " CO1.PCCNTR.321988"
    elif change == "sha":
        corpus.sha = "new"
    elif change == "ocr":
        corpus.method = "ocr"
    elif change == "scope":
        corpus.docs.pop("a")
    elif change == "other_case":
        corpus.docs["a"]["case_id"] = "other"
    elif change == "conflict":
        corpus.fused[1]["retrieval_metadata"]["identity_conflict"] = True
    elif change == "future":
        corpus.field = corpus.field.replace("2024", "2027")
    elif change == "other_heading":
        corpus.header = corpus.header.replace("INICIO", "ENTREGA")
    elif change == "ambiguous":
        query += " y ASCON24-856"
    elif change == "unrequested":
        query = "Identifique al supervisor de ASCON24-842"
    assert corpus.reserve(query, cap=1 if change == "cap" else None) == corpus.fused


def test_other_original_needs_the_same_date():
    corpus = Corpus()
    corpus.context = corpus.context.replace("17 de abril", "11 de mayo")
    result = corpus.reserve()
    assert [r["chunk_id"] for r in result if r["retrieval_metadata"].get("coverage_priority")] == [
        "ref", "a:1:1:2", "a:1:3:4",
    ]
