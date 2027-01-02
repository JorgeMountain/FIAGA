"""Cautela de lectura, referencia documental y fecha consultada, sin proveedor."""

import pytest
from test_claim_attribution import audit, inquiry
from test_claim_grounding import _numeric_review, record, verdict

from pqrs_claro.draft_claim_checks import paragraph_claim_checks

HEAD = "En los fragmentos citados no se formula una determinación sobre ese supuesto."
CONTINUATION = "Tampoco se describe allí un trámite ni se identifica quién lo dirigiría."
RESOLUTION = "La Resolución Rectoral 64 de 2022 contiene las pautas del procedimiento."
QUESTION = "Explicar los requisitos del semestre 2021\u00ad01."


def limitation(sid="T1"):
    return verdict(sid, [], "limitation")


@pytest.mark.parametrize("text", [
    "Los pasajes no informan si se remitió el certificado en formato digital y legible.",
    "Sin embargo, el pasaje no identifica el informe ni informa el resultado del cotejo.",
    "Respecto de la actuación solicitada, la fuente no identifica al funcionario competente.",
    "El fragmento no se pronuncia sobre el respaldo de la actuación.",
    HEAD,
])
def test_reporting_an_evidence_gap_needs_a_semantic_verdict_and_no_claimed_lines(text):
    g = audit(record(True, text), inquiry())
    assert not g.validate([limitation()])[1]
    for votes in ([], [limitation(), limitation()], [verdict(status="limitation")],
                  [verdict(ids=[], status="unsupported")], [verdict(ids=[], status="uncertain")],
                  [verdict(ids=[], status="contradicted")]):
        assert g.validate(votes)[1]


@pytest.mark.parametrize("first,second", [
    (HEAD, CONTINUATION),
    ("Los fragmentos no informan si se eliminaron datos del centro, del servicio o del comité;",
     "tampoco identifican el mecanismo ni indican si este contó con aprobación del comité."),
])
def test_anaphora_cannot_borrow_a_different_paragraph_or_unsupported_head(first, second):
    g = audit(record(True, f"{first} {second}"), inquiry())
    votes = [limitation(), limitation("T2")]
    assert not g.validate(votes)[1]
    _, problems = g.validate([verdict(status="unsupported"), limitation("T2")])
    assert len(problems) == 2
    assert audit(record(True, second), inquiry()).validate([limitation()])[1]
    row = record(True, first)
    row["paragraphs"].append(dict(row["paragraphs"][0], text=second))
    assert audit(row, inquiry()).validate(votes)[1]


@pytest.mark.parametrize("text", [
    "La entidad no informa si se pagó la cuota.",
    "El pasaje no identifica la solicitud, se entregó la copia.",
    "El pasaje no identifica la solicitud ni se pagó la cuota.",
    "Los fragmentos no informan si fue pagada y certifican la entrega.",
    "Los fragmentos no informan si fue pagada y confirmamos la ejecución.",
    "Los fragmentos no informan si se aprobó y después se entregó la copia.",
    "Los pasajes no identifican la condición porque el contrato terminó.",
    "La fuente no identifica al solicitante dado que el expediente fue destruido.",
    "La fuente no identifica el trámite ni la comisión pagó.",
    "El texto no informa la fecha debido a que la oficina canceló el trámite.",
    "El fragmento no informa sobre el plazo de 80 días.",
    "El fragmento no informa si se pagó, aunque ya se efectuó el giro.",
    "El fragmento no identifica «la autorización».",
    "En la fuente no se indica la fecha. El pago fue aprobado.",
    "No existe ningún contrato en el archivo.",
])
def test_a_new_fact_or_a_general_negation_is_not_a_documentary_limitation(text):
    g = audit(record(True, text), inquiry())
    assert g.validate([limitation(item["statement_id"]) for item in g.statements])[1]


@pytest.mark.parametrize("scope", [
    "continúa vigente, fue modificada o derogada, conserva vigencia parcial, "
    "ni precisa su incidencia actual respecto de los contratos temporales.",
    "está vigente.",
])
def test_explicit_act_and_year_in_a_question_need_one_exact_pair(scope):
    text = f"La fuente no informa si RR 64/2022 {scope}"
    g = _numeric_review(text, RESOLUTION)
    assert not g.validate([limitation()])[1]
    assert g.validate([verdict(ids=[], status="contradicted")])[1]
    assert g.validate([verdict(status="limitation")])[1]
    for source in ("RR 64/2023. RR 61/2022.", "La cifra 64 se registró en 2022."):
        assert _numeric_review(text, source).validate([limitation()])[1]


@pytest.mark.parametrize("tail", [
    "está vigente y se confirmó la entrega.",
    "continúa vigente, se pagó el contrato.",
    "está vigente desde 2022.",
    "está vigente, ni precisa su alcance respecto de los contratos porque la norma fue derogada.",
    "está vigente, ni precisa su alcance y certifica la entrega.",
])
def test_a_document_reference_is_not_proof_of_a_status_or_other_fact(tail):
    g = _numeric_review(f"La fuente no indica si RR 64/2022 {tail}", RESOLUTION)
    assert g.validate([limitation(item["statement_id"]) for item in g.statements])[1]


@pytest.mark.parametrize("text", [
    "Ese pasaje no informa si se usó el trámite del período consultado, 2021/01, ni por qué.",
    "Esta regla no acredita si la autoridad definió el plan del semestre consultado, 2021-01.",
    "El texto no explica las razones de la decisión consultada para el semestre 2021-01.",
])
def test_equivalent_separator_only_for_the_verified_period_of_the_request(text):
    req = inquiry(QUESTION)
    row = record(True, text)
    g = audit(row, req)
    assert g.statements[0]["request_periods"]["page"] == 2
    assert not g.validate([limitation()])[1]
    assert g.validate([verdict()])[1]
    assert g.validate([verdict(ids=[], status="unsupported")])[1]
    _, issues = paragraph_claim_checks(text, row["available_supports"], request=req)
    assert not any(x["code"] == "period_grounded" for x in issues)
    assert audit(row, inquiry(QUESTION.replace("01", "02"))).validate([limitation()])[1]
    req["source_refs"][0]["quote"] = "Semestre 2021-01."
    assert audit(row, req).validate([limitation()])[1]


@pytest.mark.parametrize("connector", ["dado que", "puesto que", "porque", "debido a que"])
def test_a_queried_period_does_not_excuse_an_external_cause(connector):
    text = (f"Esta regla no acredita el trámite {connector} la oficina canceló "
            "el semestre consultado, 2021-01.")
    review = audit(record(True, text), inquiry(QUESTION))
    assert not review.statements[0].get("request_periods")
    assert review.validate([limitation()])[1]


def test_limitation_keeps_nominal_objects_and_unambiguous_act_in_same_paragraph():
    text = "El pasaje no identifica el trámite pendiente ni la fecha límite."
    assert not audit(record(True, text), inquiry()).validate([limitation()])[1]
    question = "Esa referencia no permite establecer si la Resolución 64 aún está vigente."
    review = _numeric_review(RESOLUTION + " " + question, RESOLUTION)
    assert not review.validate([verdict(), limitation("T2")])[1]
