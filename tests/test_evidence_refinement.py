from types import SimpleNamespace

import pytest

from pqrs_claro.config import Settings
from pqrs_claro.source_search import UnifiedSearchSession

QUESTION = "1) ¿Qué plazo tiene la comisión académica? 2) ¿Quién autoriza una matrícula tardía?"
REQUEST = dict(id="P", description=QUESTION, title="Convocatoria con vigencia 2025",
               case_id="C", allowed_collection_ids=["ok"], reference_date="2025-01-20")


class Lookup:
    def __init__(self, change=None):
        self.calls = []
        self.change = change

    def retrieve(self, text, **kw):
        self.calls.append((text, kw))
        n = len(self.calls)
        row = dict(chunk_id=str(n), source_id="s", collection_id="ok", category="case_evidence",
                   quote="Criterios", retrieval_channel="case", case_id="C", sha256="Y",
                   page=n, line_start=1, line_end=1)
        vector = {"status": "ready", "generation": "v1"}
        if n > 1 and self.change:
            self.change(row, vector)
        return SimpleNamespace(candidates=[row], diagnostics=dict(vector_search=vector))


def session(lookup):
    s = UnifiedSearchSession([], [REQUEST], lookup, corpus_eligible_count=50, input_sha="X",
                             use_ai_planner=True, use_ai_reranker=True, evidence_refinement=True)
    s.evidence_options = {"components"}
    return s


def test_subsearch_respects_scope_title_period_and_no_ai_recursion():
    lookup = Lookup()
    s = session(lookup)
    assert len(s.retrieve(REQUEST)) == 3
    assert len(lookup.calls) == 3
    for text, kw in lookup.calls[1:]:
        assert text.startswith(REQUEST["title"])
        assert kw["allowed_collection_ids"] == {"ok"}
        assert kw["input_sha"] == "X" and kw["case_id"] == "C"
        assert kw["reference_date"] == REQUEST["reference_date"]
        assert not kw["use_ai_planner"] and not kw["use_ai_reranker"]
    s.retrieve(REQUEST, followup=QUESTION)
    assert len(lookup.calls) == 4


@pytest.mark.parametrize("change", [
    lambda r, v: r.update(collection_id="denied"),
    lambda r, v: r.update(case_id="another"),
    lambda r, v: r.update(sha256="X"),
    lambda r, v: v.update(generation="v2"),
    lambda r, v: v.update(status="error"),
])
def test_reject_mixed_generation_or_scope(change):
    with pytest.raises(ValueError, match="complement"):
        session(Lookup(change)).retrieve(REQUEST)


def test_refinement_switch_is_explicit(monkeypatch, tmp_path):
    monkeypatch.setenv("PQRS_CLARO_DATA_DIR", str(tmp_path))
    flag = "PQRS_CLARO_UNIFIED_EVIDENCE_REFINEMENT"
    for value, expected in [("1", True), ("false", False)]:
        monkeypatch.setenv(flag, value)
        assert Settings.load().unified_evidence_refinement is expected
    monkeypatch.setenv(flag, "automatic")
    with pytest.raises(ValueError, match=flag):
        Settings.load()
