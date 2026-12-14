"""Preguntas compuestas, sin nombres ni datos de un escrito real."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from pqrs_claro.ra_completion import complete_requirements
from pqrs_claro.request_requirements import build_requirements
from pqrs_claro.source_ra import RAIndex
from pqrs_claro.source_search import SearchSession, authorized_rows, retrieve


def piece(page, text, start=1, **fields):
    row = dict(
        source_id="reglas", document_id="reglas", title="Reglas de laboratorio",
        filename="reglas.pdf", quote=text, page=page, line_start=start, line_end=start + 8,
        category="institutional_norm", collection_id="laboratorios", case_id=None,
        validity="current", version=2, sha256="actual", is_latest=True,
    )
    row.update(fields)
    row["chunk_id"] = f"{row['source_id']}:{page}:{start}:{start + 8}"
    return row


def question():
    request = dict(
        id="Q73", case_id="caso", title="Temperatura límite y embalaje",
        description="Indicar la temperatura límite del traslado y cómo se prepara el embalaje.",
        allowed_collection_ids=["laboratorios"],
    )
    request["request_requirements"] = build_requirements(request)
    return request


def corpus(**updates):
    noise = "Traslado de materiales y embalaje. Reglamento de transporte de materiales."
    rows = [piece(i, noise) for i in range(1, 34)]
    rows[2]["quote"] = "El traslado requiere embalaje doble. " + noise * 2
    continuation = piece(
        3, "Mantenga el recipiente a una temperatura límite de ocho grados. " + "Texto. " * 170,
        start=8, **updates,
    )
    return rows, continuation


def test_compound_request_recovers_omitted_phrase_without_a_second_embedding():
    rows, target = corpus()
    req = question()
    allowed = authorized_rows(rows + [target], "caso", ["laboratorios"], "entrada")
    initial = deepcopy(allowed)
    session = SearchSession(
        allowed, [req], None, titles={"Q73": "Reglamento de transporte de materiales " * 6},
    )
    base = session.find(req)
    assert len(base) == 24 and target["chunk_id"] not in {r["chunk_id"] for r in base}
    assert rows[2]["chunk_id"] in {r["chunk_id"] for r in base}
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: retrieve(req, allowed, index=session), range(12)))
    assert all(result == results[0] for result in results)
    result = results[0]
    assert result[:8] == base[:8] and len({r["chunk_id"] for r in result}) == 24
    assert {**target, "retrieval_channel": "ra_N_requirement"} in result
    assert rows[2]["chunk_id"] in {r["chunk_id"] for r in result}
    assert allowed == initial


@pytest.mark.parametrize("change", [
    {"case_id": "ajeno"}, {"collection_id": "privada"}, {"is_latest": False},
    {"validity": "superseded"}, {"sha256": "entrada"}, {"extraction_status": "unsupported"},
])
def test_adjacent_passage_cannot_bypass_scope_or_original_filter(change):
    req = question()
    rows, target = corpus(**change)
    allowed = authorized_rows(rows + [target], "caso", ["laboratorios"], "entrada")
    session = SearchSession(allowed, [req], None)
    assert all(r["chunk_id"] != target["chunk_id"] for r in retrieve(req, allowed, index=session))


def test_continuation_never_displaces_another_document_or_front_page():
    req = question()
    rows, target = corpus()
    anchors = [rows[2], *[piece(i, "Material", source_id="otra") for i in range(1, 23)], rows[0]]
    allowed = authorized_rows(anchors + [target], "caso", ["laboratorios"], "entrada")
    index = RAIndex(allowed)
    chosen = [{**row, "retrieval_channel": "ra_N"} for row in anchors]
    assert complete_requirements(req, chosen, index) == chosen
    fewer = complete_requirements(req, chosen[:12], index)
    assert fewer[-1]["chunk_id"] == target["chunk_id"]
    assert complete_requirements(req, fewer, index) == fewer


def test_unrelated_page_or_other_version_cannot_become_a_continuation():
    rows, target = corpus()
    other = piece(3, target["quote"], source_id="otra")
    distant = piece(30, target["quote"], start=8)
    index = RAIndex([*rows, distant, other])
    chosen = [{**rows[2], "retrieval_channel": "ra_N"}]
    assert complete_requirements(question(), chosen, index) == chosen
