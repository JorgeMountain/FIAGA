"""Reapertura y generación con propuestas congeladas, sin modelo ni recuperación."""

from copy import deepcopy

import pytest

from pqrs_claro.draft_engine import OpenAIDraftEngine, _pending
from pqrs_claro.evidence_contract import (
    apply_evidence_contract,
    normalize_item,
    normalize_pending,
    pending_registry,
    support_fallback,
)
from pqrs_claro.request_intent import DELIVERY_FALLBACK
from pqrs_claro.request_requirements import build_requirements


def gap(description, stage="evidence"):
    return dict(kind="fact", description=description, affected_claim="Extremo " + description,
                why_unresolved="Falta consultar el registro", stage=stage, basis="content_gap")


def fixture(text, gaps):
    req = dict(id="P", description=text)
    requirements = build_requirements(req)
    req["request_requirements"] = requirements
    reviews = [dict(requirement_id=r["id"], status="pending", missing_indexes=[i])
               for i, r in enumerate(requirements)]
    return req, dict(request_id="P", status="no_matches", supports=[], missing=deepcopy(gaps),
                     sufficiency=dict(request_requirements=requirements, requirement_checks=reviews,
                                      evaluated_gaps=deepcopy(gaps)))


def test_review_and_generation_keep_both_specific_checks_and_audit_generic():
    req, finding = fixture("¿Cuándo se abrió? ¿Quién lo decidió?",
                           [gap("Cotejar la fecha"), gap("Cotejar el responsable")])
    original = deepcopy(finding)
    old = normalize_item(req, support_fallback(req))
    engine = object.__new__(OpenAIDraftEngine)
    draft = engine.write(req, finding, engine.plan(req, finding))
    assert draft["status"] == "needs_evidence" and not draft["paragraphs"]
    assert draft["pending"] == pending_registry(req, finding)
    assert len(draft["pending"]) == 2
    assert all(c["blocks_approval"] for c in draft["pending"])
    audit = []
    reopened = normalize_pending(req, finding, [*draft["pending"], old], decisions=audit)
    assert reopened == draft["pending"] == normalize_pending(req, finding, reopened)
    assert audit == draft["pending_decisions"]
    assert audit[0]["original"] == old
    assert audit[0]["covering_check_keys"] == sorted(c["check_key"] for c in reopened)
    assert finding == original


@pytest.mark.parametrize("problem", [
    "incomplete", "stale", "unknown", "metadata", "error", "only_action", "resolved", "other",
])
def test_keep_search_for_uncovered_or_inconsistent_requirement(problem):
    req, finding = fixture("Indique el departamento; indique la fecha",
                           [gap("Consultar el área"), gap("Cotejar la fecha")])
    s = finding["sufficiency"]
    if problem == "incomplete":
        s["requirement_checks"].pop()
    elif problem == "stale":
        s["evaluated_gaps"][1]["description"] = "Otra fecha"
    elif problem == "unknown":
        s["requirement_checks"][1]["missing_indexes"] = [8]
    elif problem == "metadata":
        finding["missing"][1]["basis"] = s["evaluated_gaps"][1]["basis"] = "metadata_only"
    elif problem == "error":
        finding["search_audit"] = {"retrieval_error": "timeout"}
    elif problem == "only_action":
        finding["missing"][1]["stage"] = s["evaluated_gaps"][1]["stage"] = "fulfillment"
    elif problem == "resolved":
        item = normalize_item(req, finding["missing"][1])
        item["resolution"] = {"status": "resolved", "application_id": "v1"}
        finding["missing"][1] = item
    else:
        finding["request_id"] = "otra"
    assert normalize_item(req, support_fallback(req)) in _pending(req, finding, [])


def test_exact_fallback_only_never_removes_a_material_or_human_control():
    req, finding = fixture("Informe el saldo.", [gap("Confirmar el saldo")])
    generic = normalize_item(req, support_fallback(req))
    for override in ({"linked_source_ids": ["acuerdo"]}, {"description": "Localizar otro soporte"},
                     {"resolution": {"status": "open", "comment": "Verificar con nómina"}}):
        preserved = {**generic, **override}
        assert preserved in normalize_pending(req, finding, [preserved])


@pytest.mark.parametrize("text,action,reason", [
    ("Se solicita que se facilite al solicitante el acceso inmediato al programa de bienestar.",
     "Coordinar y facilitar al solicitante el acceso al servicio de bienestar.", "service_access"),
    ("Realice una auditoría de los sistemas para localizar y extraer la copia de respaldo.",
     "Realizar y documentar la auditoría de los sistemas.", "internal_inspection"),
])
def test_legacy_delivery_artifacts_versus_actual_open_action(text, action, reason):
    req, finding = fixture(text, [gap(action, "fulfillment")])
    specific = normalize_item(req, finding["missing"][0])
    verification = normalize_item(req, gap("Comprobar con el área si se reúnen las condiciones"))
    delivery = normalize_item(req, dict(
        kind="clarification", stage="fulfillment", reason_code="document_delivery",
        description=DELIVERY_FALLBACK,
    ))
    identity = normalize_item(req, dict(kind="clarification", stage="evidence",
        reason_code="source_identity", basis="content_gap",
        description="Precisar la identidad del archivo cuya copia se solicita. "
                    "La referencia no identifica un objeto documental único. "
                    "Esta duda no demuestra que el archivo falte."))
    finding["checks"] = [specific, verification, delivery, identity]
    initial = deepcopy(finding)
    current = apply_evidence_contract(req, finding)
    assert current["actions"] == [specific] and not specific["blocks_approval"]
    assert current["missing"] == [verification] and verification["blocks_approval"]
    assert current["request_intent"][reason+"_requested"]
    assert {d["original"]["check_key"] for d in current["gap_decisions"]} >= {
        delivery["check_key"], identity["check_key"]}
    assert normalize_pending(req, finding, finding["checks"]) == [specific, verification]
    assert finding == initial
    finding["checks"][-1]["resolution"] = {"status": "resolved", "application_id": "V"}
    finding["checks"][-2]["description"] = "Preparar la entrega solo con autorización"
    assert finding["checks"][-1] in pending_registry(req, finding)
    assert finding["checks"][-2] in normalize_pending(req, finding, [])


def test_unrelated_action_cannot_replace_service_or_cancel_explicit_copy():
    req, finding = fixture("Facilite el acceso al servicio y remita la copia del acta.",
                           [gap("Citar al comité.", "fulfillment")])
    codes = {c["reason_code"] for c in normalize_pending(req, finding, [])}
    assert {"service_access", "document_delivery"} <= codes


@pytest.mark.parametrize("text,other,reason", [
    ("Facilite el acceso a la consulta psicológica.",
     "Facilitar el acceso al programa de orientación vocacional.", "service_access"),
    ("Realice una auditoría de los gastos de extensión.",
     "Realizar una inspección de los baños.", "internal_inspection"),
    ("Realice una auditoría de los gastos de extensión.",
     "Realizar una auditoría de los gastos de docencia.", "internal_inspection"),
    ("Solicito una auditoría.", "Realizar una auditoría financiera.", "internal_inspection"),
])
def test_reuse_requires_the_same_specific_object(text, other, reason):
    req, finding = fixture(text, [gap(other, "fulfillment")])
    controls = normalize_pending(req, finding, [])
    assert len(controls) == 2 and controls[0]["description"] == other
    assert controls[1]["reason_code"] == reason


def test_conditional_copy_reopening_keeps_public_character_check_once():
    req, finding = fixture(
        "Informe si hay registros. En caso afirmativo, indicar el resultado y suministrar copia "
        "de las actas cuando sean de carácter público.",
        [gap("Confirmar qué registros existen y verificar cuáles tienen carácter público")],
    )
    previous = [normalize_item(req, finding["missing"][0]),
                normalize_item(req, support_fallback(req))]
    current = normalize_pending(req, finding, previous)
    assert current == normalize_pending(req, finding, current) == _pending(req, finding, [])
    evidence, action = current
    assert evidence == previous[0] and evidence["blocks_approval"]
    assert action["stage"] == "fulfillment" and not action["blocks_approval"]
    assert "solo si" in action["description"] and "carácter público" in action["description"]
    assert action["resolution"]["status"] == "open"
