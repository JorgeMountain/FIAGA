"""Recuperación de términos privados con expedientes sintéticos y proveedor simulado."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from pqrs_claro.config import Settings
from pqrs_claro.identification import (
    OpenAIIdentifier,
    _IdentificationSelection,
    _ParentRepair,
)
from pqrs_claro.models import DomainError, Identification, Page
from pqrs_claro.ra_titles import capture_titles, query_text, search_titles
from pqrs_claro.service import CaseService
from pqrs_claro.source_context import build_source_requests
from pqrs_claro.storage import CaseStore, Conflict
from pqrs_claro.workflow import build_graph

_LINES = [
    "En la respuesta, citen las fuentes utilizadas.",
    "Solicito el acta 43 del comité.",
    "¿En qué fecha se decidió la solicitud?",
]
_PAGES = [Page(number=1, method="native", needs_review=False, text="\n".join(_LINES))]


def _selection():
    return _IdentificationSelection.model_validate(
        {
            "subject": "Información de un trámite",
            "requester": None,
            "document_date": None,
            "warnings": [],
            "requests": [
                {
                    "label": str(i),
                    "title": title,
                    "description": description,
                    "source_refs": [{"page": 1, "line_start": i, "line_end": i}],
                    "parent_index": 2 if i == 3 else None,
                    "concepto": concept,
                    "equivalentes": ["Expresión auxiliar", "Día 703", "https://example.com"],
                }
                for i, (title, description, concept) in enumerate(
                    [
                        ("Transversal", _LINES[0], "Indicación a omitir"),
                        ("Acta", "Pido el acta del comité.", "Registro 43"),
                        ("Fecha", "Indicar fecha de decisión.", "Oportunidad"),
                    ],
                    1,
                )
            ],
        }
    )


def _assert_public(value):
    text = json.dumps(value, ensure_ascii=False)
    for forbidden in ("ra_title", "equivalentes", "Expresión auxiliar", "Registro 43"):
        assert forbidden not in text


def _invalid_tree_client(links):
    broken = _selection()
    broken.requests[1].parent_index = 3
    calls = []
    outputs = iter([broken, _ParentRepair(links=links)])

    def parse(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(status="completed", output_parsed=next(outputs))

    client = OpenAIIdentifier.__new__(OpenAIIdentifier)
    client.model = "fake"
    client.client = SimpleNamespace(responses=SimpleNamespace(parse=parse))
    return client, calls, broken


def test_one_bounded_parent_repair_preserves_citations_and_the_valid_child():
    client, calls, broken = _invalid_tree_client([dict(position=2, parent_index=None)])
    before = broken.model_dump()
    result = client.identify(_PAGES)
    assert result == OpenAIIdentifier._materialize(_selection(), _PAGES)
    assert len(calls) == 2 and calls[-1]["store"] is False
    assert calls[-1]["text_format"] is _ParentRepair
    payload = json.loads(calls[-1]["input"])
    assert payload["invalid"] == [2] and "pages" not in payload
    assert broken.model_dump() == before


@pytest.mark.parametrize("links", [
    [], [dict(position=2, parent_index=2)], [dict(position=2, parent_index=3)],
    [dict(position=2, parent_index=0)], [dict(position=3, parent_index=None)],
    [dict(position=2, parent_index=None)] * 2,
    [dict(position=2, parent_index=None), dict(position=3, parent_index=None)],
])
def test_parent_repair_fails_closed_without_rewriting_other_links(links):
    client, calls, _ = _invalid_tree_client(links)
    with pytest.raises(DomainError):
        client.identify(_PAGES)
    assert len(calls) == 2


def test_sibling_with_valid_but_suspicious_parent_is_flagged_without_changing_it():
    selection = _selection()
    for i, row in enumerate(selection.requests):
        row.label = ["A.1", "A.1.i", "A.1.ii"][i]
    selection.requests[0].description = "Informe sobre las medidas de gestión."
    selection.requests[0].title = "Medidas"
    selection.requests[1].parent_index = 1
    result = OpenAIIdentifier._materialize(selection, _PAGES)
    assert result.requests[-1].parent_id == "P2"
    assert any("P3 (posible padre P1)" in line for line in result.warnings)


def test_one_call_and_private_titles_follow_renumbered_requests(tmp_path):
    calls = []

    def parse(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(status="completed", output_parsed=_selection())

    client = OpenAIIdentifier.__new__(OpenAIIdentifier)
    client.model = "fake"
    client.client = SimpleNamespace(responses=SimpleNamespace(parse=parse))
    extractor = SimpleNamespace(extract=lambda _: _PAGES)
    store = CaseStore(tmp_path)
    cid = store.create("ejemplo.pdf", b"test")["id"]
    service = CaseService(
        Settings(data_dir=tmp_path), store, extractor=extractor, identifier=client
    )
    try:
        service.run(cid)
        case = store.get(cid)
        assert case["status"] == "needs_review"
        assert len(calls) == 1 and calls[0]["store"] is False
        schema = calls[0]["text_format"].model_json_schema()
        assert {"concepto", "equivalentes"} <= schema["$defs"]["_RequestSelection"][
            "properties"
        ].keys()
        records = store.ra_titles(cid)
        with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite")) as saver:
            graph = build_graph(None, None, saver)
            config = {"configurable": {"thread_id": cid}}
            projection = graph.get_state(config).values
            assert projection["ra_titles"] == records
            assert projection["identification"] == case["identification"]
        expected_titles = {
            "P1": "Registro 43 · Expresión auxiliar",
            "P2": "Oportunidad · Expresión auxiliar",
        }
        # La firma puede contener «703» por azar. Comprobar los títulos completos
        # antes de que search_titles descarte entradas con una firma inválida.
        assert all(set(row) == {"title", "signature"} for row in records.values())
        assert {key: row["title"] for key, row in records.items()} == expected_titles
        assert search_titles(case, records) == expected_titles
        assert case["identification"]["requests"][0]["source_refs"][0]["quote"] == _LINES[1]
        assert case["identification"]["requests"][1]["parent_id"] == "P1"
        _assert_public(case)
        _assert_public(build_source_requests(case))
        edited = deepcopy(case["identification"])
        edited["requests"][0]["title"] = "Título humano"
        saved = service.save(cid, case["version"], edited)
        _assert_public(saved)
        assert set(store.ra_titles(cid)) == {"P2"}
        final = service.confirm(cid, saved["version"])
        assert len(calls) == 1
        assert final["status"] == "confirmed"
        assert search_titles(final, store.ra_titles(cid)) == {
            "P2": "Oportunidad · Expresión auxiliar"
        }
        _assert_public(final)
        with store.connect() as conn:
            for (body,) in conn.execute("SELECT body FROM revisions WHERE case_id=?", (cid,)):
                _assert_public(json.loads(body))
        store.set_deleted(cid, version=final["version"], lifecycle_revision=0, deleted=True)
        with pytest.raises(Conflict):
            store.ra_titles(cid)
    finally:
        service.close()


def test_title_belongs_to_case_request_and_literal_quote():
    result = OpenAIIdentifier._materialize(_selection(), _PAGES)
    case = {"id": "abc", "identification": result.model_dump(mode="json")}
    records = capture_titles(case["id"], result)
    assert search_titles({**case, "id": "other"}, records) == {}
    assert not search_titles(case, {"P1": records["P2"]})
    assert not search_titles(case, {"P1": {**records["P1"], "title": "Otro asunto"}})
    for field in ("title", "description", "label"):
        edited = deepcopy(case)
        edited["identification"]["requests"][0][field] = "Cambio"
        assert set(search_titles(edited, records)) == {"P2"}
    case["identification"]["requests"][1]["source_refs"][0]["quote"] = "Corrección del texto"
    assert set(search_titles(case, records)) == {"P1"}


def test_term_filters_and_query_fallback():
    request = {
        "description": "  Plazo 2024\nsegundo inciso. ",
        "title": "Título inicial",
        "source_refs": [{"quote": "Comité 12"}],
    }
    extra = {
        "concepto": "  Sesión  12",
        "equivalentes": ["Sesión 12", "Mes 2024", "Día 7", "Cuarta expresión"],
    }
    expected = "Sesión 12 · Mes 2024\nPlazo 2024\nsegundo inciso."
    assert query_text(request, extra) == expected
    assert query_text(request, "Sesión 12 · Mes 2024") == expected
    assert query_text(request, "Plazo") == request["description"].strip()
    assert query_text(request, {"concepto": "A" * 320}).startswith("A" * 210 + "\n")
    rejected = {"concepto": "A" * 321, "equivalentes": ["x@y", "HTTPS://a", "999"]}
    assert query_text(request, rejected) == query_text(request)
    assert query_text(request) == "Título inicial\nPlazo 2024\nsegundo inciso."


def test_previous_case_and_plain_identifier_are_unchanged(tmp_path):
    result = OpenAIIdentifier._materialize(_selection(), _PAGES)
    visible = result.model_dump(mode="json")
    assert capture_titles("legacy", Identification.model_validate(visible)) == {}
    store = CaseStore(tmp_path)
    cid = store.create("histórico.pdf", b"test")["id"]
    case = store.update(cid, identification=visible)
    assert store.ra_titles(cid) == {}
    assert search_titles(case, store.ra_titles(cid)) == {}
    _assert_public(store.get(cid))
    with store.connect() as conn:
        raw = conn.execute("SELECT body FROM cases WHERE id=?", (cid,)).fetchone()[0]
        assert "_ra_titles" not in json.loads(raw)
