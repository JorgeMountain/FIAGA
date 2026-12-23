import hashlib
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from test_wave7d_pipeline import sample

from pqrs_claro.document_links import FILENAME, build, keys
from pqrs_claro.source_graph import build_source_graph
from pqrs_claro.unified_retriever import UnifiedRetriever
from scripts.install_institutional import COLLECTION, install


def test_distinguish_exact_references_and_exclude_collisions():
    assert keys("contrato 123456789") == keys("SAP 123456789") != set()
    assert not keys("Contrato 123456789 y contrato 1234567890")
    assert not keys("Contrato 123456789-1")
    assert keys("Contrato 123456789") != keys("Contrato 1234567890")
    assert keys("Anexo oficial ABC18-999") != keys("Anexo oficial ABC18-0999")
    assert keys("Resolución Rectoral 12 del 1 de enero de 2024") == keys(
        "Resolución Rectoral 0012 de 2024"
    )
    assert keys("Resolución Rectoral 12 de 2024") != keys("Resolución Rectoral 12 de 2023")
    assert keys("Message-ID: <sample@test.invalid>") == keys("In-Reply-To: <sample@test.invalid>")
    assert not keys("Respuesta para sample@test.invalid")
    assert "sample" not in str(keys("Message-ID: <sample@test.invalid>"))
    assert not keys("Curso denominado protocolo institucional")


def _build(tmp_path):
    folder, acts, manifest = sample(tmp_path)
    rows = [json.loads(line) for line in manifest.read_text("utf8").splitlines()]
    body = "Acta de posesión según Resolución Rectoral 32 del 12 de febrero de 2024."
    path = acts / "acta.txt"
    path.write_text(body, encoding="utf8")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    rows.append(
        dict(rows[0], filename=path.name, scope="possession", title="Posesión de Decano",
             sha256=sha, original_sha256=sha, original_path=str(path), doc_date="2024-03-01")
    )
    manifest.write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
    install(folder, acts, manifest)
    assert build(folder) == {"act": 2}
    return folder, sha


def _find(folder, *, scope=COLLECTION, when="2024-04-01", sha=None):
    with UnifiedRetriever(folder, use_vectors=False) as engine:
        result = engine.retrieve(
            "¿Quién ejerce el cargo de Decano de la Facultad de Artes?",
            lanes=("documental",), allowed_collection_ids=[scope], input_sha=sha,
            reference_date=when, use_ai_planner=False, use_ai_reranker=False,
        ).candidates
        return [r for r in result if r["retrieval_metadata"].get("related_key")]


def test_related_possession_is_prepared_only_for_matching_original_in_scope(tmp_path):
    folder, sha = _build(tmp_path)
    matches = _find(folder)
    assert [r["sha256"] for r in matches] == [sha]
    assert matches[0]["retrieval_metadata"]["coverage_priority"]
    assert "Acta de posesión" in matches[0]["quote"]
    assert not _find(folder, scope="other")
    assert not _find(folder, when="2024-02-28")
    assert not _find(folder, sha=sha)


@pytest.mark.parametrize("column", ["stamp", "literal", "sha", "ref"])
def test_changed_link_does_not_substitute_a_literal(tmp_path, column):
    folder, _ = _build(tmp_path)
    with closing(sqlite3.connect(folder / FILENAME)) as db:
        table = "meta" if column == "stamp" else "links"
        db.execute(f"UPDATE {table} SET {column}='mismatch'")
        db.commit()
    assert not _find(folder)


def _run(mode):
    req = dict(id="P1", title="", description="Valor final del proyecto ASCON25-734")
    a = dict(chunk_id="A", quote="ASCON25-734 contrato 123-2025")
    b = dict(chunk_id="B", quote="Adición del contrato 123-2025 en CO1.PCCNTR.555000")
    c = dict(chunk_id="C", quote="Acta de liquidación CO1.PCCNTR.555000")
    queries, readings = [], []

    def assess(_, candidates):
        readings.append([r["chunk_id"] for r in candidates])
        if len(readings) == 3 and mode == "tampered":
            candidates = [dict(a, quote="alterado"), b, c]
        if len(readings) == 2 and mode == "no_progress":
            candidates = [a]
        gap = ["Adición", "Acta de liquidación", "Acta de inicio"][len(readings)-1]
        return dict(status="needs_evidence", supports=candidates, missing=[dict(description=gap)])

    def more(_, query):
        queries.append(query)
        if len(queries) == 1:
            return [b]
        if mode == "failure":
            raise RuntimeError("falló la consulta complementaria")
        if mode == "repeat":
            return [a, b]
        return [c]

    graph = build_source_graph(
        lambda *_: [a], SimpleNamespace(assess=assess), None,
        independent_ocr_read=False, followup=more,
    )
    result = graph.invoke({"request": req, "chunks": []})
    return queries, readings, result["finding"]


def test_use_only_three_rounds_and_keep_all_previous_citations():
    queries, readings, finding = _run("success")
    assert len(queries) == len(set(queries)) == 2
    assert "CO1.PCCNTR." not in queries[0] and "CO1.PCCNTR." in queries[1]
    assert readings == [["A"], ["A", "B"], ["A", "B", "C"]]
    assert [r["chunk_id"] for r in finding["supports"]] == ["A", "B", "C"]
    assert finding["second_search"]["added_supports"] == 2
    assert [r["number"] for r in finding["second_search"]["rounds"]] == [2, 3]
    assert "CO1" not in str(finding["second_search"])


@pytest.mark.parametrize(
    ("mode", "status", "calls", "supports"),
    [("no_progress", "completed", 2, 1), ("repeat", "no_new_candidates", 2, 2),
     ("failure", "failed", 2, 2), ("tampered", "retained", 3, 2)],
)
def test_stop_after_no_progress_duplicates_or_failures(mode, status, calls, supports):
    queries, readings, finding = _run(mode)
    assert len(readings) == calls
    assert finding["second_search"]["status"] == status
    assert len(finding["supports"]) == supports
    assert finding["supports"][0]["quote"].startswith("ASCON")
    if mode == "no_progress":
        assert len(queries) == 1
