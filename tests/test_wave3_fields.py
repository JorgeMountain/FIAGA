"""El enrutamiento no sustituye la acreditación del hecho solicitado."""

from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from test_tabular_answers import _finding, _request, sample  # noqa: F401

from pqrs_claro.directed_search import followup_query
from pqrs_claro.field_review import field_review, filter_transactions, finalize_fields
from pqrs_claro.field_routing import prioritize_supports, route
from pqrs_claro.pool_drafts import _source_result
from pqrs_claro.source_graph import build_source_graph
from pqrs_claro.tabular_answers import FieldPreparation, table_paragraphs

CID = "CO1.PCCNTR.1234567"


def _payment():
    return {**_request(), "description": f"Informe el valor girado del contrato {CID}."}


def _prep(library):
    secop = SimpleNamespace(preview=lambda req, finding: finding, staged=())
    return FieldPreparation(library, secop, "2024-12-31", None)


def test_route_and_priority():
    p = route(
        "Listado de convenios por entidad, número del proceso SECOP, firmantes, "
        "valor total, valor girado, valor ejecutado y saldo pendiente."
    )
    assert p.contract and p.matrix and not p.specific
    assert {"process", "amount", "paid", "executed", "balance", "party", "signature"} <= set(
        p.fields
    )
    assert "secop" not in p.sources()["paid"]
    assert not route("Explique el artículo 9 de la Ley 80.").matrix
    assert route(_payment()["description"]).specific
    candidates = [
        dict(quote="valor girado", retrieval_metadata={"doc_family": name})
        for name in ("financial_request", "payment_record", "financial_report")
    ]
    prioritize_supports(_payment()["description"], candidates)
    assert candidates[0]["retrieval_metadata"]["doc_family"] == "payment_record"


@pytest.mark.parametrize(
    "quote",
    [
        f"Factura {CID} valor $5.000",
        f"Orden de pago {CID} $5.000",
        f"Comprobante de egreso anulado {CID} $5.000",
        f"Comprobante de egreso {CID}",
        "Comprobante de egreso CO1.PCCNTR.9876543 $5.000",
        f"Comprobante de egreso {CID} CO1.PCCNTR.9876543 $5.000",
    ],
)
def test_lack_of_transfer_proof_keeps_gap(quote):
    first = {**_finding(), "status": "references_found", "supports": [dict(quote=quote)]}
    result = finalize_fields(_payment(), first)
    assert result["status"] == "needs_evidence"
    assert "tesorería" in result["missing"][0]["description"]
    assert first["status"] == "references_found"
    assert "egreso" in followup_query(_payment(), first, feedback=field_review(_payment(), first))


def test_matching_receipt_does_not_create_a_new_pending_item():
    item = dict(quote=f"Comprobante de egreso {CID} por $5.000")
    result = {**_finding(), "status": "references_found", "supports": [item]}
    assert finalize_fields(_payment(), result)["status"] == "references_found"
    item["needs_review"] = True
    assert finalize_fields(_payment(), result)["status"] == "needs_evidence"


def test_directed_search_with_no_initial_support_uses_only_asked_id():
    request = _payment()
    assert followup_query(request, _finding()) is None
    query = followup_query(request, _finding(), feedback=field_review(request, _finding()))
    assert CID in query and "egreso" in query
    others = [
        dict(quote=f"Comprobante de egreso {cid}")
        for cid in (CID, "CO1.PCCNTR.9876543", CID + " CO1.PCCNTR.9876543", "")
    ]
    assert filter_transactions(others, {CID}) == others[:1]


def test_first_reader_receives_matrix_and_verifies_partial_payment_only_once(sample, monkeypatch):  # noqa: F811
    lib, _, _, _ = sample
    prep = _prep(lib)
    req = _request()
    req["description"] += " Listado con valor girado y número del proceso SECOP."
    new = []
    contexts = []
    from pqrs_claro import tabular_answers

    real = tabular_answers.build_report
    reports = []

    def counted(*args):
        reports.append(real(*args))
        return reports[-1]

    monkeypatch.setattr(tabular_answers, "build_report", counted)

    def assess(request, rows):
        contexts.append(request["_field_review"])
        return _finding()

    def extra(request, query):
        new.append(query)
        return [dict(chunk_id="stranger", quote=f"Comprobante de egreso {CID} $8000")]

    graph = build_source_graph(
        lambda req, chunks: [],
        SimpleNamespace(assess=assess),
        InMemorySaver(),
        independent_ocr_read=False,
        followup=extra,
        field_preview=prep.preview,
        field_filter=prep.filter_followup,
    )
    result = graph.invoke(
        {"request": req, "chunks": []}, {"configurable": {"thread_id": "field-demo"}}
    )
    final = prep.finish(req, result["finding"])
    assert len(reports) == 1 and len(contexts) == 1
    assert contexts[0]["fields"]["paid"]["reported_rows"] == 1
    assert contexts[0]["fields"]["amount"]["rows"] == 2
    assert contexts[0]["matrix"]["all_rows"] == 5
    assert final["second_search"]["added_candidates"] == 0
    assert len(new) == 1 and "egreso" in new[0]
    assert final["tabular_result"]["totals"]["paid"] in {"0", "0.00"}
    assert final["status"] == "needs_evidence"
    assert any("1 el valor girado" in p["text"] for p in table_paragraphs(final))
    assert _source_result(final)["field_review"] == final["field_review"]
    assert all(s["chunk_id"] != "stranger" for s in final["supports"])
    assert "matrix" not in prep.preview({**req, "allowed_collection_ids": []}, _finding())


def test_disappearing_citation_keeps_the_first_assessment():
    req = _payment()
    first = dict(chunk_id="A", quote=f"Contrato {CID}")
    second = dict(chunk_id="B", quote=f"Factura {CID}")

    def assess(request, rows):
        return dict(
            _finding(),
            supports=[rows[-1]],
            status="needs_evidence",
            missing=[dict(stage="evidence", description="Verificar giro")],
        )

    graph = build_source_graph(
        lambda req, chunks: [first],
        SimpleNamespace(assess=assess),
        InMemorySaver(),
        independent_ocr_read=False,
        followup=lambda req, q: [second],
        field_preview=field_review,
    )
    result = graph.invoke({"request": req, "chunks": []}, {"configurable": {"thread_id": "keep-A"}})
    assert result["finding"]["second_search"]["status"] == "retained"
    assert result["finding"]["supports"] == [first]


def test_sheet_sample_is_bounded_includes_the_tail_and_handles_blanks():
    import sqlite3
    from contextlib import closing

    from pqrs_claro.field_routing import _examples

    with closing(sqlite3.connect(":memory:")) as con:
        con.execute("CREATE TABLE sheet_rows(sheet_id,excel_row_num,row_text,row_json)")
        con.executemany(
            "INSERT INTO sheet_rows VALUES ('s', ?, 'a', '{}')",
            [(n,) for n in [*range(1, 700), 1234]],
        )
        rows = [num for num, *_ in _examples(con, "s")]
        assert len(rows) <= 64 and rows == sorted(set(rows))
        assert rows[0] == 1 and rows[-1] == 1234
        assert list(_examples(con, "empty")) == []
