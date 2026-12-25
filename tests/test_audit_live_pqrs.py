"""Separar evidencia literal, anexos reproducibles, referencias y tráfico en vivo."""

import hashlib
from types import SimpleNamespace

import pytest

from scripts import audit_live_pqrs as qa
from scripts.live_pqrs import write


@pytest.fixture
def sample():
    chunk = dict(
        chunk_id="a1",
        source_id="s1",
        sha256="a" * 64,
        page=3,
        line_start=1,
        line_end=5,
        quote="Acta de prueba.",
    )
    extra = {**chunk, "chunk_id": "a2", "line_start": 6, "line_end": 7, "quote": "Anexo."}

    def snapshot(cid, source_ids, chunk_ids):
        assert cid == "test"
        assert source_ids == {"s1"}
        return [], [r for r in [chunk, extra] if r["chunk_id"] in chunk_ids]

    finding = dict(
        request_id="P1",
        status="needs_evidence",
        candidate_documents=[dict(source_id="s1", sha256=chunk["sha256"], chunks=[chunk, extra])],
        supports=[chunk.copy()],
    )
    review = dict(request_id="P1", paragraphs=[dict(cited_chunk_ids=["a1"])], pending=[{}])
    return SimpleNamespace(snapshot=snapshot), "test", finding, review, set()


def test_recheck_every_candidate_but_count_only_selected_and_cited(sample):
    result = qa.verify_evidence(*sample)
    assert result["candidates"] == 2 and result["supports"] == result["cited"] == 1
    assert result["paragraphs"] == result["pending"] == 1
    sample[3]["paragraphs"].append(dict(text="Sin citas"))
    assert qa.verify_evidence(*sample)["without_citations"] == 1


@pytest.mark.parametrize(
    "change", ["point", "source", "origin", "quote", "citation", "sha", "missing", "table"]
)
def test_reject_changed_evidence_or_cross_request(sample, change):
    _, _, finding, review, excluded = sample
    if change == "point":
        review["request_id"] = "P9"
    elif change == "source":
        finding["candidate_documents"][0]["sha256"] = "b" * 64
    elif change == "origin":
        excluded.add("a" * 64)
    elif change == "quote":
        finding["supports"][0]["quote"] += "texto añadido"
    elif change == "citation":
        review["paragraphs"][0]["cited_chunk_ids"] = ["a2"]
    elif change == "sha":
        finding["supports"][0]["sha256"] = "c" * 64
    elif change == "missing":
        finding["candidate_documents"][0]["chunks"].append({"chunk_id": "unknown"})
    else:
        finding["tabular_result"] = {"total": 30}
    with pytest.raises(ValueError):
        qa.verify_evidence(*sample)


def test_table_is_rebuilt_even_with_consistent_summary(sample, monkeypatch):
    finding = sample[2]
    finding["supports"][0]["tabular_query"] = {"summary": {"total": 30}}
    finding["tabular_result"] = {"total": 31}
    calls = []
    monkeypatch.setattr(qa, "report_for_attachment", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="Resumen"):
        qa.verify_evidence(*sample)
    finding["tabular_result"]["total"] = 30
    assert qa.verify_evidence(*sample)["excel_supports"] == 1
    assert calls == [(sample[0], "test", finding["supports"][0])]


def test_waiting_review_after_analysis_error_is_never_counted_as_abstention(tmp_path, monkeypatch):
    item = dict(id="QA1", kind="real", question="P", text_sha=qa.fingerprint("P"))
    shared = dict(case_id="test")
    data = {
        "upload": dict(id="test", sha256="test"),
        "identified": dict(id="test", identification=dict(requests=[dict(id="P1")])),
        "review": dict(**shared, approved_count=0, requests=[]),
        "job": dict(**shared, status="waiting_review", analysis_error_ids=["P1"]),
        "sources": dict(**shared, results=[dict(request_id="P1", status="error")]),
        "trace": dict(events=[], stages={}),
        "elapsed": dict(job=10, intake=5),
        "preload": dict(seconds=1),
    }
    monkeypatch.setattr(qa, "read", lambda p: data[p.stem])
    monkeypatch.setattr(qa, "SourceLibrary", lambda *args, **kwargs: None)
    monkeypatch.setattr(qa, "UnifiedCorpusBridge", lambda *args: None)
    report = qa.audit_case(tmp_path, item, tmp_path)
    assert report["analysis_errors"] == 1
    assert report["requests"][0]["analysis_failed"]
    data["job"]["analysis_error_ids"].clear()
    with pytest.raises(ValueError, match="Faltan puntos"):
        qa.audit_case(tmp_path, item, tmp_path)


def test_transport_is_not_inferred_from_cache_or_model_stage():
    events = [
        dict(stage="secop_http", status=429),
        dict(stage="secop_http", status=200),
        dict(stage="secop_lookup", status="verified"),
        dict(stage="secop_reuse"),
        dict(stage="openai_call"),
        dict(stage="tabular_query", excel=True),
        dict(stage="tabular_query", excel=False),
        dict(stage="rag", local_ms=15, vector_ready=True),
        dict(stage="rag", error=True),
    ]
    data = dict(events=[dict(e, ms=20) for e in events], stages={"rag": {"total_ms": 40}})
    result = qa.observations(data)
    assert result["openai"]["attempts"] == 0
    assert result["secop"] == {"attempts": 2, "ok": 1}
    assert result["secop_lookups"] == ["verified"]
    assert result["vector_ready"] == result["excel_queries"] == 1
    assert result["rag_ms"] == 40 and result["local_ms"] == 15
    data["events"][-1]["ms"] = None
    with pytest.raises(ValueError, match="incompletas"):
        qa.observations(data)


@pytest.mark.parametrize("label", ["QA1", "../QA1"])
def test_plan_snapshot_must_be_sealed_and_inside_run(tmp_path, monkeypatch, label):
    plan = tmp_path / "plan.json"
    write(plan, [dict(id=label, kind="real")])
    seal = hashlib.sha256(plan.read_bytes()).hexdigest()
    write(tmp_path / "manifest.json", dict(plan="other", snapshot=seal, index={"status": "ready"}))
    write(tmp_path / "status.json", {label: "error"})
    monkeypatch.setattr(qa, "index_signature", lambda *args: {"status": "ready"})
    settings = SimpleNamespace(resolved_corpus_dir=tmp_path, data_dir=tmp_path)
    if label == "QA1":
        assert qa.audit(tmp_path, settings)[0]["status"] == "error"
    else:
        with pytest.raises(ValueError, match="Alias"):
            qa.audit(tmp_path, settings)
    plan.write_bytes(plan.read_bytes() + b" ")
    with pytest.raises(ValueError, match="plan"):
        qa.audit(tmp_path, settings)
