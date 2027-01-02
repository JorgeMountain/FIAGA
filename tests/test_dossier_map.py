"""El mapa es una guía de cotejo. Los adjuntos y las solicitudes no se modifican."""

from copy import deepcopy

import pytest

from pqrs_claro.dossier_map import build_document_map, prepare_document_map, visible_pool_map
from pqrs_claro.models import DomainError


def page(text, number=1, **kwargs):
    return {"number": number, "text": text, "method": "native", "needs_review": False, **kwargs}


def document(sid, text, **kwargs):
    return {"id": sid, "source_id": sid, "case_id": "c", "is_latest": True,
            "category": "case_evidence", "sha256": sid, "pages": [page(text)],
            "title": f"Anexo {sid}. Copia", **kwargs}


def petition():
    return dict(id="c", sha256="original", pages=[page(
        "En los antecedentes se menciona el oficio 0044-2025.\n"
        "Se pide el plan de estudios\nmencionado en el Acta 918.\n"
        "ANEXOS:\nAnexo 1. Carta\nAnexo 2. Correo\nAnexo 3. Certificado")],
        identification={"requests": [
            dict(id="P1", source_refs=[dict(page=1, line_start=2, line_end=3)]),
            dict(id="P2", description="oficio 0044-2025", source_refs=[]),
        ]})


def test_multiline_requests_and_late_email_links_are_locators_not_citations():
    case = petition()
    docs = [
        document("1", "Oficio 0044-2025\nAsunto: Respuesta a Caso# 1234567\n"
                 "Se revisó el plan de estudios y el Acta 918."),
        document("2", "", pages=[page("Re: Caso#1234567"),
                                 page("Adjuntos\nOficio 0044\u00ad2025_Respuesta.pdf", 6)]),
    ]
    before = deepcopy((case, docs))
    result = build_document_map(case, docs)
    assert (case, docs) == before
    assert result == build_document_map(case, list(reversed(docs)))
    assert result["alerts"] == [] and result["unmatched"] == [3]
    assert [r["line_start"] for r in result["declared"]] == [5, 6, 7]
    assert [(r["kind"], r["source_id"], r["page"], r["line_start"],
             r["target_id"], r["target_line"]) for r in result["links"]] == [
        ("oficio", "2", 6, 2, "1", 1), ("caso", "2", 1, 1, "1", 2)]
    one, two = result["requests"]
    assert one["source_ids"] == ["1"]
    assert one["locations"][0]["kind"] == "acta"
    assert one["locations"][0]["line_start"] == 3
    assert not two["source_ids"]
    assert "Se revisó" not in str(result) and "Adjuntos" not in str(result)


@pytest.mark.parametrize("change", [
    {"category": "previous_response"}, {"case_id": "other"}, {"case_id": None},
    {"category": "institutional_norm"}, {"validity": "superseded"}, {"is_latest": False},
    {"is_latest": None}, {"filename": "SECOP_II_9.pdf"}, {"sha256": "original"},
])
def test_no_cross_case_versions_receipts_norms_or_petition_echo(change):
    case = petition()
    missing = build_document_map(case, [document("1", "Oficio 0044-2025", **change)])
    assert missing["documents"] == [] and missing["unmatched"] == [1, 2, 3]


def test_inventory_distinguishes_empty_partial_and_untrusted_extraction():
    docs = [document("1", ""),
            document("2", "Acta 918", extraction_status="partial"),
            document("3", "", pages=[page("Acta 918", method="ocr", needs_review=True)])]
    result = build_document_map(petition(), docs)
    assert [d["status"] for d in result["documents"]] == ["unread", "review", "review"]
    assert result["documents"][2]["review_pages"] == [1]
    assert result["unmatched"] == [] and not result["requests"][0]["locations"]
    assert not result["alerts"]


def test_ambiguous_numbers_do_not_select_one_office_or_assume_one_attachment():
    docs = [document("1", "Oficio 0044-2025"),
            document("2", "Oficio 0044-2025", title="Anexo 01. Otro"),
            document("3", "Se cita el oficio 0044-2025.")]
    result = build_document_map(petition(), docs)
    assert result["links"] == [] and result["unmatched"] == [1, 2]


def test_titles_and_unchecked_petition_pages_do_not_establish_refs():
    case = petition()
    case["pages"][0]["needs_review"] = True
    docs = [document("1", "Acta 918", title="Anexo 1. Oficio 0044-2025"),
            document("2", "Se cita el oficio 0044-2025.")]
    result = build_document_map(case, docs)
    assert result["declared"] == [] and result["links"] == []
    assert not result["requests"][0]["source_ids"]


def test_partial_numeric_match_does_not_link_different_records():
    docs = [document("1", "Oficio 0044-2025\nAsunto: Respuesta a Caso# 1234567"),
            document("2", "Acta 918-2019\nCaso# 1234567/4")]
    result = build_document_map(petition(), docs)
    assert not result["links"] and not result["requests"][0]["locations"]


def test_incomplete_pages_do_not_support_a_conflict():
    docs = [document("1", "Oficio 0044-2025"),
            document("2", "No existe el oficio 0044-2025.", page_count=2)]
    result = build_document_map(petition(), docs)
    assert result["documents"][1]["status"] == "review"
    assert not result["alerts"] and not result["links"]


@pytest.mark.parametrize("change", [
    "removed", "replaced", "tampered", "case", "revoked", "request_id", "request_lines",
])
def test_pool_hides_saved_map_if_it_no_longer_matches_the_catalog(change, tmp_path):
    from types import SimpleNamespace

    from pqrs_claro.source_library import SourceLibrary

    library = SourceLibrary(tmp_path, None)
    case = petition()
    store = SimpleNamespace(get=lambda _: case)
    source = library.add("test.txt", b"Acta 918", title="Anexo 1. Acta",
                         category="case_evidence", case_id=case["id"], origin="Prueba")
    catalog = library.scoped("c")
    view = prepare_document_map(case, library, catalog)
    snapshot = dict(document_map=view, allowed_collection_ids=[],
                    requests=deepcopy(case["identification"]["requests"]))
    assert view and visible_pool_map("c", snapshot, library, store) == view
    if change == "removed":
        with library.connect() as conn:
            conn.execute("DELETE FROM sources WHERE id=?", (source["id"],))
        assert prepare_document_map(case, library, catalog) is None
    elif change == "replaced":
        library.add("test.txt", b"Acta 919", title="Anexo 1. Acta",
                    category="case_evidence", case_id="c", origin="Prueba",
                    document_id=source["document_id"])
    elif change == "case":
        case["sha256"] = "nuevo"
    elif change == "revoked":
        snapshot["scope_revoked"] = True
    elif change == "request_id":
        snapshot["requests"][0]["id"] = "P100"
    elif change == "request_lines":
        snapshot["requests"][0]["source_refs"][0]["line_end"] = 2
    else:
        (library.root / source["id"] / "original.txt").write_bytes(b"Cambio")
        with pytest.raises(DomainError):
            library.verify_originals(catalog)
        assert prepare_document_map(case, library, catalog) is None
    assert visible_pool_map("c", snapshot, library, store) is None
