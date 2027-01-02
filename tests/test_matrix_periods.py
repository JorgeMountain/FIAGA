"""Un periodo discrepante requiere dos objetos literales del mismo instrumento."""

import sqlite3
from contextlib import closing, nullcontext
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_contrast_records import _row_dispute

from pqrs_claro.annexes import _disputed_rows
from pqrs_claro.contrast_records import matrix_conflicts
from pqrs_claro.draft_engine import normalize_pending
from pqrs_claro.draft_service import DraftService
from pqrs_claro.evidence_contract import normalize_item
from pqrs_claro.evidence_partial import evidence_partial
from pqrs_claro.matrix_periods import _difference, _passage, check_periods
from pqrs_claro.storage import Conflict
from pqrs_claro.tabular_answers import _hash

OBJECT = "Coordinar las jornadas formativas y ambientales durante 2022."
TEXT = (
    "Contrato interadministrativo N° 812 – 2022, Objeto: Coordinar las jornadas formativas\n"
    "y ambientales con la Agencia Ambiental en la vigencia 2021."
)


def _input():
    view, finding = _row_dispute()
    anchor = finding["supports"][0]
    trace = anchor["tabular_query"]
    trace["summary"]["records"][0]["data"]["Objeto"] = OBJECT
    trace["summary_hash"] = _hash(trace["summary"])
    anchor["quote"] += " | Objeto: " + OBJECT
    finding["checks"] = finding["missing"] = []
    finding["sufficiency"]["coverage"][0]["citations"][0]["quote"] = anchor["quote"]
    return view["request_snapshot"], finding


def _library(tmp_path, anchor):
    text, master = tmp_path / "text.sqlite", tmp_path / "catalog.sqlite"
    with closing(sqlite3.connect(text)) as db, db:
        db.executescript("""
            CREATE VIRTUAL TABLE blocks_fts USING fts5(doc_id UNINDEXED, page_no UNINDEXED, text);
            CREATE TABLE document_pages(doc_id, page_no, literal_text, method, needs_review);
        """)
        db.execute("INSERT INTO blocks_fts VALUES ('doc_a',2,?)", (TEXT,))
        db.execute("INSERT INTO document_pages VALUES ('doc_a',2,?,'native',0)",
                   ("Antecedentes\n" + TEXT + "\nAnexo",))
    with closing(sqlite3.connect(master)) as db, db:
        db.executescript("""
            CREATE TABLE documents(doc_id, lane, case_id, sensitivity, is_latest,
                                    catalog_validity, extract_status, needs_review, sha256,
                                    doc_date);
            INSERT INTO documents VALUES ('doc_a','documental',NULL,'contractual_general',1,
                                          'current','ready',0,'sha-doc','2024-01-01');
            CREATE TABLE document_locations(doc_id, is_active, sensitivity_override, collection_id);
            INSERT INTO document_locations VALUES ('doc_a',1,'unknown','public');
        """)
    document = dict(anchor, source_id="doc_a", chunk_id="doc_a:2:2:3", sha256="sha-doc",
                    lane="documental", page=2, line_start=2, line_end=3, quote=TEXT,
                    document_id="doc_a", retrieval_metadata={})
    document.pop("tabular_query")

    def resolve(ids, case, allowed, *, chunk_ids, verify_sha):
        assert case == "test" and allowed == ["public"] and verify_sha
        return [], [s for s in [anchor, document] if s["chunk_id"] in chunk_ids]

    return SimpleNamespace(
        corpus=SimpleNamespace(text_db=text, master_db=master, resolve_selected=resolve),
        linked_collections=lambda _: ["public"], scope_revoked=lambda *_: False,
        provenance_receipt=lambda *_: {"method": "native-v1", "digest": "verified"},
    )


def _period_pair(request, finding, *, ref="812", year="2022", subject="Vigencia"):
    anchor, proposal = finding["supports"][:2]
    purpose = "Coordinar las jornadas formativas y ambientales con la Agencia Ambiental"
    proposal.update(quote="Contrato 999 de 2021.\n" + TEXT.replace("\n", " "), line_end=2,
                    provenance_receipt={"digest": "verified"})
    act = dict(proposal, source_id="act", document_id="act", chunk_id="act:1", sha256="2" * 64,
               quote=f"Objeto: {purpose} en la vigencia {year}.", line_end=1)
    identity = dict(act, chunk_id="act:2", page=2,
                    quote=f"Contrato {ref} de 2022 con la Agencia Ambiental. Objeto: {purpose}")
    finding["supports"].extend([act, identity])
    summary = finding["sufficiency"]
    summary["coverage"] = []
    finding["citation_locations"] = []
    for i, sources in enumerate(([anchor], [proposal, act], [identity, act])):
        citations = []
        for j, source in enumerate(sources):
            citations.append(dict(chunk_id=source["chunk_id"],
                                  quote=source["quote"].splitlines()[-1]))
            n = source["line_end"] - source["line_start"] + 1
            finding["citation_locations"].append(dict(
                kind="coverage", aspect_index=i, citation_index=j, chunk_id=source["chunk_id"],
                source_id=source["source_id"], page=source["page"], passage_line_start=n,
                passage_line_end=n, chunk_line_start=source["line_start"],
                chunk_line_end=source["line_end"],
            ))
        summary["coverage"].append(dict(use="attributed_content", citations=citations))
    summary["requirement_checks"][0]["coverage_indexes"] = [0, 1, 2]
    links = [proposal["chunk_id"], act["chunk_id"]]
    claim = f"{subject} del objeto del contrato 812 de 2022."
    summary["evaluated_gaps"] = [dict(basis="contradiction", source_chunk_ids=links,
                                      affected_claim=claim)]
    gap = normalize_item(request, dict(
        kind="fact", stage="evidence", reason_code="fact_confirmation", basis="contradiction",
        affected_claim=claim, description="Cotejar las versiones del contrato.",
        linked_chunk_ids=links, linked_source_ids=["doc", "act"],
    ), [proposal, act])
    for key in ("checks", "missing"):
        finding[key] = [*finding[key], gap]


@pytest.mark.parametrize("prior_local_check", [False, True])
def test_period_pair_preserves_open_controls_and_avoids_duplicate(tmp_path, prior_local_check):
    request, finding = _input()
    lib = _library(tmp_path, finding["supports"][0])
    if prior_local_check:
        finding = check_periods(lib, request, finding, "input")
    _period_pair(request, finding)
    before = deepcopy(finding)
    checked = check_periods(lib, request, finding, "input")
    assert checked == before
    pending = normalize_pending(request, checked, [])
    assert len(pending) == 1 + prior_local_check and all(p["blocks_approval"] for p in pending)
    view = dict(available_supports=checked["supports"], pending=pending,
                sufficiency=checked["sufficiency"],
                citation_locations=checked["citation_locations"])
    assert _disputed_rows(view, checked["supports"][0]) == (12,)
    paragraphs = evidence_partial(request, checked, pending)["draft"]["paragraphs"]
    assert "discrepancia" in paragraphs[1]["text"] and "837 de 2022" in paragraphs[2]["text"]
    assert "2021" not in str(paragraphs)
    assert sum("cotejar la fila" in p["text"] for p in paragraphs) == 1
    assert set(paragraphs[-1]["cited_chunk_ids"]) == {s["chunk_id"] for s in checked["supports"]}


@pytest.mark.parametrize("change", [
    {"ref": "837"}, {"year": "2021"}, {"subject": "Valor y vigencia"}, {"tamper": "version"},
    {"tamper": "location"}, {"tamper": "provenance_receipt"}, {"tamper": "is_latest"},
])
def test_period_pair_rejects_unverified_or_unrelated_differences(change):
    request, finding = _input()
    _period_pair(request, finding, **{k: v for k, v in change.items() if k != "tamper"})
    if change.get("tamper") == "location":
        finding["citation_locations"][1]["passage_line_start"] = 1
    elif key := change.get("tamper"):
        finding["supports"][-1][key] = 2 if key == "version" else None
    assert not matrix_conflicts(finding)
    assert not evidence_partial(request, finding, normalize_pending(request, finding, []))


def test_period_check_adds_a_blocking_pair_without_claiming_ai_coverage(tmp_path):
    request, finding = _input()
    lib = _library(tmp_path, finding["supports"][0])
    before = deepcopy(finding)
    checked = check_periods(lib, request, finding, "input")
    assert finding == before
    assert checked["sufficiency"] == before["sufficiency"]
    assert checked["citation_locations"] == before["citation_locations"]
    assert set(matrix_conflicts(checked)) == {12}
    assert check_periods(lib, request, checked, "input") == checked
    gap, = checked["checks"]
    assert gap["basis"] == "contradiction" and gap["blocks_approval"]
    assert gap["linked_chunk_ids"] == ["s:s1:r12", "doc_a:2:2:3"]
    pending = normalize_pending(request, checked, [])
    row = dict(available_supports=checked["supports"], pending=pending)
    assert _disputed_rows(row, checked["supports"][0]) == (12,)
    draft = evidence_partial(request, checked, pending)["draft"]
    assert "837 de 2022" in draft["paragraphs"][2]["text"]
    assert "discrepancia" in draft["paragraphs"][1]["text"]
    assert "2021" not in str(draft["paragraphs"])
    assert set(draft["paragraphs"][-1]["cited_chunk_ids"]) == set(gap["linked_chunk_ids"])
    checked["supports"][-1]["quote"] = TEXT.replace("2021", "2022")
    assert not evidence_partial(request, checked, pending)


def test_period_control_survives_verified_rematerialization_for_draft_and_annex(tmp_path):
    request, finding = _input()
    lib = _library(tmp_path, finding["supports"][0])
    checked = check_periods(lib, request, finding, "input")
    # La biblioteca solo devuelve líneas y metadatos originales, sin señales del lector.
    chunks = deepcopy(checked["supports"])
    for source in chunks:
        for key in ("role", "tabular_query", "retrieval_metadata", "provenance_receipt"):
            source.pop(key, None)
    lib.lock = nullcontext()
    lib.snapshot = lambda *a, **kw: ([], chunks)
    case = dict(status="confirmed", version=1, identification={"requests": [request]})
    service = SimpleNamespace(
        library=lib, cases=SimpleNamespace(original=lambda _: None),
        _current=lambda _: (case, {"results": [checked]}, "version", True),
    )

    def read():
        _, _, rows, _, _ = DraftService._inputs_with_chunks(service, request["case_id"], 1)
        return rows[request["id"]]

    current = read()
    pending = normalize_pending(request, current, [])
    row = dict(request_snapshot=request, pending=pending, available_supports=current["supports"])
    state = DraftService._draft_option(row, current)
    assert "discrepancia" in state["draft"]["paragraphs"][1]["text"]
    assert _disputed_rows(row, current["supports"][0]) == (12,)
    lib.provenance_receipt = lambda *_: None
    with pytest.raises(Conflict, match="procedencia"):
        read()
    checked["supports"][-1].pop("provenance_receipt")
    assert not DraftService._draft_option(row, read())


@pytest.mark.parametrize("old,new", [
    ("812", "821"), ("2022", "2023"), ("2021", "2022"),
    ("2021", "2021 y 2022"), ("vigencia", "Resolución"),
    ("Agencia Ambiental", "Agencia Distrital"),
    ("jornadas formativas", "reuniones educativas"),
    ("Objeto:", "Observaciones:"),
    ("2021.", "2021, suscrito con el Ministerio de Educación."),
])
def test_require_explicit_matching_contract_party_and_purpose(old, new):
    report = _input()[1]["tabular_result"]
    row, cols = report["records"][0], report["columns"]
    assert not _difference(TEXT.replace(old, new), row, cols)
    assert not _passage(TEXT.replace("2021.", "2021\ny 2022.").splitlines(), row, cols)


@pytest.mark.parametrize("change", [
    "case_id='privado'", "sensitivity='restricted_pii'", "is_latest=0",
    "catalog_validity='superseded'", "sha256='input'", "doc_date='2025-01-01'",
    "needs_review=1", "extract_status='partial'",
])
def test_only_authorized_originals_in_scope(tmp_path, change):
    request, finding = _input()
    lib = _library(tmp_path, finding["supports"][0])
    with closing(sqlite3.connect(lib.corpus.master_db)) as db, db:
        db.execute("UPDATE documents SET " + change)
    assert check_periods(lib, request, finding, "input") is finding


def test_full_reader_reports_the_unchecked_row_without_claiming_a_conflict(tmp_path):
    request, finding = _input()
    anchor = finding["supports"][0]
    lib = _library(tmp_path, anchor)
    finding["supports"] = [anchor, *[dict(anchor, chunk_id=f"extra-{i}") for i in range(7)]]
    before = deepcopy(finding)
    checked = check_periods(lib, request, finding, "input")
    assert finding == before
    assert checked["supports"] == before["supports"]
    assert checked["checks"] == before["checks"]
    assert not matrix_conflicts(checked)
    assert "fila 12" in checked["warnings"][-1]
    assert "límite de soportes" in checked["warnings"][-1]
    assert check_periods(lib, request, checked, "input") == checked


def test_missing_scope_revocation_provenance_and_limits(tmp_path):
    request, finding = _input()
    lib = _library(tmp_path, finding["supports"][0])
    for key in ("case_id", "allowed_collection_ids"):
        assert check_periods(lib, dict(request, **{key: None}), finding, "") is finding
    assert check_periods(None, request, finding, "") is finding
    lib.scope_revoked = lambda *_: True
    assert check_periods(lib, request, finding, "") is finding
    lib.scope_revoked = lambda *_: False
    lib.provenance_receipt = lambda *_: None
    assert check_periods(lib, request, finding, "") is finding
    records = finding["tabular_result"]["records"]
    for i in range(8):
        records.append(dict(excel_row_num=30 + i,
                            data={**records[0]["data"], "Contrato": f"{900+i} de 2022"}))
    checked = check_periods(lib, request, finding, "")
    assert "limitado" in checked["warnings"][-1]
