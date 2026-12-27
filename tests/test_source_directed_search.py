"""Controles de las búsquedas supletorias con claves de documentos locales."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace

import pytest

from pqrs_claro.directed_search import local_probe, supplement
from pqrs_claro.pool_drafts import _source_result
from pqrs_claro.ra_parallel import ParallelSearch
from pqrs_claro.source_graph import build_source_graph, review_saved_sources


def _request(text="Copia del informe del contrato N.º 876543210"):
    return dict(id="P1", case_id="c", allowed_collection_ids=["team"],
                description="Entregar la copia solicitada", source_refs=[{"quote": text}])


def _row(key, quote="Informe del contrato 876543210", **kwargs):
    return dict(chunk_id=key, source_id=key, quote=quote, category="case_evidence",
                page=1, line_start=2, line_end=3, role="document", **kwargs)


def _gap(*sources, hint="Falta el informe"):
    return dict(status="needs_evidence" if sources else "no_matches", supports=list(sources),
                missing=[dict(description=hint, reason_code="search_incomplete", stage="evidence")])


def _run(first, follow, assess, *, request=None, initial=None, check_scope=None):
    log = []

    def read(req, rows):
        log.append(("read", [r["chunk_id"] for r in rows]))
        return first if len(log) == 1 else assess(rows)

    def local(req, query):
        log.append(("local", query))
        return follow(query)

    graph = build_source_graph(
        lambda *_: initial or [], SimpleNamespace(assess=read), None,
        independent_ocr_read=False, check_scope=check_scope,
        followup=lambda *_: pytest.fail("la pista local no admite enriquecimiento externo"),
        local_followup=local, review_external=lambda *_: log.append(("review", None)) or [],
    )
    return graph.invoke({"request": request or _request(), "chunks": []})["finding"], log


def test_local_search_without_support_only_rereads_new_matching_passages():
    original, report = _row("a", "Contrato 876543210"), _row("b")
    result, log = _run(
        _gap(), lambda _: [original, _row("noise", "Informe del contrato 876543211"), report],
        lambda rows: dict(status="references_found", supports=rows[:1]), initial=[original],
    )
    assert log == [("read", ["a"]), ("review", None), ("local", "contrato 876543210 informe"),
                   ("read", ["b", "a"])]
    assert result["supports"] == [report]
    trace = result["second_search"]
    assert trace["added_candidates"] == trace["added_supports"] == 1
    assert trace["rounds"][0]["strategy"] == "local_literal"
    assert "876543210" not in str(trace)
    assert _source_result(result)["directed_search"] == {"attempts": 1, "stop": "not_pending"}
    saved = []
    secop = SimpleNamespace(review=lambda req, finding: saved.append(finding))
    review_saved_sources(secop.review, _request(), result)
    assert not saved
    review_saved_sources(secop.review, _request(), _gap())
    assert saved == [_gap()]


def test_irrelevant_candidates_record_attempt_without_second_model_call():
    first = _row("a")
    rows = [
        first, _row("duplicate"), _row("other_case", "Informe contrato 876543210.", case_id="z"),
        _row("other_collection", "Informe contrato 876543210.", collection_id="hidden"),
        _row("expired", "Informe contrato 876543210.", is_latest=False),
        _row("scan", "Informe contrato 876543210.", needs_review=True),
        _row("sheet", "Informe contrato 876543210.", sheet_name="Resumen"),
        _row("wrong", "Informe contrato 8765432100"), _row("no_label", "Informe 876543210"),
        _row("noise", "Factura del contrato 876543210"),
        _row("mix", "Informe del contrato 876543210 o contrato 876543211"),
        _row("short", "Informe del contrato 876543210 o contrato 123-2024"),
        dict(_row("reply", "Informe contrato 876543210."), category="historical_response",
             collection_id="team"),
    ]
    result, log = _run(_gap(), lambda _: rows, lambda _: pytest.fail("relectura"), initial=[first])
    assert [action for action, _ in log] == ["read", "review", "local"]
    assert result["directed_search"] == dict(attempts=1, stop="no_new_candidates")
    trace = result["second_search"]["rounds"][0]
    assert trace["returned_candidates"] == len(rows)
    assert trace["matched_candidates"] == trace["added_candidates"] == 0


def test_local_third_round_requires_a_new_hint_and_progress():
    report, annex = _row("b"), _row("c", "Anexo del contrato 876543210")
    result, log = _run(
        _gap(), lambda q: [report] if "informe" in q else [report, annex],
        lambda rows: _gap(*rows, hint="Falta el anexo"),
    )
    assert [action for action, _ in log] == ["read", "review", "local", "read", "local", "read"]
    assert [r["number"] for r in result["second_search"]["rounds"]] == [2, 3]
    assert result["directed_search"]["stop"] == "round_limit"
    repeated, log = _run(_gap(), lambda q: [report], lambda rows: _gap(*rows))
    assert repeated["directed_search"] == dict(attempts=1, stop="repeated_query")
    unchanged, log = _run(_gap(), lambda q: [report], lambda rows: _gap(hint="Falta otro anexo"))
    assert unchanged["directed_search"] == dict(attempts=1, stop="retained")
    assert unchanged["missing"] == _gap()["missing"]


def test_no_anchor_from_neighbors_ambiguous_values_or_generated_text():
    req = _request("Informe del registro")
    req["context"] = {"ancestors": [_request()]}
    req["description"] = "Informe del contrato 876543210"
    result, log = _run(_gap(hint=req["description"]), None, None, request=req)
    assert result["directed_search"] == dict(attempts=0, stop="no_literal_anchor")
    assert "second_search" not in result
    assert [action for action, _ in log] == ["read", "review"]
    for text in ("contrato 876543210 y contrato 876543211", "contrato 876543210 y PQ20-654"):
        assert local_probe(_request(text), _gap())[1] == "ambiguous_reference"
    assert local_probe(_request(), _gap(), {"matrix": {"all_rows": 2}})[0] is None
    blocked = _gap()
    blocked["missing"][0]["basis"] = "metadata_only"
    assert local_probe(_request(), blocked)[1] == "no_searchable_gap"


def _cited():
    row = _row("original", "Documento PQ20-654\nOtra línea")
    result = _gap(row, hint="Falta el anexo PQ20-654")
    result.update(
        citation_locations=[dict(
            kind="coverage", aspect_index=0, citation_index=0, chunk_id="original",
            source_id="original", page=1, chunk_line_start=2, chunk_line_end=3,
            passage_line_start=1, passage_line_end=1,
        )],
        sufficiency=dict(
            coverage=[dict(use="attributed_content", citations=[
                dict(chunk_id="original", quote="Documento PQ20-654\n")
            ])],
            requirement_checks=[dict(requirement_id="r", status="pending", coverage_indexes=[0])],
        ),
    )
    return result


def test_derived_reference_must_be_in_verified_lines_and_the_gap():
    request = _request("Copia de los anexos")
    first = _cited()
    assert local_probe(request, first)[0].query == "pq20-654 anexo"
    for invalid in (
        dict(first, missing=_gap(hint="Anexo con otra clave")["missing"]),
        dict(first, citation_locations=[]),
        dict(first, supports=[dict(first["supports"][0], needs_review=True)]),
        dict(first, supports=[dict(first["supports"][0], collection_id="other")]),
    ):
        assert local_probe(request, invalid)[0] is None
    first["citation_locations"][0]["passage_line_start"] = 2
    assert local_probe(request, first)[0] is None


@pytest.mark.parametrize("loss", ["lines", "assignment", "check", "verification", "uncertainty"])
def test_same_chunk_id_cannot_hide_a_regression(loss):
    first = _cited()
    first["checks"] = [dict(reason_code="provenance", stage="evidence", blocks_approval=True)]
    first["verifications"] = [dict(chunk_id="original", declaration_quote="constancia")]
    first["sufficiency"]["uncertainties"] = [dict(basis="content_gap", requirement_ids=["r"])]
    extra = _row("new", "Anexo PQ20-654")
    after = deepcopy(first)
    after["supports"].append(extra)
    if loss == "lines":
        after["citation_locations"][0]["passage_line_end"] = 2
    elif loss == "assignment":
        after["sufficiency"]["requirement_checks"][0]["coverage_indexes"] = []
    elif loss == "check":
        after["checks"].clear()
    elif loss == "verification":
        after["verifications"].clear()
    else:
        after["sufficiency"]["uncertainties"].clear()
    result = supplement(_request(), first, first["supports"], "query", lambda *_: [extra],
                        lambda *_: after, None, local=True)
    assert result["second_search"]["status"] == "retained"
    assert {k: result[k] for k in first} == first


def test_scope_change_aborts_even_if_there_are_no_new_passages():
    expired = False

    def changed(_):
        nonlocal expired
        expired = True
        return []

    def verify():
        if expired:
            raise PermissionError("revocado")

    with pytest.raises(PermissionError, match="revocado"):
        _run(_gap(), changed, None, check_scope=verify)


def test_parallel_local_query_never_reuses_an_enriched_future():
    req = _request()
    calls = []

    def locate(_req, query, *, local_only=False):
        calls.append(local_only)
        return [dict(local_only=local_only)]

    with ThreadPoolExecutor(1) as pool, ParallelSearch(pool, [req], locate) as batch:
        assert batch.followup(req, "consulta") == [dict(local_only=False)]
        for _ in range(2):
            assert batch.followup(req, "consulta", local_only=True) == [dict(local_only=True)]
        with pytest.raises(ValueError):
            batch.followup(dict(req, case_id="otro"), "consulta", local_only=True)
    assert calls == [False, True]
