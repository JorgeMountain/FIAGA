"""Las líneas añadidas deben estar visibles, pertenecer al alias y conservar sus controles."""

from copy import deepcopy

import pytest

from pqrs_claro.line_support import extend_support
from pqrs_claro.literal_ranges import materialize_with_trace, seal_ranges
from pqrs_claro.passage_confidence import _fingerprint
from tests.test_citation_context import cite, draft, page

ITEM = "c) Presentar el certificado oficial de notas obtenido\npor la institución de origen."
RULE = "La inscripción es gratuita para todos los aspirantes."
TEXT = "Presentar el certificado oficial de notas obtenido por la institución, sin costo [7]."
DATA = ITEM + "\n\n" + RULE
BASE = draft(TEXT, cite(7, 4, 4))


def public(text=DATA, alert=False, **changes):
    row = page(text, needs_review=alert, **changes)
    proof = row["retrieval_metadata"]["passage_confidence"]
    proof.update(status="document_review_only" if alert else "clean",
                 other_page_review=alert, page_review=False, fragment_review=False,
                 extraction_risk=False)
    proof["fingerprint"] = _fingerprint(row, proof)
    return row


def extend(proposal=BASE, row=None, bounds=None):
    rows = {7: row or public()}
    bounds = bounds or {7: (1, rows[7]["line_end"])}
    return extend_support(proposal, seal_ranges(rows, bounds), bounds)


@pytest.mark.parametrize("alert", [False, True])
def test_new_lines_belong_to_same_marker_and_are_auditable(alert):
    row = public(alert=alert)
    rows = seal_ranges({7: row}, {7: (1, 4)})
    original = deepcopy(BASE)
    updated, actions = extend(BASE, row)
    assert updated == draft(TEXT, cite(7, 4, 4), cite(7, 1, 2))
    assert actions == [dict(code="linked_lines_added", n=7, inicio=1, fin=2)]
    assert extend(updated, row) == (updated, [])
    assert BASE == original
    answer, issues, trace = materialize_with_trace(updated, rows, {7: (1, 4)})
    assert not issues and answer["evidencia"][-1]["cita"] == ITEM + "\n"
    assert all(t["needs_review"] == alert for t in trace)
    assert [(t["line_start"], t["line_end"]) for t in trace] == [(4, 4), (1, 2)]


def test_add_exclusion_from_the_same_section():
    data = ("Artículo 12. Se permite solicitar el apoyo.\n\n"
            "Parágrafo 2. No podrán solicitar el apoyo económico las personas que ya\n"
            "recibieron el beneficio en el semestre inmediatamente anterior.")
    answer = draft("Se excluye a las personas que ya recibieron el beneficio en el semestre "
                   "inmediatamente anterior [7].", cite(7, 1, 1))
    proposal, _ = extend(answer, public(data))
    assert proposal["evidencia"] == [cite(7, 1, 1), cite(7, 3, 4)]


@pytest.mark.parametrize("proposal", [
    dict(BASE, estado="abstencion"),
    draft(TEXT, cite(7, 4, 5)), draft(TEXT, cite(8, 4, 4)),
    draft(TEXT.replace("[7]", "[8]"), cite(7, 4, 4)),
    draft(TEXT.replace("[7]", "[7][8]"), cite(7, 4, 4)),
    draft(TEXT.replace("[7]", "[8]. Otra afirmación [7]"), cite(7, 4, 4)),
    draft("Presentar el certificado oficial de notas [7].", cite(7, 4, 4)),
    draft(TEXT.replace("[7]", "\n\nOtra solicitud. [7]"), cite(7, 4, 4)),
])
def test_ambiguous_or_missing_anchor_not_completed(proposal):
    assert extend(proposal) == (proposal, [])


@pytest.mark.parametrize("bounds", [(2, 4), (3, 4), (4, 4), (1, 2)])
def test_lines_not_shown_to_reader(bounds):
    assert extend(bounds={7: bounds}) == (BASE, [])


@pytest.mark.parametrize("changes", [
    dict(case_id="otra"), dict(review_status="rejected"), dict(is_latest=False),
    dict(category="historical_attachment"), dict(review_only=True),
])
def test_other_document_or_scope_never_added(changes):
    assert extend(row=public(**changes)) == (BASE, [])


@pytest.mark.parametrize("change", ["page_review", "fragment_review", "extraction_risk"])
def test_uncertain_text(change):
    row = public()
    proof = row["retrieval_metadata"]["passage_confidence"]
    proof[change] = True
    proof["fingerprint"] = _fingerprint(row, proof)
    assert extend(row=row) == (BASE, [])


def test_require_unchanged_seal_and_trusted_proof():
    bounds = {7: (1, 4)}
    row = public()
    assert extend_support(BASE, {7: row}, bounds) == (BASE, [])
    sealed = seal_ranges({7: row}, bounds)
    sealed[7]["version"] += 1
    assert extend_support(BASE, sealed, bounds) == (BASE, [])
    row["quote"] = row["quote"].replace("gratuita", "costosa")
    assert extend_support(BASE, seal_ranges({7: row}, bounds), bounds) == (BASE, [])


@pytest.mark.parametrize("prefix", [
    ITEM + "\n" + ITEM,
    ITEM + "\nArtículo 13. Otro ámbito.",
    ITEM.replace("c) ", ""),
    ITEM.replace(".", ";"),
    ITEM + "\nSalvo estudiantes de intercambio,",
])
def test_no_duplicate_or_truncated_or_unrelated_block(prefix):
    text = prefix + "\n" + RULE
    n = len(text.splitlines())
    answer = draft(TEXT, cite(7, n, n))
    assert extend(answer, public(text)) == (answer, [])
