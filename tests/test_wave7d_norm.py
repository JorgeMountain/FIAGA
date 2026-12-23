"""Controles sin red para admitir únicamente una edición institucional revisada."""

from __future__ import annotations

import hashlib
import json
import shutil
from contextlib import closing

import pytest

from pqrs_claro.corpus_norm_bridge import _infer_norm_category
from pqrs_claro.norm_index_builder import canonical_key, extract_metadata_v2
from pqrs_claro.unified_retriever import UnifiedRetriever
from scripts.wave2 import readonly
from scripts.wave7d_norm import COLLECTION, checked_edition, install
from tests.test_corpus_extraction import _make_text_pdf
from tests.test_unified_retriever import _build_full_synthetic_corpus


@pytest.mark.parametrize(
    "title",
    ["Acuerdo Superior 2 · 2018", "Acuerdo Académico 14 de 2019", "Resolución Rectoral 815"],
)
def test_heading_takes_precedence_over_statute_in_abbreviations(title):
    page = "Abreviaturas utilizadas. C.P. Constitución Política. L. Ley 30 de 1992."
    assert _infer_norm_category(title, "", page) == "institutional_norm"
    assert _infer_norm_category("Ley 30 de 1992", "", page) == "national_norm"


@pytest.mark.parametrize(
    "heading",
    [
        "ACUERDO SUPERIOR 88 DE 10 DE MARZO DE 2008",
        "3\nAcuerdo Superior 94\nACUERDO SUPERIOR 94",
        "CONSEJO SUPERIOR UNIVERSITARIO\n\nACUERDO SUPERIOR 306",
        "UNIVERSIDAD\nDE ANTIOQUIA\nACUERDO SUPERIOR 307",
        "Versión actualizada por la Secretaría General el 1 de mayo de 2010.\nACUERDO SUPERIOR 2",
        "RESOLUCIÓN RECTORAL 40000",
    ],
)
def test_unnamed_university_act_is_not_the_national_law_it_cites(heading):
    page = heading + "\nEn aplicación de la Ley 30 de 1992..."
    assert _infer_norm_category("a088-2008", "", page) == "institutional_norm"
    national = "Ley 30 de 1992\nConcordancias:\n" + heading
    assert _infer_norm_category("Ley 30 de 1992", "", national) == "national_norm"


def test_decree_is_not_merged_with_the_statute_in_its_preamble():
    text = "DECRETO 045 DE 2005\nEn desarrollo de la Ley 99 de 1992..."
    assert canonical_key("id", "decreto", text, "national_norm") == "decreto:45:2005"
    body = dict(title="Copia digital", category="national_norm")
    document = extract_metadata_v2("id", body, [dict(raw_text=text, clean_text=text)], None)
    assert document["tipo_norma"] == "decreto"
    assert document["nombre_corto"] == "Decreto 45 de 2005"
    assert canonical_key("id", "Ley 99 de 1992", "Ley 99 de 1992", "national_norm") == "ley:99:1992"


def test_ocr_document_with_long_date_in_title_does_not_inherit_cited_law():
    title = "DECRETO 456 DEL 27 DE AGOSTO DE 2007_Incremento"
    text = "El Gobierno nacional, de conformidad con la Ley 10 de 1994..."
    assert canonical_key("id", title, text, "national_norm") == "decreto:456:2007"
    body = dict(title=title, category="national_norm")
    document = extract_metadata_v2("id", body, [dict(raw_text=text, clean_text=text)], None)
    assert document["nombre_corto"] == "Decreto 456 de 2007"
    assert document["tipo_norma"] == "decreto"


@pytest.fixture
def edition(tmp_path):
    pdf = tmp_path / "Reglamento de prueba.pdf"
    _make_text_pdf(
        pdf,
        [
            "Abreviaturas utilizadas. C.P. Constitución Política. AS. Acuerdo Superior.\n"
            "Reglamento académico ficticio para pruebas de estructura y selección de artículos.",
            "ACUERDO SUPERIOR 40 DE 2018\n"
            "Por el cual se expide el Reglamento de laboratorio de ejemplo.\n"
            "EL CONSEJO SUPERIOR\n"
            "ACUERDA:\n"
            "Artículo 1. Las prácticas de experimentación requieren una reserva de laboratorio.\n"
            "Artículo 2. El registro de materiales se lleva en el libro de prácticas.",
        ],
    )
    return pdf, dict(
        title="Acuerdo Superior 40 · 2018 · Reglamento de laboratorio",
        issuer="Consejo Superior ficticio",
        issued="2018-02-01",
        edition="2024-01-01",
        url="https://www.udea.edu.co/ejemplo-ficticio.pdf",
        reviewed=True,
        sha256=hashlib.sha256(pdf.read_bytes()).hexdigest(),
        article="2",
        page=2,
        pages=2,
    )


@pytest.mark.parametrize(
    "override",
    [
        {"url": "https://www.udea.edu.co.invalid/reglamento.pdf"},
        {"url": "http://www.udea.edu.co/test.pdf"},
        {"url": "https://user@www.udea.edu.co/test.pdf"},
        {"pages": 4},
        {"sha256": "b" * 64},
        {"reviewed": False},
        {"page": 3},
        {"edition": "2000-01-01"},
    ],
)
def test_incomplete_review_rejected(edition, override):
    pdf, data = edition
    with pytest.raises(ValueError):
        checked_edition(pdf, {**data, **override})


def test_preserves_previous_norms_and_authorized_scope(tmp_path, edition):
    pdf, data = edition
    source = _build_full_synthetic_corpus(tmp_path)
    stage = tmp_path / "etapa"
    shutil.copytree(source, stage)
    receipt = stage / "origen.json"
    receipt.write_text(json.dumps({"source": str(source)}), encoding="utf-8")
    original = stage / "normativa_estructurada.sqlite"
    previous = original.read_bytes()
    with pytest.raises(ValueError, match="artículo cotejado"):
        install(stage, pdf, {**data, "article": "99"})
    assert original.read_bytes() == previous
    result = install(stage, pdf, data)
    assert result["page_start"] == 2
    with closing(readonly(original)) as db:
        content = db.execute(
            "SELECT categoria,catalog_validity FROM norm_documents WHERE doc_id=?",
            (result["doc_id"],),
        ).fetchone()
        assert content == ("norma_institucional", "unknown")
    with UnifiedRetriever(stage, use_vectors=False) as engine:

        def query(**scope):
            found = engine.retrieve(
                "Artículo 2 del Acuerdo Superior 40 de 2018. Registro de materiales.",
                use_ai_planner=False,
                use_ai_reranker=False,
                reference_date="2025-01-01",
                **scope,
            )
            return [c for c in found.candidates if c["source_id"] == result["doc_id"]]

        assert any(
            "registro de materiales" in row["quote"]
            for row in query(allowed_collection_ids=[COLLECTION])
        )
        assert not query(allowed_collection_ids=["otra"])
        assert not query(input_sha=data["sha256"])
    assert (source / original.name).read_bytes() == previous
