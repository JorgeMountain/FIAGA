"""Las segundas lecturas contractuales requieren una pista que se pueda comprobar."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from pqrs_claro.directed_search import contract_review
from pqrs_claro.secop_preparation import AutomaticSecop, _project_hint
from pqrs_claro.source_graph import build_source_graph

CID = "CO1.PCCNTR.1234567"
PROJECT = "ASCON25-701"
ORDER = "4500123456"


def request(text):
    return dict(id="P1", case_id="case", allowed_collection_ids=["public"], description=text,
                source_refs=[dict(quote=text)])


def doc(key, body, **extras):
    return dict(chunk_id=key, source_id=key, sha256=key * 64, collection_id="public",
                category="case_evidence", role="fact", quote=body, is_latest=True,
                page=1, line_start=2, line_end=2, **extras)


def finding(*sources):
    citations = [dict(chunk_id=s["chunk_id"], quote=s["quote"]) for s in sources]
    return dict(
        request_id="P1", status="needs_evidence", supports=list(sources), missing=[],
        citation_locations=[dict(
            kind="coverage", aspect_index=0, citation_index=i, chunk_id=s["chunk_id"],
            source_id=s["source_id"], page=1, chunk_line_start=2, chunk_line_end=2,
            passage_line_start=1, passage_line_end=1,
        ) for i, s in enumerate(sources)],
        sufficiency=dict(
            coverage=[dict(use="attributed_content", citations=citations)],
            requirement_checks=[dict(requirement_id="R1", status="pending", coverage_indexes=[0])],
        ),
    )


def project():
    req = request(f"Fecha del convenio {PROJECT} en SECOP II con la UPME.")
    first = finding(doc("a", f"UPME. Acta de inicio del {CID}", title=f"Acta {PROJECT}"),
                    doc("b", f"Otrosí al convenio {CID}", title=f"Otrosí {PROJECT}"))
    return req, first


def test_recheck_only_corroborated_id_after_project_miss_and_keep_approval_blocked():
    req, first = project()
    sent = []

    def search(q, **kwargs):
        sent.append(q)
        return [dict(external_id=CID, evidence_text="Ficha oficial")] if q == CID else []

    runner = AutomaticSecop(None, SimpleNamespace(search=search), "case", [req])
    try:
        assert runner.enrich(req, first["supports"]) == first["supports"]
        for _ in range(2):
            assert not runner.review(req, first)
        assert sent == [PROJECT, CID]
        assert not runner.staged
        final = runner.annotate(req, first)
        assert [x["status"] for x in final["secop_lookups"]] == ["not_found", "ambiguous"]
        assert final["secop_pending"] and final["missing"]
    finally:
        runner.close()


@pytest.mark.parametrize("change", [
    dict(needs_review=True), dict(sha256="a" * 64), dict(is_latest=False),
    dict(validity="superseded"), dict(category="historical_response"),
    dict(case_id="other"), dict(collection_id="private"), dict(title="Otro título"),
    dict(retrieval_metadata={"lane": "tabular"}), dict(retrieval_metadata={"review_only": True}),
    dict(title=f"{PROJECT} CO1.PCCNTR.1234568"), dict(quote=f"{CID}@correo.co"),
])
def test_id_hint_requires_two_in_scope_originals_with_the_same_reference(change):
    req, first = project()
    first["supports"][1].update(change)
    assert not _project_hint(req, first, [dict(query=PROJECT, status="not_found")])


def test_id_hint_ignores_generated_text_missing_lines_and_conflicting_documents():
    req, first = project()
    logs = [dict(query=PROJECT, status="not_found")]
    assert not _project_hint(req, first, [dict(query=PROJECT, status="verified")])
    assert not _project_hint(req, dict(first, citation_locations=[]), logs)
    assert not _project_hint(dict(req, source_refs=[dict(quote="Otro proyecto")]), first, logs)
    assert not _project_hint(req, finding(*first["supports"], doc(
        "c", "UPME. Convenio CO1.PCCNTR.1234568", title=f"Acta {PROJECT}")), logs)
    first["sufficiency"]["coverage"][0]["citations"][1]["quote"] = CID
    assert not _project_hint(req, first, logs)


def test_id_hint_can_use_a_second_original_with_id_in_title_and_body_for_search_only():
    req, first = project()
    logs = [dict(query=PROJECT, status="not_found")]
    first["citation_locations"].pop()
    other = first["supports"][1]
    other.update(category="historical_attachment", title=f"Adición {PROJECT} {CID}")
    assert _project_hint(req, first, logs) == CID
    for change in (dict(title=PROJECT), dict(quote="Sin ID en el texto"), dict(needs_review=True),
                   dict(case_id="other"), dict(sha256="a" * 64), dict(is_latest=False),
                   dict(quote="CO1.PCCNTR.1234568"),
                   dict(retrieval_metadata={"review_only": True})):
        changed = deepcopy(first)
        changed["supports"][1].update(change)
        assert not _project_hint(req, changed, logs)
    first["supports"][0].update(category="historical_attachment", title=f"Acta {PROJECT} {CID}")
    assert not _project_hint(req, dict(first, citation_locations=[]), logs)


def official():
    return doc("a", f"Contrato {CID} del proceso CO1.BDOS.1234567", case_id="case",
               filename="SECOP_II_a.txt", retrieval_channel="secop_ii")


def gap(*keys, reason="fact_confirmation", basis="contradiction", text="Cotejar fechas"):
    return dict(stage="evidence", blocks_approval=True, reason_code=reason, basis=basis,
                description=text, linked_chunk_ids=list(keys))


def run(req, first, *, local=(), external=()):
    calls = []

    def read(req, rows):
        calls.append("read")
        return deepcopy(first)

    graph = build_source_graph(
        lambda *_: first["supports"], SimpleNamespace(assess=read), None,
        independent_ocr_read=False, followup=lambda _, q: calls.append(("broad", q)) or [],
        local_followup=lambda _, q: calls.append(("local", q)) or local,
        review_external=lambda *_: external,
        field_preview=lambda *_: {"verified_secop": 1, "fields": {
            "settled": {"state": "sin_verificar"}}},
    )
    return graph.invoke({"request": req, "chunks": []})["finding"], calls


@pytest.mark.parametrize("check", [
    gap("b", reason="applicability", basis="content_gap", text="Verificar firmas del original"),
    gap("a", "b"),
])
def test_manual_comparison_keeps_every_check_and_citation_without_a_new_model_call(check):
    req = request(f"Estado del contrato {CID}")
    first = finding(official(), doc("b", f"Acta de liquidación del {CID}"))
    first["checks"] = first["missing"] = [check]
    result, calls = run(req, first)
    assert calls == ["read"]
    assert result == dict(first, directed_search={"attempts": 0, "stop": "document_review"})
    # Si el contraste externo sí entrega evidencia nueva, debe llegar al lector.
    _, calls = run(req, first, external=[doc("c", "Acta complementaria")])
    assert calls.count("read") == 2
    for extra in (gap("a"), gap("z", "a"), gap("b", basis="content_gap"),
                  gap("a", "b", reason="document_search")):
        changed = dict(first, missing=[check, extra], checks=[check, extra])
        assert contract_review(req, changed, {"verified_secop": 1}) == (None, None)
    assert contract_review(req, first, {"verified_secop": 1, "matrix": {"rows": 2}}) == (None, None)


def test_identity_conflict_never_recycles_the_foreign_process_for_a_separate_order():
    first = finding(official())
    first["checks"] = first["missing"] = [gap("a", reason="source_identity")]
    req = request(f"Estado del contrato {CID}")
    result, calls = run(req, first)
    assert calls == ["read"] and result["directed_search"]["stop"] == "identity_review"
    req = request(f"Estado del contrato {CID} y del pedido SAP {ORDER}")
    first["missing"].append(gap(reason="document_search", basis="content_gap"))
    result, calls = run(req, first, local=[doc("b", f"Acta del contrato {CID}")])
    assert calls == ["read", ("local", f"pedido SAP {ORDER}")]
    assert result["missing"] == first["missing"]
    _, calls = run(req, first, local=[doc("b", f"Comprobante del pedido SAP {ORDER}")])
    assert calls.count("read") == 2


def test_field_review_cannot_reintroduce_an_incidental_rule_into_project_query():
    req = request("Liquidación de BUPPE2024-12345")
    first = finding(doc("a", "Acuerdo 87. Registro de BUPPE2024-12345"))
    first["missing"] = [gap("a", reason="document_search", basis="content_gap",
                            text="Buscar el acta de liquidación o la relación de cobros")]
    _, calls = run(req, first)
    assert len(calls) == 2 and calls[1][0] == "local"
    assert "acuerdo" not in calls[1][1] and "buppe2024-12345" in calls[1][1]
