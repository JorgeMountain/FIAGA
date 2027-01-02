"""La ampliación antes de Vision nunca constituye una aprobación de evidencia."""

from contextlib import closing
from copy import deepcopy
from types import SimpleNamespace

import pytest

from pqrs_claro.corpus_master import open_corpus_master
from pqrs_claro.corpus_text import open_corpus_text
from pqrs_claro.passage_confidence import diagnostic_eligible
from pqrs_claro.reading_budget import choose
from pqrs_claro.visual_context import prepare_visual_context
from tests.test_evidence_windows import OPTIONS
from tests.test_evidence_windows import norm as norm

QUESTION = {
    **OPTIONS,
    "description": "Según el Acuerdo Superior 617, ¿cuáles son las condiciones de movilidad "
                   "y qué plazo y excepciones hay para el reembolso del transporte?",
}


@pytest.fixture
def flagged(request):
    engine, anchor = request.getfixturevalue("norm")
    with closing(open_corpus_master(engine.master_db)) as db, db:
        db.execute("UPDATE documents SET needs_review=1")
    with closing(open_corpus_text(engine.text_db)) as db, db:
        db.execute("UPDATE document_text_meta SET any_page_needs_review=1")
        for n, method, text in [
            (1, "native", f"Acuerdo Superior 617 de 2018\n{anchor['quote']}\n"
                          "El estudiante requiere permiso previo para la movilidad.\n"
                          "Parágrafo. No se autorizará sin matrícula vigente.\n"),
            (2, "ocr", "Secretaría General\nArtículo 9. Reembolso del transporte.\n"
                       "El plazo será de seis meses para solicitar el reembolso.\n"
                       "Parágrafo. Salvo que exista un convenio internacional.\n"
                       "Dado en la ciudad de Medellín.\nRÚBRICAS ILEGIBLES"),
        ]:
            db.execute("UPDATE document_pages SET needs_review=1, method=?, literal_text=?, "
                       "char_count=?, line_count=? WHERE page_no=?",
                       (method, text, len(text), len(text.splitlines()), n))
    anchor.update(title="Acuerdo Superior 617 de 2018", needs_review=True)
    anchor["retrieval_metadata"].update(lane="normative")
    session = SimpleNamespace(scope=("local", OPTIONS["allowed_collection_ids"]),
                              input_sha=None, retriever=engine)
    return session, anchor


def test_complete_before_visual_review_without_clearing_warnings(flagged):
    session, row = flagged
    other = dict(source_id="other", chunk_id="other:1:1:1", category="case_evidence")
    original = deepcopy(row)
    trace = {}
    rows = prepare_visual_context(session, QUESTION, [other, row], trace=trace)
    assert row == original
    assert rows[0] is other
    assert len(rows) == 3
    assert len(trace["proposed"]) == 2
    assert {r["page"] for r in rows[1:]} == {1, 2}
    first, second = sorted(rows[1:], key=lambda r: r["page"])
    assert first["method"] == "native" and second["method"] == "ocr"
    assert "permiso previo" in first["quote"] and "No se autorizará" in first["quote"]
    assert "seis meses" in second["quote"] and "Salvo que" in second["quote"]
    assert "RÚBRICAS" not in second["quote"] and "Secretaría" not in second["quote"]
    for r in (first, second):
        assert not diagnostic_eligible(r)
        assert r["needs_review"]
        meta = r["retrieval_metadata"]
        assert meta["passage_confidence"]["status"] == "page_review"
        assert meta["visual_context"]["anchor"] == row["chunk_id"]
        assert r["line_start"] == 2 and r["line_end"] == 4
        assert r["sha256"] == row["sha256"] and r["version"] == row["version"]


def test_renew_permissions_and_check_edition(flagged):
    session, row = flagged
    with pytest.raises(ValueError, match="ámbito"):
        prepare_visual_context(session, dict(QUESTION, allowed_collection_ids=[]), [row])
    with pytest.raises(ValueError, match="acceso"):
        prepare_visual_context(session, QUESTION, [dict(row, sha256="f"*64)])
    session.input_sha = row["sha256"]
    with pytest.raises(ValueError, match="acceso"):
        prepare_visual_context(session, QUESTION, [row])


def test_deny_private_alias_or_corrupt_text(flagged):
    session, row = flagged
    for field in ("explicit_article", "review_only", "identity_conflict", "partial_extract"):
        copy = deepcopy(row)
        copy["retrieval_metadata"][field] = True
        assert prepare_visual_context(session, QUESTION, [copy]) == [copy]
    for change in (dict(quote="alterada"), dict(method="ocr"), dict(version=2),
                   dict(review_status="rejected"), dict(is_latest=False)):
        changed = dict(row, **change)
        assert prepare_visual_context(session, QUESTION, [changed]) == [changed]
    with closing(open_corpus_master(session.retriever.master_db)) as db, db:
        db.execute("UPDATE document_locations SET sensitivity_override='case_private'")
    assert prepare_visual_context(session, QUESTION, [row]) == [row]


def test_preserve_budget_and_avoid_non_matching_instruments(flagged):
    session, row = flagged
    for text in ("Acuerdo Superior 302", "Acuerdo Académico 617", "Decreto 617",
                 "Caso RFABC834770993"):
        request = dict(QUESTION, description=text + " sobre reembolso y movilidad")
        assert prepare_visual_context(session, request, [row]) == [row]
    kept = [dict(source_id=str(i), chunk_id=str(i)) for i in range(23)]
    out = prepare_visual_context(session, QUESTION, [*kept, row])
    assert len(out) == 24 and out[:-1] == kept
    assert out[-1] in choose(QUESTION, out)
