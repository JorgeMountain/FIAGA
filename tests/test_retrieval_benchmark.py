"""Rúbrica de recuperación sobre datos sintéticos, sin llamadas externas."""

from copy import deepcopy

import pytest
from test_source_ra import row

from scripts import check_retrieval_benchmark as bench
from scripts.make_retrieval_fixture import make_fixture
from scripts.retrieval_rubric import compare, latency, metrics, validate_split


def test_legacy_keeps_hit_equivalence_and_nonzero_exit_on_lost_passage(tmp_path):
    case = {
        "id": "X",
        "identification": {
            "requests": [
                {"id": "P1", "title": "Reglas", "description": "Reglas de matrícula"},
            ]
        },
    }
    checks = [
        {
            "request_id": "P1",
            "quote": "reglas  DE MATRÍCULA",
            "passage_hits": ["old"],
            "relation": "A",
            "citation_index": 2,
            "accepted_source_ids": ["1", "2"],
        }
    ]
    args = ["--output", str(tmp_path / "out.json")]
    for name, value in {
        "case": case,
        "scope": ["shared"],
        "reference": {"checks": checks},
        "chunks": [row(1), row(2)],
    }.items():
        path = tmp_path / f"{name}.json"
        bench.write(path, value)
        args.extend((f"--{name}", str(path)))
    bench.main(args)
    result = bench.read(tmp_path / "out.json")
    assert result["summary"]["previously_found"] == result["summary"]["now_found"] == 1
    assert result["checks"][0]["first_rank"] == 1
    assert len(result["checks"][0]["new_hits"]) == 2
    bench.write(tmp_path / "scope.json", [])
    with pytest.raises(SystemExit) as stop:
        bench.main(args)
    assert stop.value.code == 1
    assert bench.read(tmp_path / "out.json")["summary"]["lost"] == [
        {"request_id": "P1", "relation": "A", "citation_index": 2}
    ]


@pytest.mark.parametrize("key", ["project_ids", "contract_ids"])
def test_group_by_project_and_contract_before_opening_reserve(key):
    first = {
        "id": "D",
        "group": "exact",
        "project_ids": [],
        "contract_ids": [],
        "split": "development",
        key: ["ABC-123"],
    }
    with pytest.raises(ValueError, match="compartido"):
        validate_split([first, {**first, "split": "reserved", "id": "H", key: ["abc-123 "]}])


def test_shared_secop_request_and_review_grade_independently():
    event = {
        "status": "verified",
        "attempted": True,
        "attempts": 1,
        "operation_id": "abc",
        "duration_ms": 1020,
        "query": "texto excluido",
    }
    obs = bench._observation(
        {
            "secop_lookups": [event],
            "secop_useful": False,
            "first_local_ms": 300,
            "draft_ms": 5100,
            "second_search": {"status": "completed", "added_candidates": 4, "added_supports": 2},
            "round_review": {"gained_requirements": 1, "lost_evidence": 0, "extra_model_calls": 1},
            "review": {
                "requirements": 3,
                "resolved": 2,
                "citations": 3,
                "verified_citations": 2,
                "wrong_contracts": 1,
                "invented_citations": 0,
                "unsupported_contradictions": 0,
                "avoidable_pending": 1,
                "comment": "texto excluido",
            },
        }
    )
    assert "texto excluido" not in str(obs)
    r = {
        "id": "X",
        "request_id": "P1",
        "ranks": [1, 8, 0],
        "insufficient": False,
        "times_ms": [10, 18],
        "distractor_ranks": [3],
        "secop_required": True,
        "observation": obs,
    }
    empty = {**r, "ranks": [], "insufficient": True, "distractor_ranks": []}
    rows = [
        r,
        {**empty, "request_id": "P2", "observation": {"secop_lookups": [event]}},
        {**empty, "request_id": "P3", "observation": {"secop_lookups": [event]}},
        {**empty, "request_id": "P4", "observation": {"secop_lookups": []}},
    ]
    scored = metrics(rows)
    assert scored["secop"]["http_calls"] == 1
    assert scored["secop"]["mandatory_attempted"] == {"count": 3, "total": 4, "rate": 0.75}
    assert scored["secop"]["useful_among_graded"]["rate"] == 0
    assert scored["secop"]["operation_time"]["n"] == 1
    assert scored["recall_at_5"]["count"] == 1 and scored["recall_at_24"]["count"] == 2
    assert scored["fully_retrieved"]["total"] == 1
    assert scored["draft_quality"]["wrong_contracts"] == 1
    assert scored["draft_quality"]["requirements"]["total"] == 3
    assert scored["second_round"]["added_supports"] == 2
    assert scored["second_round"]["gained_requirements"] == 1
    assert latency(range(1, 21)) == {"n": 20, "median_ms": 10.5, "p95_ms": 19}
    assert scored["observed_flow"]["without_secop"]["draft_ms"] is None


def test_manifest_scores_unified_and_freezes_before_opening_holdout(tmp_path):
    root = tmp_path / "qa"
    make_fixture(root)
    manifest = bench.read(root / "manifest.json")
    dev, reserved = manifest["cases"][0], manifest["cases"][6]
    # La referencia reservada queda fuera del alcance durante desarrollo.
    reserved["split"] = "reserved"
    reserved["reference"] = "reserve.json"
    manifest["cases"] = [dev, reserved]
    bench.write(root / "manifest.json", manifest)
    baseline = root / "baseline.json"
    common = ["--manifest", str(root / "manifest.json")]
    for path in ("reserve.json", "corpus/corpus_master.sqlite", "scope.json"):
        with pytest.raises(ValueError, match="sobrescribiría"):
            bench.main([*common, "--output", str(root / path)])
    assert not (root / "reserve.json").exists()
    bench.main([*common, "--output", str(baseline), "--repeat", "2"])
    run = bench.read(baseline)
    assert run["network_calls"] == run["llm_calls"] == 0
    assert run["summary"]["cases"] == 1
    assert run["groups"]["exact"]["recall_at_24"]["count"] == 1
    assert run["groups"]["norms"]["recall_at_24"]["rate"] is None
    assert run["summary"]["secop"] is None and run["summary"]["draft_quality"] is None
    assert run["summary"]["retrieval"]["n"] == 2
    assert "quote" not in run["rows"][0]
    changed = deepcopy(run["rows"])
    changed[0]["ranks"] = [0]
    assert compare(changed, run)["lost_at_24"][0]["id"] == dev["id"]
    args = [*common, "--output", str(root / "variant.json")]
    bench.main([*args, "--baseline", str(baseline)])
    holdout = [*args, "--frozen", str(baseline), "--split", "reserved"]
    with pytest.raises(ValueError, match="congelados"):
        bench.main([*holdout, "--variant", "base"])
    bench.write(root / "reserve.json", bench.read(root / "S07-reference.json"))
    bench.main(holdout)
    tested = bench.read(root / "variant.json")
    assert tested["rows"][0]["id"] == "S07"
    with pytest.raises(ValueError, match="otra muestra"):
        bench.main([*holdout, "--baseline", str(baseline)])


def test_literal_reference_checks_exact_scope_and_pagination():
    check = {"quote": "matrícula", "accepted_source_ids": ["1", "2"], "page": 1}
    assert bench.hits(check, [row(3), row(1, page=2), row(2)]) == [(3, "2:1:1:1")]
    with pytest.raises(ValueError, match="pasaje"):
        bench.hits({**check, "quote": " "}, [row(1)])


def test_secop_distinguishes_detection_from_network_use():
    event = {
        "status": "queue_timeout",
        "attempted": False,
        "attempts": 0,
        "operation_id": "abc",
        "duration_ms": 9000,
    }
    row = {
        "id": "X",
        "ranks": [],
        "insufficient": True,
        "times_ms": [10],
        "distractor_ranks": [],
        "secop_required": False,
        "observation": bench._observation({"secop_lookups": [event]}),
    }
    scored = metrics([row])["secop"]
    assert scored["unnecessary"]["count"] == 1
    assert scored["unnecessary_attempted"]["count"] == scored["http_calls"] == 0
    with pytest.raises(ValueError, match="intentos"):
        bench._observation({"secop_lookups": [{**event, "attempts": 1}]})


def test_hybrid_measurement_requires_a_live_vector_index(tmp_path):
    root = tmp_path / "sample"
    make_fixture(root)
    assert bench._options("all") == dict(bench._options("hybrid"), use_vectors=False)
    assert bench._options("hybrid")["use_vectors"]
    with pytest.raises(ValueError, match="índice vectorial vigente"):
        bench.main(
            [
                "--manifest",
                str(root / "manifest.json"),
                "--variant",
                "hybrid",
                "--output",
                str(root / "out.json"),
            ]
        )
    assert not (root / "out.json").exists()
