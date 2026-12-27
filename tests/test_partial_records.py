"""El parcial muestra campos citados sin convertir vacíos en hechos ni en entregas."""

from copy import deepcopy

import pytest
from test_evidence_partial import ARTICLE, make_case
from test_evidence_partial_passages import cite

from pqrs_claro.claim_grounding import grounding
from pqrs_claro.draft_service import DraftService
from pqrs_claro.review_service import ReviewService

CODE = "CO1.PCCNTR.123459"
PROJECT = "ASCON23-999"


def paragraph(row, finding):
    option = DraftService._draft_option(row, finding, allow_advisory_checks=True)
    draft = option["draft"]
    assert draft["status"] == "needs_evidence" and draft["evidence_partial"]
    assert draft["pending"] == row["pending"] and option["checks"]["status"] == "needs_changes"
    audit = grounding(finding, draft["paragraphs"], request=row["request_snapshot"])
    assert audit.statements and not audit.validate()[1]
    (p,) = draft["paragraphs"]
    assert "Texto del lector" not in p["text"]
    return p


def norm():
    row, finding = make_case(
        "¿Qué autorización requiere el estudiante según los artículos 15 y 16 de la "
        "Resolución Rectoral 82 del 11 de abril de 2024?",
        ARTICLE, title="RR82_reglamento", category="institutional_norm", doc_family="norm",
        role="rule", validity="current", sha256="a" * 64, version=1, page=3,
    )
    source = finding["supports"][0]
    header = dict(source, page=1, chunk_id="s:1:1:1", quote=(
        "RESOLUCIÓN RECTORAL 82 11 de abril de 2024"
    ))
    finding["supports"].append(header)
    finding["sufficiency"]["coverage"][0]["citations"].append(
        dict(chunk_id=header["chunk_id"], quote=header["quote"])
    )
    finding["citation_locations"].append(
        dict(finding["citation_locations"][0], page=1, chunk_id=header["chunk_id"],
             citation_index=1)
    )
    return row, finding


def test_article_list_uses_two_separate_citations_without_inventing_the_second_article():
    row, finding = norm()
    p = paragraph(row, finding)
    assert p["cited_chunk_ids"] == ["s:1:1:1", "s:1:1:2"]
    assert "RESOLUCIÓN RECTORAL 82" in p["text"] and "ARTÍCULO 15." in p["text"]
    assert "16" not in p["text"]


@pytest.mark.parametrize("change", ["date", "sha", "alias", "version", "page", "old", "number"])
def test_header_is_not_a_hint_from_another_source_version_or_article(change):
    row, finding = norm()
    source, header = finding["supports"]
    if change in ("date", "number"):
        before, after = ("11", "12") if change == "date" else ("82", "80")
        header["quote"] = header["quote"].replace(before, after)
        finding["sufficiency"]["coverage"][0]["citations"][1]["quote"] = header["quote"]
    elif change == "page":
        header["page"] = finding["citation_locations"][1]["page"] = 2
    elif change == "alias":
        source["title"] = header["title"] = "RR97_reglamento"
    elif change == "old":
        source["retrieval_metadata"] = {"article_status": "derogado_o_suprimido"}
    elif change == "version":
        header["version"] = 2
    else:
        header["sha256"] = "b" * 64
    assert not DraftService._draft_option(row, finding)


def test_catalog_separators_preserve_the_year_and_the_requested_edition():
    row, finding = make_case(
        "Indique la autorización del estudiante según el artículo 15 del Acuerdo Superior 3 "
        "de 1999, edición al 11 de enero de 2023.",
        ARTICLE, category="institutional_norm", role="rule", doc_family="norm",
        title="Acuerdo Superior 3 · 1999 · Edición al 11 de enero de 2023",
        retrieval_metadata={"article_number": "15", "article_status": "vigente"},
    )
    assert "ARTÍCULO 15." in paragraph(row, finding)["text"]
    source = finding["supports"][0]
    title = source["title"]
    for year in ("1999", "2023"):
        source["title"] = title.replace(year, "2022")
        assert not DraftService._draft_option(row, finding)


def receipt():
    row, finding = make_case(
        f"Indique el estado, valor, objeto y firma del convenio {CODE}.",
        f"ID del contrato SECOP II: {CODE}\nEntidad contratante: Empresa (NIT 123456789)\n"
        "Estado del contrato: Terminado\nValor del contrato: $230.000.000 COP\n"
        "Fecha de firma: 2021-03-05\nObjeto del contrato:\nAdecuar las sedes\n"
        "con excepción de la sede central.",
        category="case_evidence", case_id="test", collection_id=None, doc_family=None, role="fact",
        origin="SECOP II (datos.gov.co) · consulta oficial", version=1,
    )
    finding["secop_lookups"] = [dict(source_id="s", query=CODE, status="verified", version=1)]
    finding["sufficiency"]["coverage"][0]["application"] = dict(status="not_requested")
    cite(finding, (1, 3), (4, 4), (6, 8))
    return row, finding


def test_official_fields_only_from_authorized_lines_with_separate_passages():
    row, finding = receipt()
    original = deepcopy((row, finding))
    text = paragraph(row, finding)["text"]
    assert CODE in text and "Terminado" in text and "$230.000.000 COP" in text
    assert "Adecuar las sedes con excepción de la sede central." in text
    assert "NIT" not in text and "123456789" not in text and "firma" not in text
    assert original == (row, finding)
    cite(finding, (1, 3), (6, 7), (8, 8))
    text = paragraph(row, finding)["text"]
    assert "Terminado" in text and "230" not in text and "Adecuar" not in text


@pytest.mark.parametrize("change", [
    "id_missing", "different_contract", "other_case", "old_version", "ambiguous",
    "missing_lookup", "duplicated", "disputed", "unclear", "no_line", "scope", "table",
])
def test_no_receipt_as_unrestricted_text_or_source_for_disputed_claims(change):
    row, finding = receipt()
    log = finding["secop_lookups"][0]
    source = finding["supports"][0]
    if change == "id_missing":
        cite(finding, (2, 8))
    elif change == "different_contract":
        log["query"] = CODE + "1"
    elif change == "old_version":
        log["version"] = 2
    elif change == "other_case":
        source["case_id"] = "otro"
    elif change == "ambiguous":
        log["status"] = "ambiguous"
    elif change == "missing_lookup":
        finding.pop("secop_lookups")
        finding["sufficiency"]["requirement_checks"][0]["status"] = "supported"
    elif change == "duplicated":
        finding["secop_lookups"].append(deepcopy(log))
    elif change == "disputed":
        finding.update(secop_pending=True, checks=[dict(basis="contradiction")])
    elif change == "unclear":
        row["pending"][0]["linked_source_ids"] = [source["source_id"]]
    elif change == "scope":
        finding["sufficiency"]["coverage"][0]["application"]["status"] = "unresolved"
    elif change == "table":
        source.update(lane="tabular")
    else:
        finding["citation_locations"][0]["passage_line_end"] = 4
    assert not DraftService._draft_option(row, finding)


def record(query, quote, **kwargs):
    row, finding = make_case(query, quote, **kwargs)
    finding["sufficiency"]["coverage"][0]["application"] = dict(status="not_requested")
    return row, finding


def test_header_dates_are_not_signature_or_execution_dates():
    row, finding = record(
        f"¿Cuál es la fecha del acta de inicio del proyecto {PROJECT}?",
        f"Radicado 123456789\nFecha: 15-01-2024\nACTA DE INICIO\nContrato No. {CODE}",
        title=f"Acta de inicio {PROJECT} {CODE}", doc_family="act",
    )
    assert not DraftService._draft_option(row, finding)
    finding["sufficiency"]["requirement_checks"][0]["status"] = "supported"
    text = paragraph(row, finding)["text"]
    assert "15-01-2024" in text and CODE in text and "no confirma" in text
    assert "123456789" not in text and "se firmó" not in text
    cite(finding, (3, 4))
    assert not DraftService._draft_option(row, finding)
    cite(finding, (1, 4))
    finding["supports"][0]["title"] += "1"
    assert not DraftService._draft_option(row, finding)


def test_complete_paragraph_with_same_project_and_provenance_only():
    def example(number="23-999", end=".", receipt=True):
        return record(
            f"¿Hay prórroga para el proyecto {PROJECT}?",
            f"2. Se autorizó una prórroga para el proyecto {number} por un mes{end}",
            title=f"Acta de prórroga {PROJECT}", doc_family="contract_record",
            provenance_receipt={"origin": "inventory"} if receipt else None,
        )

    assert "por un mes" in paragraph(*example())["text"]
    for pair in (example("23-9991"), example(end=""), example(receipt=False),
                 example(end=" con cédula 123456789.")):
        assert not DraftService._draft_option(*pair)


def test_rebind_requires_same_reproducible_paragraphs_and_all_original_blocks():
    row, finding = receipt()
    req = row["request_snapshot"]
    row["pending"] = ReviewService._pending([], finding, request=req)
    draft = DraftService._draft_option(row, finding)["draft"]
    assert DraftService._same_partial(req, finding, draft)
    altered = deepcopy(draft)
    altered["paragraphs"][0]["text"] += " Puede entregarse."
    assert not DraftService._same_partial(req, finding, altered)
    changed = deepcopy(finding)
    changed["missing"].append(dict(kind="document", description="Falta el acta firmada."))
    assert not DraftService._same_partial(req, changed, draft)
    finding["secop_lookups"][0]["status"] = "ambiguous"
    assert not DraftService._same_partial(req, finding, draft)
