"""Parciales deterministas con referencias y brechas comprobables."""

from copy import deepcopy

import pytest
from test_draft_service_api import draft_app, prepared_case, ready_map  # noqa: F401
from test_preparation import wait
from test_review_service_api import FakeReviewEngine, approve, assess, save

from pqrs_claro.annexes import plan_annexes
from pqrs_claro.draft_service import DraftService
from pqrs_claro.request_requirements import build_requirements

ACT = (
    "RESOLUCIÓN RECTORAL 00017 17 de abril de 2024\n"
    "ARTÍCULO SEGUNDO. Designar a la señora Ana Ejemplo, identificada con cédula 987654321, "
    "para que desempeñe el cargo de Directora de la Escuela, con la remuneración correspondiente."
)
ARTICLE = (
    "ARTÍCULO 15. Las actividades requieren matrícula del estudiante y autorización "
    "previa del comité académico."
)
QUESTION = "Indique la identificación de la Directora de la Escuela y el acto de designación."


def attach(finding, request, source, *, supported=False):
    reqs = request["request_requirements"]
    finding.update(
        status="needs_evidence",
        request_id=request["id"],
        supports=[source],
        missing=[
            dict(
                kind="fact",
                reason_code="fact_confirmation",
                basis="content_gap",
                description="Comprobar el hecho específico solicitado.",
                affected_claim="Aplicación al expediente.",
                why_unresolved="Falta una constancia individual.",
            )
        ],
        sufficiency=dict(
            request_requirements=reqs,
            coverage=[
                dict(
                    use="attributed_content",
                    claim="Texto del lector que jamás debe pasar al borrador.",
                    citations=[dict(chunk_id=source["chunk_id"], quote=source["quote"])],
                )
            ],
            requirement_checks=[
                dict(
                    requirement_id=r["id"],
                    status="supported" if supported else "pending",
                    coverage_indexes=[0],
                )
                for r in reqs
            ],
        ),
        analysis_diagnostic=dict(code="validated"),
        citation_locations=[
            dict(
                kind="coverage",
                aspect_index=0,
                citation_index=0,
                chunk_id=source["chunk_id"],
                source_id=source["source_id"],
                page=source["page"],
                chunk_line_start=source["line_start"],
                chunk_line_end=source["line_end"],
                passage_line_start=1,
                passage_line_end=len(source["quote"].splitlines()),
            )
        ],
    )


def make_case(query=QUESTION, text=ACT, **changes):
    request = dict(
        id="P1",
        description=query,
        reference_date="2024-05-01",
        case_id="test",
        allowed_collection_ids=["public"],
    )
    request["request_requirements"] = build_requirements(request)
    source = dict(
        category="historical_attachment",
        doc_family="institutional_act",
        role="historical_evidence",
        case_id=None,
        collection_id="public",
        source_id="s",
        chunk_id="s:1:1:2",
        is_latest=True,
        needs_review=False,
        method="native",
        quote=text,
        page=1,
        line_start=1,
        line_end=len(text.splitlines()),
    )
    source.update(changes)
    finding = {}
    attach(finding, request, source)
    row = dict(request_snapshot=request, pending=deepcopy(finding["missing"]), paragraphs=[])
    return row, finding


def test_appointment_preserves_limits_without_publishing_identity_number():
    row, f = make_case()
    opt = DraftService._draft_option(row, f)
    assert opt["checks"]["status"] == "needs_changes"
    draft = opt["draft"]
    assert draft["evidence_partial"] and draft["status"] == "needs_evidence"
    assert draft["pending"] == row["pending"]
    (p,) = draft["paragraphs"]
    assert p["cited_chunk_ids"] == ["s:1:1:2"]
    assert "Ana Ejemplo" in p["text"] and "Directora" in p["text"]
    assert "00017" in p["text"] and "Queda por comprobar" in p["text"]
    assert all(x not in p["text"] for x in ("987654321", "remuneración", "Texto del lector"))


@pytest.mark.parametrize(
    "change",
    [
        {"doc_family": "institutional_locator"},
        {"category": "historical_response"},
        {"category": "historical_petition"},
        {"origin_case_id": "other"},
        {"collection_id": "other"},
        {"case_id": "other"},
        {"needs_review": True},
        {"retrieval_metadata": {"review_only": True}},
        {"method": "ocr"},
        {"is_latest": False},
        {"role": "antecedent", "category": "historical_response"},
        {"text": ACT.replace("Directora", "Rectora")},
        {"text": ACT.replace("2024", "2025")},
    ],
)
def test_no_cross_case_or_unsupported_inference(change):
    row, f = make_case(**change)
    assert not DraftService._ready_for_draft(row, f)


@pytest.mark.parametrize(
    "change", ["quote", "range", "alias", "point", "check", "stage", "gap", "edited", "resolved"]
)
def test_never_replace_a_decision_or_accept_an_unverified_quote(change):
    row, f = make_case()
    if change == "quote":
        f["sufficiency"]["coverage"][0]["citations"][0]["quote"] += "Falso"
    elif change == "range":
        f["citation_locations"][0]["passage_line_end"] = 1
    elif change == "alias":
        f["citation_locations"][0]["source_id"] = "other"
    elif change == "point":
        f["request_id"] = "P2"
    elif change == "check":
        f["sufficiency"]["requirement_checks"] = []
    elif change == "stage":
        f["analysis_diagnostic"]["code"] = "citation_validation_failed"
    elif change == "gap":
        row["pending"][0]["basis"] = "contradiction"
    elif change == "edited":
        row["edited_by"] = "Persona revisora"
    else:
        row["pending"].append({"resolution": {"action": "resolved"}})
    assert not DraftService._ready_for_draft(row, f, allow_advisory_checks=True)


def test_exact_article_without_deducing_application_or_equating_different_norms():
    row, f = make_case(
        "¿Se autoriza al personal a sustituir al estudiante según el artículo 15 "
        "del Reglamento de Pregrado?",
        ARTICLE,
        category="institutional_norm",
        role="rule",
        doc_family="norm",
        title="Reglamento estudiantil de Pregrado",
        validity="current",
    )
    result = DraftService._draft_option(row, f)["draft"]
    assert "ARTÍCULO 15." in result["paragraphs"][0]["text"]
    assert "no acredita una autorización" in result["paragraphs"][0]["text"]
    f["supports"][0]["title"] = "Estatuto de personal"
    assert not DraftService._ready_for_draft(row, f)
    row, f = make_case(
        QUESTION, ARTICLE, category="institutional_norm", role="rule", doc_family="norm"
    )
    assert not DraftService._ready_for_draft(row, f)


def test_contract_heading_is_a_candidate_only():
    row, f = make_case(
        "Solicito copia del contrato entre Minera Ejemplo y la Universidad "
        "de Prueba para Medellín.",
        "CONTRATO DE SERVICIOS ENTRE MINERA EJEMPLO Y LA UNIVERSIDAD DE PRUEBA",
        doc_family="contract_record",
    )
    draft = DraftService._draft_option(row, f)["draft"]
    assert "MINERA EJEMPLO" in draft["paragraphs"][0]["text"]
    assert "debe verificarse" in draft["paragraphs"][0]["text"]


def test_catalog_family_and_cited_header_without_fixed_counterparty():
    heading = "CONVENIO DE COOPERACIÓN ENTRE MINERA EJEMPLO Y LA FUNDACIÓN CENTRAL"
    row, f = make_case(
        "Solicito copia del convenio entre Minera Ejemplo y la Fundación Central.",
        heading,
        doc_family="contract_record",
    )
    paragraph = DraftService._draft_option(row, f)["draft"]["paragraphs"][0]
    assert heading in paragraph["text"] and "debe verificarse" in paragraph["text"]
    candidate, finding = make_case(
        row["request_snapshot"]["description"],
        heading.replace("MINERA EJEMPLO", "MINERA DISTINTA"),
        doc_family="contract_record",
    )
    draft = DraftService._draft_option(candidate, finding)["draft"]
    assert "no confirma la identidad de las partes" in draft["paragraphs"][0]["text"]
    assert draft["status"] == "needs_evidence" and draft["pending"]
    for text, page in (
        (heading, 2),
        ("CONVENIO DE COOPERACIÓN ENTRE MINERA DISTINTA Y LA FUNDACIÓN SUR", 1),
        (heading + " NIT 777", 1),
        ("CONVENIO BORRADOR ENTRE MINERA EJEMPLO Y LA FUNDACIÓN CENTRAL", 1),
    ):
        bad, finding = make_case(
            row["request_snapshot"]["description"], text, doc_family="contract_record", page=page
        )
        assert not DraftService._ready_for_draft(bad, finding)


@pytest.mark.parametrize(
    ("name", "title", "meta", "valid"),
    [
        ("del Manual de Matrícula", "Manual de Matrícula", {"article_number": "15"}, True),
        ("del Manual de Matrícula", "Manual de Contratación", {}, False),
        ("del Manual de Matrícula", "Manual de Matrícula", {"article_number": "18"}, False),
        (
            "del Manual de Matrícula", "Manual de Matrícula",
            {"article_status": "derogado_o_suprimido"}, False,
        ),
        ("de la Ley 123 de 2019", "Ley 123 de 2019", {}, True),
        ("de la Ley 123 de 2019", "Ley 123 de 2023", {}, False),
        ("de la Ley 123 de 2019", "Circular sobre la Ley 123 de 2019", {}, False),
        ("", "Manual de Matrícula", {}, False),
    ],
)
def test_article_requires_catalog_identity_and_consistent_unit(name, title, meta, valid):
    row, f = make_case(
        f"¿Qué autorización requiere el estudiante según el artículo 15 {name}?",
        ARTICLE,
        category="institutional_norm",
        role="rule",
        doc_family="norm",
        title=title,
        validity="current",
        retrieval_metadata=meta,
    )
    assert DraftService._ready_for_draft(row, f) is valid


def test_possession_requires_one_explicit_effective_date_in_the_cited_line():
    source = dict(
        provenance_receipt={"origin": "institutional_extract"},
        title="Acta de posesión del 2024-04-18",
        retrieval_metadata={"issued_on": "2024-04-18"},
    )
    text = "El acta rige desde el 18 de abril de 2024."
    row, f = make_case(text=text, **source)
    paragraph = DraftService._draft_option(row, f)["draft"]["paragraphs"][0]
    assert "rige desde el 18 de abril" in paragraph["text"]
    assert "pendiente" in paragraph["text"]
    for invalid in (
        "El acta se firmó el 18 de abril de 2024.",
        "El acta no rige desde el 18 de abril de 2024.",
        "El acta rige desde el 19 de abril de 2024.",
        text + " Se corrige al 20 de abril de 2024.",
    ):
        bad, finding = make_case(text=invalid, **source)
        assert not DraftService._ready_for_draft(bad, finding)
    f["supports"][0]["retrieval_metadata"]["issued_on"] = "2024-04-20"
    assert not DraftService._ready_for_draft(row, f)


def test_review_keeps_the_unanswered_point_and_does_not_automatically_attach(draft_app):  # noqa: F811
    app, client, engine, _ = draft_app
    case, _ = prepared_case(app, count=1)
    app.state.sources.assessor = object()
    app.state.reviews.engine = FakeReviewEngine()
    req = case["identification"]["requests"][0]
    req = {**req, "request_requirements": build_requirements(req)}
    # Incorporar una fuente del propio expediente para comprobar ambas lecturas.
    source = app.state.library.add(
        "acta.txt",
        b"El registro de requisitos institucionales se abre el quince de enero.",
        category="case_evidence",
        case_id=case["id"],
        origin="Prueba",
        title="Acta",
    )

    run = ready_map(app, case)
    _, chunks = app.state.library.snapshot(case["id"])
    fact = next(r for r in chunks if r["source_id"] == source["id"])
    attach(run["results"][0], req, {**fact, "role": "fact"}, supported=True)
    run["results"][0]["missing"].append(
        dict(
            kind="document",
            reason_code="document_search",
            basis="unavailable_document",
            description="Localizar la resolución que aprobó los requisitos.",
        )
    )
    app.state.library.save_run(run)
    prefix = f"/api/cases/{case['id']}"
    response = client.post(prefix + "/preparation", json={"version": case["version"]})
    assert response.status_code == 202, response.text
    job = wait(app, client, case["id"])
    assert job["status"] == "waiting_review" and job["waiting_request_ids"] == ["P1"], job
    row = client.get(prefix + "/review").json()["requests"][0]
    assert not engine.calls and row["evidence_partial"] and not row["approval"]
    assert row["paragraphs"] and row["paragraphs"][0]["cited_chunk_ids"] == [fact["chunk_id"]]
    assert "quince de enero" in row["paragraphs"][0]["text"]
    assert row["pending"] and all(not p["resolution"] for p in row["pending"])
    assert not plan_annexes(app.state.library, case["id"], [row]).defaults
    checked = assess(app, client, case, row)
    assert checked["status"] == "needs_evidence", checked.get("error")
    assert approve(client, case, checked).status_code == 409
    gap = next(p for p in checked["pending"] if p["kind"] == "document")
    rejected = save(
        client,
        case,
        checked,
        resolutions=[
            dict(
                pending_id=gap["id"],
                action="resolved",
                cited_chunk_ids=[fact["chunk_id"]],
                note="Se intenta usar una mención sin tener la resolución.",
            )
        ],
    )
    assert rejected.status_code in (400, 422) and "Localiza el documento" in rejected.text
    edited = save(
        client,
        case,
        checked,
        paragraphs=[{**checked["paragraphs"][0], "text": "Texto editado y pendiente."}],
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["pending"] == checked["pending"] and not edited.json()["approval"]
    assert not DraftService._ready_for_draft(edited.json(), run["results"][0], force_redraft=True)
