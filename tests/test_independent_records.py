"""Los controles de una cláusula no se atribuyen al resto del documento."""

import pytest
from test_contrast_records import A, B, _example, _partial

from pqrs_claro.draft_service import DraftService


def _documents(*, date="18 de marzo de 2024", extra="", role="inicio", change=False):
    project = "BUPPE2024-14233"
    act = f"Acta de inicio {project} {A}"
    title = f"Convenio {project} {A}"
    query = (f"Indique número de convenio y fecha del acta de inicio para {project} "
             "y qué estipula el anexo.")
    primary = ("Fecha: 18-03-2024\nACTA DE INICIO\nContrato No. " + A if change else
               "Fecha de suscripción del             18 de marzo de 2024\nacta de inicio")
    row, finding = _example(query, [
        ("act", act, primary),
        ("context", title, f"El {date} suscribieron el acta de {role} del convenio {A}{extra}."),
        ("annex", title, "Se mencionan dos números de modificación incompatibles."),
    ])
    summary = finding["sufficiency"]
    summary["coverage_complete"] = False
    main = summary["coverage"][0]
    main["application"] = {"status": "not_requested"}
    summary["coverage"].append(dict(main, citations=[main["citations"].pop()]))
    finding["citation_locations"][2].update(aspect_index=1, citation_index=0)
    for i, check in enumerate(summary["requirement_checks"]):
        check.update(coverage_indexes=[i], status="pending" if i else "supported",
                     missing_indexes=[0] if i else [])
    source, context, annex = finding["supports"]
    source.update(doc_family="act", retrieval_metadata={"dossier_role": "acta_inicio"})
    context.update(doc_family="contract_record")
    annex.update(doc_family="contract_record", source_id="context", sha256=context["sha256"])
    finding["citation_locations"][2]["source_id"] = "context"
    for gap in [row["pending"][0], finding["missing"][0]]:
        gap.update(linked_chunk_ids=["context-id", "annex-id"], linked_source_ids=["context"])
    summary["evaluated_gaps"] = [
        dict(basis="contradiction", source_chunk_ids=["context-id", "annex-id"])
    ]
    return row, finding


def test_independent_record_preserves_literal_context_and_all_open_checks():
    row, finding = _documents()
    result, text = _partial(row, finding)
    assert finding["supports"][1]["quote"].rstrip(".") in text
    assert "incompatibles" not in text
    assert result["draft"]["paragraphs"][0]["cited_chunk_ids"] == ["context-id", "act-id"]
    assert result["draft"]["pending"][0]["blocks_approval"]


def test_reuses_header_only_with_its_caution_and_own_reference():
    row, finding = _documents(date="10 de abril de 2024", change=True)
    result, text = _partial(row, finding)
    assert "18-03-2024" in text and "no confirma" in text and "abril" not in text
    assert result["draft"]["paragraphs"][0]["cited_chunk_ids"] == ["act-id"]


@pytest.mark.parametrize("change", [
    "date", "scope", "identity", "catalog", "possible_other", "project", "locator",
    "shared", "role", "unresolved", "personal", "tamper", "detached", "primary", "context",
])
def test_unverified_or_disputed_material_cannot_enter_an_independent_paragraph(change):
    opts = {"date": {"date": "11 de marzo de 2024"}, "role": {"role": "cierre"},
            "personal": {"extra": ", cuenta bancaria 87654321"},
            "context": {"extra": ", según la modificación en discusión"}}
    row, finding = _documents(**opts.get(change, {}))
    source, context, _ = finding["supports"]
    summary = finding["sufficiency"]
    if change == "scope":
        context["case_id"] = "other"
    elif change == "identity":
        context["sha256"] = source["sha256"]
    elif change == "catalog":
        context["title"] = context["title"].replace(A, B)
    elif change == "possible_other":
        source["retrieval_metadata"]["contract_refs"] = [B]
    elif change == "project":
        context["title"] = context["title"].replace("14233", "54232")
    elif change == "locator":
        context["doc_family"] = "institutional_locator"
    elif change == "shared":
        summary["requirement_checks"][1]["coverage_indexes"].append(0)
    elif change == "unresolved":
        summary["coverage"][0]["application"]["status"] = "unresolved"
    elif change == "tamper":
        finding["citation_locations"][0]["passage_line_end"] = 1
    elif change == "detached":
        summary["evaluated_gaps"][0]["source_chunk_ids"] = ["annex-id"]
    elif change == "primary":
        row["pending"][0]["linked_chunk_ids"].append("act-id")
        summary["evaluated_gaps"][0]["source_chunk_ids"].append("act-id")
    assert not DraftService._draft_option(row, finding)


def _fields(basis="content_gap", *, changed=False):
    row, finding = _documents()
    summary = finding["sufficiency"]
    primary = finding["supports"][0]
    location = finding["citation_locations"][0]
    header = dict(primary, quote=f"ACTA DE INICIO\nContrato No. {A}", chunk_id="header")
    finding["supports"].append(header)
    finding["citation_locations"].append(dict(location, chunk_id="header", citation_index=2))
    primary.update(line_start=10, line_end=11)
    location.update(chunk_line_start=10, chunk_line_end=11)
    citations = summary["coverage"][0]["citations"]
    citations.append(dict(chunk_id="header", quote=header["quote"]))
    # El contexto es solo un extracto y no hay una frase completa para transcribir.
    context = finding["supports"][1]
    context["quote"] = citations[1]["quote"] = context["quote"].rstrip(".")
    for gap in (row["pending"][0], finding["missing"][0], summary["evaluated_gaps"][0]):
        gap["basis"] = basis
    if changed:
        summary["requirement_checks"][1].update(missing_indexes=[], uncertainty_indexes=[0])
        summary["evaluated_gaps"] = []
        summary["uncertainties"] = [dict(
            basis=basis, requirement_ids=["R2"], coverage_indexes=[1],
            passages=[dict(chunk_id="annex-id"), dict(chunk_id="context-id")],
        )]
        summary["coverage"][1]["application"] = dict(status="unresolved", uncertainty_indexes=[0])
    return row, finding


@pytest.mark.parametrize("basis", ["content_gap", "contradiction", "unavailable_document"])
@pytest.mark.parametrize("changed", [False, True])
def test_verified_fields_do_not_depend_on_the_reason_for_a_different_open_point(basis, changed):
    row, finding = _fields(basis, changed=changed)
    result, text = _partial(row, finding)
    assert "18 de marzo de 2024" in text and A in text and "fecha de suscripción" in text
    assert "inicio efectivo" not in text and "anexo" not in text
    assert result["draft"]["paragraphs"][0]["cited_chunk_ids"] == ["header", "act-id"]


@pytest.mark.parametrize("change", [
    "version", "identity", "document", "different_day", "future", "range", "gap", "role",
    "no_label", "wrong_case", "linked_uncertainty",
])
def test_no_merging_fields_across_documents_or_inferring_signature_from_heading(change):
    row, finding = _fields(changed=change == "linked_uncertainty")
    summary = finding["sufficiency"]
    primary, _, _, header = finding["supports"]
    if change == "version":
        header["version"] += 1
    elif change == "identity":
        header["sha256"] = "b" * 64
    elif change == "document":
        header["document_id"] = "other"
    elif change == "different_day":
        primary["quote"] = primary["quote"].replace("18 de marzo", "21 de marzo")
    elif change == "future":
        row["request_snapshot"]["reference_date"] = "2024-03-17"
    elif change == "range":
        finding["citation_locations"][-1]["passage_line_end"] = 1
    elif change == "gap":
        summary["requirement_checks"][0]["status"] = "pending"
    elif change == "role":
        header["retrieval_metadata"] = {"dossier_role": "acta_entrega"}
    elif change == "no_label":
        primary["quote"] = primary["quote"].replace("suscripción", "radicación")
        summary["coverage"][0]["citations"][0]["quote"] = primary["quote"]
    elif change == "wrong_case":
        header["case_id"] = "different"
    else:
        summary["uncertainties"][0]["requirement_ids"].append("R1")
    assert not DraftService._draft_option(row, finding)
