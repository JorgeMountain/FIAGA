"""La moneda de un acumulado requiere todos los ID e importes del mismo párrafo."""

from copy import deepcopy

import pytest
from test_claim_attribution import inquiry
from test_claim_grounding import verdict
from test_contrast_records import A, B, _example, _receipt

from pqrs_claro.claim_grounding import grounding
from pqrs_claro.claim_totals import for_claims
from pqrs_claro.review_service import input_hash


def _case():
    query = f"Valor acumulado de {A} y {B}."
    row = f"Número del contrato: {A} {B} | Valor acumulado: 12560000"
    _, finding = _example(query, [(A, "Ficha", _receipt(A)), (B, "Ficha", _receipt(B)),
                                  ("m", "Matriz", row)])
    request = dict(inquiry(query), description=query, case_id="test",
                   allowed_collection_ids=["public"])
    finding["supports"][-1]["lane"] = "tabular"
    old = finding["sufficiency"]["coverage"][0]["citations"]
    finding["sufficiency"]["coverage"] = [
        dict(citations=[citation], use="attributed_content" if i == 2 else "verified_fact")
        for i, citation in enumerate(old)
    ]
    for i, loc in enumerate(finding["citation_locations"]):
        loc.update(aspect_index=i, citation_index=0)
    paragraph = dict(text=f"La matriz reporta un valor acumulado de $12.560.000 para {A} y {B}.",
                     cited_chunk_ids=[s["chunk_id"] for s in finding["supports"]])
    return request, finding, paragraph


def test_validated_sum_requires_all_lines_and_a_separate_semantic_verdict():
    req, finding, p = _case()
    original = deepcopy(finding)
    finding["secop_lookups"].append(dict(status="ambiguous", query="unverified"))
    finding["secop_lookups"][0]["candidates"] = ["unverified"]
    trimmed = for_claims(finding)
    assert "secop_lookups" not in trimmed and "unverified" not in str(trimmed)
    assert trimmed["verified_receipts"] == original["secop_lookups"]
    review = dict(trimmed, request_snapshot=req, available_supports=trimmed["supports"])
    assert input_hash(review) != input_hash(dict(review, verified_receipts=[]))
    for row in (finding, trimmed, review):
        audit = grounding(row, [p], request=req)
        assert audit.needs_model and not audit.validate()[1]
        proof = audit.prompt["statements"][0]["contract_sum"]
        assert proof["total_cop_cents"] == "1256000000" and set(proof["terms"]) == {A, B}
        assert not audit.validate([verdict(ids=["L1", "L2", "L3"])])[1]
        assert audit.validate([verdict(ids=["L1", "L2"])])[1]
        assert audit.validate([verdict(ids=["L3"])])[1]
        assert audit.validate([verdict(status="unsupported")])[1]


@pytest.mark.parametrize("change", [
    "case", "version", "stale", "duplicate", "unverified", "row", "set", "currency",
    "missing", "other", "id", "partial", "payment", "altered", "manual", "repeated", "usd",
])
def test_no_sum_from_unverified_or_incomplete_values(change):
    req, f, p = _case()
    receipt = f["supports"][0]
    row = f["supports"][-1]
    log = f["secop_lookups"][0]
    coverage = f["sufficiency"]["coverage"]
    if change == "case":
        receipt["case_id"] = "otro"
    elif change == "version":
        log["version"] += 1
    elif change == "stale":
        row["is_latest"] = False
    elif change == "duplicate":
        f["secop_lookups"].append(log)
    elif change == "unverified":
        log["status"] = "ambiguous"
    elif change in {"row", "set"}:
        before, after = ("12560000", "12560001") if change == "row" else (A, B)
        row["quote"] = row["quote"].replace(before, after)
        coverage[-1]["citations"][0]["quote"] = row["quote"]
    elif change == "currency":
        receipt["quote"] = receipt["quote"].replace("COP", "USD")
        coverage[0]["citations"][0]["quote"] = receipt["quote"]
    elif change == "usd":
        row["quote"] += " | Moneda: USD"
        coverage[-1]["citations"][0]["quote"] = row["quote"]
    elif change == "missing":
        p["cited_chunk_ids"].pop(0)
    elif change == "other":
        req["description"] += " y CO1.PCCNTR.123456"
    elif change == "id":
        f["citation_locations"][0]["passage_line_start"] = 2
        coverage[0]["citations"][0]["quote"] = receipt["quote"].split("\n", 1)[1]
    elif change == "partial":
        row["retrieval_metadata"] = {"partial_extract": True}
    elif change == "payment":
        p["text"] = p["text"].replace("acumulado", "acumulado pagado")
    elif change == "altered":
        p["text"] = p["text"].replace("12.560.000", "12.560.000,01")
    elif change == "manual":
        receipt["origin_selection"] = "candidate"
    elif change == "repeated":
        p["cited_chunk_ids"].append(receipt["chunk_id"])
    audit = grounding(f, [p], request=req)
    assert "contract_sum" not in audit.prompt["statements"][0]
    assert audit.validate()[1][0]["code"] == "number_outside_lines"
