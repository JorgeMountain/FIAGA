from pqrs_claro.component_search import merge_components
from pqrs_claro.directed_evidence import merge_followup, missing_query

QUESTION = "¿Qué condiciones, requisitos y plazo establece la licencia remunerada anual?"
ORIGINAL = [dict(chunk_id=str(i), quote="condiciones de la licencia") for i in range(24)]
NEW = dict(chunk_id="extra", quote="Plazo anual para solicitar licencia remunerada.")


def test_focus_keeps_anchors_and_skips_answered_or_personal_search():
    terms = missing_query(QUESTION, ORIGINAL).split()
    assert {"plazo", "licencia", "requisitos"} <= set(terms)
    assert not missing_query(QUESTION, [dict(quote=QUESTION)])
    assert not missing_query(QUESTION + " expediente AB543210999", ORIGINAL)


def test_only_new_concepts_survive_and_fit_in_one_component():
    items = merge_followup(QUESTION, ORIGINAL, [
        dict(NEW, chunk_id="bad", needs_review=True), dict(ORIGINAL[0], chunk_id="dup"), NEW,
    ], 24)
    assert NEW in items and len(items) == 24 and items[0] == ORIGINAL[0]
    assert not {"bad", "dup"} & {r["chunk_id"] for r in items}
    assert NEW in merge_components([], [items, ORIGINAL], 24)
    assert merge_followup(QUESTION, items, [NEW], 24) == items


def test_new_match_cannot_displace_protected_references():
    rows = [dict(r, retrieval_metadata={"explicit_article": True}) for r in ORIGINAL]
    assert merge_followup(QUESTION, rows, [NEW], 24) == rows
