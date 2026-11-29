from pqrs_claro.source_retrieval import _topic_passages, retrieve


def piece(identity, quote, *, title="Archivo de prueba", category="institutional_norm"):
    return {"chunk_id": identity, "source_id": identity, "document_id": identity,
            "title": title, "quote": quote, "category": category, "case_id": None,
            "page": 1, "line_start": 1, "line_end": 1}


def test_topic_in_body_survives_generic_workflow_and_filename_noise():
    request = {"title": "Informar sobre el trámite de constancia académica",
               "description": "Documentos necesarios, canal de atención y pasos que debe seguir."}
    relevant = piece("rule", "Los certificados de información académica se solicitan en Registro.")
    noise = [piece(str(i), "Pasos del trámite: debe seguir el canal y aportar documentos.",
                   title="Constancia de notificación académica") for i in range(30)]
    result = retrieve(request, [*noise, relevant])
    assert relevant["chunk_id"] in {row["chunk_id"] for row in result}
    assert next(row for row in result if row["chunk_id"] == "rule")["quote"] == relevant["quote"]
    assert _topic_passages(request, noise) == []


def test_phrase_variants_are_candidates_not_changed_quotes_or_duplicate_sources():
    request = {"title": "Constancia académica", "description": "Consulta del trámite."}
    certificate = piece("certificate", "Los certificados académicos se expiden con solicitud.")
    copy = piece("copy", certificate["quote"])
    result = _topic_passages(request, [certificate, copy])
    assert len(result) == 1 and result[0]["quote"] == certificate["quote"]
    assert "role" not in result[0] and "verified" not in result[0]


def test_topic_cannot_introduce_unlinked_or_foreign_sources():
    request = {"title": "Constancia académica", "description": "Información.",
               "case_id": "mine", "allowed_collection_ids": []}
    quote = "Los certificados académicos requieren una solicitud."
    hidden = {**piece("hidden", quote), "collection_id": "private"}
    foreign = {**piece("foreign", quote), "case_id": "other"}
    assert retrieve(request, [hidden, foreign]) == []


def test_topic_filters_generic_verbs_and_ranks_matching_period_over_ancient_noise():
    request = {
        "title": "Fechas para presentar el examen",
        "description": "Qué fechas establecía el calendario de la convocatoria 2027-1 "
        "para presentar el examen de admisión.",
    }
    unrelated_verb = piece(
        "verb-1986",
        "Recuerda las fechas para presentar la programación de actividades académicas.",
        title="Acta 0032 · 1986/05/29",
        category="historical_attachment",
    )
    old_exam = piece(
        "old-2005",
        "Fechas del examen de admisión del año 2005.",
        title="Resolución 1734 · 2005/06/23",
        category="historical_attachment",
    )
    current_exam = piece(
        "current-2027",
        "Fechas del examen de admisión de la convocatoria 2027-1: 26 y 27 de octubre.",
        title="Guía técnica para aspirantes nuevos 2027-1",
        category="institutional_norm",
    )
    result = _topic_passages(request, [unrelated_verb, old_exam, current_exam])
    ids = [row["chunk_id"] for row in result]
    assert "verb-1986" not in ids
    assert ids[0] == "current-2027"


def test_topic_does_not_penalize_standing_general_norm_for_enactment_year():
    request = {
        "title": "Requisitos de transferencia regular",
        "description": "Para la convocatoria 2027-1, cuáles son los requisitos de transferencia "
        "regular según el reglamento vigente.",
    }
    standing = piece(
        "acuerdo-2017",
        "El reglamento fija los requisitos de transferencia regular: promedio mínimo y cupos.",
        title="Acuerdo general de transferencia de 2017",
        category="institutional_norm",
    )
    undated_historical = piece(
        "hist-undated",
        "Se consultó por requisitos de transferencia regular en un trámite previo.",
        title="Oficio de archivo",
        category="historical_response",
    )
    old_calendar = piece(
        "cal-2024",
        "El reglamento fija requisitos de transferencia regular para la convocatoria 2024-2.",
        title="Calendario de transferencia 2024-2",
        category="institutional_norm",
    )
    result = _topic_passages(request, [old_calendar, undated_historical, standing])
    ids = [row["chunk_id"] for row in result]
    assert ids[0] == "acuerdo-2017"
    assert ids[-1] == "cal-2024"
