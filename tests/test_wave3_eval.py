"""Pruebas del comparador entre generaciones de FIAGA."""

from copy import deepcopy

import pytest

from scripts import wave3_eval as ev


def _packet():
    return ev.Packet(
        "piloto",
        {"id": "R01", "sha256": "input"},
        ["catalog"],
        {
            "checks": [
                {
                    "request_id": "P33",
                    "requirement_id": "ref",
                    "accepted_source_ids": ["x"],
                    "quote": "valor solicitado",
                }
            ]
        },
        [{"id": "P33", "description": "explicación institucional " * 12}],
    )


def _hit(**updates):
    return {
        "collection_id": "catalog",
        "sha256": "original",
        "source_id": "x",
        "chunk_id": "section",
        "quote": "Valor solicitado",
        **updates,
    }


def _row(items):
    p = _packet()
    return dict(**ev._score(p, p.requests[0], items), elapsed=13, vec_ms=2)


def _result(rows):
    return dict(protocol=ev.PROTOCOL, vector={"model": "a", "generation": "previous"}, rows=rows)


def test_echoes_do_not_replace_source_or_promote_next_hit():
    echo = _hit(quote="valor solicitado " + _packet().requests[0]["description"])
    row = _row([echo, _hit(filename="RepartoResponsabilidades.xlsx"), _hit()])
    assert row["ranks"] == [3]
    assert row["raw"] == [1]
    assert row["echoes"] == 2


@pytest.mark.parametrize(
    "invalid",
    [
        {"case_id": "private"},
        {"origin_case_id": "leak"},
        {"sha256": "input"},
        {"collection_id": "unknown"},
    ],
)
def test_out_of_scope_is_a_hard_failure(invalid):
    with pytest.raises(ValueError, match="ámbito"):
        _row([_hit(**invalid)])


def test_comparison_requires_same_sample_and_tracks_each_cutoff():
    prev = _result([_row([_hit()])])
    curr = _result([_row([_hit(source_id="irrelevant")] * 10 + [_hit()])])
    curr["vector"]["generation"] = "next"
    changes = ev.compare(prev, curr)["piloto"]
    assert len(changes["lost"]["10"]) == 1
    assert changes["lost"]["24"] == []
    assert ev.summarize(curr["rows"])["complete"] == {"5": 0, "10": 0, "24": 1}
    for target, field in [("vector", "model"), ("row", "signature")]:
        broken = deepcopy(curr)
        (broken["vector"] if target == "vector" else broken["rows"][0])[field] = "different"
        with pytest.raises(ValueError):
            ev.compare(prev, broken)


def test_duplicate_question_is_rejected():
    with pytest.raises(ValueError):
        ev.summarize([_row([]), _row([])])


def test_scope_and_references_protected_for_whole_serial_run():
    row = _row([_hit()])
    packet = _packet()
    assert ev._sample_keys([packet]) == ev._keys([row])
    packet.scope.append("other")
    assert ev._sample_keys([packet]) != ev._keys([row])


def test_load_compares_same_questions_and_flags_unstable_rank(monkeypatch):
    from contextlib import nullcontext

    sample = _packet()
    record = _row([_hit()])
    monkeypatch.setattr(ev.Packet, "open", lambda self, corpus: nullcontext(None))
    monkeypatch.setattr(ev, "_one", lambda *args: _row([]))
    report = ev._burst(ev._tasks([sample]), None, [record])
    assert report["identical_lists"] == 0
    assert report["identical_ranks"] == 0
    assert report["times"]["n"] == 1
