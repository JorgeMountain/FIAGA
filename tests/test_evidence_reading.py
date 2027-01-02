"""La ayuda para ubicar la evidencia no reemplaza el cotejo de cada afirmación."""

import json
from copy import deepcopy

import pytest
from test_claim_grounding import record, verdict
from test_draft_engine import run

from pqrs_claro.answer_coverage import authority_hints
from pqrs_claro.claim_grounding import grounding
from pqrs_claro.request_requirements import draft_requirement_issues
from pqrs_claro.source_assessment import _reader_candidates


def test_article_guide_is_local_and_does_not_join_or_extend_lines():
    common = {"source_id": "s", "title": "Reglamento sanitario del campus"}
    rows = [
        dict(common, chunk_id="C1", quote="Texto.\r\nArtículo 31. Comité.\r\na. Evaluar.\n"),
        dict(common, chunk_id="C2", quote="Art. 32. Rectoría.\nVer artículo 33.\n"),
        dict(common, chunk_id="C3", quote="Inciso sin sujeto en el fragmento."),
    ]
    original = deepcopy(rows)
    first, second, third = _reader_candidates(rows)["candidates"]
    assert rows == original
    assert first["article_starts"] == [2] and second["article_starts"] == [1]
    assert first["numbered_lines"][1] == [2, "Artículo 31. Comité.\r\n"]
    assert "article_starts" not in third


@pytest.mark.parametrize("text", [
    "Los pasajes disponibles no permiten determinar si se cumple la condición.",
    "El pasaje no establece esa condición, ni determina el plazo.",
    "Ese antecedente no determina si procede la gestión.",
    "Esa regla, por sí sola, no determina el costo de la copia.",
    "El fragmento no precisa el alcance del acto.",
    "La fuente citada no indica el término aplicable;",
    "Por tanto, con esos textos no es posible establecer la condición.",
    "La disposición no aporta el dato de cierre ni confirma su aplicación.",
    "En consecuencia, con estos soportes no es posible concluir si procede la solicitud.",
])
def test_source_caution_needs_explicit_semantic_vote_and_empty_references(text):
    data = record(True, text)
    audit = grounding(data, data["paragraphs"])
    assert not audit.validate([verdict(ids=[], status="limitation")])[1]
    for votes in ([], [verdict(status="limitation")], [verdict(ids=[], status="uncertain")],
                  [verdict(ids=[], status="unsupported")],
                  [verdict(ids=[], status="contradicted")]):
        assert audit.validate(votes)[1]


@pytest.mark.parametrize("text", [
    "El pago no determina si hubo atención.",
    "El pasaje no determina el trámite, se efectuó el giro.",
    "Los pasajes no permiten determinar la fecha y certifican la entrega.",
    "La fuente no precisa quién efectuó el pago en 2024.",
    "El pasaje no indica «se giraron los fondos».",
    "No hay registro de ningún trámite.",
    "La comisión no aporta el acta.",
    "El soporte no aporta la copia, aunque ya se entregó.",
    "El soporte no aporta el documento de 2025.",
])
def test_factual_claims_numbers_and_quotes_cannot_pass_as_limitations(text):
    data = record(True, text)
    audit = grounding(data, data["paragraphs"])
    votes = [verdict(item["statement_id"], [], "limitation") for item in audit.statements]
    assert audit.validate(votes)[1]


def test_semicolon_ends_caution_but_does_not_hide_the_next_claim():
    data = record(True, "El texto no determina los efectos; se aprobó la matrícula.")
    audit = grounding(data, data["paragraphs"])
    _, problems = audit.validate([verdict(ids=[], status="limitation"),
                                  verdict("T2", [], "limitation")])
    assert len(problems) == 1 and "T2." in problems[0]["description"]


def test_named_authority_hint_is_bound_to_its_citation_and_contiguous_words():
    units = [{"required": True, "details": [
        dict(id="U1-K1", kind="authority", members=[dict(quote="Sección de Compras:")],
             citation={"chunk_id": "a"}),
    ]}]
    paragraphs = [
        dict(cited_chunk_ids=["b"], text="Sección de Compras"),
        dict(cited_chunk_ids=["a"], text="Sección General de Compras"),
        dict(cited_chunk_ids=["a"], text="Sección de Compras"),
        dict(cited_chunk_ids=["a"], text="Lee la Sección de Compras, por favor."),
        dict(cited_chunk_ids=["a"], text="Seccion de Compras"),
    ]
    assert authority_hints(paragraphs, units) == [
        dict(detail_id="U1-K1", paragraph_index=2, word_start=1, word_end=3),
        dict(detail_id="U1-K1", paragraph_index=3, word_start=3, word_end=5),
    ]
    units[0]["required"] = False
    assert not authority_hints(paragraphs, units)


def test_indexes_come_from_current_draft_and_out_of_range_is_still_invalid():
    _, draft, _, calls = run()
    context = json.loads(calls[-1]["input"])
    links = context["draft_links"]
    assert links["paragraph_indexes"] == list(range(len(draft["paragraphs"])))
    assert links["pending_indexes"] == list(range(len(draft["pending"])))
    req = {"request_requirements": [dict(id="R1", text="Motivos de la decisión")]}
    review = {"requirement_checks": [
        dict(requirement_id="R1", status="pending", paragraph_indexes=[],
             pending_indexes=[0, len(draft["pending"])]),
    ]}
    issue, = draft_requirement_issues(req, review, draft)
    assert issue["code"] == "coverage_review_invalid"
