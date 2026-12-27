"""Lectura por lotes, vinculación de soportes y cómputo por alcance. Sin red."""

import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from types import SimpleNamespace

import httpx
import pytest

from pqrs_claro import secop_classifier, secop_review
from pqrs_claro.external_connectors import SECOP_II_CONTRATOS_URL, UDEA_NIT, SecopIIConnector
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.secop_classifier import Choice, additional_forms, classify, decision
from pqrs_claro.secop_listing import ListingQuery, summary_text
from pqrs_claro.secop_partial import partial_answer
from pqrs_claro.secop_preparation import AutomaticSecop
from pqrs_claro.secop_review import PROCESSES_URL, _processes
from pqrs_claro.source_library import SourceLibrary

QUERY = ListingQuery(date(2025, 1, 1), date(2025, 12, 31), False, True, False)


def _row(index, **changes):
    return {
        "id_contrato": f"CO1.PCCNTR.{100000 + index}",
        "nombre_entidad": "Universidad de prueba",
        "nit_entidad": "999002",
        "documento_proveedor": UDEA_NIT,
        "tipo_de_contrato": "Otro",
        "justificacion_modalidad_de": "Contratos o convenios interadministrativos",
        "proceso_de_compra": f"CO1.BDOS.{510000 + index}",
        "urlproceso": {
            "url": f"https://community.secop.gov.co/Public/Index?noticeUID=CO1.NTC.{810000 + index}"
        },
        "fecha_de_firma": "2025-05-30",
        "valor_del_contrato": str(index),
        "nombre_supervisor": "Identidad que no necesita el modelo",
        **changes,
    }


def _call(index, kind="interadministrativo", code="J"):
    return Choice(id=str(100000 + index), kind=kind, field=code)


def _process(row, **changes):
    return dict(
        {
            "id_del_portafolio": row["proceso_de_compra"],
            "id_contrato": row["id_contrato"],
            "nit_entidad": row["nit_entidad"],
            "id_del_proceso": "CO1.REQ.123456",
            "urlproceso": row["urlproceso"],
            "nombre_del_procedimiento": "Contrato interadministrativo con la UdeA",
        },
        **changes,
    )


def _requests():
    heading = (
        "Bloque C. Comprende todo convenio, contrato interadministrativo, "
        "de formación e interventoría."
    )
    return [
        dict(
            id="P1",
            title="",
            description="Total de contratos interadministrativos firmados en 2025.",
            source_refs=[{"quote": heading}],
            allowed_collection_ids=["c"],
        ),
        dict(
            id="P2",
            title="",
            description=(
                "Listado en tabla del Bloque C con nombres de supervisores "
                "de los contratos firmados en 2025."
            ),
            source_refs=[{"quote": heading}],
            allowed_collection_ids=["c"],
        ),
    ]


def test_same_contracts_reviewed_once_with_different_scopes_and_delayed_storage(
    tmp_path, monkeypatch
):
    a, b = _requests()
    assert not additional_forms(a)
    assert set(additional_forms(b)) == {"convenio", "formacion", "interventoria"}
    library = SourceLibrary(tmp_path, PDFExtractor())
    other = {"justificacion_modalidad_de": "Regla aplicable"}
    rows = [
        _row(1),
        _row(2, **other),
        _row(3, **other, objeto_del_contrato="Interventoría integral del transporte"),
        _row(
            4, **other, objeto_del_contrato="Apoyar el contrato interadministrativo de otra entidad"
        ),
        _row(5, **other, tipo_de_contrato="Comodato"),
        _row(6, objeto_del_contrato="Financiación en recuperación contingente"),
    ]
    sent, reviewed = [], []

    def http(url, *, params, **kwargs):
        sent.append(url)
        if url == PROCESSES_URL:
            assert "$q" not in params and "CO1.BDOS.510002" in params["$where"]
            return httpx.Response(200, json=[_process(rows[1])])
        if params.get("$limit"):
            return httpx.Response(200, json=rows)
        return httpx.Response(200, json=[{"n": "6", "ids": "6"}])

    def review(payload):
        reviewed.extend(r["id"] for r in payload["fichas"])
        assert "Identidad que" not in str(payload) and "nombre_supervisor" not in str(payload)
        assert "UdeA" in payload["fichas"][1]["P"]
        return [
            _call(1),
            _call(2, code="P"),
            _call(3, "interventoria", "O"),
            _call(4, code="O"),
            _call(5, "otro", "T"),
            _call(6, "contradiccion", "O"),
        ]

    def local(library, case, scope, items):
        assert case == "case" and scope == {"c"}
        assert rows[0]["id_contrato"] not in {row["id_contrato"] for row in items}
        return {
            rows[5]["id_contrato"]: [
                {"quote": "No es un contrato interadministrativo. Dato interno."}
            ]
        }

    monkeypatch.setattr(secop_review, "local_evidence", local)
    service = AutomaticSecop(
        library,
        SecopIIConnector(http_get=http, app_token=""),
        "case",
        [a, b],
        assessor=SimpleNamespace(classify_secop=review, model="modelo", fast_model="auxiliar"),
    )

    def evaluate(req):
        service.enrich(req, [])
        finding = service.annotate(req, {"supports": []})
        (entry,) = finding["secop_lookups"]
        assert entry["status"] == "verified" and entry["incomplete"]
        assert finding["supports"][0]["quote"].split() == summary_text(entry["listing"]).split()
        answer = partial_answer(req, finding)
        assert answer["status"] == "needs_evidence" and answer["pending"]
        return entry

    try:
        with ThreadPoolExecutor(max_workers=2) as threads:
            first, second = threads.map(evaluate, [a, b])
        assert evaluate(a)["source_id"] == first["source_id"] != second["source_id"]
        assert sent.count(SECOP_II_CONTRATOS_URL) == 3 and sent.count(PROCESSES_URL) == 1
        assert len(reviewed) == len(set(reviewed)) == 6
        for entry, expected, amount in ((first, 2, "3"), (second, 3, "6")):
            meta = entry["listing"]
            stats = meta["classification"]
            assert stats["model"] == "auxiliar"
            assert "Modelo: auxiliar" in summary_text(meta)
            assert stats["reviewed"] == meta["scanned"] == 6
            assert stats["included"] == meta["count"] == expected
            assert stats["excluded"] == 1 and stats["pending"] == 5 - expected
            assert stats["initial_count"] == 2 and stats["removed"] == 1
            assert stats["added"] == expected - 1 and meta["value"] == amount
            assert stats["processes"] == stats["local_matches"] == 1
        assert len(service.staged) == 2 and not library.list("case")
        for item in service.staged:
            assert b"Dato interno" not in item.inventory and b"_buyer" not in item.inventory
            data = json.loads(item.inventory)
            assert len(data["rows"]) + len(data["other_rows"]) == 6
            for row in data["rows"]:
                trace = row["classification"]
                assert trace["quote"] in row[trace["field"]]
        library.store_batch(service.staged)
        assert len(library.list("case")) == 2 and not library.list("another")
    finally:
        service.close()


def test_batch_507_rows_retry_invalid_only_and_fail_closed(monkeypatch):
    rows = [_row(i) for i in range(507)]
    calls = []

    def batch(payload):
        keys = tuple(int(item["id"]) - 100000 for item in payload["fichas"])
        calls.append(keys)
        if keys == (1, 2, 3):
            return [_call(1), _call(2), _call(3, code="P")]
        if 0 in keys:
            return [_call(i) for i in keys if i != 1] + [_call(2), _call(3), _call(999)]
        if 60 in keys:
            raise TimeoutError("error con datos que no se deben almacenar")
        return [_call(i) for i in keys]

    monkeypatch.setattr(secop_classifier, "BATCH_SIZE", 28)
    answers = classify(SimpleNamespace(classify_secop=batch), rows, QUERY, (), threading.Event())
    assert len(calls) == 20 and (1, 2, 3) in calls
    assert len(answers) == 507 - 28 - 1
    assert "100999" not in answers and "100003" not in answers
    assert decision(rows[60], None, True, ())["decision"] == "pending"
    assert Counter(k for call in calls for k in call)[100] == 1


@pytest.mark.parametrize(
    "text",
    [
        "No es un contrato interadministrativo",
        "Documento del contrato interadministrativo 111",
        "En el marco del contrato interadministrativo antiguo",
        "Consultoría para apoyar al contrato interadministrativo",
        "Ayuda al convenio interadministrativo",
    ],
)
def test_unrelated_public_mention_does_not_support_an_inclusion(text):
    row = _row(1, objeto_del_contrato=text)
    assert decision(row, _call(1, code="O"), False, ())["decision"] == "pending"


def test_same_comodato_supported_by_type_or_justification():
    row = _row(1, tipo_de_contrato="Comodato", justificacion_modalidad_de="Prestamo de uso")
    for field in ("J", "T", "O", "P", "R"):
        assert decision(row, _call(1, "otro", field), False, ())["decision"] == "exclude"
    row["objeto_del_contrato"] = "Convenio interadministrativo de préstamo de uso"
    assert decision(row, _call(1, "otro", "T"), False, ())["decision"] == "pending"


@pytest.mark.parametrize(
    "override",
    [
        {"nit_entidad": "901000"},
        {"urlproceso": "https://otro.invalid/?noticeUID=CO1.NTC.810001"},
        {"id_contrato": "CO1.PCCNTR.900000"},
        {"id_del_portafolio": "CO1.BDOS.999999"},
    ],
)
def test_process_title_requires_an_unambiguous_link(override):
    row = _row(1, _buyer="999002")

    def get(*args, **kwargs):
        return httpx.Response(200, json=[_process(row, **override)])

    assert _processes(SecopIIConnector(http_get=get), [row], threading.Event()) == 0
    assert "nombre_del_procedimiento" not in row


def test_shared_title_without_award_is_not_evidence():
    row = _row(1, _buyer="999002")
    other = {**row, "id_contrato": "CO1.PCCNTR.123456"}

    def get(*args, **kwargs):
        return httpx.Response(200, json=[_process(row, id_contrato="No definido")])

    assert _processes(SecopIIConnector(http_get=get), [row, other], threading.Event()) == 1
    assert row["proceso_compartido"] and other["proceso_compartido"]
    assert decision(row, _call(1, code="P"), False, ())["decision"] == "pending"
