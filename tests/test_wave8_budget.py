import hashlib
import json
import sqlite3
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_evidence_partial import make_case

from pqrs_claro.evidence_partial import _possession, evidence_partial
from pqrs_claro.external_connectors import SecopIIConnector
from pqrs_claro.generation_cache import Versions
from pqrs_claro.information_requests import awaiting_condition
from pqrs_claro.institutional_acts import current_office_gap
from pqrs_claro.reading_budget import budget, choose
from scripts.onbase_delta import reconcile
from scripts.wave8_acts import project


def test_current_office_only_with_acts():
    req = dict(description="¿Quién ejerce actualmente el cargo de Vicedecana?")
    s = dict(
        doc_family="institutional_act",
        source_id="s",
        chunk_id="a",
        provenance_receipt=dict(origin="institutional_extract"),
    )
    summary = dict(
        coverage_complete=True,
        request_requirements=[dict(id="r1", text="Titular")],
        requirement_checks=[dict(requirement_id="r1", status="supported")],
    )
    assert not current_office_gap({"description": "Copia del acto"}, [s], summary, [])
    assert not current_office_gap(req, [s, dict(doc_family="report")], summary, [])
    assert summary["coverage_complete"]
    gap = current_office_gap(req, [s], summary, [])
    assert gap["reason_code"] == "fact_confirmation"
    assert not summary["coverage_complete"]
    assert summary["requirement_checks"][0]["missing_indexes"] == [0]
    assert summary["evaluated_gaps"][0]["source_chunk_ids"] == ["a"]
    assert not current_office_gap(req, [s], summary, [gap])
    assert len(summary["evaluated_gaps"]) == 1


def test_current_office_indexes_use_evaluated_gaps_not_operational_checks():
    from pqrs_claro.request_requirements import validate_requirement_checks
    from pqrs_claro.source_assessment import _SourceSelection

    text = "¿Quién ejerce actualmente el cargo de Rector?"
    supports = [dict(doc_family="institutional_act", source_id="s", chunk_id="a",
                     provenance_receipt=dict(origin="institutional_extract"))]
    requirements = [dict(id="R1", text="Un antecedente"), dict(id="R2", text=text)]
    req = dict(description=text, request_requirements=requirements)
    initial = dict(kind="document", description="Falta un anexo", basis="content_gap")
    summary = dict(
        coverage_complete=False, request_requirements=requirements, evaluated_gaps=[initial],
        requirement_checks=[
            dict(requirement_id="R1", status="pending", missing_indexes=[0],
                 explanation="Falta un anexo"),
            dict(requirement_id="R2", status="supported", coverage_indexes=[0],
                 explanation="Consta el nombramiento"),
        ],
    )
    operational = [dict(reason_code="provenance"), dict(reason_code="validity")]
    gap = current_office_gap(req, supports, summary, operational)
    assert gap["linked_chunk_ids"] == ["a"]
    assert summary["evaluated_gaps"][0] == initial
    assert summary["evaluated_gaps"][1]["why_unresolved"] == gap["why_unresolved"]
    assert [r["missing_indexes"] for r in summary["requirement_checks"]] == [[0], [1]]
    selection = _SourceSelection(
        status="needs_evidence", summary="Pendientes", missing=summary["evaluated_gaps"],
        supports=[], warnings=[], requirement_checks=summary["requirement_checks"],
        coverage=[dict(
            aspect="Nombramiento", claim="Designación", use="attributed_content",
            citations=[dict(chunk_id="a", quote="Nombrar")], explanation="Designación",
            application=dict(status="not_requested", explanation="Acto", uncertainty_indexes=[]),
        )],
    )
    assert len(validate_requirement_checks(req, selection)) == 2


def test_copy_can_be_a_conditional_followup():
    req = dict(description="¿Existe registro? Si la respuesta es Sí, suministre copia.")
    items = [
        dict(kind="fact", basis="content_gap"),
        dict(kind="document", blocks_approval=False, reason_code="document_search"),
    ]
    assert awaiting_condition(req, items)
    assert not awaiting_condition(dict(description="Suministre una copia."), items)


def test_repaired_passages_require_same_literal_match():
    row, f = make_case()
    f["analysis_diagnostic"]["code"] = "validated_after_repair"
    assert evidence_partial(row["request_snapshot"], f, row["pending"])
    f["sufficiency"]["coverage"][0]["citations"][0]["quote"] = "frase inventada"
    assert evidence_partial(row["request_snapshot"], f, row["pending"]) is None


@pytest.mark.parametrize(
    ("description", "limit"),
    [
        ("¿Cuál es el plazo?", 6),
        ("Remita el artículo 14 del reglamento", 9),
        ("Informe sobre el contrato y la adición", 12),
        ("Listado de convenios", 18),
        ("", 24),
    ],
)
def test_budget(description, limit):
    request = dict(description=description)
    assert budget(request) == limit
    assert budget(request, followup=True) == min(24, limit + 4)


def test_keeps_exact_keys_contradictions_and_scope():
    rows = [dict(chunk_id=i) for i in range(24)]
    rows[19]["quote"] = "Folio 1234567"
    rows[20]["retrieval_metadata"] = dict(coverage_priority=True)
    rows[21]["retrieval_metadata"] = dict(identity_conflict=True)
    rows[22]["retrieval_metadata"] = dict(review_only=True)
    rows[23]["category"] = "case_evidence"
    copy = deepcopy(rows)
    actual = choose({"description": "Solicito copia del contrato 1234567"}, rows)
    assert len(actual) == 12
    assert [r["chunk_id"] for r in actual[-4:]] == [19, 20, 21, 23]
    assert rows == copy


def test_revalidation_makes_http_request_and_does_not_reuse_changed_data():
    calls = []

    def http(url, params, headers, timeout):
        calls.append(headers.copy())
        if len(calls) == 2:
            return SimpleNamespace(status_code=304)
        return SimpleNamespace(
            status_code=200, headers={"ETag": '"v1"'}, json=lambda: [{"n": len(calls)}]
        )

    obj = SecopIIConnector(http_get=http)
    result = obj._get_json({"k": "a"})
    result[0]["n"] = 123
    assert obj._get_json({"k": "a"}) == [dict(n=1)]
    assert calls[1]["If-None-Match"] == '"v1"'
    assert obj._get_json({"k": "b"}) == [dict(n=3)]
    assert "If-None-Match" not in calls[2]


def test_cache_is_bounded_and_returns_isolated_objects():
    store = Versions(limit=1)
    data = [{"r": 3}]
    store.store("first", data)
    data.clear()
    store.get("first").clear()
    assert store.get("first") == [dict(r=3)]
    store.store("second", {})
    assert store.get("first") is None
    expired = Versions(ttl=0)
    expired.store("x", 1)
    assert expired.get("x") is None


def test_act_requires_one_exact_designation_and_effective_date():
    effect = (
        "La presente acta surte efectos a partir del 03 de mayo de 2024, "
        "fecha en la cual el empleado público iniciará su labor."
    )
    text = (
        "ACTA DE POSESIÓN\nEn la ciudad Medellín el día 03 de mayo de 2024; se presentó a la "
        "División de "
        "Talento Humano de la Universidad de Antioquia Ana Ejemplo quien se identifica con cédula "
        "de ciudadanía número 123456789 para tomar posesión de su cargo en virtud de lo dispuesto "
        "en la Resolución Rectoral 0012 del 29 de abril de 2024.\n" + effect
    )
    act = (
        "Resolución - Decana - Facultad Central",
        "Resolución Rectoral 12 29 de abril de 2024 Nombrar a la señora Ana Ejemplo, docente.",
    )
    info, excerpt = project(text, [act])
    assert "123456789" not in excerpt and "Ana Ejemplo" in excerpt
    assert info["doc_date"] == "2024-05-03"
    assert project(text, [act, act]) is None
    assert project(text.replace("0012", "0013"), [act]) is None
    assert project(text.replace("Ana", "Otra"), [act]) is None
    source = dict(provenance_receipt=dict(origin="institutional_extract"), title=info["title"])
    assert _possession(source, effect, "2024-04-30") is None
    assert "03 de mayo" in _possession(source, effect, "2024-05-04")


def test_multiple_citations_do_not_mix_original_and_modification():
    row, finding = make_case(
        "Copia del contrato entre Minera Ejemplo y la Universidad de Prueba para Medellín.",
        "CONTRATO DE SERVICIOS ENTRE MINERA EJEMPLO Y LA UNIVERSIDAD DE PRUEBA",
        doc_family="contract_record",
    )
    original = finding["supports"][0]
    other = dict(
        original,
        source_id="b",
        chunk_id="b:1:1:1",
        quote="OTROSÍ por otro objeto.",
        doc_family="contract_change",
    )
    finding["supports"].append(other)
    finding["sufficiency"]["coverage"][0]["citations"].append(
        dict(chunk_id=other["chunk_id"], quote=other["quote"])
    )
    finding["citation_locations"].append(
        dict(
            finding["citation_locations"][0],
            source_id="b",
            chunk_id=other["chunk_id"],
            citation_index=1,
        )
    )
    assert evidence_partial(row["request_snapshot"], finding, row["pending"]) is None
    original["provenance_receipt"] = {"origin": "inventory"}
    answer = evidence_partial(row["request_snapshot"], finding, row["pending"])["draft"]
    assert len(answer["paragraphs"]) == 1 and answer["pending"]
    assert answer["paragraphs"][0]["cited_chunk_ids"] == [original["chunk_id"]]
    assert "OTROSÍ" not in answer["paragraphs"][0]["text"]


def test_onbase_delta_matches_original_without_trusting_filename(tmp_path):
    exp = tmp_path / "export"
    exp.mkdir()
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    with sqlite3.connect(corpus / "corpus_master.sqlite") as db:
        db.executescript("""
          CREATE TABLE documents (doc_id,sha256,is_latest,case_id,sensitivity);
          CREATE TABLE external_records(linked_doc_id,sha256,source_system,payload_json);
          CREATE TABLE document_locations(doc_id,is_active,collection_id,sensitivity_override);
        """)
    blob = b"%PDF-1.5 test data"
    sha = hashlib.sha256(blob).hexdigest()
    (exp / "untrusted.pdf").write_bytes(blob)
    row = dict(pedido="1234567890", codigo="OB1", sha256=sha, formato="PDF", sugerido="../x")
    manifest = exp / "documentos.jsonl"
    manifest.write_text(json.dumps(row))
    result = reconcile(exp, corpus, tmp_path / "out")
    assert result["review"] == 1
    assert (tmp_path / "out" / (sha + ".pdf")).read_bytes() == blob
    assert not (tmp_path / "x").exists()
    manifest.write_text(json.dumps(dict(row, sha256="1" * 64)))
    assert reconcile(exp, corpus, tmp_path / "absent")["missing_pdf"] == 1
    manifest.write_text(json.dumps(dict(row, codigo="../escape")))
    with pytest.raises(ValueError):
        reconcile(exp, corpus, tmp_path / "bad")
