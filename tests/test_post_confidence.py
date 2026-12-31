from copy import deepcopy
from types import SimpleNamespace

import pytest

from pqrs_claro.evidence_refinement import OPTIONS as ALL
from pqrs_claro.evidence_refinement import refine
from pqrs_claro.evidence_windows import expand_windows
from pqrs_claro.passage_confidence import assess_passages, diagnostic_eligible
from pqrs_claro.post_confidence import _compatible, _focus, _gap, supplement
from tests.test_evidence_windows import OPTIONS
from tests.test_evidence_windows import norm as norm

QUESTION = "¿Qué condiciones de movilidad aplican al estudiante para el reembolso de transporte?"


def test_public_gaps_find_adjacent_page_without_losing_anchor(request):
    retriever, raw = request.getfixturevalue("norm")
    full = expand_windows(retriever, QUESTION, [raw], limit=1, **OPTIONS)
    first, = assess_passages(retriever, full, **OPTIONS)
    history = dict(category="historical_attachment", chunk_id="other", source_id="other")
    original = [first, history]
    before = deepcopy(original)
    trace = {}
    out = supplement(retriever, QUESTION, (), original, 2, OPTIONS, lambda _: [], trace)
    assert before == original
    assert len(out) == 2 and out[0] == first
    assert out[1]["page"] == 2 and diagnostic_eligible(out[1])
    assert out[1]["retrieval_metadata"]["window_anchor"] == first["chunk_id"]
    assert trace["added"] == [dict(via="page", component=1, chunk_id=out[1]["chunk_id"])]


@pytest.mark.parametrize("guard", [
    {"needs_review": True}, {"category": "case_evidence"}, {"origin_case_id": "C"},
    {"review_status": "approved"}, {"category": "institutional_norm"},
    {"retrieval_metadata": {"review_only": True}}, {"case_id": "C"},
])
def test_post_confidence_protects_limit_and_controls(guard):
    row = {"category": "historical_attachment", **guard}
    tr = {}
    assert supplement(None, QUESTION, (), [row], 1, {}, None, tr) == [row]
    assert tr["reason"] == "protected_limit"


def test_personal_queries_do_not_trigger_supplement():
    trace = {}
    assert supplement(None, QUESTION + " RF780AB153830", (), [], 3, {}, None, trace) == []
    assert trace == dict(added=[], lookups=0, reason="private_reference")


def test_coverage_is_aggregated_and_program_heading_kept():
    first = "¿Cuánto dura la movilidad académica del estudiante de Economía?"
    second = "¿Quién administra Literatura y Teatro y cuánto dura?"
    rows = [dict(quote="Cuánto dura la movilidad."), dict(quote="Académica estudiante Economía.")]
    assert _gap((first,), rows) is None
    _, index, _, missing = _gap((first, second), rows)
    assert index == 2
    assert _focus(second, "Compare los doctorados de 2023.", missing) == (
        "doctorado en Literatura y Teatro 2023"
    )


def test_search_rechecks_scope_and_document_before_delivery(request):
    retriever, raw = request.getfixturevalue("norm")
    trace, calls = {}, []

    def lookup(focus):
        calls.append(focus)
        return [dict(raw, sha256="0" * 64), raw]

    rows = supplement(retriever, QUESTION, (), [], 2, OPTIONS, lookup, trace)
    assert len(calls) == trace["lookups"] == len(rows) == 1
    assert rows[0]["sha256"] == raw["sha256"] and diagnostic_eligible(rows[0])
    assert trace["added"][0]["via"] == "search"


def test_instrument_and_period_cannot_be_swapped():
    assert not _compatible("Acuerdo Superior 357", {"title": "Acuerdo Superior 315"})
    assert not _compatible("Acuerdo Académico 357", {"title": "Acuerdo Superior 357"})
    assert not _compatible("Inscripción 2031-2", {"title": "Instructivo 2031-1"})
    assert _compatible("Acuerdo Superior 357", {"title": "Acuerdo Superior 357"})


def test_post_confidence_only_in_explicit_public_mode():
    session = SimpleNamespace(evidence_options=ALL, diagnostics={}, input_sha=None,
                              retriever=None, scope=("local", ("allowed",)))
    req = dict(description="Movilidad", id="p")
    for flag in [False, "true", 1, True]:
        req["public_norm_only"] = flag
        assert refine(session, req, req["description"], [], 1, None) == []
        assert ("post_confidence" in session.diagnostics["evidence_refinement"]["p"]) == (
            flag is True
        )
