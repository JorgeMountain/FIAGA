"""Distintas versiones del mismo instrumento permanecen atribuidas y bloqueadas."""

import json
from copy import deepcopy

import pytest
from test_evidence_partial import make_case
from test_matrix_records import COLS, DESCRIPTION, row, select_records

from pqrs_claro.contrast_records import matrix_conflicts
from pqrs_claro.draft_service import DraftService, _GuardedEngine
from pqrs_claro.evidence_partial import evidence_partial
from pqrs_claro.tabular_answers import _hash, scoped_plan

A, B = "CO1.PCCNTR.135791", "CO1.PCCNTR.246802"


def _receipt(code):
    return (
        f"ID del contrato SECOP II: {code}\nEstado del contrato: En ejecución\n"
        "Valor del contrato: $6.280.000 COP\nFecha de terminación: 2025-09-30"
    )


def _example(query, documents):
    view, finding = make_case(query)
    request = view["request_snapshot"]
    request["source_refs"] = [dict(quote=query)]
    sample = finding["supports"][0]
    loc = finding["citation_locations"][0]
    finding.update(supports=[], citation_locations=[], secop_lookups=[])
    summary = finding["sufficiency"]
    summary["attribution_only_allowed"] = True
    citations = summary["coverage"][0]["citations"] = []
    for i, (key, title, text) in enumerate(documents):
        last = len(text.splitlines())
        source = dict(sample, source_id=key, chunk_id=key+"-id", title=title, doc_family="other",
                      quote=text, line_end=last, sha256=str(i)*64, version=1, document_id=key)
        if key in {A, B}:
            source.update(case_id="test", collection_id=None, origin="SECOP II (datos.gov.co)",
                          category="case_evidence", role="fact")
            finding["secop_lookups"].append(
                dict(query=key, source_id=key, status="verified", version=1)
            )
        finding["supports"].append(source)
        citations.append(dict(chunk_id=source["chunk_id"], quote=text))
        finding["citation_locations"].append(
            dict(loc, source_id=key, chunk_id=source["chunk_id"], citation_index=i,
                 chunk_line_end=last, passage_line_end=last)
        )
    item = dict(
        basis="contradiction", state="confirmation_pending", blocks_approval=True,
        kind="fact", stage="evidence", request_ids=[request["id"]], reason_code="fact_confirmation",
        linked_source_ids=[s["source_id"] for s in finding["supports"]],
        linked_chunk_ids=[s["chunk_id"] for s in finding["supports"]],
        description="El comentario del lector no se publica.",
        check_key="check-1", resolution={"status": "open"},
    )
    finding["checks"] = finding["missing"] = [item]
    view["pending"] = [dict(item, resolution=None)]
    view["available_supports"] = finding["supports"]
    return view, finding


def _status(message=None):
    return _example(
        f"Estado y valor acumulado de {A} y {B}.",
        [(A, "Ficha", _receipt(A)), (B, "Ficha", _receipt(B)),
         ("memo", "Oficio", message or f"Se comunica el cierre de la ejecución de {A} y {B}.")],
    )


def _partial(view, finding):
    before = deepcopy((view, finding))
    result = DraftService._draft_option(view, finding, allow_advisory_checks=True)
    assert (view, finding) == before
    assert result["draft"]["status"] == "needs_evidence"
    assert result["draft"]["pending"] == view["pending"]
    assert result["checks"]["status"] == "needs_changes"
    text = " ".join(p["text"] for p in result["draft"]["paragraphs"])
    assert "comentario del lector" not in text and "pendiente" in text
    return result, text


def test_all_ids_match_and_only_published_values_are_summed():
    view, finding = _status()
    result, text = _partial(view, finding)
    assert "$12.560.000 COP" in text and "cierre de la ejecución" in text
    assert text.count("En ejecución") == 2
    total, contrast = result["draft"]["paragraphs"][-2:]
    assert total["cited_chunk_ids"] == [A+"-id", B+"-id"]
    assert contrast["cited_chunk_ids"] == ["memo-id"]
    engine = _GuardedEngine(None, None)
    args = (None, "test", view["request_snapshot"], DraftService._reviewed_finding(finding, view))
    assert engine.check_partial(*args, result)["checks"]["local_checks"][0]["passed"]
    altered = deepcopy(result)
    altered["draft"]["pending"].clear()
    with pytest.raises(ValueError, match="discrepancia"):
        engine.check_partial(*args, altered)
    result["draft"]["paragraphs"][0]["text"] += " Se confirma la terminación."
    with pytest.raises(ValueError, match="discrepancia"):
        engine.check_partial(*args, result)


@pytest.mark.parametrize("change", [
    "third_contract", "unverified", "edited", "no_line", "different_request", "changed_case",
    "stale", "confidential", "wrong_collection", "closed", "approval", "missing_ref",
])
def test_dispute_does_not_override_control_or_identification(change):
    view, finding = _status()
    if change == "third_contract":
        view, finding = _status(f"Se informa del fin de la ejecución de {A} y {B}1.")
    elif change == "unverified":
        finding["secop_lookups"][0]["status"] = "ambiguous"
    elif change == "edited":
        view["edited_by"] = "Agente"
    elif change == "no_line":
        finding["citation_locations"][-1]["passage_line_start"] = 2
    elif change == "different_request":
        view["pending"][0]["request_ids"] = ["otro"]
    elif change == "changed_case":
        finding["supports"][1]["case_id"] = "otro"
    elif change == "stale":
        finding["supports"][2]["is_latest"] = False
    elif change == "confidential":
        view, finding = _status(f"Terminó la ejecución de {A} y {B}. Correo privado@ejemplo.org")
    elif change == "wrong_collection":
        finding["supports"][-1]["collection_id"] = "otra"
    elif change == "closed":
        view["pending"][0]["resolution"] = {"status": "resolved"}
        # Una decisión humana sale del tratamiento de discrepancias abiertas.
        assert not evidence_partial(view["request_snapshot"], finding, view["pending"])
        return
    elif change == "approval":
        view["pending"][0]["blocks_approval"] = False
    elif change == "missing_ref":
        view["request_snapshot"]["source_refs"][0]["quote"] = f"Solo el contrato {A}."
    assert not DraftService._draft_option(view, finding, allow_advisory_checks=True)


def _extensions(deadline="2025-05-31", extra=None):
    row = dict(
        id_contrato=A, identificador_modificacion="CO1.CTRMOD.12345",
        estado_modificacion="Publicado", dias_extendidos="42.000000",
        proposito_modificacion="Prórroga hasta el 30 de mayo de 2024.",
        fecha_fin_contrato=deadline,
    )
    other = dict(row, identificador_modificacion="CO1.CTRMOD.22345",
                 proposito_modificacion="Se prorroga el contrato.", dias_extendidos="11")
    rows = [
        row, row, other, dict(other, identificador_modificacion="CO1.CTRMOD.32345",
                              estado_modificacion="Cancelado"),
        dict(other, identificador_modificacion="CO1.CTRMOD.42345",
             proposito_modificacion="Terminación."),
    ]
    if extra:
        rows.append(dict(row, **extra))
    return _example(
        f"Modificaciones y prórrogas, días de extensión y fecha de terminación de {A}.",
        [(A, "Ficha", _receipt(A)), ("rows", "Cambios", json.dumps(rows, ensure_ascii=False))],
    )


def test_disputed_extension_uses_published_days_once_and_does_not_infer_local_date():
    result, text = _partial(*_extensions())
    assert "2 prórrogas" in text and "53 días" in text
    assert "2025-09-30" in text and "2025-05-31" in text and "30 de mayo de 2024" in text
    assert result["draft"]["paragraphs"][0]["cited_chunk_ids"] == ["rows-id"]
    for args in (_extensions("2024-05-31"), _extensions(extra={"dias_extendidos": "20"})):
        assert not DraftService._draft_option(*args)


def test_a_matched_internal_row_does_not_hide_or_add_to_published_extensions():
    view, f = _extensions()
    row = dict(f["supports"][1], source_id="mat", chunk_id="mat:s1:r12",
               lane="tabular", quote=f"Contrato {A} | 233 días sin cotejar",
               extraction_status="ready", retrieval_metadata={"contract_match": "exact"})
    f["supports"].append(row)
    view["pending"][0]["linked_chunk_ids"].append(row["chunk_id"])
    result, text = _partial(view, f)
    assert "53 días" in text and "233" not in text
    assert all(row["chunk_id"] not in p["cited_chunk_ids"] for p in result["draft"]["paragraphs"])
    row["quote"] = f"Contrato {B}"
    assert not DraftService._draft_option(view, f)


def _matrix(payment="Total del contrato $3.200.000."):
    view, f = _example(
        DESCRIPTION,
        [("act", "Acta 812 de 2022", "VALOR FINAL: $4.000.000"),
         ("pago", "Giro", f"Instrumento 812 de 2022. {payment}")],
    )
    plan = dict(scoped_plan(view["request_snapshot"]), sheet_id="sheet")
    columns = COLS.copy()
    records, columns["date"], exclusions = select_records(
        plan, [row(Contrato="812 de 2022", **{"Valor total": "4000000"}),
               dict(row(Contrato="837 de 2022"), excel_row_num=15)], columns
    )
    summary = dict(mode="records", records=records, columns=columns, exclusions=exclusions,
                   start=plan["start"], end=plan["end"], unit="Facultad de Ciencias")
    trace = dict(plan=plan, purpose="records", summary=summary, summary_hash=_hash(summary))
    f["tabular_result"] = summary
    f["supports"].append(dict(chunk_id="m", source_id="s", tabular_query=trace,
                              collection_id="public"))
    return view, f


def test_matrix_keeps_both_rows_and_marks_only_the_disputed_instrument():
    view, f = _matrix()
    state, text = _partial(view, f)
    assert "837 de 2022" in text and "812 de 2022" in text
    assert "$3.200.000" in text and "$4.000.000" in text
    assert set(matrix_conflicts(f)) == {12}
    assert state["draft"]["paragraphs"][-1]["cited_chunk_ids"] == ["m", "act-id", "pago-id"]
    f["supports"][0]["title"] = "Acta 837 de 2022"
    assert not matrix_conflicts(f)
    assert not DraftService._draft_option(view, f)


@pytest.mark.parametrize(("source", "expected"), [
    ("Abono del 80% del valor total del contrato $3.200.000.",
     "«Abono del 80% del valor total del contrato $3.200.000»"),
    ("Pago correspondiente al 80PTO del valor 512.000 0 43.500\ntotal del contrato $3.200.000.",
     "«Pago correspondiente al 80PTO del valor» […] «total del contrato $3.200.000»"),
])
def test_matrix_does_not_truncate_payment_context(source, expected):
    view, finding = _matrix(source)
    _, text = _partial(view, finding)
    assert expected in text and "512.000" not in text
    assert set(matrix_conflicts(finding)) == {12}


def _row_dispute(message="Contrato N° 812 – 2022. Agencia Ambiental. Vigencia 2021."):
    # La consulta completa incluye dos filas. Solo una está vinculada al cotejo.
    view, f = _example(DESCRIPTION, [
        ("s", "Matriz", "Contrato: 812 de 2022 | Contraparte: Agencia Ambiental"),
        ("doc", "Informe", message),
    ])
    trace = _matrix()[1]["supports"][-1]["tabular_query"]
    f["tabular_result"] = trace["summary"]
    cid = "s:s1:r12"
    f["supports"][0].update(chunk_id=cid, line_start=12, line_end=12,
                            extraction_status="ready", lane="tabular", tabular_query=trace,
                            retrieval_metadata={"lane": "tabular", "row_example": True})
    f["sufficiency"]["coverage"][0]["citations"][0]["chunk_id"] = cid
    f["citation_locations"][0].update(chunk_id=cid, chunk_line_start=12, chunk_line_end=12)
    f["missing"][0]["linked_chunk_ids"][0] = cid
    return view, f


def test_only_the_linked_matrix_row_is_withheld_for_a_nonmonetary_discrepancy(monkeypatch):
    from pqrs_claro.annexes import _disputed_rows

    view, f = _row_dispute()
    result, text = _partial(view, f)
    assert "812 de 2022 (fila 12)" in text and "$4.000.000" not in text
    assert "837 de 2022 (fila 15)" in text and "$3.500" in text
    assert "Vigencia 2021" not in text
    assert result["draft"]["paragraphs"][-1]["cited_chunk_ids"] == ["doc-id", "s:s1:r12"]
    assert _disputed_rows(view, f["supports"][0]) == (12,)
    calls = []
    monkeypatch.setattr("pqrs_claro.tabular_answers.report_for_attachment",
                        lambda *args, **kwargs: calls.append(args[1]))
    engine = _GuardedEngine(None, None)
    reviewed = DraftService._reviewed_finding(f, view)
    state = engine.check_partial(None, "test", view["request_snapshot"], reviewed, result)
    assert calls == ["test"]
    assert [c["code"] for c in state["checks"]["local_checks"]] == [
        "contrasting_passages_verified", "tabular_report_verified", "matrix_statements_verified",
    ]
    result["draft"]["paragraphs"][1]["text"] += " Vigencia confirmada."
    with pytest.raises(ValueError, match="discrepancia"):
        engine.check_partial(None, "test", view["request_snapshot"], reviewed, result)


@pytest.mark.parametrize("message", [
    "Contrato 837 de 2022 con Agencia Ambiental.",
    "Contrato 812 de 2023 con Agencia Ambiental.",
    "Contrato 812 de 2022 con Otra Entidad.",
    "Contrato 812 de 2022 y contrato 837 de 2022 con Agencia Ambiental.",
])
def test_disputed_matrix_record_requires_matching_number_year_and_party(message):
    assert not DraftService._draft_option(*_row_dispute(message))


@pytest.mark.parametrize("change", [
    dict(collection_id="privada"), dict(is_latest=False), dict(case_id="otro"),
    dict(page=2), dict(line_start=13), dict(needs_review=True), dict(method="ocr"),
    dict(retrieval_metadata={"review_only": True}),
])
def test_disputed_record_requires_exact_current_row(change):
    view, finding = _row_dispute()
    finding["supports"][0].update(change)
    assert not DraftService._draft_option(view, finding)
