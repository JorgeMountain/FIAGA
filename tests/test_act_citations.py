"""Una fecha cotejada localmente no sustituye el cotejo de identidad del otro original."""

from copy import deepcopy

import pytest
from test_independent_records import A, B, _identity_on_other_original

from pqrs_claro.act_citations import omitted_act_field, preserves_reading
from pqrs_claro.source_passages import PassageRange


def _omission():
    row, finding = _identity_on_other_original()
    request = row["request_snapshot"]
    field = finding["supports"].pop(0)
    header = finding["supports"][-1]
    for source in (field, header):
        source["extraction_status"] = "ready"
        source["retrieval_metadata"] = dict(
            source["retrieval_metadata"], coverage_priority=True,
            reference_date=request["reference_date"],
        )
    field.update(quote="Plazo\n" + field["quote"] + "\nImporte", line_end=13)
    aliases = {f"C{i}": source for i, source in enumerate([*finding["supports"], field], 1)}
    aspect = finding["sufficiency"]["coverage"][0]
    aspect["citations"].pop(0)
    aspect["claim"] = aspect["citations"][0]["quote"]
    return request, finding, aliases


def test_selects_only_the_matching_lines_not_the_neighbours_or_the_header_date():
    request, finding, aliases = _omission()
    before = deepcopy((request, finding, aliases))
    assert omitted_act_field(request, finding, aliases) == (
        0, PassageRange(chunk_id="C4", line_start=2, line_end=3),
    )
    assert before == (request, finding, aliases)


@pytest.mark.parametrize("reference, label, reason, expected", [
    ("El acta", "inicio", "inicio", True),
    ("El acta", "inicio", "cierre", False),
    ("El acta", "entrega", "inicio", False),
    ("El acta de inicio y cierre", "inicio", "inicio", False),
    ("El acta de entrega", "inicio", "inicio", False),
    ("El acta de conciliación", "inicio", "inicio", False),
    ("El acta y otra acta", "inicio", "inicio", False),
    ("El documento", "inicio", "inicio", False),
])
def test_abbreviated_act_needs_consistent_scope_and_original_fields(reference, label, reason,
                                                                   expected):
    request, finding, aliases = _omission()
    aspect = finding["sufficiency"]["coverage"][0]
    aspect.update(claim=f"{reference} registra la referencia {A} el 18 de marzo de 2024.",
                  aspect=f"Fecha del acta de {label}",
                  explanation=f"El original identifica el acta de {reason}.")
    assert bool(omitted_act_field(request, finding, aliases)) == expected
    aliases.pop("C4")
    assert omitted_act_field(request, finding, aliases) is None


@pytest.mark.parametrize("change", [
    "unselected", "ambiguous", "identity", "different_date", "wrong_label", "wrong_role",
    "revision", "source", "collection", "project", "pending", "shared", "claim", "control",
    "quoted", "method", "reference", "ocr", "role", "budget", "superseded", "scope",
])
def test_evidence_cannot_be_created_or_transferred(change):
    request, finding, aliases = _omission()
    field = aliases["C4"]
    summary = finding["sufficiency"]
    if change == "unselected":
        aliases.pop("C4")
    elif change == "ambiguous":
        aliases["C5"] = dict(field, chunk_id="second")
    elif change == "identity":
        field["retrieval_metadata"]["identity_conflict"] = True
    elif change == "different_date":
        field["quote"] = field["quote"].replace("18 de", "17 de")
    elif change == "wrong_label":
        field["quote"] = field["quote"].replace("suscripción", "radicación")
    elif change == "wrong_role":
        field["retrieval_metadata"]["dossier_role"] = "acta_entrega"
    elif change == "revision":
        field["extraction_revision"] = "v2"
    elif change == "source":
        field["document_id"] = "other"
    elif change == "collection":
        field["collection_id"] = "other"
    elif change == "project":
        field["title"] = field["title"].replace("14233", "54232")
    elif change == "pending":
        summary["requirement_checks"][0]["status"] = "pending"
    elif change == "shared":
        summary["requirement_checks"][1]["coverage_indexes"].append(0)
    elif change == "claim":
        aspect = summary["coverage"][0]
        aspect["claim"] = aspect["claim"].replace(A, B)
    elif change == "control":
        finding["missing"][0]["linked_source_ids"] = ["act"]
    elif change == "quoted":
        finding["supports"].append(field)
    elif change == "method":
        field["method"] = "ocr"
    elif change == "reference":
        request["reference_date"] = "2024-03-16"
    elif change == "ocr":
        field["needs_review"] = True
    elif change == "role":
        aliases["C3"]["role"] = "document"
    elif change == "budget":
        finding["supports"].extend([field] * 5)
    elif change == "superseded":
        field["validity"] = "superseded"
    else:
        field["case_id"] = "other"
    assert omitted_act_field(request, finding, aliases) is None


def test_any_change_to_original_analysis_or_controls_discards_local_enrichment():
    _, finding, aliases = _omission()
    finding["gap_decisions"] = []
    after = deepcopy(finding)
    after["supports"].append(aliases["C4"])
    aspect = after["sufficiency"]["coverage"][0]
    aspect["citations"].append(dict(chunk_id=aliases["C4"]["chunk_id"]))
    assert preserves_reading(finding, after, 0)
    aspect["claim"] = "Una conclusión diferente"
    assert not preserves_reading(finding, after, 0)
    aspect["claim"] = finding["sufficiency"]["coverage"][0]["claim"]
    after["missing"] = []
    assert not preserves_reading(finding, after, 0)
