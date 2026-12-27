"""A second passage in the cited file may substantiate a separate statement."""

from types import SimpleNamespace

import pytest

from pqrs_claro.contribution_quotes import COUNT_REVIEW
from pqrs_claro.pool_integration import apply_contributions

ISSUER = "La oficina de patrimonio emitió el acta."
DETAIL = "Las cuatro mesas de ensayo\ndel taller central quedaron habilitadas para uso docente."
ANSWER = "Según el acta, las 4 mesas de ensayo quedaron habilitadas para uso docente."


def _item(text, identity="file", kind="attachment"):
    return dict(id=identity, title="Informe", kind=kind, text=text,
                instruction="Verificar equipos.", department="Taller")


def _run(*inputs, answer=ANSWER, previous="", additional=()):
    row = dict(text="Estado de los equipos", answer=previous,
               gaps=["Confirmar el emisor.", "Entregar copia."])
    calls = []

    def integrate(request, context):
        calls.append(request["answer"])
        return dict(answer=answer, gaps=[], citations=[
            dict(input_id="A1", quote=ISSUER, gap_id="F1"), *additional,
        ])

    apply_contributions(SimpleNamespace(integrate=integrate), row, list(inputs))
    assert calls == [previous]
    return row


@pytest.mark.parametrize("statement", [ANSWER, ANSWER.replace("4", "cuatro")])
def test_missing_count_recovers_intact_multiline_passage_without_closing_more_gaps(statement):
    row = _run(_item(DETAIL + "\n" + ISSUER), answer=statement)
    assert row["answer"] == statement
    assert row["gaps"] == ["Entregar copia."]
    first, second = row["contribution_sources"]
    assert [first["quote"], second["quote"]] == [ISSUER, DETAIL]
    assert second["id"] == "file" and second["kind"] == "attachment"
    assert "text" not in second and "instruction" not in second
    assert row["gap_resolutions"] == [{"gap": "Confirmar el emisor.", "citations": [first]}]


@pytest.mark.parametrize("detail", [
    DETAIL.replace("cuatro", "seis"),
    DETAIL.replace("cuatro", "treinta y cuatro"),
    DETAIL.replace("de ensayo", "de cocina"),
    DETAIL.replace("quedaron", "no quedaron"),
    DETAIL.replace("habilitadas", "desmontadas"),
    DETAIL + " Otras cuatro mesas de ensayo quedaron habilitadas para uso docente.",
    DETAIL + " Dos mesas de ensayo quedaron inhabilitadas.",
    "Las cuatro mesas de ensayo fueron retiradas. Las otras quedaron habilitadas para uso docente.",
])
def test_ambiguous_or_unsubstantiated_count_preserves_prior_version_and_controls(detail):
    row = _run(_item(ISSUER + " " + detail), previous="Respuesta anterior.")
    assert row["answer"] == "Respuesta anterior."
    assert row["gaps"] == ["Confirmar el emisor.", "Entregar copia.", COUNT_REVIEW]
    assert not row.get("contribution_sources") and not row.get("gap_resolutions")


def test_no_implicit_support_from_notes_uncited_attachments_or_partial_documents():
    note = _item(ISSUER + " " + DETAIL, kind="note")
    primary = _item(ISSUER)
    primary.update(title=DETAIL, instruction=DETAIL)
    other = _item(DETAIL, identity="other")
    truncated = _item(ISSUER + " " + DETAIL + " Contenido extenso." * 10_000)
    for row in (_run(note), _run(primary, other), _run(truncated)):
        assert COUNT_REVIEW in row["gaps"]
        assert not row.get("contribution_sources")


@pytest.mark.parametrize("detail", [
    DETAIL.replace("quedaron", "no quedaron"),
    DETAIL.replace("habilitadas", "clausuradas"),
    DETAIL.replace("de ensayo", "de dibujo"),
])
def test_count_alone_in_direct_quote_cannot_cover_other_predicates_or_negation(detail):
    row = _run(_item(ISSUER + " " + detail),
               additional=[dict(input_id="A1", quote=detail)])
    assert COUNT_REVIEW in row["gaps"]
    assert not row.get("contribution_sources") and not row.get("gap_resolutions")


@pytest.mark.parametrize(("answer", "quote"), [
    ("El comité aprobó tres becas.", "Tres becas fueron aprobadas por el comité."),
    ("Las 4 mesas no están disponibles.", "Las cuatro mesas no están disponibles."),
    ("El informe indica que cuatro mesas están listas.", "Las 4 mesas están listas."),
])
def test_direct_quotes_allow_voice_changes_and_matching_negative_statements(answer, quote):
    row = _run(_item(ISSUER + " " + quote), answer=answer,
               additional=[dict(input_id="A1", quote=quote)])
    assert row["answer"] == answer and row["gaps"] == ["Entregar copia."]


def test_incomplete_direct_quote_gets_original_predicate_from_same_passage():
    row = _run(_item(ISSUER + " " + DETAIL),
               additional=[dict(input_id="A1", quote="Las cuatro mesas de ensayo")])
    assert row["answer"] == ANSWER
    assert row["contribution_sources"][-1]["quote"] == DETAIL


def test_existing_count_citation_not_duplicated_and_unchanged_sentences_stay_covered():
    row = _run(_item(ISSUER + " " + DETAIL),
               additional=[dict(input_id="A1", quote=" ".join(DETAIL.split()))])
    assert [s["quote"] for s in row["contribution_sources"]] == [ISSUER, DETAIL]
    row = _run(_item(ISSUER), previous=ANSWER,
               answer=ANSWER + " " + ISSUER)
    assert row["gaps"] == ["Entregar copia."]
    assert [s["quote"] for s in row["contribution_sources"]] == [ISSUER]


@pytest.mark.parametrize("prefix", [
    "La constancia técnica aportada acredita que ",
    "Con base en el documento adjunto, ",
    "El anexo hace constar que ",
    "La dependencia informó que ",
])
@pytest.mark.parametrize("direct", [False, True])
def test_simple_affirmative_attribution_preserves_count_and_predicate(prefix, direct):
    answer = prefix + "las cuatro mesas de ensayo quedaron habilitadas para uso docente."
    extra = [dict(input_id="A1", quote=DETAIL)] if direct else []
    row = _run(_item(ISSUER + " " + DETAIL), answer=answer, additional=extra)
    assert row["answer"] == answer and row["gaps"] == ["Entregar copia."]
    assert [s["quote"] for s in row["contribution_sources"]] == [ISSUER, DETAIL]


@pytest.mark.parametrize("prefix", [
    "El acta de 2031 acredita que ",
    "Según la constancia de 2031, ",
    "El acta de 2031 indica que ",
    "La constancia no acredita que ",
    "Con base en el documento provisional, ",
    "La constancia acredita que si procede ",
    "El anexo hace constar que solamente ",
])
def test_qualified_attribution_cannot_clear_count_control(prefix):
    answer = prefix + "las cuatro mesas de ensayo quedaron habilitadas para uso docente."
    row = _run(_item(ISSUER + " " + DETAIL), answer=answer,
               additional=[dict(input_id="A1", quote=DETAIL)])
    assert COUNT_REVIEW in row["gaps"] and not row["answer"]


@pytest.mark.parametrize("prefix", [
    "La Dirección Técnica de Planta informa que ", "Según la Dirección Técnica de Planta, ",
])
@pytest.mark.parametrize("direct", [True, False])
def test_count_attributed_to_a_named_unit_in_the_cited_attachment(prefix, direct):
    answer = prefix + "las cuatro mesas de ensayo quedaron habilitadas para uso docente."
    extra = [dict(input_id="A1", quote=DETAIL)] if direct else []
    file = _item(ISSUER + " " + DETAIL + "\n\nDirección Técnica de Planta")
    row = _run(file, answer=answer, additional=extra)
    assert row["answer"] == answer and row["gaps"] == ["Entregar copia."]
    assert [s["quote"] for s in row["contribution_sources"]] == [ISSUER, DETAIL]


@pytest.mark.parametrize("prefix", [
    "La Oficina de Almacén informa que ", "La Dirección Técnica de Planta no informa que ",
    "Según la Dirección Técnica de Planta en 2032, ", "La Dirección Técnica de Planta, ",
])
def test_named_source_requires_the_same_attachment_and_no_qualifications(prefix):
    answer = prefix + "las cuatro mesas de ensayo quedaron habilitadas para uso docente."
    file = _item(ISSUER + " " + DETAIL + "\n\nDirección Técnica de Planta")
    other = _item("Oficina de Almacén", "other")
    row = _run(file, other, answer=answer, additional=[dict(input_id="A1", quote=DETAIL)])
    assert COUNT_REVIEW in row["gaps"] and not row["answer"]
