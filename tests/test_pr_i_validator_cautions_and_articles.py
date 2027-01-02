"""Pruebas sintéticas independientes para PR I: cautelas, encabezados, conteos y rescate."""

from __future__ import annotations

from copy import deepcopy

import pytest
from test_claim_attribution import audit, inquiry
from test_claim_grounding import _numeric_review, record, verdict
from test_evidence_windows import OPTIONS
from test_evidence_windows import norm as norm
from test_page_rescue import TOPIC, anchor
from test_post_confidence import QUESTION as MOBILITY_QUESTION

from pqrs_claro.citation_identity import attribution_issue
from pqrs_claro.claim_grounding import WRITE_LINES, _limitation, _problem, grounding
from pqrs_claro.claim_origins import factual_values, period_scope
from pqrs_claro.draft_engine import _WRITE_INSTRUCTIONS
from pqrs_claro.evidence_windows import expand_windows
from pqrs_claro.page_rescue import recover_pages
from pqrs_claro.passage_confidence import assess_passages
from pqrs_claro.post_confidence import _compatible, supplement
from pqrs_claro.reading_budget import choose
from pqrs_claro.source_assessment import INSTRUCTIONS as READER_INSTRUCTIONS

# =====================================================================
# 1. Cautelas de alcance anual, sin cifras y no determinación de vigencia
# =====================================================================


def _limit(sid="T1"):
    return verdict(sid, [], "limitation")


@pytest.mark.parametrize(
    "text,question,year",
    [
        (
            "La consulta se refiere al presupuesto del laboratorio para 2028.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
            "2028",
        ),
        (
            "La consulta se refiere al Reglamento de Biblioteca de 2004.",
            "Expliquen el artículo 7 del Reglamento de Biblioteca de 2004.",
            "2004",
        ),
        (
            "El período normativo consultado es el Reglamento de Biblioteca de 2004.",
            "Expliquen el artículo 7 del Reglamento de Biblioteca de 2004.",
            "2004",
        ),
        (
            "La solicitud versa sobre el plan operativo de 2029.",
            "¿Qué regla fija el plan operativo de 2029 para los comités?",
            "2029",
        ),
    ],
)
def test_annual_scope_declaration_accepts_verified_request_year_with_limitation_verdict(
    text, question, year
):
    req = inquiry(question)
    scope = period_scope(text, req)
    assert scope is not None and scope["periods"] == [year]
    g = audit(record(True, text), req)
    assert g.statements[0]["request_periods"]["periods"] == [year]
    assert not g.validate()[1]
    assert not g.validate([_limit()])[1]
    # Nunca se admite sin veredicto de limitation o como hecho respaldado.
    assert g.validate([verdict()])[1]
    assert g.validate([verdict(ids=[], status="unsupported")])[1]
    assert g.validate([verdict(status="limitation")])[1]


@pytest.mark.parametrize(
    "text,question",
    [
        (
            "La consulta se refiere al presupuesto del laboratorio para 2029.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere al presupuesto vigente de 2028.",
            "En el presupuesto de 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere a que el pago fue aprobado en 2028.",
            "En el presupuesto de 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere al acuerdo que fija la tarifa de 2028.",
            "En el presupuesto de 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere al presupuesto de 2028 y 15 días de plazo.",
            "En el presupuesto de 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere al reglamento de 2028 porque se derogó el anterior.",
            "Expliquen el reglamento de 2028.",
        ),
    ],
)
def test_annual_scope_declaration_rejects_unverified_years_or_factual_assertions(text, question):
    req = inquiry(question)
    assert period_scope(text, req) is None
    g = audit(record(True, text), req)
    assert g.validate([_limit(s["statement_id"]) for s in g.statements])[1]


@pytest.mark.parametrize(
    "text",
    [
        "El período consultado es desde la segunda cohorte.",
        "El alcance consultado corresponde al trámite de homologación ordinaria.",
        "La consulta se refiere al régimen de prácticas externas.",
        "Esta respuesta describe el contenido del pasaje;",
        "no determina la vigencia actual de la regla ni su aplicación a un caso particular.",
        "Esta respuesta expone el contenido de los artículos consultados, "
        "sin determinar su vigencia o aplicación actual.",
        "Este borrador únicamente informa el contenido de las disposiciones citadas, "
        "sin determinar su vigencia ni su aplicación a un caso concreto.",
        "Pero no determina la vigencia actual de estas normas ni su aplicación.",
    ],
)
def test_descriptive_and_numberless_scope_cautions_require_limitation_verdict(text):
    assert _limitation(text)
    g = audit(record(True, text), inquiry())
    assert not g.validate([_limit()])[1]
    assert g.validate([verdict(ids=[], status="unsupported")])[1]
    assert g.validate([verdict(status="limitation")])[1]


@pytest.mark.parametrize(
    "text",
    [
        "El período consultado es desde la segunda cohorte y está vigente.",
        "El supuesto consultado es que se pagó la matrícula.",
        "La consulta se refiere al reglamento que fija la cuota.",
        "La consulta se refiere al plazo de 15 días.",
        "Esta respuesta describe el contenido de la resolución que aprobó el giro.",
        "no determina la vigencia actual de la regla y confirma la entrega.",
        "no determina la vigencia actual de la regla porque fue derogada.",
        "Esta respuesta expone el contenido del pasaje; además certifica su vigencia.",
        "La respuesta no confirma que el trámite haya sido aprobado en 2026.",
    ],
)
def test_adversarial_claims_never_pass_as_descriptive_or_scope_cautions(text):
    g = audit(record(True, text), inquiry())
    assert g.validate([_limit(s["statement_id"]) for s in g.statements])[1]


# =====================================================================
# 2. Encabezado envolvente de artículo en citation_identity / grounding
# =====================================================================


def _two_article_record(draft_text, *, title="Acuerdo Superior 710 de 2021"):
    full_chunk = (
        "Acuerdo Superior 710 de 2021\n"
        "Artículo 7. El director general presenta el plan anual.\n"
        "El consejo académico emite recomendación.\n"
        "Artículo 8. Planes sectoriales.\n"
        "Los jefes de laboratorio presentan su plan sectorial.\n"
        "El plazo corre desde la aprobación del plan general.\n"
    )
    row = record(True, draft_text)
    src = row["available_supports"][0]
    src.update(
        category="institutional_norm",
        title=title,
        is_latest=True,
        validity="current",
        line_start=1,
        line_end=6,
        quote=full_chunk,
    )
    # Cita 0 cubre Artículo 7 (líneas 2-3); cita 1 cubre el cuerpo de Artículo 8
    # (líneas 5-6) sin incluir la línea 4 («Artículo 8.»).
    c1 = (
        "Artículo 7. El director general presenta el plan anual.\n"
        "El consejo académico emite recomendación.\n"
    )
    c2 = (
        "Los jefes de laboratorio presentan su plan sectorial.\n"
        "El plazo corre desde la aprobación del plan general.\n"
    )
    row["sufficiency"]["coverage"] = [
        {
            "aspect": "Planes",
            "claim": "Reglas de los artículos 7 y 8",
            "use": "attributed_content",
            "citations": [
                {"chunk_id": src["chunk_id"], "quote": c1},
                {"chunk_id": src["chunk_id"], "quote": c2},
            ],
            "explanation": "Citas literales.",
        }
    ]
    row["citation_locations"] = [
        {
            "kind": "coverage",
            "aspect_index": 0,
            "citation_index": 0,
            "chunk_id": src["chunk_id"],
            "source_id": src["source_id"],
            "page": src["page"],
            "chunk_line_start": 1,
            "chunk_line_end": 6,
            "passage_line_start": 2,
            "passage_line_end": 3,
        },
        {
            "kind": "coverage",
            "aspect_index": 0,
            "citation_index": 1,
            "chunk_id": src["chunk_id"],
            "source_id": src["source_id"],
            "page": src["page"],
            "chunk_line_start": 1,
            "chunk_line_end": 6,
            "passage_line_start": 5,
            "passage_line_end": 6,
        },
    ]
    return row


def test_enclosing_article_prevents_false_wrong_article_while_keeping_strict_checks():
    draft = (
        "El artículo 7 dispone que el director general presenta el plan anual. "
        "El artículo 8 dispone que los jefes de laboratorio presentan su plan sectorial."
    )
    g = grounding(_two_article_record(draft), _two_article_record(draft)["paragraphs"])
    assert g.passage_meta["L2"]["_enclosing_article"] == "8"
    assert not g.validate()[1]
    assert not g.validate([verdict("T1", ["L1"]), verdict("T2", ["L2"])])[1]

    # Artículo inexistente sigue bloqueado con wrong_article.
    bad_art = "El artículo 9 dispone que los jefes de laboratorio presentan su plan."
    g_bad = grounding(_two_article_record(bad_art), _two_article_record(bad_art)["paragraphs"])
    _, issues = g_bad.validate()
    assert any(i["code"] == "wrong_article" for i in issues)


def test_enclosing_article_never_credits_a_foreign_act():
    # Aunque el cuerpo cite otra norma y el pasaje tenga enclosing="8" del Acuerdo 710,
    # atribuir el artículo 8 a la Ley 99 de 2015 debe rechazarse con wrong_act.
    passages = [
        ("Acuerdo Superior 710 de 2021", "Según la Ley 99 de 2015, el comité revisa el plan.", "8")
    ]
    assert attribution_issue("El artículo 8 de la Ley 99 de 2015 revisa el plan.", passages) == (
        "wrong_act"
    )
    assert attribution_issue(
        "El artículo 8 del Acuerdo Superior 710 de 2021 revisa el plan.", passages
    ) is None
    assert attribution_issue("El artículo 8 revisa el plan.", passages) is None
    assert attribution_issue("El artículo 9 revisa el plan.", passages) == "wrong_article"
    # Sin acto en el título, un enclosing no respalda un acto ajeno nombrado en el enunciado.
    assert (
        attribution_issue(
            "El artículo 8 de la Ley 99 de 2015 revisa el plan.",
            [
                ("Manual interno", "Artículo 7. Regla general.", None),
                ("Manual interno", "Texto.", "8"),
            ],
        )
        == "wrong_article"
    )


# =====================================================================
# 3. Conteos españoles entre paréntesis con cero a la izquierda: ocho (08)
# =====================================================================


@pytest.mark.parametrize(
    "word,padded,plain",
    [
        ("uno", "01", "1"),
        ("dos", "02", "2"),
        ("cinco", "05", "5"),
        ("ocho", "08", "8"),
        ("nueve", "09", "9"),
    ],
)
def test_spanish_word_parenthetical_zero_padded_count_matches_plain_digit(word, padded, plain):
    source = f"El número mínimo de participantes sin exención deberá ser {word} ({padded})."
    assert ("number", padded) in factual_values(source)
    assert ("number", plain) in factual_values(source)
    g = _numeric_review(f"Se exige un mínimo de {plain} participantes sin exención.", source)
    assert not g.validate()[1]
    assert not g.validate([verdict()])[1]


@pytest.mark.parametrize(
    "draft,source",
    [
        ("Se exige un mínimo de 8 participantes.", "El código 08 aplica al laboratorio."),
        ("Se exige un mínimo de 8 participantes.", "El valor es (08) sin palabra previa."),
        ("Se exige un mínimo de 8 participantes.", "El mínimo deberá ser siete (08)."),
        ("La resolución 342 fija la cuota.", "La resolución 00342 fija la cuota."),
        ("La fecha es 8/2025.", "La fecha es 08/2025."),
        ("La tasa es 8.", "La tasa es 0.8."),
    ],
)
def test_leading_zero_codes_dates_decimals_and_mismatched_words_stay_strict(draft, source):
    assert _problem(draft, [{"text": source}]) == "number_outside_lines"


# =====================================================================
# 4. page_rescue + post_confidence: colocación junto al ancla y cupo de lectura
# =====================================================================


def test_page_rescue_places_rescued_page_next_to_anchor_within_reading_budget(norm):
    search, first = anchor(norm)
    filler = [
        {
            **deepcopy(first),
            "source_id": f"other_{i}",
            "document_id": f"other_{i}",
            "chunk_id": f"other_{i}:1:1:1",
            "quote": f"Cláusula administrativa independiente número {i}.",
            "title": f"Circular {100 + i}",
            "retrieval_metadata": {"lane": "normative"},
        }
        for i in range(1, 24)
    ]
    rows = [first, *filler]
    assert len(rows) == 24
    rescued, count = recover_pages(search, [TOPIC], rows, 24, **OPTIONS)
    assert count == 1 and len(rescued) == 24
    # La página 3 rescatada queda inmediatamente junto a su ancla (índice 1),
    # no en el índice 23 donde el cupo de lectura la recortaría.
    assert rescued[0]["chunk_id"] == first["chunk_id"]
    assert rescued[1]["source_id"] == first["source_id"] and rescued[1]["page"] == 3
    chosen = choose({"description": TOPIC}, rescued)
    assert any(r["source_id"] == first["source_id"] and r["page"] == 3 for r in chosen)


def test_post_confidence_compatible_normalizes_leading_zeros_and_places_page_near_anchor(norm):
    assert _compatible("Resolución Rectoral 00342", {"title": "Resolución Rectoral 342 de 2026"})
    assert not _compatible(
        "Resolución Rectoral 00342", {"title": "Resolución Rectoral 343 de 2026"}
    )
    assert not _compatible("Acuerdo Académico 0376", {"title": "Acuerdo Superior 376"})

    retriever, raw = norm
    full = expand_windows(retriever, MOBILITY_QUESTION, [raw], limit=1, **OPTIONS)
    (first,) = assess_passages(retriever, full, **OPTIONS)
    histories = [
        {"category": "historical_attachment", "chunk_id": f"hist_{i}", "source_id": f"hist_{i}"}
        for i in range(1, 14)
    ]
    rows = [first, *histories]
    trace = {}
    out = supplement(
        retriever,
        MOBILITY_QUESTION,
        (),
        rows,
        len(rows),
        OPTIONS,
        lambda _: [],
        trace,
    )
    assert len(out) == len(rows)
    assert trace["added"] and trace["added"][0]["via"] == "page"
    assert out[0]["chunk_id"] == first["chunk_id"]
    assert out[1]["source_id"] == first["source_id"] and out[1]["page"] == 2


# =====================================================================
# 5. Regresiones de guías del redactor y del lector
# =====================================================================


def test_writer_and_reader_prompts_enforce_full_authority_names_and_article_headings():
    assert "esas unidades" in WRITE_LINES and "denominación literal completa" in WRITE_LINES
    assert "esas unidades" in _WRITE_INSTRUCTIONS
    assert "encabezado «Artículo N»" in READER_INSTRUCTIONS
