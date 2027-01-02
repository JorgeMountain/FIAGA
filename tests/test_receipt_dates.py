"""La fecha de corte y el encabezado no acreditan cuándo se recibió la petición."""

from types import SimpleNamespace

import pytest

from pqrs_claro.draft_claim_checks import paragraph_claim_checks
from pqrs_claro.pool_integration import IntegratedAnswer, OpenAIPoolIntegration, apply_contributions
from pqrs_claro.receipt_dates import RECEIPT_REVIEW, needs_receipt_cutoff, receipt_conflict
from pqrs_claro.source_context import build_source_requests, request_for_assessment

RECEIVED = "2025-03-02"
FILED = "2025-03-01"


@pytest.mark.parametrize("claim", [
    "A la fecha de radicación, el 1 de marzo de 2025, seguía vigente.",
    "La petición se recibió el 01/03/2025.",
    "La solicitud fue radicada el 2025-03-01.",
    "Para la fecha de radicación de esta petición (01-03-2025).",
    "Fecha de recepción de la solicitud: 1 de marzo del 2025.",
    "La petición fue recibida el día 1 de marzo de 2025.",
    "Recepción: 01/03/2025.",
    "Se registró la recepción de su solicitud el día 01/03/2025.",
])
def test_wrong_date_remains_blocked_even_when_the_document_mentions_it(claim):
    _, issues = paragraph_claim_checks(
        claim, [{"quote": claim, "category": "case_evidence", "role": "fact"}],
        request={"recorded_receipt_date": RECEIVED}, paragraph_index=3,
    )
    assert any(i["code"] == "receipt_date_mismatch" and i["paragraph_index"] == 3 for i in issues)
    assert not receipt_conflict(claim, FILED)
    assert receipt_conflict(claim, None)


@pytest.mark.parametrize("claim", [
    "La solicitud se recibió el 2 de marzo de 2025.",
    "El escrito está fechado el 1 de marzo de 2025.",
    "La fecha de recepción del informe fue el 1 de marzo de 2025.",
    "El certificado vence el 1 de abril de 2025.",
    "La resolución fue radicada el 1 de marzo de 2025.",
    "El acta de recepción del 1 de marzo de 2025 se archivó.",
    "El proveedor informó su recepción el 1 de marzo de 2025.",
])
def test_keep_unrelated_dates_and_confirmed_receipt(claim):
    assert not receipt_conflict(claim, RECEIVED)


def test_receipt_is_not_inferred_from_creation_or_heading():
    case = dict(
        id="c", created_at="2025-03-04T15:00:00Z",
        identification=dict(document_date=FILED, requests=[
            dict(id="P1", description="¿Estaba vigente?", title="Vigencia", label="1",
                 source_refs=[]),
        ]),
    )
    request, = build_source_requests(case)
    assert request["reference_date"] == "2025-03-04"
    assert "recorded_receipt_date" not in request
    case["receipt"] = {"received_date": RECEIVED}
    request, = build_source_requests(case)
    assert request_for_assessment(request)["recorded_receipt_date"] == RECEIVED
    assert request["context"]["document_date"] == FILED
    corrected, = build_source_requests(case, reference_date="2025-03-03")
    assert corrected["recorded_receipt_date"] == "2025-03-03"


def test_contribution_cannot_close_a_control_by_confusing_issue_and_receipt_dates():
    row = dict(id="P1", text="¿Estaba vigente?", answer="Antecedente.", gaps=["Vigencia"])
    inputs = [dict(id="file", title="Acta", kind="attachment", text="Vigente todo el año.")]
    dates = []

    def integrate(request, context):
        dates.append(request["recorded_receipt_date"])
        return dict(answer="Vigente a la fecha de radicación, el 1 de marzo de 2025.",
                    gaps=[], citations=[dict(input_id="A1", gap_id="F1", quote=context[0]["text"])])

    engine = SimpleNamespace(integrate=integrate)
    apply_contributions(engine, row, inputs, received=RECEIVED)
    assert row["answer"] == "Antecedente." and not row.get("gap_resolutions")
    assert row["gaps"] == ["Vigencia", RECEIPT_REVIEW]
    apply_contributions(engine, row, inputs, received=FILED)
    assert dates == [RECEIVED, FILED]
    assert row["gaps"] == [RECEIPT_REVIEW]
    assert row["gap_resolutions"][0]["gap"] == "Vigencia"


@pytest.mark.parametrize("corrected", [True, False])
def test_integration_rechecks_omitted_cutoff_before_closing_gap(corrected):
    text = "Vigencia a la fecha de radicación de la solicitud"
    row = dict(id="P1", text=text, answer="", gaps=[text, "Copia firmada"])
    inputs = [dict(id="file", title="Acta", kind="attachment", text="Vigente durante 2025.")]
    attempts = []

    def call(request, context):
        attempts.append(request["receipt_cutoff"])
        answer = "El acta indica vigencia durante 2025."
        if corrected and "receipt_correction" in request:
            answer += " Fecha de recepción de la solicitud: 2025-03-02."
        return IntegratedAnswer(answer=answer, gaps=[], citations=[
            dict(input_id="A1", gap_id="F1", quote=context[0]["text"]),
        ])

    engine = object.__new__(OpenAIPoolIntegration)
    engine._call = call
    apply_contributions(engine, row, inputs, received=RECEIVED)
    assert attempts == [RECEIVED, RECEIVED]
    assert "Copia firmada" in row["gaps"]
    assert (text in row["gaps"]) is not corrected
    assert (RECEIPT_REVIEW in row["gaps"]) is not corrected
    assert len(row["gap_resolutions"]) == int(corrected)
    assert row["contribution_sources"][0]["quote"] == inputs[0]["text"]


def test_unrelated_dates_do_not_trigger_receipt_correction():
    assert not needs_receipt_cutoff("Fecha de recepción del informe técnico")
    assert not needs_receipt_cutoff("Fecha de radicación de la factura")
    assert needs_receipt_cutoff("Vigencia al momento de radicación, según el registro")
