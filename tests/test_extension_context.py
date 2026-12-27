"""La terminación puede repetir un plazo. Conservar las dos filas originales."""

import json

import pytest
from test_contrast_records import A, B, _example, _partial, _receipt

from pqrs_claro.evidence_partial import evidence_partial


def _overlap(**changes):
    row = dict(
        id_contrato=A, identificador_modificacion="CO1.CTRMOD.915713",
        estado_modificacion="Publicado", dias_extendidos="15.0000",
        fecha_fin_contrato="2024-01-11T04:00:00", proposito_modificacion="Prórroga de plazo",
    )
    end = dict(row, identificador_modificacion="CO1.CTRMOD.915714",
               proposito_modificacion="Se termina el contrato")
    end.update(changes)
    view, f = _example(
        f"Prórrogas de {A} y terminación.",
        [(A, "Ficha", _receipt(A)),
         ("rows", "Cambios", json.dumps([row, end], ensure_ascii=False))],
    )
    # El rango citado solo contiene el estado y la fecha, sin la línea del ID.
    f["sufficiency"]["coverage"][0]["citations"][0]["quote"] = _receipt(A).split("\n", 1)[1]
    f["citation_locations"][0]["passage_line_start"] = 2
    return view, f


def test_independent_rows_keep_control_without_lending_the_receipt_a_date():
    result, text = _partial(*_overlap())
    assert "15 días" in text and "30 días" not in text
    assert "915713" in text and "915714" in text and "Se termina el contrato" in text
    assert "2025-09-30" not in text
    assert result["draft"]["paragraphs"][0]["cited_chunk_ids"] == ["rows-id"]


@pytest.mark.parametrize("change", [
    dict(id_contrato=B), dict(dias_extendidos="17"), dict(estado_modificacion="Cancelado"),
    dict(proposito_modificacion="Se termina a instancia de privado@example.net"),
    dict(fecha_fin_contrato="2024-01-11T05:00:00"),
])
def test_overlap_requires_same_terms_and_no_unsupported_association(change):
    view, f = _overlap(**change)
    assert not evidence_partial(view["request_snapshot"], f, view["pending"])


def test_missing_id_quote_cannot_replace_a_verified_lookup():
    view, f = _overlap()
    f["secop_lookups"][0]["status"] = "ambiguous"
    assert not evidence_partial(view["request_snapshot"], f, view["pending"])


def test_internal_check_does_not_supply_a_quote_and_cannot_cross_contracts():
    view, f = _overlap()
    control = dict(f["supports"][1], chunk_id="mat:r4", source_id="mat", quote=A,
                   extraction_status="ready",
                   retrieval_metadata={"lane": "tabular", "contract_match": "exact"})
    f["supports"].append(control)
    view["pending"][0]["linked_chunk_ids"].append(control["chunk_id"])
    result = evidence_partial(view["request_snapshot"], f, view["pending"])
    assert result["draft"]["paragraphs"][0]["cited_chunk_ids"] == ["rows-id"]
    for change in ({"quote": B}, {"is_latest": False}, {"collection_id": "another"}):
        f["supports"][-1] = dict(control, **change)
        assert not evidence_partial(view["request_snapshot"], f, view["pending"])
