"""Pruebas con números ficticios, sin proveedores ni archivos de expedientes."""

from copy import deepcopy

import pytest
from test_claim_attribution import audit, inquiry
from test_claim_grounding import _numeric_review, record, verdict

from pqrs_claro.claim_attribution import _original_refs
from pqrs_claro.claim_grounding import _problem
from pqrs_claro.draft_claim_checks import paragraph_claim_checks
from pqrs_claro.numeric_guide import with_numeric_guide
from pqrs_claro.source_context import build_source_requests

FULL = "La Resolución Rectoral 412 de 2021 modifica la Resolución Rectoral 333 de 2020."
LIMIT = "Esa referencia no permite establecer si la Resolución 412 está vigente."
PAIR = "RR 412/2021 modifica la RR 333 de 2020."
QUESTION = "Explicar el registro del semestre 2020\u00ad02 para cursar el semestre 2021-01."
CAUTION = "El pasaje no explica la actuación que el inciso ubica en 2020-02."


def _limit(sid="T1"):
    return verdict(sid, ids=[], status="limitation")


def _long_case():
    req = inquiry(QUESTION)
    req["source_refs"][0].update(page=2, line_start=1, line_end=1)
    case = dict(
        id=req["case_id"], identification={"requests": [req]},
        pages=[dict(number=1, text="Otra referencia al semestre 2017-02.\n" * 400,
                    method="native", needs_review=False),
               dict(number=2, text=QUESTION, method="native", needs_review=False)],
    )
    return case


def test_same_rectory_resolution_and_unambiguous_short_reference():
    g = _numeric_review(FULL + " " + LIMIT, PAIR)
    assert g.statements[1]["resolution_references"] == {"412": "2021"}
    assert not g.validate()[1]
    assert not g.validate([verdict(), _limit("T2")])[1]
    assert g.validate([verdict()])[1]
    assert g.validate([verdict(status="contradicted"), _limit("T2")])[1]
    assert g.validate([verdict(), verdict("T2", status="limitation")])[1]
    assert not _numeric_review(PAIR, FULL).validate([verdict()])[1]


def test_numeric_guide_keeps_pairs_and_never_suggests_external_support_for_request():
    g = _numeric_review(FULL + " " + LIMIT, PAIR)
    context = dict(statement_review=g.prompt, draft={"paragraphs": [{"cited_chunk_ids": ["S1"]}]})
    entries = with_numeric_guide(context)["numeric_review"]["items"]
    assert [x["literal"] for x in entries[0]["values"]] == [
        "Resolución Rectoral 412 de 2021", "Resolución Rectoral 333 de 2020",
    ]
    assert entries[1]["values"] == [
        {"literal": "Resolución 412", "locations": [["L1", "S1", 1, 1]]},
    ]
    context["statement_review"] = audit(record(True, CAUTION), inquiry(QUESTION)).prompt
    assert with_numeric_guide(context) is context


def test_missing_or_incorrect_verdict_still_blocks_a_qualified_reference():
    g = _numeric_review(FULL + " " + LIMIT, PAIR)
    assert g.validate([verdict(), verdict("T2", status="uncertain")])[1]
    assert g.validate([verdict(), _limit("T2"), _limit("T2")])[1]
    assert g.validate([verdict(), verdict("T2", ids=["L2"])])[1]


@pytest.mark.parametrize("text,source", [
    (FULL, "RR 412/2020 y RR 333/2021."),
    (FULL, "La cifra es 412 en 2021 y la RR 333 de 2020."),
    (FULL, "RR 412/2021-03 y RR 333/2020."),
    (FULL, "Resolución Académica 412 de 2021 y RR 333 de 2020."),
    (FULL, "RR 412/2021. La otra resolución es la 333/2020."),
    ("Se pagaron 412 pesos.", PAIR),
    ("Se matricularon 412 personas.", PAIR),
    ("Se matricularon 412 personas.", "RR 412 de 2021."),
    ("Se inscribieron 87 personas.", "Ley 87 de 2023."),
    ("La Resolución 412 aparece en el listado.", PAIR),
    ("La Ley 412 define el trámite.", "El artículo 412 define el trámite."),
    ("Según el Oficio 0045-2024, se informó.", "El código 0045-2024 consta."),
    ("Según el Oficio 0045-2024, se informó.", "Oficio 0045-2024-2."),
    ("La Ley 12 regula el trámite.", "Oficio 12."),
    ("La Ley 12 de 2023.", "Ley 12 de 2022 y Ley 13 de 2023."),
    ("La Ley 12.", "Ley 12 de 2022 y Ley 12 de 2023."),
    ("La Resolución 412.", "RR 412 de 2020 y RR 412 de 2021."),
    ("La declaración dice «RR 412/2021».", FULL),
    (FULL + " " + LIMIT, PAIR + " También existe RR 412/2019."),
    (FULL + " " + LIMIT[:-1] + " y se entregó la copia.", PAIR),
])
def test_unrelated_or_ambiguous_numbers_and_unsupported_facts_stay_blocked(text, source):
    g = _numeric_review(text, source)
    votes = [verdict()] + [_limit(s["statement_id"]) for s in g.statements[1:]]
    assert g.validate(votes)[1]


def test_no_composite_reference_across_fragments_or_from_title():
    assert _problem("RR 412/2021.", [{"text": "RR 412"}, {"text": "En 2021."}])
    assert _problem("La Ley 12.", [{"text": "Artículo 12.", "locator": "«Ley 12»"}])
    assert not _problem("El Oficio 0045-2024.", [{"text": "Oficio 0045\u00ad2024."}])
    assert _problem("RR 412/2021. Se pagaron 412.", [{"text": PAIR}])
    assert _problem("La Ley 12 entregó 12.", [{"text": "Ley 12/2025."}])


def test_reference_is_local_to_one_paragraph_and_selected_evidence():
    g = _numeric_review(FULL, PAIR)
    g.passages["L2"] = dict(g.passages["L1"], text="En 2021 hubo 412 y 333 en 2020.")
    g.statements[0]["allowed_passage_ids"].append("L2")
    assert not g.validate([verdict()])[1]
    assert g.validate([verdict(ids=["L2"])])[1]
    row = record(True, FULL)
    s = row["available_supports"][0]
    s["quote"] = PAIR + "\r\nOtra línea."
    row["sufficiency"]["coverage"][0]["citations"][0]["quote"] = PAIR + "\r\n"
    row["paragraphs"].append(dict(row["paragraphs"][0], text=LIMIT))
    assert audit(row, inquiry()).validate([verdict(), _limit("T2")])[1]


@pytest.mark.parametrize("text", [
    CAUTION,
    "Ese fragmento no describe la consulta sobre la matrícula en 2020-02, "
    "de una estudiante para cursar el semestre 2021-01.",
    "Con las fuentes disponibles no es posible confirmar que el registro corresponda "
    "al período 2020-02 indicado en la solicitud.",
])
def test_request_period_only_qualifies_a_limitation(text):
    q = inquiry(QUESTION)
    row = record(True, text)
    g = audit(row, q)
    assert not g.validate()[1]
    assert not g.validate([_limit()])[1]
    _, issues = paragraph_claim_checks(text, row["available_supports"], request=q)
    assert not any(x["code"] == "period_grounded" for x in issues)
    if text == CAUTION:
        # Delimitar la fecha no resuelve una atribución histórica pendiente.
        assert any(x["code"] == "historical_attribution" for x in issues)
    assert g.prompt["statements"][0]["request_periods"]["page"] == 2
    assert g.validate([])[1]
    assert g.validate([verdict()])[1]
    assert g.validate([verdict(status="contradicted")])[1]
    assert g.validate([verdict(status="limitation")])[1]


@pytest.mark.parametrize("text", [
    "Se confirmó la matrícula en el semestre 2020-02.",
    "La solicitud certifica la matrícula en 2020-02.",
    "No se acreditó el pago de 2020-02.",
    CAUTION.replace("2020-02", "2021-02"),
    CAUTION.replace("2020-02", "2020-02-01"),
    CAUTION.replace("2020-02", "2020-02 por $400"),
    CAUTION.replace("2020-02", "«2020-02»"),
    CAUTION[:-1] + " y se pagó la cuota.",
    CAUTION[:-1] + ", pero se realizó la matrícula.",
    CAUTION[:-1] + " y hubo entrega.",
    CAUTION[:-1] + " y el funcionario autorizó la matrícula.",
    CAUTION + " La matrícula se registró en 2020-02.",
])
def test_question_cannot_prove_events_or_other_values(text):
    g = audit(record(True, text), inquiry(QUESTION))
    assert g.validate([_limit(s["statement_id"]) for s in g.statements])[1]


def test_long_request_bound_to_native_original_without_expanding_other_contracts():
    case = _long_case()
    q = build_source_requests(case)[0]
    assert not _original_refs(q)
    assert _original_refs(q, periods=True)
    assert not audit(record(True, CAUTION), q).validate([_limit()])[1]
    assert audit(record(True, CAUTION.replace("2020", "2017")), q).validate([_limit()])[1]
    for change in (dict(method="ocr"), dict(needs_review=True), dict(text="Texto distinto.")):
        changed = deepcopy(case)
        changed["pages"][1].update(change)
        assert not _original_refs(build_source_requests(changed)[0], periods=True)


@pytest.mark.parametrize("damage", ["text", "case", "point", "overlap", "unverified", "absent"])
def test_long_request_detects_stale_ambiguous_and_unverified_anchors(damage):
    q = build_source_requests(_long_case())[0]
    doc = q["context"]["document_context"]
    if damage == "text":
        q["source_refs"][0]["quote"] += " Más texto."
    elif damage == "case":
        q["case_id"] = "otro"
    elif damage == "point":
        q["context"]["target_request_id"] = "P2"
    elif damage == "overlap":
        doc["question_ranges"].append(dict(doc["question_ranges"][0], request_id="P2"))
    elif damage == "unverified":
        doc["unverified_request_reference_count"] = 1
    else:
        del q["context"]["period_scope_digest"]
    assert audit(record(True, CAUTION), q).validate([_limit()])[1]
