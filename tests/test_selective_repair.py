"""Regresiones de cobertura y trazabilidad del único ajuste automático."""

from copy import deepcopy

import pytest

from pqrs_claro.draft_graph import build_draft_graph
from pqrs_claro.selective_repair import with_repair_guide


def test_targeted_statements_and_members_use_only_their_own_cited_passage():
    paragraphs = [
        {"text": "Se inició el proceso.", "cited_chunk_ids": ["S2"]},
        {"text": "La Secretaría responde. El plazo es de diez días.", "cited_chunk_ids": ["S1"]},
    ]
    ctx = {
        "draft": {"paragraphs": paragraphs},
        "plan": {
            "coverage_units": [{
                "required": True,
                "details": [{
                    "id": "U1-K1",
                    "members": [
                        {"chunk_id": "S1", "quote": "Secretaría"},
                        {"chunk_id": "S2", "quote": "diez días"},
                        {"chunk_id": "S1", "quote": "diez días"},
                    ],
                }],
            }]
        },
        "authorized_passages": {
            "L1": {"source": "S1", "text": "La Secretaría responde.", "start": 1},
            "L2": {"source": "S2", "text": "El plazo es de diez días.", "start": 2},
        },
        "repair_targets": [0, 1],
        "removable_request_scope_indices": [0],
        "repair_issues": [
            {"paragraph_index": 0, "description": "Párrafo 1, enunciado T1. Alcance."},
            {"paragraph_index": 1, "description": "Párrafo 2, enunciado T3. Revisar plazo."},
            {"paragraph_index": 1, "description": "Incidencia del párrafo."},
        ],
    }
    saved = deepcopy(ctx)
    row, = with_repair_guide(ctx)["selective_repair"]["paragraphs"]
    assert ctx == saved
    assert row["paragraph_index"] == 1 and row["other_issues"]
    assert [(s["id"], s["flagged"]) for s in row["statements"]] == [("T2", False), ("T3", True)]
    assert row["matching_details"] == [
        {"detail_id": "U1-K1", "member_index": 1, "passage_ids": ["L1"]}
    ]
    ctx["repair_targets"] = [0]
    assert with_repair_guide(ctx) is ctx


@pytest.mark.parametrize("kind", ["requirement", "unit", "detail"])
@pytest.mark.parametrize("status", ["omitted", "absent", "answered", "pending"])
def test_recheck_does_not_mix_a_candidate_with_the_original_verdict(kind, status):
    key, field = kind + "_id", kind + "_checks"
    previous = {
        "status": "needs_changes",
        "issues": [{"paragraph_index": 0, "code": "claim_unverified"}],
        field: [{key: "X", "status": "answered"}],
    }
    next_check = {
        "status": "passed",
        "issues": [],
        field: [] if status == "absent" else [{key: "X", "status": status}],
    }

    class Engine:
        numeric_review = True
        attempts = 0

        def plan(self, request, finding):
            return {}

        def write(self, request, finding, plan):
            return {"paragraphs": [{"text": "original"}], "pending": [{"id": "P1"}]}

        def check(self, request, finding, plan, draft):
            return previous if draft["paragraphs"][0]["text"] == "original" else next_check

        def repair(self, request, finding, plan, draft, checks):
            self.attempts += 1
            draft["paragraphs"][0]["text"] = "candidato"
            return draft

    engine = Engine()
    state = build_draft_graph(engine, None).invoke({"request": {}, "finding": {}})
    assert engine.attempts == 1 and state["draft"]["pending"] == [{"id": "P1"}]
    if status in {"omitted", "absent"}:
        assert state["repair"]["lost_ids"] == ["X"]
        assert not state["repair"]["changed"]
        assert state["draft"]["paragraphs"][0]["text"] == "original"
        assert state["checks"] == previous
    else:
        assert state["repair"]["changed"]
        assert state["draft"]["paragraphs"][0]["text"] == "candidato"
        assert state["checks"] == next_check
