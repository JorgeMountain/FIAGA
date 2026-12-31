"""Regresiones de pendientes de cotejo. No se consulta ningún servicio."""

from copy import deepcopy

import pytest

from pqrs_claro.evidence_contract import (
    apply_evidence_contract,
    catalog_audit,
    normalize_item,
    normalize_pending,
    pending_registry,
)
from pqrs_claro.review_pairs import preserve_review_pairs
from pqrs_claro.verification_policy import application_matches_check


def request(description):
    return {"id": "Q", "case_id": "C", "description": description}


def finding():
    return {"request_id": "Q", "status": "needs_evidence", "supports": [], "missing": []}


def paired(description="Solicito copia del Acta 42 de 2020 y sus anexos."):
    req = request(description)
    doc = dict(source_id="S", document_id="D", version=1, sha256="a"*64, category="case_evidence")
    row = dict(**doc, case_id="C", method="native", is_latest=True, needs_review=False,
               line_start=1, line_end=1)
    offer = dict(**row, page=1, chunk_id="S:1:1:1", quote=(
        "Ponemos a su disposición copia del Acta 42 de 2020 con los documentos soporte."))
    paper = dict(**row, page=4, chunk_id="S:4:1:1", quote=(
        "Los anexos del Acta 42 de 2020 están en el archivo físico y debe efectuar el pago "
        "de las copias."))
    assessment = {**finding(), "supports": [offer],
                  "candidate_documents": [{**doc, "chunks": [offer]}]}
    return req, preserve_review_pairs(req, assessment, [[offer, paper]])


def test_contrasting_access_is_open_evidence_not_a_second_delivery():
    req, src = paired()
    original = deepcopy(src)
    result = apply_evidence_contract(req, src)
    assert src == original and result["supports"] == src["supports"]
    assert [p["reason_code"] for p in result["actions"]] == ["document_delivery"]
    task, = result["missing"]
    assert task["requires_human_review"] and task["blocks_approval"]
    assert task["resolution"] == {"status": "open"}
    assert task["linked_chunk_ids"] == ["S:1:1:1", "S:4:1:1"]
    assert task["source_versions"][0]["sha256"] == "a"*64
    assert [p["page"] for p in task["review_pair"]] == [1, 4]
    assert "pago" in task["description"] and "comparecencia" in task["description"]
    assert normalize_pending(req, result, result["checks"]) == result["checks"]
    assert apply_evidence_contract(req, result)["checks"] == result["checks"]


def declared_application(task):
    rec = dict(id="V", case_id="C", source_id="S", document_id="D", version=1,
               source_sha256="a"*64, recorded_by="equipo", recorded_at="2026-01-01",
               fact="Cotejado", basis="Observación", passage={"quote": "Pasaje"},
               kind="antecedent_declared", recording_method="model_extraction")
    return dict(id="A", case_id="C", verification_id="V", record=rec, request_ids=["Q"],
                check_key=task["check_key"], scope_key=task["scope_key"],
                check_reason=task["reason_code"])


def test_contrast_requires_human_review_even_with_matching_antecedent():
    req, src = paired()
    task, = apply_evidence_contract(req, src)["missing"]
    app = declared_application(task)
    assert not application_matches_check(app, task, "Q")
    app["record"].update(kind="human_review", recording_method="human_form")
    assert application_matches_check(app, task, "Q")
    result = apply_evidence_contract(req, src, applications=[app])
    assert not result["missing"]
    assert task["check_key"] not in {x["check_key"] for x in normalize_pending(req, result, [task])}
    assert result["actions"]


def test_inspection_is_not_a_request_for_access_to_an_attachment():
    req, src = paired("Realice una auditoría de los anexos del Acta 42 de 2020.")
    assert src.get("review_pairs")
    assert not any(p.get("review_pair") or p["reason_code"] == "document_delivery"
                   for p in pending_registry(req, src))


def test_prior_specific_contradiction_retained_once():
    req, src = paired()
    task = normalize_item(req, dict(
        kind="fact", stage="evidence", basis="contradiction", reason_code="fact_confirmation",
        linked_chunk_ids=["S:4:1:1", "S:1:1:1"], linked_source_ids=["S"],
        description="Conciliar la puesta a disposición con la exigencia de pagar las copias.",
        affected_claim="Acceso a los anexos.", why_unresolved="Falta cotejo.",
    ), src["supports"])
    src["checks"] = [task]
    assert apply_evidence_contract(req, src)["missing"] == [task]
    assert_prior_requires_human(req, src, task)


def assert_prior_requires_human(req, src, task):
    assert not task.get("requires_human_review")
    app = declared_application(task)
    assert not application_matches_check(app, task, "Q")
    result = apply_evidence_contract(req, src, applications=[app])
    assert result["missing"] == [task]
    assert [p for p in normalize_pending(req, result, [task]) if p["blocks_approval"]] == [task]
    app["record"].update(kind="human_review", recording_method="human_form")
    verified = apply_evidence_contract(req, result, applications=[app])
    assert not verified["missing"] and verified["actions"]
    assert not any(p["blocks_approval"] for p in normalize_pending(req, verified, [task]))


def test_existing_access_check_requires_human_without_rekeying_an_unrelated_fact():
    req, src = paired("Facilite el acceso inmediato al programa de salud mental.")
    raw = dict(kind="fact", stage="evidence", basis="content_gap", reason_code="applicability",
               description="Verificar la disponibilidad y el canal de atención psicológica.",
               linked_source_ids=["S"])
    task = normalize_item(req, raw, src["supports"])
    src["checks"] = [task]
    assert_prior_requires_human(req, src, task)
    unrelated = normalize_item(req, {**raw, "description": "Disponibilidad del acta en el canal "
                                     "institucional."}, src["supports"])
    assert application_matches_check(declared_application(unrelated), unrelated, "Q")


def test_service_availability_does_not_replace_urgent_action_or_human_assessment():
    req = request("Facilite el acceso inmediato al programa de salud mental.")
    prior = normalize_item(req, dict(kind="fact", stage="evidence", basis="content_gap",
                                     description="Valoración humana del riesgo actual."))
    result = apply_evidence_contract(req, {**finding(), "checks": [prior]})
    assert [p["reason_code"] for p in result["actions"]] == ["service_access"]
    assert not result["actions"][0]["blocks_approval"]
    original, availability = result["missing"]
    assert prior == original
    assert availability["blocks_approval"] and availability["requires_human_review"]
    assert "canal" in availability["description"]
    assert "disponibilidad" in availability["description"]
    assert result["checks"] == pending_registry(req, result)
    covered = normalize_item(req, dict(
        kind="fact", stage="evidence", basis="content_gap", reason_code="applicability",
        description="Confirmar la disponibilidad del servicio de salud y el canal de atención.",
    ))
    result = apply_evidence_contract(req, {**finding(), "checks": [covered]})
    assert result["missing"] == [covered]
    unrelated = normalize_item(req, dict(
        kind="fact", stage="evidence", basis="content_gap", reason_code="applicability",
        description="Comprobar la disponibilidad del canal para el envío de documentos.",
    ))
    result = apply_evidence_contract(req, {**finding(), "checks": [unrelated]})
    assert result["missing"] == [unrelated, availability]


@pytest.mark.parametrize("description", [
    "Remita copia del plan de atención urgente.",
    "¿Hay disponibilidad de consulta médica?",
    "Solicito acceso al programa de salud mental.",
])
def test_other_requests_do_not_create_urgent_channel_requirement(description):
    assert not any(p.get("requires_human_review")
                   for p in pending_registry(request(description), finding()))


def test_empty_catalog_cannot_establish_absence():
    req = request("Remita copia del Acta 52.")
    src = {**finding(), "missing": [{"kind": "document", "description": "Localizar el acta 52."}]}
    scoped = catalog_audit(req, src, [])
    audit = scoped["search_audit"]
    assert audit["catalog_count"] == 0 and not audit["catalog_complete"]
    assert not audit["negative_sufficient_references"]
    assert apply_evidence_contract(scoped, src)["missing"][0]["reason_code"] == "search_incomplete"


@pytest.mark.parametrize("fault", [
    {"catalog_count": 0}, {"content_search_complete": False}, {"full_catalog_text_search": False},
    {"access_limited": True}, {"retrieval_error": "fallo"}, {"unread_source_ids": ["abc"]},
])
def test_reopening_preserves_task_without_unsubstantiated_absence(fault):
    req = request("Remita el Acta 52.")
    audit = dict(catalog_count=1, negative_sufficient_references=["acta 52"], catalog_complete=True)
    raw = dict(kind="document", description="Localizar el Acta 52.", basis="content_gap")
    old = normalize_item(req, raw, search_audit=audit)
    assert old["state"] == "document_missing"
    src = {**finding(), "checks": [old], "search_audit": {**audit, **fault}}
    current = normalize_pending(req, src, [old])
    assert old["state"] == "document_missing"
    search, delivery = current
    assert search == {**old, "state": "confirmation_pending"}
    assert delivery["reason_code"] == "document_delivery" and not delivery["blocks_approval"]
    remade = apply_evidence_contract(req, src)
    assert remade["missing"][0]["reason_code"] == "search_incomplete"
    assert normalize_pending(req, remade, [old]) == remade["checks"]


def test_reference_of_original_does_not_disprove_subsequent_acts():
    audit = dict(catalog_count=2, negative_sufficient_references=["acta 52"], catalog_complete=True)
    raw = dict(kind="document", description="Buscar disposiciones posteriores al Acta 52.")
    item = normalize_item(request("Entregue los actos modificatorios."), raw, search_audit=audit)
    assert item["state"] == "confirmation_pending" and item["reason_code"] == "search_incomplete"
