"""General passage selection on fictional documents."""

from copy import deepcopy

import pytest

from pqrs_claro.source_retrieval import (
    RetrievalIndex,
    _baseline_document_content,
    _calendar_scope_query,
    _collapse_exact_duplicate_copies,
    _date_passages,
    _DocumentPassageRanker,
    _PassageGroups,
    _period_concordance,
    _promote_passages,
    _retrieve,
    retrieve,
)


def passage(source, number, text, **changes):
    return {
        "source_id": source, "document_id": source, "chunk_id": f"{source}:{number}",
        "version": 1, "sha256": f"hash-{source}", "title": "Manual de préstamos culturales",
        "filename": "manual.pdf", "category": "institutional_norm", "case_id": None,
        "collection_id": "public", "validity": "current", "page": number,
        "line_start": 1, "line_end": 4, "quote": text, "method": "native",
        "needs_review": False, **changes,
    }


def request(**changes):
    return {
        "id": "Q1", "title": "Datos del préstamo cultural",
        "description": "Qué datos debo comprobar en el comprobante del préstamo cultural",
        "context": {"subject": "Manual de préstamos culturales"},
        "case_id": "new-fictional-case", "allowed_collection_ids": ["public"],
        **changes,
    }


class RankedSemantic:
    def __init__(self, preferred=(), extras=()):
        self.preferred, self.extras, self.calls, self.passage_calls = preferred, extras, [], []

    def rank(self, query, eligible, limit):
        self.calls.append((query, tuple(row["chunk_id"] for row in eligible)))
        return []

    def rank_passages(self, query, eligible, limit):
        self.passage_calls.append((query, tuple(row["chunk_id"] for row in eligible)))
        order = {key: i for i, key in enumerate(self.preferred)}
        rows = sorted(eligible, key=lambda row: order.get(row["chunk_id"], len(order)))
        return [*self.extras, *[{**row, "semantic_score": .9 - i / 100}
                              for i, row in enumerate(rows)]][:limit]


def test_local_fusion_retains_two_lexical_leaders_and_four_passage_budget():
    rows = [passage("policy", n, f"Original literal {n}.") for n in range(1, 9)]
    semantic = RankedSemantic([rows[4]["chunk_id"], rows[5]["chunk_id"]])
    actual = _DocumentPassageRanker("Una consulta nueva", semantic).rank([rows], [rows])[0]
    assert len(actual) == 4
    assert actual[:2] == rows[:2]
    assert rows[4] in actual
    assert all(row in rows for row in actual)
    assert len(semantic.passage_calls) == 1


def test_local_fusion_uses_one_union_and_independent_document_ranks():
    groups = [[passage(source, n, f"Texto original {source} {n}") for n in range(1, 7)]
              for source in ("alpha", "beta", "gamma")]
    preferred = [group[4]["chunk_id"] for group in groups]
    semantic = RankedSemantic(preferred)
    ranked = _DocumentPassageRanker("Datos exigidos", semantic).rank(groups, groups)
    assert len(semantic.passage_calls) == 1
    assert len(semantic.passage_calls[0][1]) == 18
    for group, found in zip(groups, ranked):
        assert len(found) == 4
        assert found[:2] == group[:2]
        assert group[4] in found
        assert {row["source_id"] for row in found} == {group[0]["source_id"]}


@pytest.mark.parametrize("title, answer", [
    ("Lugar de devolución", "El lugar de devolución es la ventanilla central."),
    ("Autorización del traslado", "La autorización del traslado corresponde al comité."),
])
def test_focused_title_recovers_passage_diluted_by_long_description_without_e5(title, answer):
    rows = [passage("policy", n, "Trámite general, formularios, registro y documentación.")
            for n in range(1, 7)]
    rows[4]["quote"] = answer
    query = title + " Informar sobre el trámite, formularios, registro y documentación necesaria."
    result = _DocumentPassageRanker(query, None, title=title).rank([rows], [rows])[0]
    assert len(result) == 4
    assert result[:2] == rows[:2]
    assert rows[4] in result
    assert all(row in rows for row in result)


def test_broad_semantic_similarity_cannot_displace_focused_title_leader():
    rows = [passage("policy", n, "Trámite general, formularios y registro.")
            for n in range(1, 9)]
    rows[4]["quote"] = "El plazo de devolución es de tres días."
    title = "Plazo de devolución"
    semantic = RankedSemantic([row["chunk_id"] for row in reversed(rows)])
    actual = _DocumentPassageRanker(title + " Trámite del registro", semantic,
                                   title=title).rank([rows], [rows])[0]
    assert len(actual) == 4
    assert actual[:2] == rows[:2]
    assert actual[2] == rows[4]


def test_reranker_cannot_inject_revoked_or_stale_citations_or_remove_ocr_control():
    rows = [passage("policy", n, f"Texto vigente {n}") for n in range(1, 7)]
    rows[4].update(method="ocr", needs_review=True)
    forged = {**rows[4], "quote": "Transcripción de una versión anterior", "needs_review": False}
    hidden = passage("private", 20, "Fuera de permisos", collection_id="private")
    semantic = RankedSemantic([rows[4]["chunk_id"]], [hidden, forged])
    actual = _DocumentPassageRanker("Datos", semantic).rank([rows], [rows])[0]
    assert rows[4] in actual
    assert not any(row["source_id"] == "private" for row in actual)
    assert next(row for row in actual if row["chunk_id"] == rows[4]["chunk_id"])["needs_review"]


@pytest.mark.parametrize("raises", [False, True])
def test_failed_or_empty_local_channel_preserves_lexical_results(raises):
    rows = [passage("policy", n, str(n)) for n in range(1, 9)]

    class Unavailable(RankedSemantic):
        def rank_passages(self, query, eligible, limit):
            if raises:
                raise RuntimeError("local model unavailable")
            return []

    result = _DocumentPassageRanker("Consulta", Unavailable()).rank([rows], [rows])
    assert result[0][:4] == rows[:4]


def test_period_match_precedes_closer_event_in_other_period_without_discarding_it():
    q = request(title="Calendario del préstamo", description="Fecha del préstamo cultural 2033-2")
    requested = passage("requested", 2, "La entrega del préstamo cultural será el 18 de junio.",
                        title="Calendario cultural 2033-2")
    previous = passage("previous", 4, "Préstamo cultural 18 de junio.",
                       title="Calendario cultural 2032-2")
    actual = _date_passages(q, [previous, requested], prefer_period=True)
    assert actual == [requested, previous]
    assert _period_concordance(q["description"], requested) == 2
    assert _period_concordance(q["description"], previous) == -1


def test_period_does_not_confuse_signing_year_with_calendar_scope_or_iso_date():
    q = "Calendario del período 2033-2"
    act = passage("act", 1, "Se fija el calendario del período 2033-2.",
                  title="Acto aprobado el 2032-12-11")
    assert _period_concordance(q, act) == 2
    assert _period_concordance(q, passage("iso", 1, "Firma: 2033-02-12")) == 0
    assert _period_concordance(q, passage("old", 1, "Acta del 21 de abril de 1999.",
                                          title="Acta 0137 · 1999/04/28",
                                          document_date_text="1999/04/28")) == -1
    assert _period_concordance("Fecha de la reunión 2034", passage("year", 1, "12/05/2034")) == 1


def test_baseline_calendar_demotes_distant_era_acts_without_breaking_proximity():
    q = request(
        title="Fechas para presentar el examen",
        description="Indicar qué fechas establecía el calendario de la convocatoria 2027-1 "
        "para presentar el examen de admisión.",
    )
    ancient = passage(
        "old-1999", 10,
        "Carta del 21 de abril de 1999 para presentar el examen de admisión.",
        title="Acta del Consejo 0137 · 1999/04/28",
        category="historical_attachment",
        document_date_text="1999/04/28",
    )
    current_p3 = passage(
        "guia", 3,
        "1. Calendario\nExamen de\n26 y 27 de octubre de 2026\nAdmisión",
        title="Guía técnica 2027-1",
    )
    current_p44 = passage(
        "guia", 44,
        "El examen de admisión se efectuará el 26 y el 27 de octubre de 2026.",
        title="Guía técnica 2027-1",
    )
    actual = _date_passages(q, [ancient, current_p3, current_p44], prefer_period=False)
    assert [row["chunk_id"] for row in actual] == [current_p3["chunk_id"], current_p44["chunk_id"]]
    assert ancient["chunk_id"] not in {row["chunk_id"] for row in actual}


def test_period_calendar_rescue_can_replace_out_of_era_topic_noise():
    query = "Fechas del calendario de becas 2034-2"
    old_topic = passage(
        "old-topic", 1, "Fechas de becas en 1995.",
        title="Acta de 1995/03/10", category="historical_attachment",
        retrieval_channel="topic",
    )
    requested = passage(
        "current", 3, "Calendario de becas 2034-2: entrega el 15 de mayo.",
        title="Manual de becas 2034-2", retrieval_channel="calendar",
    )
    found = _promote_passages([old_topic], [requested], limit=1, named_ids=set(), query=query)
    assert found == [requested]


def test_standing_general_norm_is_not_demoted_or_evicted_for_enactment_year():
    query = "Requisitos de becas para el período 2027-1"
    agreement = passage(
        "acuerdo-2017", 1, "El acuerdo establece los requisitos generales de becas.",
        title="Acuerdo general de becas de 2017",
        category="institutional_norm",
        document_date_text="30 de noviembre de 2017",
        retrieval_channel="topic",
    )
    national_law = passage(
        "ley-2015", 1, "Reglas generales sobre el derecho de petición.",
        title="Ley 1755 de 2015",
        category="national_norm",
    )
    resolution_citing_acta = passage(
        "res-2018", 1, "Reglamenta los cursos de inglés del plan de estudios.",
        title="Resolución 910 para reglamentar los cursos de inglés acta 1723",
        category="institutional_norm",
        document_date_text="2018/05/10",
    )
    old_calendar_year_only = passage(
        "cal-2019", 1, "Fechas de becas del calendario 2019.",
        title="Calendario académico 2019",
        category="institutional_norm",
    )
    old_period_norm = passage(
        "guia-2025", 1, "Guía de becas para 2025-2.",
        title="Guía técnica de becas 2025-2",
        category="institutional_norm",
    )
    assert _period_concordance(query, agreement) == 0
    assert _period_concordance("Requisitos de becas 2027", agreement) == 0
    assert _period_concordance(query, national_law) == 0
    assert _period_concordance(query, resolution_citing_acta) == 0
    assert _period_concordance(query, old_calendar_year_only) == -1
    assert _period_concordance(query, old_period_norm) == -1
    assert _period_concordance("Requisitos de becas 2027", old_period_norm) == -1
    calendar_hit = passage(
        "cal-2027", 2, "Calendario de becas 2027-1: entrega el 15 de mayo.",
        title="Calendario de becas 2027-1",
        retrieval_channel="calendar",
    )
    # A standing general norm in topic must not be evicted as wrong-period noise.
    promoted = _promote_passages([agreement], [calendar_hit], limit=1, named_ids=set(), query=query)
    assert promoted == [agreement]


def test_retrieve_rescues_fifth_fused_passage_when_top_four_overlap_baseline():
    q = request(
        title="Datos de credencial",
        description="Enumerar los datos de inscripción, procedimiento, modalidad, ubicación "
        "y credencial del aspirante en el manual.",
    )
    docs = [
        passage("manual", 1, "Procedimiento de inscripción, modalidad y ubicación del aspirante."),
        passage("manual", 2, "Inscripción, procedimiento, modalidad, ubicación y aspirante."),
        passage("manual", 3, "Modalidad presencial, ubicación, inscripción y aspirante."),
        passage("manual", 4, "Procedimiento de ubicación, modalidad, aspirante y credencial."),
        passage("manual", 5, "Datos de credencial: apellidos, documento, bloque y aula."),
    ]
    noise = [
        passage(
            f"noise-{i}", 1, "Consulta general sobre trámites administrativos.",
            title=f"Archivo {i}", category="historical_response",
        )
        for i in range(25)
    ]
    found = retrieve(q, [*docs, *noise])
    assert docs[4]["chunk_id"] in {row["chunk_id"] for row in found}


def test_no_explicit_period_keeps_calendar_order_unchanged():
    q = request(title="Calendario", description="Fecha del préstamo cultural")
    rows = [passage(str(n), 1, f"Préstamo cultural el {n + 1} de junio.",
                    title=f"Calendario {2030 + n}-2") for n in range(4)]
    assert _date_passages(q, rows) == _date_passages(q, rows, prefer_period=True)


def calendar_request_from_original(introduction, question, sibling=None):
    from pqrs_claro.source_context import build_source_requests

    lines = [introduction, question, *([sibling] if sibling else [])]
    questions = [{"id": f"Q{i}", "label": str(i), "title": text,
                  "description": text, "parent_id": None,
                  "source_refs": [{"page": 1, "line_start": i + 1, "line_end": i + 1,
                                   "quote": text}]}
                 for i, text in enumerate(lines[1:], 1)]
    return build_source_requests({
        "id": "fictional-new-calendar",
        "pages": [{"number": 1, "text": "\n".join(lines), "method": "native",
                   "needs_review": False}],
        "identification": {"subject": "Calendario de becas", "requests": questions},
    }, allowed_collection_ids=["public"])[0]


def test_original_shared_period_rescues_a_saturated_calendar_without_inheriting_sibling():
    q = calendar_request_from_original(
        "Consulta sobre las postulaciones a becas de la convocatoria 2039-2.",
        "¿Desde cuándo y hasta cuándo se recibían las postulaciones a becas?",
        "En otro asunto, ¿cuáles son los requisitos de la convocatoria 2040-1?",
    )
    previous = passage("past", 1, "Postulaciones a becas del 3 al 8 de abril.",
                       title="Calendario de becas 2038-2", retrieval_channel="calendar")
    current = passage("current", 1, "Postulaciones a becas del 5 al 12 de abril.",
                      title="Calendario de becas 2039-2", retrieval_channel="calendar")
    unknown = passage("undated", 1, "Información de becas del 6 de abril.",
                      title="Boletín del comité", retrieval_channel="calendar")
    supports = [passage(f"independent-{i}", 1, "Respaldo independiente.",
                        retrieval_channel="semantic") for i in range(22)]
    baseline = [previous, unknown, *supports]
    before = deepcopy(baseline)
    proposals = [{**row, "retrieval_channel": "calendar"} for row in _date_passages(
        q, [previous, current], prefer_period=True)]
    assert proposals[0] == current
    found = _promote_passages(baseline, proposals, limit=24, named_ids=set(),
                             query=_calendar_scope_query(q))
    assert found == [unknown, *supports, current]
    assert baseline == before
    assert "2040-1" not in _calendar_scope_query(q)


@pytest.mark.parametrize("introduction,sibling", [
    ("Consulta de las convocatorias 2039-1 y 2039-2.", None),
    ("Consulta general sobre becas.", "¿Qué cambió en las becas de 2039-2?"),
])
def test_ambiguous_shared_period_or_sibling_only_cannot_replace_a_calendar(introduction, sibling):
    q = calendar_request_from_original(introduction, "¿Cuándo se presentan las becas?", sibling)
    previous = passage("past", 1, "Becas del 3 de abril.", title="Calendario 2038-2",
                       retrieval_channel="calendar")
    proposed = passage("new", 1, "Becas del 5 de abril.", title="Calendario 2039-2",
                       retrieval_channel="calendar")
    atomic = " ".join(q[key] for key in ("title", "description"))
    assert _calendar_scope_query(q) == atomic
    assert _promote_passages([previous], [proposed], limit=1, named_ids=set(),
                             query=_calendar_scope_query(q)) == [previous]


@pytest.mark.parametrize("atomic_period", ["2038-2", "2038"])
def test_atomic_period_or_year_precedes_shared_introduction(atomic_period):
    q = calendar_request_from_original(
        "Consulta general del calendario de becas 2039-2.",
        f"Para comparar, ¿cuándo se presentaban las becas en {atomic_period}?",
    )
    assert _calendar_scope_query(q) == " ".join(q[key] for key in ("title", "description"))
    assert "2039-2" not in _calendar_scope_query(q)


@pytest.mark.parametrize("uncertain", ["truncated", "unverified_request_reference_count"])
def test_incomplete_original_cannot_supply_a_calendar_period(uncertain):
    q = calendar_request_from_original("Consulta de becas 2039-2.", "¿Cuándo se solicitan?")
    q["context"]["document_context"][uncertain] = True
    assert _calendar_scope_query(q) == " ".join(q[key] for key in ("title", "description"))


def test_saturated_results_can_exchange_another_period_but_keep_independent_evidence():
    query = "Fecha de entrega de las becas en 2034-2"
    previous = passage("past", 1, "Entrega de becas el 5 de mayo.",
                       title="Calendario 2034-1", retrieval_channel="calendar")
    undated_scope = passage("uncertain", 1, "Entrega el 4 de mayo.",
                            title="Boletín del comité", retrieval_channel="calendar")
    protected = [passage(f"support-{i}", 1, "Respaldo adicional.",
                         retrieval_channel="semantic") for i in range(22)]
    requested = passage("current", 1, "Entrega de becas el 14 de mayo.",
                        title="Calendario 2034-2", retrieval_channel="calendar")
    baseline = [previous, undated_scope, *protected]
    found = _promote_passages(baseline, [requested], limit=24, named_ids=set(), query=query)
    assert found == [undated_scope, *protected, requested]


@pytest.mark.parametrize(
    "change", ["named", "identity", "ambiguous", "unqualified", "not_calendar"]
)
def test_calendar_rescue_needs_precise_period_and_cannot_displace_protected_support(change):
    query = "Fecha de entrega de las becas en 2034-2"
    previous = passage("past", 1, "La entrega será el 3 de mayo.",
                       title="Calendario 2034-1", retrieval_channel="calendar")
    requested = passage("current", 1, "La entrega será el 15 de mayo.",
                        title="Calendario 2034-2", retrieval_channel="calendar")
    named_ids = {"past"} if change == "named" else set()
    if change == "identity":
        previous["document_identity_rank"] = 1
    if change == "ambiguous":
        previous["title"] = "Circular de entrega"
    if change == "unqualified":
        query = "Fecha de entrega de las becas en 2034"
    if change == "not_calendar":
        requested["retrieval_channel"] = "document_content"
    found = _promote_passages([previous], [requested], limit=1,
                              named_ids=named_ids, query=query)
    assert found == [previous]


def test_regular_retrieve_uses_local_semantics_without_repeating_global_search():
    rows = [passage("guide", n, f"Datos del préstamo cultural. Apartado {n}") for n in range(1, 8)]
    semantic = RankedSemantic([rows[-1]["chunk_id"]])
    before = deepcopy(rows)
    assert retrieve(request(), rows, semantic=semantic)
    assert len(semantic.calls) == 1
    assert len(semantic.passage_calls) == 1
    assert rows == before


def test_candidate_filters_scope_and_superseded_content_before_both_rankings():
    rows = [passage("guide", n, f"Datos del préstamo cultural. Apartado {n}") for n in range(1, 8)]
    excluded = [
        passage("private", 1, "Datos del préstamo cultural", collection_id="secret"),
        passage("old", 1, "Datos del préstamo cultural", validity="superseded"),
        passage("other-case", 1, "Datos del préstamo cultural", case_id="someone-else"),
    ]
    semantic = RankedSemantic([rows[4]["chunk_id"]])
    found = retrieve(request(), [*rows, *excluded], semantic=semantic)
    excluded_ids = {row["chunk_id"] for row in excluded}
    assert semantic.passage_calls
    assert all(not excluded_ids.intersection(ids)
               for _, ids in [*semantic.calls, *semantic.passage_calls])
    assert len(found) <= 24
    assert not excluded_ids.intersection(row["chunk_id"] for row in found)
    assert all({key: row[key] for key in rows[0]} in rows for row in found)


def test_reused_index_cannot_restore_corrected_quote_or_revoked_document():
    rows = [passage("guide", n, f"Datos del préstamo cultural. Apartado {n}") for n in range(1, 8)]
    index = RetrievalIndex(rows)
    q = request()
    assert retrieve(q, rows, index=index, semantic=RankedSemantic())
    corrected = [{**row, "quote": row["quote"] + " Corrección actual.", "version": 2,
                  "sha256": "new-hash"} for row in rows]
    found = retrieve(q, corrected, index=index, semantic=RankedSemantic())
    assert found and all(row["version"] == 2 and row["sha256"] == "new-hash" for row in found)
    assert all(row["quote"].endswith("Corrección actual.") for row in found)
    assert retrieve({**q, "allowed_collection_ids": []}, corrected,
                    index=index, semantic=RankedSemantic()) == []


def test_dense_corpus_preserves_24_budget_and_explicit_document_identity():
    q = request(description="Entregar copia de la Resolución 44 sobre el préstamo cultural")
    policy = [passage("identified", n, f"RESOLUCIÓN 44\nDatos del préstamo cultural. Apartado {n}.",
                      title="Resolución 44", filename="resolucion_44.pdf") for n in range(1, 9)]
    noise = [passage(f"archive-{n}", 1, "Datos del préstamo cultural. Respuesta a la consulta.",
                     title=f"Carta de archivo {n}", category="historical_response")
             for n in range(40)]
    semantic = RankedSemantic([policy[4]["chunk_id"]])
    corpus = [*policy, *noise]
    baseline = _retrieve(q, corpus, semantic=RankedSemantic())
    candidate = retrieve(q, corpus, semantic=semantic)
    assert len(candidate) == 24
    assert len({row["chunk_id"] for row in candidate}) == 24
    identities = {row["chunk_id"] for row in baseline if row.get("document_identity_rank")}
    assert identities
    assert identities.issubset(row["chunk_id"] for row in candidate)
    originals = {row["chunk_id"]: row for row in corpus}
    assert all({key: row[key] for key in originals[row["chunk_id"]]} == originals[row["chunk_id"]]
               for row in candidate)


def test_body_selection_keeps_original_coordinates_under_local_normalization():
    rows = [passage("guide", n, f"Datos del préstamo cultural. Sección {n}.") for n in range(1, 8)]
    q = request()
    ranker = _DocumentPassageRanker(q["title"] + " " + q["description"], RankedSemantic())
    before = deepcopy(rows)
    actual = _baseline_document_content(q, rows, passage_ranker=ranker)
    assert len(actual) == 4
    assert all(row in rows for row in actual)
    assert rows == before


def test_exact_duplicate_copies_collapse_to_canonical_norm_and_preserve_provenance():
    art11 = (
        "Artículo 11. El estudiante puede iniciar su práctica académica solo cuando esté "
        "asentada la respectiva matrícula ante Admisiones y Registro de la Universidad, "
        "previa validación de la coordinación de prácticas y formalización del convenio "
        "vigente con la entidad receptora correspondiente."
    )
    art8 = (
        "Artículo 8. Para iniciar el proceso de prácticas en cualquiera de sus modalidades "
        "el estudiante debe haber aprobado el 80 % de los créditos del plan de estudios, "
        "realizado los talleres de inducción programados por la facultad y cumplido con "
        "los requisitos específicos definidos por el programa académico."
    )
    shared_sha = "a" * 64
    annex_p5 = passage(
        "anexo10", 5, art11,
        sha256=shared_sha,
        title="Anexo 10. Reglamento de prácticas Acuerdo 958 de 2020",
        validity="unknown", retrieval_channel="document_content",
    )
    norm_p5 = passage(
        "norma958", 5, art11,
        sha256=shared_sha,
        title="NORMA. Acuerdo CdF 958 del 7 octubre de 2020. Reglamento de Prácticas",
        validity="unknown", retrieval_channel="document_content",
    )
    annex_p3 = passage(
        "anexo10", 3, art8,
        sha256=shared_sha,
        title="Anexo 10. Reglamento de prácticas Acuerdo 958 de 2020",
        validity="unknown", retrieval_channel="semantic",
    )
    norm_p3 = passage(
        "norma958", 3, art8,
        sha256=shared_sha,
        title="NORMA. Acuerdo CdF 958 del 7 octubre de 2020. Reglamento de Prácticas",
        validity="unknown", retrieval_channel="semantic",
    )
    passages = _PassageGroups([annex_p5, norm_p5, annex_p3, norm_p3])
    collapsed = _collapse_exact_duplicate_copies([annex_p3, annex_p5, norm_p5], passages=passages)
    assert [row["source_id"] for row in collapsed] == ["norma958", "norma958"]
    assert [row["page"] for row in collapsed] == [3, 5]
    assert all(
        row["duplicate_exact_sources"][0]["source_id"] == "anexo10" for row in collapsed
    )

    # Distinct files (different sha256 and document_id) must keep BOTH citations and
    # only use canonical copy quality to order the norm ahead of the annex.
    distinct_annex = {**annex_p5, "sha256": "b" * 64}
    distinct_norm = {**norm_p5, "sha256": "c" * 64}
    ordered = _collapse_exact_duplicate_copies(
        [distinct_annex, distinct_norm],
        passages=_PassageGroups([distinct_annex, distinct_norm]),
    )
    assert [row["source_id"] for row in ordered] == ["norma958", "anexo10"]


def test_near_identical_passages_with_substantive_difference_are_never_collapsed():
    habiles = (
        "Artículo 15. El estudiante cuenta con un plazo máximo de quince (15) días hábiles "
        "para presentar la solicitud de revisión ante el comité correspondiente del programa."
    )
    calendario = (
        "Artículo 15. El estudiante cuenta con un plazo máximo de quince (15) días calendario "
        "para presentar la solicitud de revisión ante el comité correspondiente del programa."
    )
    native = passage("native", 1, habiles, title="Reglamento", method="native", needs_review=False)
    ocr = passage("ocr", 1, calendario, title="Anexo OCR", method="ocr", needs_review=True)
    collapsed = _collapse_exact_duplicate_copies([native, ocr])
    assert [row["source_id"] for row in collapsed] == ["native", "ocr"]


def test_adaptive_requirement_rescue_recovers_missed_subrequirement_without_displacing_named_norm():
    named_rule = passage(
        "reglamento-practicas", 1,
        "Reglamento de prácticas: la matrícula académica obligatoria y los créditos "
        "aprobados del semestre vigente son requisito para iniciar prácticas profesionales.",
        title="Reglamento de prácticas",
    )
    # Distinct historical responses match all R1 terms heavily so R2 falls outside limit=8.
    fillers = [
        passage(
            f"oficio-{i}", 1,
            f"Concepto matrícula académica obligatoria créditos aprobados semestre vigente "
            f"prácticas profesionales exige iniciar "
            f"alfa{chr(97 + i)} beta{chr(97 + i)} gamma{chr(97 + i)} delta{chr(97 + i)} "
            f"epsilon{chr(97 + i)} zeta{chr(97 + i)} eta{chr(97 + i)} theta{chr(97 + i)}.",
            title=f"Oficio {i}",
            category="historical_response",
            collection_id="archivo",
        )
        for i in range(12)
    ]
    # Background docs each mention one term so global IDF stays realistic without answering R2.
    background = [
        passage(
            f"bg-{i}", 1,
            f"Informe anual de archivo general sobre póliza vehicular institucional "
            f"y renovación de contratos administrativos en sede{chr(97 + i)}.",
            title=f"Boletín {i}",
        )
        for i in range(10)
    ]
    missed_r2 = passage(
        "guia-induccion", 2,
        "Lineamientos operativos de bienestar y trámites administrativos generales "
        "del campus universitario para los programas de pregrado y posgrado. "
        "Se recuerda que la póliza estudiantil de prácticas vence cada doce meses "
        "cuando no se radica el acta de inicio ante coordinación administrativa.",
        title="Guía operativa",
    )
    req = {
        "title": "Matrícula obligatoria en prácticas",
        "description": (
            "Según el Reglamento de prácticas, ¿qué exige la matrícula académica obligatoria "
            "de créditos aprobados en el semestre vigente para iniciar prácticas profesionales "
            "y cuándo vence la póliza estudiantil?"
        ),
        "allowed_collection_ids": ["public", "archivo"],
        "request_requirements": [
            {
                "id": "R1",
                "text": (
                    "¿qué exige la matrícula académica obligatoria de créditos aprobados "
                    "en el semestre vigente para iniciar prácticas profesionales"
                ),
            },
            {"id": "R2", "text": "cuándo vence la póliza estudiantil?"},
        ],
    }
    rows = [named_rule, *fillers, *background, missed_r2]
    without_rescue = _retrieve(req, rows, limit=8)
    assert missed_r2["chunk_id"] not in {row["chunk_id"] for row in without_rescue}

    selected = retrieve(req, rows, limit=8)
    ids = {row["chunk_id"] for row in selected}
    assert len(selected) <= 8
    assert named_rule["chunk_id"] in ids
    assert missed_r2["chunk_id"] in ids
    rescued = next(row for row in selected if row["chunk_id"] == missed_r2["chunk_id"])
    assert rescued["retrieval_channel"] == "requirement_rescue"
    assert rescued["rescued_requirement_id"] == "R2"


def test_adaptive_requirement_rescue_skips_when_all_subrequirements_already_covered():
    class TrackingSemantic:
        def __init__(self):
            self.rank_many_calls = 0

        def rank(self, query, eligible, limit=60):
            return []

        def rank_many(self, queries, eligible, limit=60):
            self.rank_many_calls += 1
            return [[] for _ in queries]

    covered_chunk = passage(
        "regla", 1,
        "La matrícula académica exige crédito completo y la inducción pierde vigencia al año.",
        title="Reglamento",
    )
    req = {
        "title": "Matrícula e inducción",
        "description": "¿Qué exige la matrícula académica y cuándo pierde vigencia la inducción?",
        "allowed_collection_ids": ["public"],
        "request_requirements": [
            {"id": "R1", "text": "¿Qué exige la matrícula académica"},
            {"id": "R2", "text": "cuándo pierde vigencia la inducción?"},
        ],
    }
    semantic = TrackingSemantic()
    selected = retrieve(req, [covered_chunk], limit=10, semantic=semantic)
    assert [row["chunk_id"] for row in selected] == [covered_chunk["chunk_id"]]
    assert semantic.rank_many_calls == 0


def test_adaptive_requirement_rescue_skips_semantic_when_no_replaceable_slot_exists():
    from pqrs_claro.source_retrieval import _rescue_uncovered_requirements

    class TrackingSemantic:
        def __init__(self):
            self.rank_many_calls = 0

        def rank_many(self, queries, eligible, limit=60):
            self.rank_many_calls += 1
            return [[] for _ in queries]

    protected = [
        passage(f"doc-{i}", 1, f"Reglamento matrícula obligatoria {i}.",
                retrieval_channel="document_content")
        for i in range(4)
    ]
    missed = passage("other", 1, "La póliza estudiantil vence cada doce meses.")
    req = {
        "title": "Matrícula y póliza",
        "description": "¿Qué exige la matrícula y cuándo vence la póliza?",
        "request_requirements": [
            {"id": "R1", "text": "¿Qué exige la matrícula obligatoria"},
            {"id": "R2", "text": "cuándo vence la póliza estudiantil?"},
        ],
    }
    passages = _PassageGroups([*protected, missed])
    semantic = TrackingSemantic()
    result = _rescue_uncovered_requirements(
        req,
        protected,
        limit=4,
        passages=passages,
        index=RetrievalIndex([*protected, missed]),
        statistics=None,
        semantic=semantic,
        named_ids=set(),
        located=set(),
    )
    assert result == protected
    assert semantic.rank_many_calls == 0


def test_normative_paragrafo_continuation_beats_unrelated_neighbor():
    # Build enough other anchors to fill the 4-slot continuation budget if unordered,
    # then verify the Parágrafo exception right after the article is prioritized.
    article = passage(
        "norma-excepcion", 1,
        "Artículo 15. El estudiante dispondrá de cinco días para solicitar revisión de notas.",
        chunk_id="norma-excepcion:1:1", title="Estatuto académico", line_start=1, line_end=10,
    )
    paragrafo = passage(
        "norma-excepcion", 1,
        "Parágrafo 1. Salvo en pruebas prácticas, el término será de dos días.",
        chunk_id="norma-excepcion:1:2", title="Estatuto académico", line_start=11, line_end=16,
    )
    decoys = []
    for i in range(6):
        decoys.append(passage(
            f"decoy-{i}", 1,
            f"Nota general {i} sobre revisión de notas académicas del curso {i}.",
            chunk_id=f"decoy-{i}:1:1", title=f"Circular {i}", line_start=1, line_end=10,
        ))
        decoys.append(passage(
            f"decoy-{i}", 1,
            f"Información administrativa complementaria del archivo {i}.",
            chunk_id=f"decoy-{i}:1:2", title=f"Circular {i}", line_start=11, line_end=16,
        ))
    req = {
        "title": "Revisión de notas",
        "description": "¿Cuál es el término para solicitar revisión de notas?",
        "allowed_collection_ids": ["public"],
    }
    selected = retrieve(req, [article, paragrafo, *decoys], limit=12)
    selected_ids = {row["chunk_id"] for row in selected}
    assert article["chunk_id"] in selected_ids
    assert paragrafo["chunk_id"] in selected_ids


def test_backward_parent_article_rescued_when_hit_starts_at_paragrafo():
    parent_article = passage(
        "norma-retro", 2,
        "Artículo 20. Todo trámite ordinario de homologación se radicará por el portal.",
        chunk_id="norma-retro:2:1", title="Estatuto académico", line_start=1, line_end=8,
    )
    paragrafo_hit = passage(
        "norma-retro", 2,
        "Parágrafo único. Salvo fuerza mayor comprobada, la homologación especial aplica.",
        chunk_id="norma-retro:2:2", title="Estatuto académico", line_start=9, line_end=14,
    )
    req = {
        "title": "Fuerza mayor en homologación especial",
        "description": "¿Cómo aplica la fuerza mayor comprobada en homologación especial?",
        "allowed_collection_ids": ["public"],
    }
    selected = retrieve(req, [parent_article, paragrafo_hit], limit=4)
    selected_ids = {row["chunk_id"] for row in selected}
    assert paragrafo_hit["chunk_id"] in selected_ids
    assert parent_article["chunk_id"] in selected_ids


@pytest.mark.parametrize("prefer_period", [False, True])
def test_fast_date_passages_matches_reference_bm25_including_ties_and_prepared_terms(prefer_period):
    from collections import Counter

    from pqrs_claro.source_retrieval import RetrievalIndex, _date_passages, terms_key, tokenize

    rows = [
        passage(
            "cal-a", 1,
            "Convocatoria 2027-1: inscripción de examen el 14 de mayo. Informaciones adicionales.",
            title="Calendario examen inscripción 2027-1",
        ),
        passage(
            "cal-b", 1,
            "Convocatoria 2027-1: inscripción de examen el 18 de mayo. Requisitos de inscripción.",
            title="Calendario examen 2027-1",
        ),
        passage(
            "cal-c", 1,
            "Convocatoria 2027-1: inscripción de examen el 20 de mayo. Examen examen examen.",
            title="Calendario 2027-1",
        ),
        passage(
            "cal-old", 1,
            "Convocatoria 2023-2: inscripción de examen el 10 de noviembre.",
            title="Calendario 2023-2",
        ),
    ]
    prepared = {
        terms_key(row): Counter(tokenize(f"{row['title']} {row['quote']}"))
        for row in rows[:-1]
    }
    request = {
        "title": "Fecha de inscripción de examen 2027-1",
        "description": "¿Cuándo es la fecha de inscripción de examen para 2027-1?",
    }
    index = RetrievalIndex(rows, prepared_terms=prepared)
    reference = _date_passages(request, rows, index=None, prefer_period=prefer_period)
    fast = _date_passages(request, rows, index=index, prefer_period=prefer_period)
    assert [row["chunk_id"] for row in fast] == [row["chunk_id"] for row in reference]


def test_global_bm25_norm_leader_survives_historical_answers_and_weak_adjacent_qa():
    norm = passage(
        "reglamento-posgrado", 10,
        "Artículo 23. En posgrado se solicita al Comité de Posgrado la cancelación "
        "de un curso si no ha superado el 50 por ciento de la evaluación académica. "
        "La prueba de suficiencia se tramita antes del período y sólo se registra si aprueba.",
        title="Reglamento de Posgrado",
    )
    # 12 historical answers with explicit answer marker + 8-page weakly related Q&A.
    answers = [
        passage(
            f"resp-{i}", 1,
            f"Damos respuesta a su solicitud sobre curso y programa académico "
            f"en bloque{chr(97 + i)} registro{chr(97 + i)} periodo{chr(97 + i)}.",
            title=f"Respuesta histórica {i}",
            category="historical_response",
            collection_id="archivo",
        )
        for i in range(12)
    ]
    weak_qa = [
        passage(
            "oficio-largo", 1,
            "3. Copia enviada por el profesor donde anuncia el programa del curso de mecánica.",
            chunk_id="oficio-largo:1",
            title="Oficio histórico extenso",
            category="historical_response",
            collection_id="archivo",
            line_start=1, line_end=5,
        ),
        *[
            passage(
                "oficio-largo", p,
                f"Página {p} de respuesta histórica sobre archivo de correo sin posgrado.",
                chunk_id=f"oficio-largo:{p}",
                title="Oficio histórico extenso",
                category="historical_response",
                collection_id="archivo",
                line_start=1, line_end=5,
            )
            for p in range(2, 9)
        ],
    ]
    req = {
        "title": "Cancelación de curso y prueba de suficiencia en posgrado",
        "description": (
            "En un programa de posgrado, ¿hasta qué porcentaje evaluado puede pedirse la "
            "cancelación de un curso ante el Comité de Posgrado y cuándo se tramita una "
            "prueba de suficiencia?"
        ),
        "allowed_collection_ids": ["public", "archivo"],
    }
    selected = retrieve(req, [norm, *answers, *weak_qa], limit=12)
    selected_ids = {row["chunk_id"] for row in selected}
    assert norm["chunk_id"] in selected_ids
    assert not any(row.get("retrieval_channel") == "adjacent_answer" for row in selected)


def test_lexical_hit_that_is_also_top_semantic_is_never_evicted_for_semantic_fourth():
    top_both = passage(
        "res-00031", 1,
        "Resolución Académica 00031: examen de admisión 2027-1 los días 26 y 27 de octubre.",
        title="Resolución Académica 00031",
        category="historical_attachment",
        collection_id="archivo",
    )
    lex_fillers = [
        passage(
            f"filler-{i}", 1,
            f"Nota examen admisión calendario convocatoria bloque{chr(97 + i)} "
            f"grupo{chr(97 + i)} sede{chr(97 + i)}.",
            title=f"Boletín {i}",
            category="historical_response",
            collection_id="archivo",
        )
        for i in range(10)
    ]
    sem_extras = [
        passage(f"sem-{i}", 1, f"Contenido semántico adicional {i}.", title=f"Extra {i}")
        for i in range(2, 5)
    ]
    corpus = [top_both, *lex_fillers, *sem_extras]
    req = {
        "title": "Fecha del examen de admisión 2027-1",
        "description": "¿Cuándo se presenta el examen de admisión 2027-1?",
        "allowed_collection_ids": ["public", "archivo"],
    }

    class Semantic:
        def rank(self, query, eligible, limit=60):
            return [
                {**top_both, "semantic_score": 0.99},
                {**sem_extras[0], "semantic_score": 0.95},
                {**sem_extras[1], "semantic_score": 0.92},
                {**sem_extras[2], "semantic_score": 0.80},
            ]

    selected = retrieve(req, corpus, limit=8, semantic=Semantic())
    ids = {row["chunk_id"] for row in selected}
    assert top_both["chunk_id"] in ids
    assert sem_extras[2]["chunk_id"] not in ids


def test_exact_duplicate_collapse_preserves_requested_convocatoria_over_native_other_period():
    shared_quote = (
        "El aspirante deberá presentarse en el campus asignado treinta minutos antes de la hora "
        "fijada con su documento de identidad original vigente, lápiz de mina negra número dos y "
        "borrador de nata; no se permitirá el ingreso de teléfonos celulares, relojes inteligentes "
        "ni calculadoras programables al aula de evaluación."
    )
    cal_2026_p6 = passage(
        "cal-2026-1", 6, shared_quote,
        title="Calendario de admisión 2026-1",
        filename="calendario_2026_1.pdf",
        method="native",
        needs_review=False,
    )
    cal_2027_p4 = passage(
        "cal-2027-1", 4, shared_quote,
        title="Calendario de admisión 2027-1",
        filename="calendario_2027_1.pdf",
        method="ocr",
        needs_review=True,
    )
    req = {
        "title": "Reglas de ingreso al aula convocatoria 2027-1",
        "description": (
            "Para la convocatoria 2027-1, ¿qué elementos debe llevar el aspirante al aula "
            "de evaluación y qué objetos están prohibidos?"
        ),
        "allowed_collection_ids": ["public"],
    }
    selected = retrieve(req, [cal_2026_p6, cal_2027_p4], limit=24)
    assert [(row["source_id"], row["page"], row["method"]) for row in selected] == [
        ("cal-2027-1", 4, "ocr"),
        ("cal-2026-1", 6, "native"),
    ]


def test_exact_duplicate_collapse_keeps_both_when_scope_or_document_identity_uncertain():
    shared_quote = (
        "La inscripción únicamente queda formalizada una vez el aspirante realiza el pago de "
        "los derechos de inscripción en los canales autorizados, diligencia el formulario "
        "electrónico institucional y descarga la credencial oficial de citación dentro del "
        "plazo publicado por la Dirección de Admisiones y Registro."
    )
    pregrado = passage(
        "guia-pre-2027", 2, shared_quote,
        title="Guía técnica para aspirantes nuevos pregrado 2027-1",
        filename="guia_pregrado_2027_1.pdf",
        method="ocr",
        needs_review=True,
    )
    posgrado = passage(
        "guia-pos-2027", 3, shared_quote,
        title="Guía técnica para aspirantes nuevos posgrado 2027-1",
        filename="guia_posgrado_2027_1.pdf",
        method="native",
        needs_review=False,
    )
    assert [row["source_id"] for row in _collapse_exact_duplicate_copies([posgrado, pregrado])] == [
        "guia-pos-2027", "guia-pre-2027",
    ]

    numbered_act = passage(
        "res-031", 1, shared_quote,
        title="Resolución Académica 031 de 2026",
        filename="resolucion_031_2026.pdf",
        method="ocr",
        needs_review=True,
    )
    unnumbered_guide = passage(
        "guia-2026", 4, shared_quote,
        title="Guía informativa de inscripción 2026",
        filename="guia_informativa_2026.pdf",
        method="native",
        needs_review=False,
    )
    assert [
        row["source_id"]
        for row in _collapse_exact_duplicate_copies([unnumbered_guide, numbered_act])
    ] == ["guia-2026", "res-031"]

    manual = passage(
        "manual-bienestar", 1, shared_quote,
        title="Manual de Bienestar Universitario",
        filename="manual_bienestar.pdf",
        method="ocr",
        needs_review=True,
    )
    boletin = passage(
        "boletin-registro", 2, shared_quote,
        title="Boletín de Registro Académico",
        filename="boletin_registro.pdf",
        method="native",
        needs_review=False,
    )
    assert [row["source_id"] for row in _collapse_exact_duplicate_copies([boletin, manual])] == [
        "boletin-registro", "manual-bienestar",
    ]


def test_requirement_rescue_keeps_date_search_open_when_candidate_only_mentions_topic_at_limit_24():
    named_rule = passage(
        "reglamento-practicas", 1,
        "Reglamento de prácticas: la matrícula académica obligatoria y los créditos "
        "aprobados del semestre vigente son requisito para iniciar prácticas profesionales.",
        title="Reglamento de prácticas",
    )
    fillers = []
    for i in range(25):
        tag = (
            f"alfa{chr(97 + i % 26)}{chr(97 + i // 26)} beta{chr(97 + i % 26)} "
            f"gamma{chr(97 + i % 26)} delta{chr(97 + i % 26)} "
            f"epsilon{chr(97 + i % 26)} zeta{chr(97 + i % 26)}"
        )
        if i == 0:
            extra = " En el expediente 2026-0412 se menciona una póliza estudiantil."
        elif i == 1:
            extra = (
                " Medellín, 12 de mayo de 2026. Primera nota sobre archivos internos. "
                "Segunda nota sin plazos aplicables. En el trámite se menciona una póliza "
                "estudiantil."
            )
        else:
            extra = ""
        fillers.append(
            passage(
                f"oficio-{i}", 1,
                f"Concepto matrícula académica obligatoria créditos aprobados semestre vigente "
                f"prácticas profesionales exige iniciar {tag}.{extra}",
                title=f"Oficio {i}",
                category="historical_response",
                collection_id="archivo",
            )
        )
    background = [
        passage(
            f"bg-{i}", 1,
            "Informe anual de archivo general sobre póliza vehicular institucional "
            f"que vence cada año y renovación de contratos en sede{chr(97 + i % 26)}"
            f"{chr(97 + i // 26)}.",
            title=f"Boletín {i}",
        )
        for i in range(25)
    ]
    guide_with_deadline = passage(
        "guia-poliza", 2,
        "Lineamientos operativos de bienestar y trámites administrativos generales "
        "del campus universitario para los programas de pregrado y posgrado. "
        "Se recuerda que la póliza estudiantil de prácticas vence cada doce meses "
        "cuando no se radica el acta de inicio ante coordinación administrativa.",
        title="Guía operativa",
    )
    req = {
        "title": "Matrícula obligatoria en prácticas",
        "description": (
            "Según el Reglamento de prácticas, ¿qué exige la matrícula académica obligatoria "
            "de créditos aprobados en el semestre vigente para iniciar prácticas profesionales "
            "y cuándo vence la póliza estudiantil?"
        ),
        "allowed_collection_ids": ["public", "archivo"],
        "request_requirements": [
            {
                "id": "R1",
                "text": (
                    "¿qué exige la matrícula académica obligatoria de créditos aprobados "
                    "en el semestre vigente para iniciar prácticas profesionales"
                ),
            },
            {"id": "R2", "text": "cuándo vence la póliza estudiantil?"},
        ],
    }
    rows = [named_rule, *fillers, *background, guide_with_deadline]
    without_rescue = _retrieve(req, rows, limit=24)
    assert len(without_rescue) == 24
    assert guide_with_deadline["chunk_id"] not in {row["chunk_id"] for row in without_rescue}

    selected = retrieve(req, rows, limit=24)
    assert len(selected) == 24
    ids = {row["chunk_id"] for row in selected}
    assert named_rule["chunk_id"] in ids
    assert guide_with_deadline["chunk_id"] in ids
    rescued = next(row for row in selected if row["chunk_id"] == guide_with_deadline["chunk_id"])
    assert rescued["retrieval_channel"] == "requirement_rescue"
    assert rescued["rescued_requirement_id"] == "R2"


def test_pdf_library_catalog_period_preserves_requested_convocatoria_page_2_both_directions(
    tmp_path,
):
    import pymupdf

    from pqrs_claro.extraction import PDFExtractor
    from pqrs_claro.source_library import SourceLibrary

    shared_p2 = (
        "El aspirante deberá presentarse en el campus asignado treinta minutos antes de la hora "
        "fijada con su documento de identidad original vigente, lápiz de mina negra número dos y "
        "borrador de nata; no se permitirá el ingreso de teléfonos celulares, relojes inteligentes "
        "ni calculadoras programables al aula de evaluación."
    )

    def make_pdf(pages):
        with pymupdf.open() as doc:
            for text in pages:
                page = doc.new_page()
                page.insert_textbox((40, 40, 550, 760), text, fontsize=11)
            return doc.tobytes()

    library = SourceLibrary(tmp_path / "data", PDFExtractor())
    library.save_collection({"id": "admisiones", "name": "Admisiones"})
    s2026 = library.add(
        "calendario_admision.pdf",
        make_pdf(["Calendario de admisión convocatoria 2026-1.", shared_p2]),
        title="Calendario de admisión",
        category="institutional_norm",
        origin="Oficial",
        collection_id="admisiones",
    )
    s2027 = library.add(
        "calendario_admision.pdf",
        make_pdf(["Calendario de admisión convocatoria 2027-1.", shared_p2]),
        title="Calendario de admisión",
        category="institutional_norm",
        origin="Oficial",
        collection_id="admisiones",
    )
    library.update_sector_labels(
        s2026["id"], topics=["Admisiones"], issuer="Admisiones", period="2026-1",
        expected_revision=0,
    )
    library.update_sector_labels(
        s2027["id"], topics=["Admisiones"], issuer="Admisiones", period="2027-1",
        expected_revision=0,
    )
    library.review(
        s2026["id"], reviewed_by="Equipo QA", review_note="Revisado.", validity="current"
    )
    library.link_collections("case-period", ["admisiones"])
    _, chunks = library.snapshot("case-period")
    labels = library.sector_labels("case-period")
    assert labels[s2026["id"]]["period"] == "2026-1"
    assert labels[s2027["id"]]["period"] == "2027-1"

    def ask(period, *, use_labels):
        req = {
            "id": f"P-{period}",
            "title": f"Reglas de ingreso al aula {period}",
            "description": (
                f"Para la convocatoria {period}, ¿qué elementos debe llevar el aspirante al aula "
                "de evaluación y qué objetos están prohibidos?"
            ),
            "allowed_collection_ids": ["admisiones"],
        }
        kwargs = {"sector_labels": labels} if use_labels else {}
        return retrieve(req, chunks, limit=24, **kwargs)

    for use_labels in (False, True):
        sel_2027 = ask("2027-1", use_labels=use_labels)
        p2_2027 = [r for r in sel_2027 if r["source_id"] == s2027["id"] and r["page"] == 2]
        assert len(p2_2027) == 1
        assert "lápiz de mina negra" in p2_2027[0]["quote"]
        idx_2027 = next(
            i for i, r in enumerate(sel_2027) if r["source_id"] == s2027["id"] and r["page"] == 2
        )
        idx_2026 = next(
            i for i, r in enumerate(sel_2027) if r["source_id"] == s2026["id"] and r["page"] == 2
        )
        assert idx_2027 < idx_2026

        sel_2026 = ask("2026-1", use_labels=use_labels)
        p2_2026 = [r for r in sel_2026 if r["source_id"] == s2026["id"] and r["page"] == 2]
        assert len(p2_2026) == 1
        assert "lápiz de mina negra" in p2_2026[0]["quote"]
        idx_2026_rev = next(
            i for i, r in enumerate(sel_2026) if r["source_id"] == s2026["id"] and r["page"] == 2
        )
        idx_2027_rev = next(
            i for i, r in enumerate(sel_2026) if r["source_id"] == s2027["id"] and r["page"] == 2
        )
        assert idx_2026_rev < idx_2027_rev

    # Also verify catalog-only periods (no period in cover text at all) when labels are passed.
    lib_only_cat = SourceLibrary(tmp_path / "data-cat", PDFExtractor())
    lib_only_cat.save_collection({"id": "admisiones", "name": "Admisiones"})
    c2026 = lib_only_cat.add(
        "calendario_admision.pdf",
        make_pdf(["Portada edición anterior del calendario.", shared_p2]),
        title="Calendario de admisión",
        category="institutional_norm",
        origin="Oficial",
        collection_id="admisiones",
    )
    c2027 = lib_only_cat.add(
        "calendario_admision.pdf",
        make_pdf(["Portada edición nueva del calendario.", shared_p2]),
        title="Calendario de admisión",
        category="institutional_norm",
        origin="Oficial",
        collection_id="admisiones",
    )
    lib_only_cat.update_sector_labels(
        c2026["id"], topics=["Admisiones"], issuer="Admisiones", period="2026-1",
        expected_revision=0,
    )
    lib_only_cat.update_sector_labels(
        c2027["id"], topics=["Admisiones"], issuer="Admisiones", period="2027-1",
        expected_revision=0,
    )
    lib_only_cat.review(
        c2026["id"], reviewed_by="Equipo QA", review_note="Revisado.", validity="current"
    )
    lib_only_cat.link_collections("case-cat", ["admisiones"])
    _, cat_chunks = lib_only_cat.snapshot("case-cat")
    cat_labels = lib_only_cat.sector_labels("case-cat")
    req_cat_2027 = {
        "id": "P-cat-2027",
        "title": "Reglas de ingreso al aula 2027-1",
        "description": "Para 2027-1, ¿qué elementos debe llevar el aspirante al aula?",
        "allowed_collection_ids": ["admisiones"],
    }
    sel_cat = retrieve(req_cat_2027, cat_chunks, limit=24, sector_labels=cat_labels)
    assert any(r["source_id"] == c2027["id"] and r["page"] == 2 for r in sel_cat)


def test_requirement_rescue_ignores_nearby_price_when_searching_deadline_at_limit_24():
    from pqrs_claro.evidence_contract import apply_evidence_contract
    from pqrs_claro.source_retrieval import (
        _passage_data_windows,
        _requirement_covered,
        _requirement_data_kinds,
        _search_words,
        tokenize,
    )

    named_rule = passage(
        "reglamento-practicas", 1,
        "Reglamento de prácticas: la matrícula académica obligatoria y los créditos "
        "aprobados del semestre vigente son requisito para iniciar prácticas profesionales.",
        title="Reglamento de prácticas",
    )

    def make_fillers(oficio_0_extra):
        rows = []
        for i in range(25):
            tag = (
                f"alfa{chr(97 + i % 26)}{chr(97 + i // 26)} beta{chr(97 + i % 26)} "
                f"gamma{chr(97 + i % 26)} delta{chr(97 + i % 26)} "
                f"epsilon{chr(97 + i % 26)} zeta{chr(97 + i % 26)}"
            )
            extra = f" {oficio_0_extra}" if i == 0 and oficio_0_extra else ""
            rows.append(
                passage(
                    f"oficio-{i}", 1,
                    f"Concepto matrícula académica obligatoria créditos aprobados semestre vigente "
                    f"prácticas profesionales exige iniciar {tag}.{extra}",
                    title=f"Oficio {i}",
                    category="historical_response",
                    collection_id="archivo",
                )
            )
        return rows

    background = [
        passage(
            f"bg-{i}", 1,
            "Informe anual de archivo general sobre póliza vehicular institucional "
            f"que vence cada año y renovación de contratos en sede{chr(97 + i % 26)}"
            f"{chr(97 + i // 26)}.",
            title=f"Boletín {i}",
        )
        for i in range(25)
    ]
    guide = passage(
        "guia-poliza", 2,
        "Lineamientos operativos de bienestar y trámites administrativos generales "
        "del campus universitario para los programas de pregrado y posgrado. "
        "Se recuerda que la póliza estudiantil de prácticas vence cada doce meses "
        "cuando no se radica el acta de inicio ante coordinación administrativa.",
        title="Guía operativa",
    )
    req = {
        "id": "P-POLIZA",
        "title": "Matrícula obligatoria en prácticas",
        "description": (
            "Según el Reglamento de prácticas, ¿qué exige la matrícula académica obligatoria "
            "de créditos aprobados en el semestre vigente para iniciar prácticas profesionales "
            "y cuándo vence la póliza estudiantil?"
        ),
        "allowed_collection_ids": ["public", "archivo"],
        "request_requirements": [
            {
                "id": "R1",
                "text": (
                    "¿qué exige la matrícula académica obligatoria de créditos aprobados "
                    "en el semestre vigente para iniciar prácticas profesionales"
                ),
            },
            {"id": "R2", "text": "cuándo vence la póliza estudiantil?"},
        ],
    }

    # Baseline without the price sentence: guide p. 2 is retrieved.
    sel_base = retrieve(req, [named_rule, *make_fillers(""), *background, guide], limit=24)
    assert len(sel_base) == 24
    assert any(r["source_id"] == "guia-poliza" and r["page"] == 2 for r in sel_base)

    # Adding a nearby price ("30 pesos") must NOT satisfy the temporal deadline requirement.
    price_mention = "La póliza estudiantil figura en el archivo. El curso cuesta 30 pesos."
    fillers_with_price = make_fillers(price_mention)
    sel_price = retrieve(req, [named_rule, *fillers_with_price, *background, guide], limit=24)
    assert len(sel_price) == 24
    ids = {r["chunk_id"] for r in sel_price}
    assert named_rule["chunk_id"] in ids
    assert guide["chunk_id"] in ids
    rescued = next(r for r in sel_price if r["chunk_id"] == guide["chunk_id"])
    assert rescued["retrieval_channel"] == "requirement_rescue"
    assert rescued["rescued_requirement_id"] == "R2"

    # Without the guide, the mention + 30 pesos does not cover R2 and keeps expiry pending.
    sel_no_guide = retrieve(req, [named_rule, *fillers_with_price, *background], limit=24)
    assert not any(r["source_id"] == "guia-poliza" for r in sel_no_guide)
    oficio_0 = next(r for r in sel_no_guide if r["source_id"] == "oficio-0")
    r2_terms = set(tokenize(_search_words("cuándo vence la póliza estudiantil?")))
    r2_kinds = _requirement_data_kinds("cuándo vence la póliza estudiantil?")
    assert r2_kinds == frozenset({"temporal"})
    oficio_info = (
        set(tokenize(_search_words(oficio_0["quote"]))),
        _passage_data_windows(oficio_0["quote"]),
    )
    assert not _requirement_covered(
        r2_terms,
        {"poliza", "estudiantil", "vence"},
        [oficio_info],
        required_kinds=r2_kinds,
    )
    finding_pending = {
        "request_id": req["id"],
        "status": "needs_evidence",
        "supports": [named_rule],
        "missing": [
            {
                "id": "m-r2",
                "kind": "fact",
                "reason_code": "fact_confirmation",
                "description": "Plazo de vencimiento de la póliza estudiantil.",
                "stage": "evidence",
                "blocks_approval": True,
                "requirement_ids": ["R2"],
            }
        ],
        "actions": [],
        "checks": [],
        "sufficiency": {
            "coverage_complete": False,
            "request_requirements": req["request_requirements"],
            "coverage": [],
            "requirement_checks": [
                {"requirement_id": "R1", "status": "supported",
                 "coverage_indexes": [], "missing_indexes": []},
                {"requirement_id": "R2", "status": "pending",
                 "coverage_indexes": [], "missing_indexes": [0]},
            ],
        },
    }
    contracted = apply_evidence_contract(req, finding_pending)
    assert contracted["status"] == "needs_evidence"
    assert any(m.get("blocks_approval") for m in contracted["missing"])


def test_retrieval_preserves_distinct_council_issuers_and_uncertain_act_identity(tmp_path):
    import pymupdf

    from pqrs_claro.extraction import PDFExtractor
    from pqrs_claro.source_library import SourceLibrary

    def make_pdf(pages):
        with pymupdf.open() as document:
            for page_text in pages:
                page = document.new_page()
                page.insert_textbox((40, 40, 550, 760), page_text, fontsize=11)
            return document.tobytes()

    shared_rule = (
        "Artículo 14. La regla general establece que toda solicitud de homologación de asignaturas "
        "cursadas en programas externos deberá radicarse dentro de los primeros diez días hábiles "
        "del semestre académico con certificado oficial de calificaciones, contenido programático "
        "detallado y concepto previo del comité curricular correspondiente."
    )
    assert len(shared_rule) > 240

    for idx, (include_issuer_in_cover, fname_acad, fname_sup) in enumerate([
        (True, "acuerdo_031_2027_acad.pdf", "acuerdo_031_2027_sup.pdf"),
        (False, "acuerdo_031_version_extendida.pdf", "a.pdf"),
    ]):
        lib = SourceLibrary(tmp_path / f"data-{idx}", PDFExtractor())
        lib.save_collection({"id": "normas", "name": "Normas"})
        p1_acad = (
            "Acuerdo 031 de 2027 expedido por el Consejo Académico."
            if include_issuer_in_cover
            else "Acuerdo 031 de 2027. Disposiciones generales sobre trámites."
        )
        p1_sup = (
            "Acuerdo 031 de 2027 expedido por el Consejo Superior."
            if include_issuer_in_cover
            else "Acuerdo 031 de 2027. Disposiciones generales sobre trámites."
        )
        s_acad = lib.add(
            fname_acad,
            make_pdf([p1_acad, shared_rule]),
            title="Acuerdo 031 de 2027",
            category="institutional_norm",
            origin="Oficial",
            collection_id="normas",
        )
        s_sup = lib.add(
            fname_sup,
            make_pdf([p1_sup, shared_rule]),
            title="Acuerdo 031 de 2027",
            category="institutional_norm",
            origin="Oficial",
            collection_id="normas",
        )
        lib.update_sector_labels(
            s_acad["id"],
            topics=["Normativa"],
            issuer="Consejo Académico",
            period=None,
            expected_revision=0,
        )
        lib.update_sector_labels(
            s_sup["id"],
            topics=["Normativa"],
            issuer="Consejo Superior",
            period=None,
            expected_revision=0,
        )
        # Mark Consejo Superior as reviewed to confirm quality tie-breaks never erase Académico.
        lib.review(
            s_sup["id"], reviewed_by="Equipo QA", review_note="Revisado.", validity="current"
        )
        lib.link_collections(f"case-{idx}", ["normas"])
        _, chunks = lib.snapshot(f"case-{idx}")
        labels = lib.sector_labels(f"case-{idx}")
        issuer_of = {s_acad["id"]: "Consejo Académico", s_sup["id"]: "Consejo Superior"}

        for target_council, target_source, other_source in [
            ("Consejo Académico", s_acad, s_sup),
            ("Consejo Superior", s_sup, s_acad),
        ]:
            for req in [
                {
                    "id": f"Q-bare-{idx}-{target_council}",
                    "title": f"Regla del {target_council}",
                    "description": f"¿Qué regla estableció el {target_council}?",
                    "allowed_collection_ids": ["normas"],
                },
                {
                    "id": f"Q-named-{idx}-{target_council}",
                    "title": f"Regla de homologación del {target_council}",
                    "description": (
                        f"¿Qué regla de homologación estableció el {target_council} "
                        "en el Acuerdo 031 de 2027?"
                    ),
                    "allowed_collection_ids": ["normas"],
                },
            ]:
                selected = retrieve(req, chunks, limit=24, sector_labels=labels)
                p2_rows = [row for row in selected if row["page"] == 2]
                p2_ids = [row["source_id"] for row in p2_rows]
                assert target_source["id"] in p2_ids
                assert other_source["id"] in p2_ids
                assert issuer_of[p2_rows[0]["source_id"]] == target_council
                target_p2 = next(r for r in p2_rows if r["source_id"] == target_source["id"])
                assert "homologación de asignaturas" in target_p2["quote"]

    # Uncertain identity: two distinct unlabeled "Acuerdo 031 de 2027" PDFs must keep both p. 2.
    lib_uncertain = SourceLibrary(tmp_path / "data-uncertain", PDFExtractor())
    lib_uncertain.save_collection({"id": "normas", "name": "Normas"})
    u1 = lib_uncertain.add(
        "acuerdo_031_a.pdf",
        make_pdf(["Acuerdo 031 de 2027. Portada ejemplar A.", shared_rule]),
        title="Acuerdo 031 de 2027",
        category="institutional_norm",
        origin="Oficial",
        collection_id="normas",
    )
    u2 = lib_uncertain.add(
        "acuerdo_031_b.pdf",
        make_pdf(["Acuerdo 031 de 2027. Portada ejemplar B.", shared_rule]),
        title="Acuerdo 031 de 2027",
        category="institutional_norm",
        origin="Oficial",
        collection_id="normas",
    )
    lib_uncertain.link_collections("case-uncertain", ["normas"])
    _, u_chunks = lib_uncertain.snapshot("case-uncertain")
    u_req = {
        "id": "Q-uncertain",
        "title": "Regla del Acuerdo 031 de 2027",
        "description": "¿Qué regla estableció el Acuerdo 031 de 2027?",
        "allowed_collection_ids": ["normas"],
    }
    u_selected = retrieve(u_req, u_chunks, limit=24, sector_labels={})
    u_p2_ids = {row["source_id"] for row in u_selected if row["page"] == 2}
    assert u_p2_ids == {u1["id"], u2["id"]}


def test_distinct_pdf_commissions_keep_both_p2_when_unlabeled_and_prioritize_after_labeling(
    tmp_path,
):
    import pymupdf

    from pqrs_claro.extraction import PDFExtractor
    from pqrs_claro.source_library import SourceLibrary

    def make_pdf(pages):
        with pymupdf.open() as document:
            for page_text in pages:
                page = document.new_page()
                page.insert_textbox((40, 40, 550, 760), page_text, fontsize=11)
            return document.tobytes()

    shared_p2 = (
        "Artículo 9. Toda asignación docente semestral deberá quedar registrada en el sistema "
        "académico institucional dentro de los cinco días hábiles previos al inicio de clases, "
        "con indicación expresa de la dedicación horaria, la modalidad del curso y el aval "
        "escrito de la coordinación curricular correspondiente."
    )
    assert len(shared_p2) > 240

    lib = SourceLibrary(tmp_path / "data", PDFExtractor())
    lib.save_collection({"id": "normas", "name": "Normas"})
    s_hist = lib.add(
        "acuerdo_031_historia.pdf",
        make_pdf(
            [
                "Acuerdo 031 de 2027 sobre asignación docente.\n"
                "Emitido por la Comisión de Historia.",
                shared_p2,
            ]
        ),
        title="Acuerdo 031 de 2027 sobre asignación docente",
        category="institutional_norm",
        origin="Oficial",
        collection_id="normas",
    )
    s_bio = lib.add(
        "acuerdo_031_biologia.pdf",
        make_pdf(
            [
                "Acuerdo 031 de 2027 sobre asignación docente.\n"
                "Emitido por la Comisión de Biología.",
                shared_p2,
            ]
        ),
        title="Acuerdo 031 de 2027 sobre asignación docente",
        category="institutional_norm",
        origin="Oficial",
        collection_id="normas",
    )
    lib.review(s_bio["id"], reviewed_by="Equipo QA", review_note="Revisado.", validity="current")
    lib.link_collections("case-docente", ["normas"])
    _, chunks = lib.snapshot("case-docente")

    req_hist = {
        "id": "Q-HIST",
        "title": "Asignación docente Comisión de Historia",
        "description": (
            "¿Cuál es la regla de asignación docente del Acuerdo 031 de 2027 "
            "para la Comisión de Historia?"
        ),
        "allowed_collection_ids": ["normas"],
    }
    # 1) Unlabeled issuers: distinct files must conserve BOTH p. 2 citations.
    unlabeled = retrieve(
        req_hist, chunks, limit=24, sector_labels=lib.sector_labels("case-docente")
    )
    unlabeled_p2 = {row["source_id"] for row in unlabeled if row["page"] == 2}
    assert unlabeled_p2 == {s_hist["id"], s_bio["id"]}

    # 2) Label issuers and verify both directions prioritize the requested commission.
    lib.update_sector_labels(
        s_hist["id"], topics=["Docencia"], issuer="Comisión de Historia", period=None,
        expected_revision=0,
    )
    lib.update_sector_labels(
        s_bio["id"], topics=["Docencia"], issuer="Comisión de Biología", period=None,
        expected_revision=0,
    )
    labels = lib.sector_labels("case-docente")
    for query_text, expected_first, expected_second in [
        ("Comisión de Historia", s_hist["id"], s_bio["id"]),
        ("Comisión de Biología", s_bio["id"], s_hist["id"]),
        ("Historia", s_hist["id"], s_bio["id"]),
        ("Biología", s_bio["id"], s_hist["id"]),
    ]:
        req = {
            "id": f"Q-{query_text}",
            "title": f"Asignación docente {query_text}",
            "description": (
                f"Para {query_text}, ¿cuál es la regla de asignación docente "
                "del Acuerdo 031 de 2027?"
            ),
            "allowed_collection_ids": ["normas"],
        }
        selected = retrieve(req, chunks, limit=24, sector_labels=labels)
        p2_ids = [row["source_id"] for row in selected if row["page"] == 2]
        assert p2_ids[:2] == [expected_first, expected_second]


def test_bulletins_with_full_date_only_in_title_and_cover_preserve_and_order_requested_day(
    tmp_path,
):
    import pymupdf

    from pqrs_claro.extraction import PDFExtractor
    from pqrs_claro.source_library import SourceLibrary

    def make_pdf(pages):
        with pymupdf.open() as document:
            for page_text in pages:
                page = document.new_page()
                page.insert_textbox((40, 40, 550, 760), page_text, fontsize=11)
            return document.tobytes()

    shared_rule = (
        "Regla operativa 4. Todo contrato de prestación de servicios profesionales que supere "
        "cincuenta salarios mínimos mensuales vigentes requerirá estudio previo de conveniencia, "
        "certificado de disponibilidad presupuestal vigente y verificación documental completa "
        "antes de la suscripción formal del acta de inicio."
    )
    assert len(shared_rule) > 240

    lib = SourceLibrary(tmp_path / "data-boletines", PDFExtractor())
    lib.save_collection({"id": "contratacion", "name": "Contratación"})
    s_may2 = lib.add(
        "boletin_contratacion_2_mayo_2027.pdf",
        make_pdf(
            [
                "Boletín de contratación del 2 de mayo de 2027.\n"
                "Lineamientos vigentes emitidos el 2 de mayo de 2027.",
                shared_rule,
            ]
        ),
        title="Boletín de contratación del 2 de mayo de 2027",
        category="institutional_norm",
        origin="Oficial",
        collection_id="contratacion",
    )
    s_may14 = lib.add(
        "boletin_contratacion_14_mayo_2027.pdf",
        make_pdf(
            [
                "Boletín de contratación del 14 de mayo de 2027.\n"
                "Lineamientos vigentes emitidos el 14 de mayo de 2027.",
                shared_rule,
            ]
        ),
        title="Boletín de contratación del 14 de mayo de 2027",
        category="institutional_norm",
        origin="Oficial",
        collection_id="contratacion",
    )
    lib.review(s_may2["id"], reviewed_by="Equipo QA", review_note="Revisado.", validity="current")
    lib.link_collections("case-bol", ["contratacion"])
    _, chunks = lib.snapshot("case-bol")
    assert all(not row.get("document_date_text") for row in chunks)
    labels = lib.sector_labels("case-bol")

    for title, desc, expected_first, expected_second in [
        (
            "Regla de contratación del 14 de mayo de 2027",
            "¿Qué regla operativa fija el boletín de contratación del 14 de mayo de 2027 "
            "para los contratos de prestación de servicios?",
            s_may14["id"],
            s_may2["id"],
        ),
        (
            "Boletín de contratación día 14",
            "Según el boletín de contratación del día 14, ¿qué requisitos aplican "
            "al contrato de prestación de servicios?",
            s_may14["id"],
            s_may2["id"],
        ),
        (
            "Regla de contratación del 2 de mayo de 2027",
            "¿Qué regla operativa fija el boletín de contratación del 2 de mayo de 2027 "
            "para los contratos de prestación de servicios?",
            s_may2["id"],
            s_may14["id"],
        ),
    ]:
        req = {
            "id": f"Q-{expected_first[:6]}",
            "title": title,
            "description": desc,
            "allowed_collection_ids": ["contratacion"],
        }
        selected = retrieve(req, chunks, limit=24, sector_labels=labels)
        p2_ids = [row["source_id"] for row in selected if row["page"] == 2]
        assert p2_ids[:2] == [expected_first, expected_second]


def test_en_dash_period_titles_match_all_period_spellings_in_catalog_and_retrieval(tmp_path):
    import pymupdf

    from pqrs_claro.catalog_labels import normalized_labels
    from pqrs_claro.extraction import PDFExtractor
    from pqrs_claro.source_library import SourceLibrary

    for spelling in ("2027-2", "2027\u20132", "2027/2", "2027 - 2"):
        assert normalized_labels(["Admisiones"], "Admisiones", spelling)["period"] == "2027-2"

    def make_pdf(pages):
        with pymupdf.open() as document:
            for page_text in pages:
                page = document.new_page()
                page.insert_textbox((40, 40, 550, 760), page_text, fontsize=11)
            return document.tobytes()

    shared_p2 = (
        "Artículo 6. El examen de clasificación y la validación de requisitos académicos para el "
        "calendario institucional se desarrollarán conforme al cronograma oficial publicado por "
        "la dependencia encargada, exigiendo documento de identidad original vigente, inscripción "
        "confirmada y credencial descargada con veinticuatro horas de anticipación."
    )
    assert len(shared_p2) > 240

    lib = SourceLibrary(tmp_path / "data-period-dash", PDFExtractor())
    lib.save_collection({"id": "admisiones", "name": "Admisiones"})
    s_sem1 = lib.add(
        "guia_2027_1.pdf",
        make_pdf(["Guía de admisión 2027\u20131.\nPortada primer semestre.", shared_p2]),
        title="Guía de admisión 2027\u20131",
        category="institutional_norm",
        origin="Oficial",
        collection_id="admisiones",
    )
    s_sem2 = lib.add(
        "guia_2027_2.pdf",
        make_pdf(["Guía de admisión 2027\u20132.\nPortada segundo semestre.", shared_p2]),
        title="Guía de admisión 2027\u20132",
        category="institutional_norm",
        origin="Oficial",
        collection_id="admisiones",
    )
    lib.review(s_sem1["id"], reviewed_by="Equipo QA", review_note="Revisado.", validity="current")
    updated = lib.update_sector_labels(
        s_sem2["id"], topics=["Admisiones"], issuer="Admisiones", period="2027\u20132",
        expected_revision=0,
    )
    assert updated["period"] == "2027-2"
    lib.link_collections("case-dash", ["admisiones"])
    _, chunks = lib.snapshot("case-dash")
    labels = lib.sector_labels("case-dash")

    for spelling in ("2027-2", "2027\u20132", "2027/2", "2027 - 2"):
        req = {
            "id": f"Q-{spelling}",
            "title": f"Requisitos de examen de clasificación {spelling}",
            "description": (
                f"Para el período {spelling}, ¿qué exige la guía para el examen de "
                "clasificación y validación de requisitos académicos?"
            ),
            "allowed_collection_ids": ["admisiones"],
        }
        selected = retrieve(req, chunks, limit=24, sector_labels=labels)
        p2_ids = [row["source_id"] for row in selected if row["page"] == 2]
        assert p2_ids[:2] == [s_sem2["id"], s_sem1["id"]]


def test_requirement_rescue_ignores_period_and_act_framing_and_contrasts_shared_head_organs():
    from pqrs_claro.source_retrieval import (
        _passage_data_windows,
        _requirement_covered,
        _requirement_data_kinds,
        _requirement_substantive_terms,
        _search_words,
        tokenize,
    )

    statute_title = "Acuerdo Superior 1 · Estatuto Institucional"
    annex_title = "ANEXO 6. Acuerdo Superior 1 (Estatuto Institucional)"
    auditoria_rule = (
        "Artículo 36. Actas. De las sesiones del Comité de Auditoría se levantan actas numeradas, "
        "las que son firmadas por el Presidente y por el Secretario. Dan fe de lo que consta en "
        "las actas las copias que con su firma expida el Secretario General."
    )
    finanzas_rule = (
        "Artículo 32. Actas. De las sesiones del Comité de Finanzas se levantan actas numeradas, "
        "las que son firmadas por el Presidente y por el Secretario."
    )
    operaciones_rule = (
        "Artículo 59. Actas. De las sesiones del Comité de Operaciones se elaboran actas "
        "numeradas y firmadas por el Coordinador y el Subcoordinador."
    )
    # Give the canonical statute a late alphabetical source_id so flat located_hits ordering
    # would previously bury it behind earlier annexes.
    annex_docs = [
        passage("00-anexo", 12, finanzas_rule, title=annex_title),
        passage("00-anexo", 28, auditoria_rule, title=annex_title),
        passage("00-anexo", 54, operaciones_rule, title=annex_title),
    ]
    canonical_docs = [
        passage("zz-estatuto", 17, finanzas_rule, title=statute_title),
        passage("zz-estatuto", 27, auditoria_rule, title=statute_title),
        passage("zz-estatuto", 50, operaciones_rule, title=statute_title),
    ]
    # Unrelated 2027-1 minutes mentioning "2027", "1" and impersonal "se aprueba" plus tail noise.
    minutes_noise = [
        passage(
            f"acta-aud-{i}", 3,
            f"Acta del Comité de Auditoría número {i + 1} del período 2027-1. "
            "El acta de la sesión anterior 1 del 2027 se aprueba por unanimidad en la sesión "
            f"ordinaria bloque{chr(97 + i)} registro{chr(97 + i)}.",
            title=f"Acta del Comité de Auditoría 00{i}",
            category="historical_attachment",
            collection_id="archivo",
        )
        for i in range(18)
    ]
    semantic_tail = [
        passage(
            f"ocr-1990-{i}", i + 1,
            f"Acta del Comité de Auditoría archivo histórico 1990 folio {i + 1}.",
            title="Acta del Comité de Auditoría 0175 · 1990/08/14",
            category="historical_attachment",
            collection_id="archivo",
            method="ocr",
            needs_review=True,
        )
        for i in range(8)
    ]

    class NoisySemantic:
        def rank(self, query, eligible, limit=40):
            by_id = {row["chunk_id"]: row for row in eligible}
            rows = [
                {**by_id[row["chunk_id"]], "semantic_score": 0.9 - idx * 0.01}
                for idx, row in enumerate(semantic_tail)
                if row["chunk_id"] in by_id
            ]
            return rows[:limit]

        def rank_many(self, queries, eligible, limit=20):
            return [self.rank(q, eligible, limit=limit) for q in queries]

    req = {
        "id": "Q-ACTAS-ORG",
        "title": (
            "Para el período 2027-1, ¿quiénes firman las actas de las sesiones del Comité de "
            "Operaciones según el Estatuto Institucional y quién da fe de lo que consta en "
            "las actas del Comité de Auditoría?"
        ),
        "description": (
            "Para el período 2027-1, ¿quiénes firman las actas de las sesiones del Comité de "
            "Operaciones según el Estatuto Institucional y quién da fe de lo que consta en "
            "las actas del Comité de Auditoría?"
        ),
        "allowed_collection_ids": ["public", "archivo"],
    }
    # Unit-check coverage directly: neither 2027-1 minutes, Finanzas, nor Auditoría cover R1.
    r1_text = (
        "Para el período 2027-1, ¿quiénes firman las actas de las sesiones del Comité de "
        "Operaciones según el Estatuto Institucional"
    )
    r1_terms = _requirement_substantive_terms(r1_text)
    assert "2027" not in r1_terms and "1" not in r1_terms and "periodo" not in r1_terms
    r1_kinds = _requirement_data_kinds(r1_text)
    assert r1_kinds == frozenset({"actor"})
    false_infos = [
        (set(tokenize(_search_words(row["quote"]))), _passage_data_windows(row["quote"]))
        for row in (minutes_noise[0], canonical_docs[0], canonical_docs[1])
    ]
    assert not _requirement_covered(
        r1_terms,
        {"operaciones", "firman", "sesion"},
        false_infos,
        required_kinds=r1_kinds,
        required_qualifiers=frozenset({"operaciones"}),
        other_unique=frozenset({"auditoria", "consta"}),
    )

    corpus = [*annex_docs, *canonical_docs, *minutes_noise, *semantic_tail]
    selected = retrieve(req, corpus, limit=24, semantic=NoisySemantic())
    assert len(selected) == 24
    ops_hits = [
        row for row in selected
        if "Comité de Operaciones" in row["quote"] and "Coordinador" in row["quote"]
    ]
    aud_hits = [
        row for row in selected
        if "Comité de Auditoría" in row["quote"] and "Secretario General" in row["quote"]
    ]
    assert ops_hits, "Comité de Operaciones signing rule must be rescued into top 24"
    assert aud_hits, "Comité de Auditoría faith rule must be preserved in top 24"
    assert ops_hits[0]["source_id"] == "zz-estatuto"
    assert ops_hits[0]["page"] == 50


@pytest.mark.parametrize("placeholder", [
    "Firma de las autorizaciones de préstamo.",
    "Autorizaciones de préstamo. Documento firmado.",
    "Se archivan las autorizaciones de préstamo. Pendientes de firmar.",
    "Las autorizaciones de préstamo están pendientes. No se conoce el responsable.",
    "Se desconoce quién firma las autorizaciones de préstamo.",
    "Registre todas las autorizaciones de préstamo ante la ventanilla.",
])
def test_rescue_looks_for_a_signatory_when_an_actor_is_unspecified(placeholder):
    from pqrs_claro.source_retrieval import _rescue_uncovered_requirements

    req = request(request_requirements=[
        {"id": "R1", "text": "¿Quién firma las autorizaciones de préstamo?"},
        {"id": "R2", "text": "¿Cuál es el costo de la inscripción?"},
    ])
    rule = passage("regla", 1, "Las autorizaciones de préstamo las firma la directora.")
    cost = passage("tarifas", 1, "El costo de la inscripción es de $ 30.000 pesos.",
                   retrieval_channel="document_content")
    current = [
        cost, passage("formulario", 1, placeholder, retrieval_channel="lexical"),
        passage("aviso-a", 1, "Texto administrativo.", retrieval_channel="lexical"),
        passage("aviso-b", 1, "Otros asuntos.", retrieval_channel="lexical"),
    ]
    rows = [*current, rule]
    selected = _rescue_uncovered_requirements(
        req, current, limit=4, passages=_PassageGroups(rows), index=RetrievalIndex(rows),
        statistics=None, semantic=None, named_ids=set(), located=set(),
    )
    assert any(row["chunk_id"] == rule["chunk_id"] and row["rescued_requirement_id"] == "R1"
               for row in selected)
    assert cost in selected


def test_signature_fields_and_repeated_questions_do_not_hide_a_rule_from_top_24():
    signer = "¿Quién firma las autorizaciones de préstamo?"
    fee = "¿Cuál es el costo de la inscripción?"
    req = request(title=f"{signer} {fee}", description=f"{signer} {fee}", context={},
                  request_requirements=[{"id": "R1", "text": signer}, {"id": "R2", "text": fee}])
    rule = passage("zz-regla", 1, "Los permisos de préstamo son firmados por la directora.",
                   title="Manual de atribuciones")
    templates = [
        "Firma: __________", "El expediente está a la espera de la firma.",
        "¿Quién firma las autorizaciones?", "Firma electrónica obligatoria.",
    ]
    forms = [
        passage(f"d{i}", 1, f"Registro de las autorizaciones de préstamo. {templates[i % 4]}",
                title=f"Trámite de autorizaciones de préstamo {i}") for i in range(32)
    ]
    fees = [
        passage(f"c{i}", 1, f"El costo de la inscripción es de 30.000 pesos. Control {i}.",
                title=f"Manual de tarifas de inscripción {i}") for i in range(8)
    ]

    class SubquerySemantic:
        def rank(self, query, eligible, limit=40):
            rows = sorted(eligible, key=lambda row: row["chunk_id"] == rule["chunk_id"])
            return [{**row, "semantic_score": .95 - i * .003} for i, row in enumerate(rows[:limit])]

        def rank_many(self, queries, eligible, limit=20):
            return [[{**rule, "semantic_score": 1.0}] for query in queries]

    selected = retrieve(req, [*forms, *fees, rule], limit=24, semantic=SubquerySemantic())
    assert any(row["chunk_id"] == rule["chunk_id"] and row.get("rescued_requirement_id") == "R1"
               for row in selected)


@pytest.mark.parametrize(("question", "text"), [
    ("¿Quién firma?", "La directora firma las autorizaciones."),
    ("¿Quién firma?", "La directora firma de inmediato las autorizaciones."),
    ("¿Quién firma?", "Las autorizaciones las firma la directora."),
    ("¿Quién firma?", "Las autorizaciones fueron firmadas por la directora."),
    ("¿Quién inmoviliza?", "El técnico responsable inmoviliza los equipos."),
    ("¿Ante quién se apela?", "El recurso se presenta ante el Consejo Superior."),
    ("¿A quién debo dirigir el escrito?", "El escrito será remitido a la oficina jurídica."),
    ("¿A quién compete la decisión?", "La decisión corresponde a la dirección."),
])
def test_actor_coverage_accepts_identified_roles_and_recipients(question, text):
    from pqrs_claro.source_retrieval import _passage_signal_kinds, _requirement_data_kinds

    kinds = _requirement_data_kinds(question)
    assert kinds and kinds <= _passage_signal_kinds(text)


def test_signatory_and_recipient_are_distinct():
    from pqrs_claro.source_retrieval import _passage_signal_kinds, _requirement_data_kinds

    recipient = _requirement_data_kinds("¿Ante quién se presenta el recurso?")
    assert not recipient <= _passage_signal_kinds("La tesorera firma el recurso.")
    actor = _requirement_data_kinds("¿A quién compete la decisión?")
    assert not actor <= _passage_signal_kinds("El recurso se presenta ante la ventanilla.")


def test_requirement_rescue_keeps_who_search_open_over_topical_distractors_without_actor():
    doc_a = [
        passage("traslados", 1, "Reglamento de traslados estudiantiles",
                title="Reglamento de traslados estudiantiles"),
        passage(
            "traslados", 2,
            "Comisión de traslados. Cambio de sede asignada.\n"
            "La directora de relaciones aprueba por escrito la modificación de la sede.",
            title="Reglamento de traslados estudiantiles",
        ),
    ]
    doc_b = [
        passage("subsidios", 1, "Protocolo de cierre de subsidios",
                title="Protocolo de cierre de subsidios"),
        passage(
            "subsidios", 2,
            "Unidad de subsidios. Cierre contable del auxilio.\n"
            "La tesorera del programa certifica el saldo final y archiva el comprobante.",
            title="Protocolo de cierre de subsidios",
        ),
    ]
    distractor_infos = [
        ("Cronograma de sesiones",
         "Se agenda una reunión ordinaria al semestre; el horario se comunica mediante circular."),
        ("Convocatoria de representantes",
         "Las invitaciones se remiten a los participantes por la ventanilla institucional."),
        ("Archivo de solicitudes",
         "Los formatos recibidos se ordenan por volumen y por año de registro."),
        ("Formato de novedades",
         "La oficina habilita un formulario electrónico de novedades al inicio del trimestre."),
        ("Acceso a expedientes",
         "La reproducción de informes anteriores se solicita por el portal de consultas."),
        ("Medición del servicio",
         "Se recopilan encuestas y se consolidan indicadores de satisfacción por trimestre."),
    ]
    distractors = []
    for idx, (subj, info) in enumerate(distractor_infos):
        sid = f"circ-{idx}"
        distractors.extend([
            passage(
                sid, 1,
                f"{subj}.\nComisión de traslados. Cambio de sede asignada. {info}",
                title=f"{subj} de Comisión de traslados",
            ),
            passage(
                sid, 2,
                f"{subj}.\nUnidad de subsidios. Cierre contable del auxilio. {info}",
                title=f"{subj} de Comisión de traslados",
            ),
        ])
    unrelated = [
        passage(f"otro-{i}", 1, f"Boletín administrativo general número {i} sin trámites.",
                title=f"Boletín general {i}")
        for i in range(16)
    ]

    class SubqueryAwareSemantic:
        def rank(self, query, eligible, limit=40):
            q_low = query.casefold()
            scored = []
            for row in eligible:
                txt = row["quote"].casefold()
                score = 0.2
                if "traslad" in q_low and "directora de relaciones" in txt:
                    score = 0.99
                elif "subsidi" in q_low and "tesorera del programa" in txt:
                    score = 0.99
                elif "otro-" in row["source_id"]:
                    score = 0.70
                elif "circ-" in row["source_id"]:
                    score = 0.80
                scored.append({**row, "semantic_score": score})
            scored.sort(key=lambda r: (-r["semantic_score"], r["chunk_id"]))
            return scored[:limit]

        def rank_many(self, queries, eligible, limit=20):
            return [self.rank(q, eligible, limit=limit) for q in queries]

    corpus = [*doc_a, *doc_b, *distractors, *unrelated]
    part_a = "¿Quién decide el cambio de sede asignada en la Comisión de traslados?"
    part_b = "¿Quién valida el cierre contable del auxilio en la Unidad de subsidios?"
    for query in (f"{part_a} {part_b}", f"{part_b} {part_a}"):
        req = {
            "id": "Q-WHO-BOTH",
            "title": query,
            "description": query,
            "allowed_collection_ids": ["public"],
        }
        selected = retrieve(req, corpus, limit=24, semantic=SubqueryAwareSemantic())
        ids = {row["chunk_id"] for row in selected}
        assert doc_a[1]["chunk_id"] in ids
        assert doc_b[1]["chunk_id"] in ids


def test_requirement_rescue_pairs_heading_page_with_rule_continuation_without_cross_section_bleed():
    protocol = [
        passage("proto", 1, "Protocolo general de laboratorios. Texto vigente de trabajo.",
                title="Protocolo general de laboratorios"),
        passage("proto", 2, "Comité de instrumentos. Sección de suspensión del uso de aparatos.",
                title="Protocolo general de laboratorios"),
        passage(
            "proto", 3,
            "Disposición operativa 16.\n"
            "El técnico responsable inmoviliza de inmediato la unidad y coloca un precinto rojo.",
            title="Protocolo general de laboratorios",
        ),
        passage(
            "proto", 4,
            "Mesa de verificación. Sección de reincorporación de aparatos al servicio.",
            title="Protocolo general de laboratorios",
        ),
        passage(
            "proto", 5,
            "Disposición operativa 32.\n"
            "La especialista principal firma la liberación una vez contrastados los patrones.",
            title="Protocolo general de laboratorios",
        ),
    ]
    distractor_infos = [
        ("Cronograma de sesiones",
         "Se agenda una reunión ordinaria al semestre; el horario se comunica mediante circular."),
        ("Convocatoria de representantes",
         "Las invitaciones se remiten a los participantes por la ventanilla institucional."),
        ("Archivo de solicitudes",
         "Los formatos recibidos se ordenan por volumen y por año de registro."),
        ("Formato de novedades",
         "La oficina habilita un formulario electrónico de novedades al inicio del trimestre."),
        ("Acceso a expedientes",
         "La reproducción de informes anteriores se solicita por el portal de consultas."),
        ("Medición del servicio",
         "Se recopilan encuestas y se consolidan indicadores de satisfacción por trimestre."),
    ]
    distractors = []
    for idx, (subj, info) in enumerate(distractor_infos):
        sid = f"lab-circ-{idx}"
        distractors.extend([
            passage(
                sid, 1,
                f"{subj}.\nComité de instrumentos. Suspensión del uso de aparatos. {info}",
                title=f"{subj} de Comité de instrumentos",
            ),
            passage(
                sid, 2,
                f"{subj}.\nMesa de verificación. Reincorporación de aparatos al servicio. {info}",
                title=f"{subj} de Comité de instrumentos",
            ),
            passage(
                sid, 3,
                f"{subj} del Comité de instrumentos y la Mesa de verificación. {info}",
                title=f"{subj} de Comité de instrumentos",
            ),
        ])
    corpus = [*protocol, *distractors]
    part_a = "¿Quién ordena en el Comité de instrumentos suspender el uso de los aparatos?"
    part_b = "¿Quién en la Mesa de verificación autoriza su reincorporación al servicio?"
    for query in (f"{part_a} {part_b}", f"{part_b} {part_a}"):
        req = {
            "id": "Q-HEADING-CONT",
            "title": query,
            "description": query,
            "allowed_collection_ids": ["public"],
        }
        selected = retrieve(req, corpus, limit=24)
        ids = {row["chunk_id"] for row in selected}
        assert protocol[2]["chunk_id"] in ids
        assert protocol[4]["chunk_id"] in ids


def test_requirement_rescue_located_sources_do_not_suffer_alphabetical_source_id_bias():
    from pqrs_claro.source_retrieval import _rescue_uncovered_requirements

    # Create 10 located annex copies sorting alphabetically before the canonical primary norm.
    annexes = []
    for idx in range(10):
        sid = f"00-anexo-{idx:02d}"
        annexes.extend([
            passage(
                sid, 1,
                "Artículo 36. Actas del Consejo de Control firmadas por el Secretario.",
                title=f"ANEXO {idx}. Estatuto Institucional",
            ),
            passage(
                sid, 2,
                "Artículo 59. De las sesiones del Consejo Territorial se elaboran actas "
                "numeradas y firmadas por el Decano y el Vicedecano.",
                title=f"ANEXO {idx}. Estatuto Institucional",
            ),
        ])
    canonical = [
        passage(
            "zz-canonico", 1,
            "Artículo 36. Actas del Consejo de Control firmadas por el Secretario.",
            title="Acuerdo Superior 1 · Estatuto Institucional",
        ),
        passage(
            "zz-canonico", 2,
            "Artículo 59. De las sesiones del Consejo Territorial se elaboran actas "
            "numeradas y firmadas por el Decano y el Vicedecano.",
            title="Acuerdo Superior 1 · Estatuto Institucional",
        ),
    ]
    current = [
        {**canonical[0], "retrieval_channel": "document_content"},
        *[
            {
                **passage(f"tail-{i}", 1, f"Oficio histórico sin relación número {i}.",
                          category="historical_response"),
                "retrieval_channel": "lexical",
            }
            for i in range(5)
        ],
    ]
    all_rows = [*annexes, *canonical, *current[1:]]
    passages = _PassageGroups(all_rows)
    located = {f"00-anexo-{idx:02d}" for idx in range(10)} | {"zz-canonico"}
    req = {
        "id": "Q-LOC-BIAS",
        "title": "Actas del Consejo Territorial y Consejo de Control",
        "description": (
            "¿Quiénes firman las actas de las sesiones del Consejo Territorial según el "
            "Estatuto Institucional y quién firma las actas del Consejo de Control?"
        ),
    }
    rescued = _rescue_uncovered_requirements(
        req,
        current,
        limit=6,
        passages=passages,
        index=RetrievalIndex(all_rows),
        statistics=None,
        semantic=None,
        named_ids={"zz-canonico"},
        located=located,
    )
    rescued_hits = [row for row in rescued if row.get("retrieval_channel") == "requirement_rescue"]
    assert rescued_hits
    assert rescued_hits[0]["source_id"] == "zz-canonico"
    assert rescued_hits[0]["page"] == 2
