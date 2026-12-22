"""La vista del pool solo publica trazas vigentes y no las usa como aportes."""

from types import SimpleNamespace

from pqrs_claro.management import ManagementStore
from pqrs_claro.pool_drafts import _source_result
from pqrs_claro.pool_integration import apply_contributions
from pqrs_claro.pool_service import PoolService
from pqrs_claro.storage import CaseStore


def test_pool_traces_exclude_candidates_from_evidence_and_contribution_input():
    finding = {
        "status": "needs_evidence",
        "supports": [],
        "secop_lookups": [
            {
                "status": "ambiguous",
                "query": "TEST-42",
                "candidates": [{"title": "Coincidencia", "evidence_text": "No verificado."}],
            }
        ],
    }
    row = dict(_source_result(finding), answer="", gaps=["Verificar el contrato."])
    assert not row["sources"]
    assert row["secop_lookups"][0]["candidates"] == [{"title": "Coincidencia"}]
    assert "secop_lookups" not in _source_result({**finding, "stale": True})
    assert "secop_lookups" not in _source_result({**finding, "scope_revoked": True})

    def integrate(request, inputs):
        assert "secop_lookups" not in request
        return {"answer": "", "gaps": request["gaps"], "citations": []}

    apply_contributions(
        SimpleNamespace(integrate=integrate),
        row,
        [
            {"id": "A1", "kind": "attachment", "text": "Acta parcial.", "title": "Acta.txt"},
        ],
    )
    assert row["secop_lookups"][0]["query"] == "TEST-42"


def test_pool_hides_secop_after_scope_or_case_access_changes(tmp_path):
    store = CaseStore(tmp_path)
    ManagementStore(store)
    allowed = {"source-1"}
    revoked = False
    library = SimpleNamespace(
        scope_revoked=lambda case_id, scope: revoked,
        visible_source_ids=lambda case_id, ids: ids & allowed,
    )
    pool = PoolService(store, library=library)
    case = store.create("test.pdf", b"pdf", receipt={"workflow": "fiaga"})
    cid = case["id"]
    pool.enroll(cid)
    row = dict(
        id="P1",
        title="Contrato",
        text="Consulta",
        answer="Texto",
        gaps=[],
        secop_lookups=[{"query": "TEST-42", "source_id": "source-1"}],
    )
    result = pool.import_admin_review(
        cid,
        "admin",
        1,
        {
            "requests": [row],
            "allowed_collection_ids": ["allowed"],
            "text": "Texto",
        },
    )
    assert result["requests"][0]["secop_lookups"] == row["secop_lookups"]
    revoked = True
    assert "secop_lookups" not in pool.get(cid)["requests"][0]
    revoked = False
    assert "secop_lookups" in pool.get(cid)["requests"][0]
    allowed.clear()
    assert "secop_lookups" not in pool.get(cid)["requests"][0]


def test_pool_pending_only_while_current_and_authorized(tmp_path):
    store = CaseStore(tmp_path)
    pool = PoolService(store, library=SimpleNamespace(scope_revoked=lambda *_: False))
    snapshot = {"allowed_collection_ids": [], "requests": [{"id": "P1"}]}
    progress = {
        "status": "running",
        "requests": [
            {"id": "P1", "secop_pending": ["A"]},
            {"id": "P2", "secop_pending": ["B"]},
        ],
    }
    pool._filter_secop("test", "preparing", snapshot, progress)
    assert progress["requests"] == [{"id": "P1", "secop_pending": ["A"]}, {"id": "P2"}]
    snapshot["scope_revoked"] = True
    pool._filter_secop("test", "preparing", snapshot, progress)
    assert progress["requests"] == [{"id": "P1"}, {"id": "P2"}]
