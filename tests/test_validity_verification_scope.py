"""Comprobaciones humanas de vigencia reutilizadas al reabrir el expediente."""

from datetime import date

import pytest
from test_validity_coverage import _norm_chunk, _request, _rule_selection, _validity_missing

from pqrs_claro.evidence_contract import apply_evidence_contract, pending_registry
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.management import ManagementAction, ManagementStore
from pqrs_claro.request_requirements import SourceRequirementCheck
from pqrs_claro.source_assessment import OpenAISourceAssessor
from pqrs_claro.source_context import build_source_requests
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.source_validity import effective_case_reference_date
from pqrs_claro.source_verifications import SourceVerificationStore
from pqrs_claro.storage import CaseStore


def test_only_the_confirmed_periods_close_on_reopening(tmp_path):
    cases = CaseStore(tmp_path)
    library = SourceLibrary(tmp_path, PDFExtractor())
    management = ManagementStore(cases)
    admin = management.add_manager("Revisora")
    verifications = SourceVerificationStore(tmp_path, library, cases)
    source = library.add(
        "estatuto.txt", b"Articulo 29. Plazo de liquidacion: seis meses.",
        title="Estatuto de prueba", category="institutional_norm", origin="Prueba",
    )
    library.review(
        source["id"], reviewed_by="Revisora", review_note="Edición cotejada", validity="current",
        validity_from="2022-01-01", validity_until="2026-06-30",
    )
    case_id = cases.create("solicitud.pdf", b"%PDF-1.4\nprueba",
                           receipt={"received_date": "2026-05-15"})["id"]
    case = cases.update(
        case_id, status="confirmed",
        identification={"subject": "Liquidación", "document_date": None, "warnings": [],
                        "requests": [{"id": "P1", "label": "1", "title": "Liquidación",
                                      "description": "¿Qué plazo aplica en octubre de 2026?",
                                      "source_refs": []}]},
    )
    _, chunks = library.snapshot(case_id)
    passage = chunks[0]

    def checks():
        req = build_source_requests(
            case, reference_date=effective_case_reference_date(case, cases)
        )[0]
        selection = _rule_selection(passage["chunk_id"], passage["quote"]).model_copy(update={
            "requirement_checks": [
                SourceRequirementCheck(requirement_id=item["id"], status="supported",
                                       coverage_indexes=[0], missing_indexes=[],
                                       explanation="Respaldado por el artículo 29.")
                for item in req["request_requirements"]
            ],
        })
        finding = OpenAISourceAssessor._materialize(selection, req, [passage])
        return _validity_missing(apply_evidence_contract(
            req, finding, applications=verifications.active_applications(case_id)
        ))

    check, = checks()
    recorded = verifications.record_human(
        case_id, case["version"], source_id=source["id"], request_ids=["P1"],
        passage={key: passage[key] for key in ("chunk_id", "page", "line_start", "line_end",
                                               "quote")},
        fact="La norma aplica en octubre de 2026.", basis="Cotejo de octubre.",
        recorded_by="Revisora",
    )
    verifications.apply(
        case_id, recorded["id"], case["version"], request_ids=["P1"], check_key=check["check_key"],
        check_reason="validity", scope_key=check["scope_key"], basis="Para octubre de 2026",
        recorded_by="Revisora",
    )
    verifications = SourceVerificationStore(tmp_path, library, cases)
    assert checks() == []

    def correct_receipt(new_date):
        management.change(case_id, ManagementAction(
            revision=management.get(case_id)["revision"], actor_id=admin["id"], action="metadata",
            received_date=new_date, note="Recepción corregida",
        ))

    correct_receipt(date(2026, 6, 15))
    assert checks() == []  # Octubre sigue siendo el único período sin cobertura.
    for new_date in (date(2026, 9, 15), date(2020, 2, 10)):
        correct_receipt(new_date)
        reopened, = checks()
        assert reopened["check_key"] != check["check_key"]
        assert "octubre de 2026" in reopened["description"]
        assert new_date.isoformat() in reopened["description"]


@pytest.mark.parametrize("changed", [
    {"validity_from": "2020-01-01"},
    {"validity_until": "2026-06-15"},
    {"validity_from": None},
])
def test_period_check_key_covers_both_bounds(changed):
    req = _request(reference_date="2026-09-15")

    def check(source):
        finding = OpenAISourceAssessor._materialize(_rule_selection(), req, [source])
        return _validity_missing(finding)[0]["check_key"]

    assert check(_norm_chunk()) != check(_norm_chunk(**changed))


def test_legacy_scope_is_reused_only_if_it_specified_the_entire_problem():
    # These are the persisted keys produced by e14b55a for these exact inputs.
    no_date = _request()
    october = _request(
        reference_date="2026-05-15", description="¿Qué plazo aplica en octubre de 2026?"
    )
    for request, old_key, reusable in (
        (no_date, "check-695d9e4864ed9eec2edc50b1", True),
        (october, "check-1e8a991448fef23eef7ddb47", False),
    ):
        finding = OpenAISourceAssessor._materialize(_rule_selection(), request, [_norm_chunk()])
        current_key = _validity_missing(finding)[0]["check_key"]
        assert (current_key == old_key) is reusable


def test_registry_and_contract_identify_one_source_across_passages_and_catalog_summary():
    req, source = _request(reference_date="2026-09-15"), _norm_chunk()
    raw = {
        "kind": "norm", "reason_code": "validity", "catalog_check": "validity_period",
        "description": "Comprobar la vigencia aplicable.", "basis": "metadata_only",
        "linked_source_ids": [source["source_id"]],
    }
    finding = {"supports": [source], "missing": [raw]}
    single, = _validity_missing(apply_evidence_contract(req, finding))
    finding["supports"].append({**source, "page": 2, "chunk_id": "norm-1:2:1:3"})
    finding["candidate_documents"] = [{"source_id": source["source_id"], "title": "Resumen"}]
    multiple, = _validity_missing(apply_evidence_contract(req, finding))
    stored, = pending_registry(req, finding)
    assert multiple["check_key"] == stored["check_key"] == single["check_key"]
