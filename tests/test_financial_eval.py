"""La medición de los dos puntos conserva la muestra y distingue candidatos de pagos."""

from copy import deepcopy
from hashlib import sha256

import pytest

from scripts import financial_eval as ev


def _point():
    counts = {"passages": 4, "hash": "orden", "extracts": {"passages": 0, "documents": 0}}
    row = dict(
        inputs="entrada",
        first=counts,
        directed=deepcopy(counts),
        admitted={"passages": 0, "hash": "sin admisiones"},
    )
    return dict(
        point="33",
        scope=["archivo-z-general"],
        inputs="entrada",
        runs=[deepcopy(row) for _ in range(3)],
        stable=True,
        summary={"local_ms": 1000},
        answer_hash="respuesta",
        sources_hash="fuente",
        draft_hash="borrador",
        gaps_hash="faltantes",
        fields={"paid": {"state": "verificar_giros"}},
        matrix={"period_rows": 57},
    )


def test_directed_search_changes_without_altering_the_draft():
    before, after = _point(), _point()
    for row in after["runs"]:
        row["directed"].update(hash="nuevo", extracts={"passages": 2, "documents": 1})
    after["summary"]["local_ms"] = 1100
    paired = ev._paired(before, after)
    assert paired["changes"] == []
    assert paired["timing"]["local_ms"]["change_pct"] == 10
    assert paired["passages"]["directed"]["lists_changed"] == 3
    assert paired["passages"]["admitted"]["counts_after"] == [0, 0, 0]
    after["sources_hash"] = "otra cita"
    assert ev._paired(before, after)["changes"] == ["sources_hash"]


@pytest.mark.parametrize("change", ["scope", "input", "count"])
def test_comparison_rejects_different_queries(change):
    before, after = _point(), _point()
    if change == "scope":
        after["scope"] = []
    elif change == "input":
        after["runs"][0]["inputs"] = "otra fecha"
    else:
        after["runs"].pop()
    with pytest.raises(ValueError):
        ev._paired(before, after)


def test_counts_only_catalog_extracts_and_checks_review():
    row = {
        "source_id": "partial",
        "collection_id": "archivo-z-general",
        "needs_review": True,
        "quote": "privado",
    }
    rows = [row, row, dict(row, source_id="other")]
    assert ev._extracts(rows, {"partial"}) == {"passages": 2, "documents": 1}
    for changes in ({"collection_id": "other"}, {"needs_review": False}):
        with pytest.raises(ValueError):
            ev._extracts([dict(row, **changes)], {"partial"})


def test_drafts_require_traceable_citations_and_unchanged_text():
    draft = {
        "sources": [{"chunk_id": "s1"}],
        "paragraphs": [{"cited_chunk_ids": ["s1"], "text": "confirmado"}],
    }
    point = {"draft_hash": ev.wave.digest(draft)}
    ev._verify_draft(draft, point)
    draft["paragraphs"][0]["text"] = "alterado"
    with pytest.raises(ValueError, match="borrador"):
        ev._verify_draft(draft, point)
    draft["paragraphs"][0]["cited_chunk_ids"] = ["s2"]
    with pytest.raises(ValueError, match="citas"):
        ev._verify_draft(draft, {"draft_hash": ev.wave.digest(draft)})


def test_sap_review_appears_even_when_queries_citations_and_contract_counts_are_identical():
    before, after = _point(), _point()
    for point in before, after:
        point["matrix"]["financial_review"] = {"references": 1, "pending": 1}
    after["matrix"]["sap_review"] = {"rows": 8, "matches": 0}
    after["review_stable"] = True
    diff = ev._paired(before, after)
    assert diff["changes"] == ["matrix"]
    assert diff["matrix_changes"] == {"sap_review": {"before": None, "after": diff["sap_after"]}}
    assert diff["sap_after"]["matches"] == 0 and diff["sap_before"] is None
    assert diff["review_stable_after"] and diff["review_stable_before"] is None
    before["matrix"]["sap_review"] = {"rows": 8, "matches": 1}
    after["matrix"]["period_rows"] = 59
    diff = ev._paired(before, after)
    assert diff["sap_before"]["matches"] == 1
    assert diff["matrix_changes"]["period_rows"] == {"before": 57, "after": 59}


def test_candidate_change_alone_does_not_complete_a_field():
    old = {"paid": dict(state="verificar_giros", reported_rows=2, rows=57, candidate_passages=0)}
    new = {"paid": dict(old["paid"], candidate_passages=2), "start": dict(state="sin_verificar")}
    fields = ev._field_changes(old, new)
    assert fields["paid"]["changed"] == ["candidate_passages"]
    assert fields["paid"]["after"]["reported_rows"] == 2
    assert fields["paid"]["after"]["state"] == "verificar_giros"
    assert fields["start"]["before"] == {}
    assert fields["start"]["after"]["state"] == "sin_verificar"


def test_probe_keeps_intermittent_review_changes_separate_from_retrieval(monkeypatch):
    observations = iter((0, 2, 0))

    def run(*args):
        count = next(observations)
        row = _point()["runs"][0]
        sap = {"matches": count}
        row.update(first_ms=13, directed_ms=15, local_ms=30, review_hash=str(count), sap_review=sap)
        draft = dict(sources=[], answer="Texto", gaps=[])
        feedback = dict(matrix={"sap_review": sap}, fields={}, verified_secop=1)
        return row, draft, feedback

    monkeypatch.setattr(ev, "_run", run)
    req = {"label": "33", "allowed_collection_ids": list("abcdef")}
    result = ev._probe({}, set(), None, None, req, {}, {}, "h1", "h2", None)
    assert result["stable"] and not result["review_stable"]
    assert [r["sap_review"]["matches"] for r in result["runs"]] == [0, 2, 0]


def test_sap_index_cannot_be_swapped_during_one_series(tmp_path):
    assert ev._sap_signature(tmp_path, None) is None
    path = tmp_path / "sap_links.sqlite"
    path.write_bytes(b"origen")
    generation = ev._sap_generation(tmp_path)
    assert ev._sap_signature(tmp_path, generation)["sha256"] == sha256(b"origen").hexdigest()
    path.write_bytes(b"indice distinto")
    with pytest.raises(ValueError):
        ev._sap_signature(tmp_path, generation)


def test_comparison_rechecks_the_annex_on_disk(tmp_path):
    annex = tmp_path / "control.xlsx"
    annex.write_bytes(b"contenido")
    digest = sha256(annex.read_bytes()).hexdigest()
    declared = {"artifacts": {annex.name: digest}}
    assert ev._artifacts(tmp_path, declared) == {ev.wave.digest(annex.name): digest}
    annex.write_bytes(b"otro")
    with pytest.raises(ValueError, match="anexo"):
        ev._artifacts(tmp_path, declared)


def _drafts():
    old = {
        "sources": [{"chunk_id": "matrix", "quote": "valor"}],
        "paragraphs": [{"text": "Primero", "cited_chunk_ids": ["matrix"]}],
        "answer": "Primero",
        "gaps": ["Verificar giros"],
    }
    new = deepcopy(old)
    new["sources"].append({"chunk_id": "row", "quote": "proyecto"})
    new["paragraphs"].append({"text": "Segundo", "cited_chunk_ids": ["matrix", "row"]})
    new["answer"] += "\n\nSegundo"
    return old, new


def test_preserve_old_paragraphs_and_validate_additional_citations():
    old, new = _drafts()
    assert ev._preserved(old, new) == {
        "paragraphs_preserved": 1,
        "paragraphs_added": 1,
        "citations_preserved": 1,
        "citations_added": 1,
    }


def test_different_dossier_selection_allowed_only_between_scopes():
    original, linked = _drafts()
    linked["sources"][1]["dossier_citation"] = {"field": "start"}
    assert ev._between_scopes(linked, original)["omitted_dossier_citations"] == 1
    with pytest.raises(ValueError):
        ev._preserved(linked, original)
    changed = deepcopy(original)
    changed["sources"][0]["quote"] = "otro"
    with pytest.raises(ValueError):
        ev._between_scopes(linked, changed)


@pytest.mark.parametrize("change", ["prior", "text", "source", "gaps", "unknown", "uncited"])
def test_new_draft_may_not_hide_previous_evidence_or_drop_pending_items(change):
    old, new = _drafts()
    if change == "prior":
        new["paragraphs"][0]["text"] = "Cambiado"
    elif change == "text":
        new["answer"] += " sin cita"
    elif change == "source":
        new["sources"][0]["quote"] = "otra"
    elif change == "gaps":
        new["gaps"] = []
    elif change == "unknown":
        new["paragraphs"][-1]["cited_chunk_ids"].append("inventada")
    else:
        new["paragraphs"][-1]["cited_chunk_ids"] = ["matrix"]
    with pytest.raises(ValueError):
        ev._preserved(old, new)


def test_extra_citation_reopens_the_exact_source_in_its_scope():
    source = dict(source_id="doc_1", chunk_id="doc_1:s1:r3", sha256="hash", quote="literal")
    request = {"case_id": "caso", "allowed_collection_ids": ["archivo-z-general"]}

    class Bridge:
        def resolve_selected(self, sources, case_id, scope, *, chunk_ids, verify_sha):
            assert sources == ["doc_1"] and chunk_ids == [source["chunk_id"]]
            assert case_id == "caso" and scope == ["archivo-z-general"] and verify_sha
            return [], [source]

    assert ev._verify_extra(Bridge(), request, {"sources": [source]}) == 1
    with pytest.raises(ValueError, match="cita adicional"):
        ev._verify_extra(Bridge(), request, {"sources": [dict(source, quote="alterada")]})
    cited = dict(source, sap_citation={"literal": sha256(b"literal").hexdigest()})
    assert ev._verify_extra(Bridge(), request, {"sources": [cited]}) == 1
    with pytest.raises(ValueError, match="SAP"):
        ev._verify_extra(Bridge(), request, {"sources": [dict(cited, needs_review=True)]})
    cited["sap_citation"]["literal"] = "no coincide"
    with pytest.raises(ValueError, match="SAP"):
        ev._verify_extra(Bridge(), request, {"sources": [cited]})


def _matrix_case():
    before, _ = _drafts()
    before["sources"][0]["tabular_query"] = dict(
        purpose="detail",
        plan={"sheet_id": "sheet"},
        report_hash="version",
        summary_hash="total",
        summary={"totals": {"count": 2, "paid": "0"}},
    )
    after = deepcopy(before)
    trace = after["sources"][0]["tabular_query"]
    counts = dict(period_rows=2, executed=2, balance=1, balance_zero=0)
    trace["coverage_3b"] = counts
    (text,) = ev.paragraphs_from_coverage(counts)
    after["paragraphs"].append({"text": text, "cited_chunk_ids": ["matrix"]})
    after["answer"] += "\n\n" + text
    return before, after


def test_authorized_coverage_reuses_a_verified_anchor_only_after_recounting(monkeypatch):
    before, after = _matrix_case()
    assert ev._preserved(before, after)["paragraphs_added"] == 1
    assert ev._field_evidence(after)["coverage_3b"]["executed"] == 2
    report = dict(
        fields=["Valor ejecutado", "Valor pendiente por ejecutar"],
        rows=[
            dict(reason="", data={"Valor ejecutado": "1", "Valor pendiente por ejecutar": "2"}),
            dict(reason="", data={"Valor ejecutado": "1"}),
        ],
    )
    after["sources"][0]["tabular_query"]["coverage_3b"]["executed_zero"] = 0
    monkeypatch.setattr(ev.replay, "report_for_attachment", lambda *args: report)
    ev._verify_matrix(None, "c", {"34": after})
    report["rows"][1]["reason"] = "Fuera del periodo"
    with pytest.raises(ValueError, match="recuentos"):
        ev._verify_matrix(None, "c", {"34": after})


@pytest.mark.parametrize("change", ["summary", "plan", "report_hash", "purpose", "text"])
def test_coverage_metadata_does_not_authorize_other_changes(change):
    before, after = _matrix_case()
    trace = after["sources"][0]["tabular_query"]
    if change == "summary":
        trace["summary"]["totals"]["paid"] = "5"
    elif change == "text":
        after["paragraphs"][-1]["text"] = "Se comprobó el giro"
        after["answer"] = "Primero\n\nSe comprobó el giro"
    else:
        trace[change] = "alterado"
    with pytest.raises(ValueError):
        ev._preserved(before, after)


def test_dossier_passage_has_exact_lines_and_counts_once_per_field():
    req = {"case_id": "case", "allowed_collection_ids": ["docs"]}
    source = dict(
        source_id="doc_a",
        chunk_id="doc_a:2:3:5",
        quote="literal",
        sha256="hash",
        page=2,
        line_start=3,
        line_end=5,
        dossier_citation=dict(
            field="start", kind="contract_start", literal=sha256(b"literal").hexdigest()
        ),
    )

    class Bridge:
        def resolve_selected(self, *args, **kwargs):
            return [], [source]

    draft = dict(sources=[source], paragraphs=[dict(cited_chunk_ids=[source["chunk_id"]])] * 2)
    assert ev._verify_extra(Bridge(), req, draft) == 1
    assert ev._field_evidence(draft)["dossier"] == {
        "start": {"documents": 1, "passages": 1, "kinds": ["contract_start"]}
    }
    for bad in (dict(source, line_end=6), dict(source, page=1), dict(source, needs_review=True)):
        with pytest.raises(ValueError):
            ev._verify_extra(Bridge(), req, dict(sources=[bad]))
