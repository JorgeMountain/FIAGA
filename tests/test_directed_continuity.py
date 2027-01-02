"""Una lectura de continuidad requiere una pista útil, incluida evidencia en contra."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from pqrs_claro.directed_search import followup_query
from pqrs_claro.evidence_contract import apply_evidence_contract
from pqrs_claro.source_graph import build_source_graph

REF = "Resolución Rectoral 906 del 8 de agosto de 2023"
DATE = "10 de agosto de 2023"
SHA = "a" * 64
EVENT = "Acta de posesión. Ana Rojas. " + REF + ". Efectos a partir del " + DATE + "."
SIGNATURE = (
    "Se ha enviado el correo a Oficina (prueba@example.org)\n"
    "2023-09-03 - 8:07:05 GMT\nOficina (prueba@example.org) ha firmado el documento."
)


def doc(key, quote, *, category="historical_attachment", **extra):
    return dict(chunk_id=key, source_id=key, document_id=key, sha256=key[0] * 64,
                category=category, collection_id="public", version=1, quote=quote,
                line_start=1, line_end=1, page=1, title="Archivo", **extra)


def initial():
    request = dict(id="D", description="¿Quién ejerce actualmente el cargo de decano?",
                   reference_date="2024-04-18", allowed_collection_ids=["public"], case_id="xyz")
    sources = [
        doc("b", REF + ". Designar a Ana Rojas como decana.",
            retrieval_metadata=dict(doc_family="institutional_act", appointment=True)),
        doc("c", EVENT, retrieval_metadata=dict(doc_family="institutional_act",
            logical_path=f"Acta-{SHA[:20]}.txt", issued_on="2023-08-10")),
    ]
    for src in sources:
        src["provenance_receipt"] = {"origin": "institutional_extract"}
    gap = dict(kind="fact", description="Cotejar el ejercicio actual según " + REF,
               reason_code="fact_confirmation", stage="evidence", basis="content_gap",
               linked_source_ids=["b", "c"], linked_chunk_ids=["b", "c"])
    checks = [dict(requirement_id="R1", status="pending", coverage_indexes=[0],
                   missing_indexes=[0])]
    aspect = dict(use="attributed_content",
                  citations=[dict(chunk_id="b", quote=sources[0]["quote"])])
    finding = dict(
        supports=sources, missing=[gap], status="needs_evidence",
        sufficiency=dict(coverage=[aspect], coverage_complete=False, evaluated_gaps=[gap],
                         requirement_checks=checks),
        citation_locations=[dict(kind="coverage", chunk_id="b", aspect_index=0, citation_index=0,
                                 passage_line_start=1, passage_line_end=1)],
    )
    return request, apply_evidence_contract(request, finding)


def run_round(request, first, new):
    calls = []

    def read(req, candidates):
        calls.append(len(candidates))
        return first

    graph = build_source_graph(
        lambda *_: first["supports"], SimpleNamespace(assess=read), None,
        independent_ocr_read=False, followup=lambda *_: new, local_followup=lambda *_: [],
    )
    return graph.invoke({"request": request, "chunks": []})["finding"], calls


def test_keep_applicability_and_stable_check_keys_without_repeating_the_reader():
    request, first = initial()
    before = deepcopy(first)
    assert followup_query(request, first)
    result, calls = run_round(request, first, [
        doc("a", EVENT), doc("d", SIGNATURE),
        doc("e", "Abreviaturas. RC. Resolución colegiada.", category="national_norm"),
        doc("f", "Ley 20 de 2011. Decreto 202 de 2018.", category="institutional_norm"),
    ])
    assert calls == [2]
    assert result["directed_search"] == dict(attempts=1, stop="no_new_evidence")
    trace, = result["second_search"]["rounds"]
    assert trace["skipped_assessment"] and not trace["added_supports"]
    assert result["status"] == "needs_evidence"
    assert [item["reason_code"] for item in result["missing"]] == [
        "fact_confirmation", "applicability"
    ]
    assert result["checks"][0] == first["checks"][0]
    assert all(item["blocks_approval"] for item in result["checks"])
    assert result["checks"] == apply_evidence_contract(request, result)["checks"]
    assert len({item["check_key"] for item in result["checks"]}) == 2
    for key in ("supports", "sufficiency", "citation_locations"):
        assert result[key] == first[key]
    assert first == before


@pytest.mark.parametrize("candidate", [
    doc("z", EVENT),  # otro original
    doc("a", EVENT.replace("Ana Rojas", "Luz Torres")),
    doc("a", EVENT.replace(DATE, "12 de agosto de 2023")),
    doc("a", EVENT.replace("906", "999")),
    doc("a", EVENT + " Queda sin efectos."),
    doc("m", SIGNATURE + "\nRenuncia aceptada."),
    doc("n", "Certificado de la oficina de personal.", category="case_evidence"),
    doc("o", "Descartar continuidad en la fecha solicitada."),
    doc("p", "Ley 17 de 2022. Decreto 307 de 2023. Encargar a otra persona.",
        category="institutional_norm"),
    doc("r", "Abreviaturas. Cese de funciones.", category="national_norm"),
    doc("s", "Abreviaturas. Resolución Rectoral 906.", category="institutional_norm"),
])
def test_reread_if_a_single_candidate_could_change_the_result(candidate):
    request, first = initial()
    result, calls = run_round(request, first, [doc("d", SIGNATURE), candidate])
    assert calls == [2, 4]
    assert not result["second_search"]["rounds"][0].get("skipped_assessment")


def test_an_unrelated_gap_is_never_suppressed():
    request, first = initial()
    first["missing"].append({"reason_code": "document_search", "description": "Falta un anexo."})
    _, calls = run_round(request, first, [doc("d", SIGNATURE)])
    assert calls == [2, 3]
