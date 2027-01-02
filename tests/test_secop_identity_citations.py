"""El ID procede de la misma ficha y no convierte un pendiente en un hecho resuelto."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_contrast_records import A, B, _extensions, _partial, _receipt

from pqrs_claro.claim_grounding import _passages
from pqrs_claro.draft_service import DraftService, _GuardedEngine
from pqrs_claro.evidence_partial import evidence_partial
from pqrs_claro.secop_citations import cite_receipt_ids
from pqrs_claro.secop_preparation import AutomaticSecop
from pqrs_claro.source_library import SourceLibrary


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    view, finding = _extensions()
    request = view["request_snapshot"]
    library = SourceLibrary(tmp_path_factory.mktemp("secop"), None)

    def search(query, *, limit):
        return [dict(
            external_id=A, title="Ficha de prueba", provider_label="SECOP II (datos.gov.co)",
            url="https://example.org/consulta", queried_at="2025-01-01",
            evidence_text=_receipt(A), fields={"end_at": "2025-09-30"},
        )]

    secop = AutomaticSecop(library, SimpleNamespace(search=search), "test", [request])
    try:
        source, = secop.enrich(request, [])
        sid, cid = source["source_id"], source["chunk_id"]
        finding["supports"][0] = dict(source, role="fact")
        for gap in (view["pending"][0], finding["checks"][0]):
            gap["linked_source_ids"][0] = sid
            gap["linked_chunk_ids"][0] = cid
        first = finding["sufficiency"]["coverage"][0]["citations"][0]
        first.update(chunk_id=cid, quote=source["quote"].splitlines()[-1])
        finding["citation_locations"][0].update(
            source_id=sid, chunk_id=cid, passage_line_start=4,
        )
        del finding["secop_lookups"]
        preview = secop.preview(request, finding)
        annotated = secop.annotate(request, finding)
        return view, preview, annotated, {A: secop.staged[0]}
    finally:
        secop.close()


def test_identity_is_separate_from_dates_and_never_certifies_extension(prepared):
    view, previous, result, items = prepared
    request = view["request_snapshot"]
    assert not evidence_partial(request, previous, view["pending"])
    source = result["supports"][0]
    cid = source["chunk_id"]
    locations = result["citation_locations"]
    assert locations[:-1] == previous["citation_locations"]
    assert locations[-1] == dict(locations[0], passage_line_start=1, passage_line_end=1,
                                 citation_index=2, selection="secop_identity")
    aspect, = result["sufficiency"]["coverage"]
    original, = previous["sufficiency"]["coverage"]
    assert aspect["citations"][:-1] == original["citations"]
    assert result["sufficiency"] == dict(previous["sufficiency"], coverage=[
        dict(original, citations=aspect["citations"]),
    ])
    assert result["missing"] == previous["missing"]
    assert cite_receipt_ids(request, result, items, [A]) == result
    assert [p["text"] for _, p in _passages(result, {cid: source})] == [
        "Fecha de terminación: 2025-09-30", f"ID del contrato SECOP II: {A}\n",
    ]
    answer, text = _partial(view, result)
    assert "53 días" in text and "2025-09-30" in text
    reviewed = DraftService._reviewed_finding(result, view)
    checked = _GuardedEngine(None, None).check_partial(None, "test", request, reviewed, answer)
    assert checked["checks"]["local_checks"][0]["passed"]


@pytest.mark.parametrize("basis", ["contradiction", "content_gap"])
def test_identity_preserves_open_uncertainties_and_replays_coverage(prepared, basis):
    from scripts.latency_evidence import _coverage

    view, finding, _, items = deepcopy(prepared)
    request = view["request_snapshot"]
    finding["summary"] = "Se debe confirmar el plazo."
    summary = finding["sufficiency"]
    aspect, = summary["coverage"]
    aspect.update(aspect="Fecha final", explanation="Fecha registrada en la ficha.",
                  application=dict(status="unresolved", uncertainty_indexes=[0],
                                   explanation="Plazo pendiente de cotejo."))
    passages = [
        dict(citation, role=source["role"], source_id=source["source_id"])
        for citation, source in zip(aspect["citations"], finding["supports"], strict=True)
    ]
    summary.update(coverage_complete=False, evaluated_gaps=[], uncertainties=[dict(
        requirement_ids=["R1"], coverage_indexes=[0], basis=basis, affected_claim="Plazo",
        why_unresolved="Requiere cotejo.", required_check="Verificar el plazo.",
        passages=passages,
    )])
    check, = summary["requirement_checks"]
    check.update(status="pending", uncertainty_indexes=[0], missing_indexes=[],
                 explanation="El plazo sigue pendiente.")
    before = deepcopy(finding)
    assert _coverage(request, finding, finding)
    result = cite_receipt_ids(request, finding, items, [A])
    assert finding == before
    assert _coverage(request, result, result)
    control, = result["sufficiency"]["uncertainties"]
    assert control["passages"] == [*passages, dict(passages[0],
                                                 quote=f"ID del contrato SECOP II: {A}\n")]
    assert result["missing"] == finding["missing"] and result["checks"] == finding["checks"]
    assert result["sufficiency"]["requirement_checks"] == [check]
    assert cite_receipt_ids(request, result, items, [A]) == result
    passages.pop()
    assert not _coverage(request, finding, finding)
    assert cite_receipt_ids(request, finding, items, [A]) is finding


@pytest.mark.parametrize("change", [
    "other_case", "wrong_request", "bad_quote", "stale_receipt", "wrong_id", "changed_id",
    "wrong_version", "hash", "duplicate_location", "bad_location", "no_log", "ambiguous",
    "incomplete", "review", "other_document", "manual", "invalid", "seen_elsewhere", "other_claim",
])
def test_unverified_or_mismatched_identity_does_not_add_a_citation(prepared, change):
    view, f, _, items = deepcopy(prepared)
    request = view["request_snapshot"]
    source = f["supports"][0]
    log, = f["secop_lookups"]
    direct = [A]
    if change == "other_case":
        request["case_id"] = "otra"
    elif change == "wrong_request":
        request["id"] = "P2"
    elif change == "bad_quote":
        f["sufficiency"]["coverage"][0]["citations"][0]["quote"] = "Otra fecha"
    elif change == "stale_receipt":
        source["is_latest"] = False
    elif change == "wrong_id":
        direct = [B]
    elif change == "other_claim":
        f["sufficiency"]["coverage"][0]["claim"] = f"Terminación del contrato {B}"
    elif change == "changed_id":
        source["quote"] = source["quote"].replace(A, B)
    elif change == "wrong_version":
        log["version"] += 1
    elif change == "hash":
        items[A] = replace(items[A], data=b"cambio")
    elif change == "duplicate_location":
        f["citation_locations"].append(f["citation_locations"][0])
    elif change == "bad_location":
        f["citation_locations"][0]["page"] += 1
    elif change == "no_log":
        f["secop_lookups"] = []
    elif change == "ambiguous":
        log["status"] = "ambiguous"
    elif change == "incomplete":
        log["incomplete"] = True
    elif change == "review":
        source["needs_review"] = True
    elif change == "other_document":
        source["document_id"] = "otro"
    elif change == "manual":
        source["origin_selection"] = "candidate"
    elif change == "invalid":
        f["analysis_diagnostic"] = {}
    elif change == "seen_elsewhere":
        items[A].pages.append(dict(items[A].pages[0], number=2, text=_receipt(B)))
    assert cite_receipt_ids(request, f, items, direct) is f
