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
