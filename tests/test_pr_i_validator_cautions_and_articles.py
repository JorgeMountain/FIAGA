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
from pqrs_claro.page_rescue import _replaceable, recover_pages
from pqrs_claro.passage_confidence import assess_passages
from pqrs_claro.post_confidence import _compatible, _spare, supplement
from pqrs_claro.reading_budget import choose
from pqrs_claro.source_assessment import INSTRUCTIONS as READER_INSTRUCTIONS
from pqrs_claro.source_service import _SAVED_READER_POLICIES, SOURCE_READER_POLICY_VERSION

# =====================================================================
# 1. Cautelas de alcance (anual y sin cifras) cotejadas con la petición
#    y cautelas descriptivas cerradas de no determinación de vigencia
# =====================================================================


def _limit(sid="T1"):
    return verdict(sid, [], "limitation")


@pytest.mark.parametrize(
    "text,question,expected_periods",
    [
        (
            "La consulta se refiere al presupuesto del laboratorio para 2028.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
            ["2028"],
        ),
        (
            "El período consultado es el presupuesto del laboratorio de 2028.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
            ["2028"],
        ),
        (
            "El período consultado es el presupuesto de la Universidad de 2026.",
            "En el presupuesto de la Universidad para 2026, ¿con cargo a qué fondos se paga?",
            ["2026"],
        ),
        (
            "El período consultado es el presupuesto de la Universidad para 2026.",
            "En el presupuesto de la Universidad de 2026, ¿con cargo a qué fondos se paga?",
            ["2026"],
        ),
        (
            "La consulta se refiere al presupuesto del laboratorio.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
            [],
        ),
        (
            "La consulta se refiere al Reglamento de Biblioteca de 2004.",
            "Expliquen el artículo 7 del Reglamento de Biblioteca de 2004.",
            ["2004"],
        ),
        (
            "El período normativo consultado es el Reglamento de Biblioteca de 2004.",
            "Expliquen el artículo 7 del Reglamento de Biblioteca de 2004.",
            ["2004"],
        ),
        (
            "El período consultado es desde la segunda cohorte.",
            "Comparen las tarifas del programa desde la segunda cohorte.",
            [],
        ),
        (
            "La solicitud versa sobre el plan operativo de 2029.",
            "¿Qué regla fija el plan operativo de 2029 para los comités?",
            ["2029"],
        ),
    ],
)
def test_scope_declaration_accepts_only_verified_petition_terms_with_limitation_verdict(
    text, question, expected_periods
):
    req = inquiry(question)
    scope = period_scope(text, req)
    assert scope is not None and scope["periods"] == expected_periods
    g = audit(record(True, text), req)
    assert g.statements[0]["request_periods"]["periods"] == expected_periods
    assert not g.validate()[1]
    assert not g.validate([_limit()])[1]
    # Nunca se admite sin veredicto de limitation o con citas indebidas;
    # si incluye año consultado tampoco puede aceptarse como hecho sin ese año en la cita.
    if expected_periods:
        assert g.validate([verdict()])[1]
    assert g.validate([verdict(ids=[], status="unsupported")])[1]
    assert g.validate([verdict(ids=[], status="contradicted")])[1]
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
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere al cierre del tres de mayo de 2028.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere a que la oficina entregó la copia en 2028.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere a que la oficina entregó la copia.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere a la norma que rige desde ayer.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere al pago por cuanto el estudiante cumplió los requisitos.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere al acuerdo que sigue en vigor desde enero de 2028.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere al convenio prorrogado hasta diciembre de 2028.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere a las normas vigentes.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere a que el pago fue aprobado en 2028.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        (
            "La consulta se refiere al presupuesto de 2028 y 15 días de plazo.",
            "En el presupuesto del laboratorio para 2028, ¿qué fondo paga la calibración?",
        ),
        # Incluso si la petición contiene una alegación factual, no se admite con «que» ni verbos.
        (
            "La consulta se refiere a que la oficina entregó la copia.",
            "La oficina entregó la copia en 2028. ¿Cuál es el presupuesto?",
        ),
        # No invertir negaciones ni recombinar fechas o atributos entre cláusulas.
        (
            "La consulta se refiere a la matrícula con exención para 2028.",
            "¿Cómo se calcula la matrícula sin exención para 2028?",
        ),
        (
            "La consulta se refiere al cierre aprobado del laboratorio en 2028.",
            "¿Qué procede ante un cierre no aprobado del laboratorio en 2028?",
        ),
        (
            "La consulta se refiere al cierre de mayo de 2028.",
            "¿Cuál es la diferencia entre el cierre de marzo y la reapertura de mayo de 2028?",
        ),
        (
            "La consulta se refiere al personal con vinculación laboral.",
            "¿Qué beneficios hay para el personal sin vinculación laboral?",
        ),
        (
            "La consulta se refiere a la exención para 2028.",
            "¿Cómo se calcula la matrícula sin exención para 2028?",
        ),
        # No relajar preposiciones fuera de «de/para YYYY» ni admitir años distintos.
        (
            "El período consultado es el presupuesto de la Universidad de 2027.",
            "En el presupuesto de la Universidad para 2026, ¿con cargo a qué fondos se paga?",
        ),
        (
            "El período consultado es el presupuesto sin exenciones de 2026.",
            "En el presupuesto con exenciones para 2026, ¿con cargo a qué fondos se paga?",
        ),
        (
            "La consulta se refiere al cierre para 2028.",
            "¿Cuál es la fecha del cierre de 2028?",
        ),
    ],
)
def test_scope_declaration_rejects_external_facts_clauses_and_unverified_terms(text, question):
    req = inquiry(question)
    assert period_scope(text, req) is None
    g = audit(record(True, text), req)
    assert g.validate([_limit(s["statement_id"]) for s in g.statements])[1]


@pytest.mark.parametrize(
    "text",
    [
        "Esta respuesta describe el contenido del pasaje;",
        "no determina la vigencia actual de la regla ni su aplicación a un caso particular.",
        "Esta respuesta expone el contenido de los artículos consultados, "
        "sin determinar su vigencia o aplicación actual.",
        "Este borrador únicamente informa el contenido de las disposiciones citadas, "
        "sin determinar su vigencia ni su aplicación a un caso concreto.",
        "Pero no determina la vigencia actual de estas normas ni su aplicación.",
    ],
)
def test_descriptive_scope_cautions_require_limitation_verdict(text):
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


def _two_article_record(
    draft_text,
    *,
    title="Acuerdo Superior 710 de 2021",
    second_heading="Artículo 8. Planes sectoriales.",
    second_body="Los jefes de laboratorio presentan su plan sectorial.",
):
    full_chunk = (
        f"{title}\n"
        "Artículo 7. El director general presenta el plan anual.\n"
        "El consejo académico emite recomendación.\n"
        f"{second_heading}\n"
        f"{second_body}\n"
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
    c1 = (
        "Artículo 7. El director general presenta el plan anual.\n"
        "El consejo académico emite recomendación.\n"
    )
    c2 = f"{second_body}\nEl plazo corre desde la aprobación del plan general.\n"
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
    rec = _two_article_record(draft)
    g = grounding(rec, rec["paragraphs"])
    assert g.passage_meta["L2"]["_enclosing_article"] == "8"
    assert not g.validate()[1]
    assert not g.validate([verdict("T1", ["L1"]), verdict("T2", ["L2"])])[1]

    # Artículo inexistente sigue bloqueado con wrong_article.
    bad_art = "El artículo 9 dispone que los jefes de laboratorio presentan su plan."
    rec_bad = _two_article_record(bad_art)
    g_bad = grounding(rec_bad, rec_bad["paragraphs"])
    _, issues = g_bad.validate()
    assert any(i["code"] == "wrong_article" for i in issues)


@pytest.mark.parametrize(
    "second_heading,claim",
    [
        (
            "Artículo 8 de la Ley 99 de 2015 (transcripción).",
            "El artículo 8 del Acuerdo Superior 710 de 2021 exige un plan.",
        ),
        (
            "Artículo 8. [Ley 99 de 2015]",
            "El artículo 8 del Acuerdo Superior 710 de 2021 exige un plan.",
        ),
        (
            "Artículo 8. Reproducción literal del artículo 8 de la Ley 99 de 2015.",
            "El artículo 8 del Acuerdo Superior 710 de 2021 exige un plan.",
        ),
        (
            "Artículo 8. Texto tomado de la Ley 99 de 2015.",
            "El artículo 8 del Acuerdo Superior 710 de 2021 exige un plan.",
        ),
        (
            "Artículo 8.1. Planes sectoriales.",
            "El artículo 8 del Acuerdo Superior 710 de 2021 exige un plan.",
        ),
        (
            "Artículo octavo. Planes sectoriales.",
            "El artículo 7 del Acuerdo Superior 710 de 2021 exige un plan.",
        ),
        (
            "Art. 8. Planes sectoriales.",
            "El artículo 7 del Acuerdo Superior 710 de 2021 exige un plan.",
        ),
        (
            "Artículo 8º. Planes sectoriales.",
            "El artículo 7 del Acuerdo Superior 710 de 2021 exige un plan.",
        ),
    ],
)
def test_transcribed_decimal_ordinal_and_abbreviated_headings_stop_enclosing_inheritance(
    second_heading, claim
):
    rec = _two_article_record(
        claim,
        second_heading=second_heading,
        second_body="La Ley 99 de 2015 exige un plan sectorial.",
    )
    g = grounding(rec, rec["paragraphs"])
    assert "_enclosing_article" not in g.passage_meta.get("L2", {})
    # Citando solo L2 (bajo el encabezado ambiguo/ajeno) no se acredita Artículo 8 ni 7.
    _, issues = g.validate([verdict("T1", ["L2"])])
    assert issues


def test_enacting_amendment_heading_still_credits_own_enclosing_article():
    rec = _two_article_record(
        "El artículo 8 del Acuerdo Superior 710 de 2021 fija el plazo.",
        second_heading="Artículo 8. Modificar el Artículo 3 del Acuerdo Superior 109 de 1997.",
        second_body="Fijar el plazo sectorial del programa en dos semestres.",
    )
    g = grounding(rec, rec["paragraphs"])
    assert g.passage_meta["L2"]["_enclosing_article"] == "8"
    assert not g.validate([verdict("T1", ["L2"])])[1]


def test_enclosing_article_and_inline_mentions_never_cross_attribute_foreign_acts():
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
    # «pero nuestro artículo 8» y «artículo 8 de este acuerdo» no vinculan a la Ley 99.
    assert (
        attribution_issue(
            "El artículo 8 de la Ley 99 de 2015 exige un plan.",
            [
                (
                    "Acuerdo Superior 710 de 2021",
                    "Se menciona la Ley 99 de 2015, pero nuestro artículo 8 exige un plan.",
                    "8",
                )
            ],
        )
        == "wrong_act"
    )
    assert (
        attribution_issue(
            "El artículo 8 de la Ley 99 de 2015 exige un plan.",
            [
                (
                    "Acuerdo Superior 710 de 2021",
                    "La Ley 99 de 2015 se cita como antecedente y el artículo 8 de este acuerdo "
                    "exige un plan.",
                    "8",
                )
            ],
        )
        == "wrong_act"
    )
    # «Se modifica el artículo 9 de la Ley 99 de 2015» no respalda artículo 9 del Acuerdo 710.
    assert (
        attribution_issue(
            "El artículo 9 del Acuerdo Superior 710 de 2021 exige un plan.",
            [
                (
                    "Acuerdo Superior 710 de 2021",
                    "Artículo 8. Se modifica el artículo 9 de la Ley 99 de 2015 que exige un plan.",
                    None,
                )
            ],
        )
        == "wrong_article"
    )


# =====================================================================
# 3. Conteos concordantes con cero a la izquierda: ocho (08) <-> 8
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
def test_concordant_spanish_counts_align_bidirectionally(word, padded, plain):
    source = f"El número mínimo de participantes sin exención deberá ser {word} ({padded})."
    g = _numeric_review(f"Se exige un mínimo de {plain} participantes sin exención.", source)
    assert not g.validate()[1]
    assert not g.validate([verdict()])[1]
    # Dirección inversa en contexto de conteo concordante: 8 -> ocho (08).
    rev = _numeric_review(
        f"El mínimo es {word} ({padded}) estudiantes.",
        f"El mínimo es {plain} estudiantes.",
    )
    assert not rev.validate()[1]
    assert not rev.validate([verdict()])[1]


@pytest.mark.parametrize(
    "draft,source",
    [
        ("Se exige un mínimo de 8 participantes.", "El código 08 aplica al laboratorio."),
        ("El código es 8.", "El código es ocho (08)."),
        ("Se exigen 8 alumnos.", "El código es ocho (08)."),
        ("El mínimo es 8 estudiantes.", "El código de la oficina es el número ocho (08)."),
        (
            "El mínimo es 8 estudiantes.",
            "El radicado número ocho (08) corresponde a otra solicitud.",
        ),
        ("El mínimo es 8 estudiantes.", "La Resolución número ocho (08) autoriza la apertura."),
        ("El mínimo es 8 estudiantes.", "El identificador es el número ocho (08)."),
        ("La solicitud lleva el radicado número ocho (08).", "El mínimo es 8 estudiantes."),
        (
            "El radicado número 8 corresponde a otra solicitud.",
            "El mínimo es ocho (08) estudiantes.",
        ),
        ("Se exigen 8 alumnos.", "El código es ocho (08)A."),
        ("La resolución 8 fija la cuota.", "La resolución ocho (08) fija la cuota."),
        ("Se exigen 8 alumnos.", "La resolución ocho (08) fija la cuota."),
        ("El código es 8.", "Hay ocho (08) alumnos."),
        ("El código es 8.", "El código es ocho (08)-B."),
        ("El mínimo es 8.", "La referencia es ocho (08).5."),
        ("Se exige un mínimo de 8 participantes.", "El valor es (08) sin palabra previa."),
        ("Se exige un mínimo de 8 participantes.", "El mínimo deberá ser siete (08)."),
        ("La resolución 342 fija la cuota.", "La resolución 00342 fija la cuota."),
        ("La fecha es 8/2025.", "La fecha es 08/2025."),
        ("La fecha es 8/2025.", "La fecha es ocho (08)/2025."),
        ("La tasa es 8.", "La tasa es 0.8."),
    ],
)
def test_identifiers_codes_resolutions_suffixes_and_non_counts_stay_strict(draft, source):
    assert _problem(draft, [{"text": source}]) == "number_outside_lines"
    assert ("number", "8") not in factual_values("El código es ocho (08).")


# =====================================================================
# 4. page_rescue + post_confidence: ancla, holgura, gaps, controles y año
# =====================================================================


def test_page_rescue_places_rescued_page_next_to_anchor_and_preserves_gaps_prefix(norm):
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
    assert rescued[0]["chunk_id"] == first["chunk_id"]
    assert rescued[1]["source_id"] == first["source_id"] and rescued[1]["page"] == 3
    chosen = choose({"description": TOPIC}, rescued)
    assert any(r["source_id"] == first["source_id"] and r["page"] == 3 for r in chosen)

    # Modo gaps=True con lote lleno conserva intacto el orden del prefijo (no mueve a índice 1).
    full_mobility = expand_windows(search, MOBILITY_QUESTION, [norm[1]], limit=1, **OPTIONS)
    (anchor_mob,) = assess_passages(search, full_mobility, **OPTIONS)
    mob_rows = [anchor_mob, *filler[:13]]
    gaps_out, gaps_count = recover_pages(
        search, [MOBILITY_QUESTION], mob_rows, len(mob_rows), gaps=True, **OPTIONS
    )
    assert gaps_count == 1
    assert [r["chunk_id"] for r in gaps_out[:-1]] == [r["chunk_id"] for r in mob_rows[:-1]]
    assert gaps_out[-1]["source_id"] == anchor_mob["source_id"] and gaps_out[-1]["page"] == 2


@pytest.mark.parametrize(
    "flag",
    [
        "direct_norm_match",
        "act_heading",
        "document_heading",
        "visual_context",
        "object_scope",
        "appointment",
        "related_key",
        "document_identity_rank",
        "contract_match",
        "tabular_query",
    ],
)
def test_priority_flags_from_reading_budget_are_never_evicted_by_rescue_or_post(flag):
    val = "exact" if flag == "contract_match" else True
    norm_row = {
        "category": "institutional_norm",
        "validity": "current",
        "is_latest": True,
        "review_status": "pending",
        "quote": "Regla general.",
        "retrieval_metadata": {flag: val},
    }
    hist_row = {
        "category": "historical_attachment",
        "review_status": "pending",
        "quote": "Antecedente.",
        "retrieval_metadata": {flag: val},
    }
    assert not _replaceable(norm_row)
    assert not _spare(hist_row)


def test_post_confidence_places_page_near_anchor_even_with_slack_and_checks_year(norm):
    assert _compatible("Resolución Rectoral 00342", {"title": "Resolución Rectoral 342 de 2026"})
    assert _compatible(
        "Resolución Rectoral 00342 de 2026", {"title": "Resolución Rectoral 342 de 2026"}
    )
    assert not _compatible(
        "Resolución Rectoral 00342 de 2025", {"title": "Resolución Rectoral 342 de 2026"}
    )
    assert not _compatible(
        "Resolución Rectoral 00342 de 2025", {"title": "Resolución Rectoral 342 · 2026/04/20"}
    )
    assert not _compatible(
        "Resolución Rectoral 00342/2025", {"title": "Resolución Rectoral 342 de 2026"}
    )
    assert _compatible(
        "Resolución Rectoral 00342/2026", {"title": "Resolución Rectoral 342 de 2026"}
    )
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
    # Tanto con lote lleno (14/14) como con holgura (14/24), la página rescatada va junto al ancla.
    for lim in (len(histories) + 1, 24):
        rows = [first, *histories]
        trace = {}
        out = supplement(retriever, MOBILITY_QUESTION, (), rows, lim, OPTIONS, lambda _: [], trace)
        assert trace["added"] and trace["added"][0]["via"] == "page"
        assert out[0]["chunk_id"] == first["chunk_id"]
        assert out[1]["source_id"] == first["source_id"] and out[1]["page"] == 2
        chosen = choose({"description": MOBILITY_QUESTION}, out)
        assert any(r["source_id"] == first["source_id"] and r["page"] == 2 for r in chosen)


# =====================================================================
# 5. Regresiones de guías del redactor/lector y versión de política
# =====================================================================


def test_prompts_and_reader_policy_version_are_updated():
    assert "esas unidades" in WRITE_LINES and "denominación literal completa" in WRITE_LINES
    assert "esas unidades" in _WRITE_INSTRUCTIONS
    assert "encabezado «Artículo N»" in READER_INSTRUCTIONS
    assert SOURCE_READER_POLICY_VERSION >= 40
    assert SOURCE_READER_POLICY_VERSION in _SAVED_READER_POLICIES
