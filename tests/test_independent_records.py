"""Los controles de una cláusula no se atribuyen al resto del documento."""

from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_contrast_records import A, B, _example, _partial

from pqrs_claro.draft_service import DraftService
from pqrs_claro.evidence_contract import source_version
from pqrs_claro.storage import Conflict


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


def _identity_on_other_original():
    row, finding = _fields("contradiction")
    sources = finding["supports"]
    for s in sources:
        s["extraction_revision"] = "v1"
        s.setdefault("retrieval_metadata", {})["contract_match"] = "project_only"
    context, annex = sources[1:3]
    annex["document_id"] = context["document_id"]
    for p in [row["pending"][0], finding["missing"][0]]:
        p.update(reason_code="source_identity", linked_chunk_ids=["annex-id"],
                 source_versions=[source_version(annex)])
    finding["sufficiency"]["evaluated_gaps"][0].update(
        reason_code="source_identity", source_chunk_ids=["annex-id"], stage="evidence",
    )
    return row, finding


def _reconciled_act(change="", *, identity=False):
    row, finding = _identity_on_other_original() if identity else _fields()
    request = row["request_snapshot"]
    for support in finding["supports"]:
        support.update(extraction_revision="v1", extraction_status="ready")
        support["retrieval_metadata"] = dict(
            support.get("retrieval_metadata", {}), doc_family=support["doc_family"],
            lane="documental", contract_match="project_only", contract_refs=[A],
        )
    # La lectura conoce el rol. La biblioteca vuelve a entregar únicamente los originales.
    chunks = deepcopy(finding["supports"])
    for source in chunks:
        source["lane"] = "documental"
        source.pop("retrieval_metadata")
        source.pop("role")
    linked = ["public"]
    field = chunks[0]
    metadata = finding["supports"][0]["retrieval_metadata"]
    if change == "revoked":
        linked = []
    elif change in ("version", "sha256", "document_id", "collection_id", "case_id",
                    "extraction_revision", "doc_family"):
        field[change] = "other"
    elif change == "role":
        metadata["dossier_role"] = "acta_entrega"
    elif change == "lane":
        metadata["lane"] = "tabular"
    elif change == "title":
        field["title"] = field["title"].replace("inicio", "entrega")
    elif change in ("unverified", "exact"):
        metadata["contract_match"] = change
    elif change == "live":
        field["retrieval_metadata"] = {"contract_match": "unverified"}
    elif change == "annex":
        finding["supports"][1]["retrieval_metadata"]["contract_refs"] = [B]
    elif change:
        metadata[change] = True
    case = dict(status="confirmed", version=1, identification={"requests": [request]})
    lib = SimpleNamespace(
        lock=nullcontext(), snapshot=lambda *a, **kw: ([], chunks),
        linked_collections=lambda _: linked, corpus=object(),
    )
    service = SimpleNamespace(
        library=lib, cases=SimpleNamespace(original=lambda _: None),
        _current=lambda _: (case, {"results": [finding]}, "version", True),
    )
    _, _, rows, _, _ = DraftService._inputs_with_chunks(service, request["case_id"], 1)
    current = rows[request["id"]]
    row["available_supports"] = current["supports"]
    return row, current


@pytest.mark.parametrize("identity", [True, False])
def test_reconciled_act_keeps_its_role_but_not_an_identity_decision(identity):
    row, finding = _reconciled_act(identity=identity)
    field, context, _, header = finding["supports"]
    for source in (field, header):
        assert source["retrieval_metadata"] == dict(
            dossier_role="acta_inicio", contract_match="project_only", contract_refs=[A],
        )
    assert context["retrieval_metadata"] == {"contract_refs": [A]}
    result, text = _partial(row, finding)
    assert A in text and "18 de marzo de 2024" in text
    assert result["draft"]["paragraphs"][0]["cited_chunk_ids"] == ["header", "act-id"]


@pytest.mark.parametrize("change", [
    "revoked", "document_id", "collection_id", "case_id", "extraction_revision", "doc_family",
    "role", "title", "lane", "identity_conflict", "mention_only", "review_only", "partial_extract",
    "unverified", "exact", "live", "annex",
])
def test_reconciled_act_never_recovers_a_role_across_a_restriction(change):
    row, finding = _reconciled_act(change)
    meta = finding["supports"][0].get("retrieval_metadata", {})
    if change in ("identity_conflict", "mention_only", "review_only", "partial_extract"):
        assert meta[change]
    if change in ("unverified", "live"):
        assert meta["contract_match"] == "unverified"
    if change != "annex":
        assert "dossier_role" not in meta
    assert not DraftService._draft_option(row, finding)


@pytest.mark.parametrize("change", ["version", "sha256"])
def test_reconciled_act_still_rejects_another_original(change):
    with pytest.raises(Conflict, match="Una cita"):
        _reconciled_act(change)


def test_only_literal_fields_from_a_different_original_when_identity_is_pending():
    row, finding = _identity_on_other_original()
    result, text = _partial(row, finding)
    assert A in text and "18 de marzo de 2024" in text
    assert "BUPPE" not in text and "suscribieron" not in text
    assert "pendiente confirmar si el documento corresponde" in text
    assert result["draft"]["paragraphs"][0]["cited_chunk_ids"] == ["header", "act-id"]
    assert result["draft"]["pending"][0]["reason_code"] == "source_identity"


@pytest.mark.parametrize("change", [
    "shared_hash", "shared_document", "missing_version", "source", "revision", "mismatch",
    "range", "other_control", "own_identity", "different_contract", "ambiguous", "unresolved",
    "no_header", "no_scope", "no_cutoff", "table",
])
def test_identity_never_falls_back_to_a_disputed_source_or_unsupported_inference(change):
    row, finding = _identity_on_other_original()
    primary, _, annex, header = finding["supports"]
    control = row["pending"][0]
    if change == "shared_hash":
        primary["sha256"] = header["sha256"] = annex["sha256"]
    elif change == "shared_document":
        primary["document_id"] = header["document_id"] = annex["document_id"]
    elif change == "missing_version":
        control.pop("source_versions")
    elif change == "source":
        control["linked_source_ids"] = ["act"]
    elif change == "revision":
        primary["extraction_revision"] = "v2"
    elif change == "mismatch":
        finding["sufficiency"]["evaluated_gaps"][0]["reason_code"] = "fact_confirmation"
    elif change == "range":
        finding["citation_locations"][0]["passage_line_end"] = 1
    elif change == "other_control":
        row["pending"].append({**control, "reason_code": "provenance"})
    elif change == "own_identity":
        control.update(linked_source_ids=["act"], linked_chunk_ids=["act-id"],
                       source_versions=[source_version(primary)])
        finding["sufficiency"]["evaluated_gaps"][0]["source_chunk_ids"] = ["act-id"]
    elif change == "different_contract":
        header["title"] = header["title"].replace(A, B)
    elif change == "ambiguous":
        primary["retrieval_metadata"]["identity_conflict"] = True
    elif change == "unresolved":
        finding["sufficiency"]["requirement_checks"][0]["status"] = "pending"
    elif change == "no_header":
        finding["sufficiency"]["coverage"][0]["citations"].pop()
        finding["citation_locations"].pop()
    elif change == "no_scope":
        header["collection_id"] = "private"
    elif change == "no_cutoff":
        row["request_snapshot"].pop("reference_date")
    else:
        finding["tabular_result"] = {"mode": "records"}
    assert not DraftService._draft_option(row, finding)
