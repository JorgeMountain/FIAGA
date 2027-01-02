"""La cita de una fila permite preparar su desglose, sin entregar el libro completo."""

import hashlib
import sqlite3
from types import SimpleNamespace

import pytest

from pqrs_claro import annexes
from pqrs_claro.storage import Conflict


@pytest.fixture
def matrix(tmp_path):
    path = tmp_path / "Matriz.xlsx"
    path.write_bytes(b"Contenido del libro sin depurar")
    sid = "doc_sheet"
    src = dict(
        id=sid,
        source_id=sid,
        document_id=sid,
        lane="tabular",
        version=1,
        title="Matriz presupuestal",
        filename=path.name,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        category="historical_attachment",
        is_latest=True,
        case_id=None,
    )
    chunks = [
        dict(
            src,
            chunk_id=f"{sid}:s1:r{n}",
            page=1,
            line_start=n,
            line_end=n,
            quote=f"Hoja: Inventario (fila Excel {n})\nViajes $50.000",
        )
        for n in (8, 9)
    ]
    library = SimpleNamespace(
        get=lambda *args: {"source": src},
        original=lambda *args: path,
        linked_collections=lambda case: ["libros"],
        case_originals=lambda case: [src],
        corpus=SimpleNamespace(resolve_selected=lambda *args, **kwargs: ([src], chunks)),
    )
    trace = {"plan": {"sheet_id": "hoja", "inventory_source": "inventario-1"}}
    return library, dict(chunks[0], tabular_query=trace), chunks[1]


def _point(*supports, label="33", prompt="Entregue una tabla con el valor total."):
    return dict(
        id=f"P{label}",
        label=label,
        text=prompt,
        sources=list(supports),
        paragraphs=[
            dict(text="Se registran $50.000.", cited_chunk_ids=[s["chunk_id"]]) for s in supports
        ],
    )


@pytest.mark.parametrize(
    "changes",
    [{"quote": "Ajena"}, {"needs_review": True}, {"sha256": "b" * 64}, {"tabular_query": None}],
)
def test_invalid_query_never_falls_back_to_original_or_unredacted_row(matrix, changes):
    library, anchor, other = matrix
    invalid = dict(anchor, **changes)
    for rows in (
        [_point(other, invalid)],
        [_point(invalid, other)],
        [_point(other), _point(invalid, label="34")],
        [_point(other, invalid, prompt="Remita copia de la matriz presupuestal.")],
    ):
        plan = annexes.plan_annexes(library, "abc", rows)
        assert not plan.options and plan.notices
        with pytest.raises(KeyError):
            plan.read(anchor["source_id"])


def test_only_an_explicit_valid_copy_can_offer_an_original_for_manual_review(matrix):
    library, _, other = matrix
    prompt = "Remita copia de la matriz presupuestal."
    row = _point(other, prompt=prompt)
    plan = annexes.plan_annexes(library, "abc", [row])
    assert not plan.defaults
    assert "datos personales" in plan.notices[0]["message"]
    assert [o["source_id"] for o in plan.options] == [other["source_id"]]
    assert plan.read(other["source_id"]) == b"Contenido del libro sin depurar"
    for changed in (
        _point(dict(other, quote="Ajena"), prompt=prompt),
        _point(other, prompt="Remita copia del contrato 42."),
        _point(other, prompt="Remita copia certificada de la matriz presupuestal."),
    ):
        assert not annexes.plan_annexes(library, "abc", [changed]).options


def test_sql_error_is_isolated_and_cannot_expose_the_original(matrix, monkeypatch):
    library, anchor, _ = matrix

    def blocked(*args, disputed=()):
        assert not disputed
        raise sqlite3.OperationalError("BASE PRIVADA")

    monkeypatch.setattr(annexes, "_tabular_file", blocked)
    for prompt in ("Entregue una tabla.", "Remita copia de la matriz presupuestal."):
        plan = annexes.plan_annexes(library, "abc", [_point(anchor, prompt=prompt)])
        assert not plan.options and plan.notices
        assert "BASE PRIVADA" not in str(plan.notices)


def test_deduplicated_matrix_checks_the_two_inventory_sources_on_download(matrix, monkeypatch):
    library, anchor, other = matrix
    blocked = set()

    def exported(library, case_id, support, *, disputed=()):
        assert not disputed
        if support["tabular_query"]["plan"]["inventory_source"] in blocked:
            raise sqlite3.DatabaseError("No se pudo abrir la constancia")
        return b"Solo el desglose verificado"

    monkeypatch.setattr(annexes, "_tabular_file", exported)
    second = dict(anchor, tabular_query={"plan": {"inventory_source": "inventario-2"}})
    rows = [_point(other, anchor), _point(second, label="34")]
    plan = annexes.plan_annexes(library, "abc", rows, flow="pool")
    assert len(plan.options) == 1
    assert plan.options[0]["labels"] == ["33", "34"]
    assert plan.options[0]["kind"] == "table"
    [key] = plan.defaults
    assert plan.read(key) == b"Solo el desglose verificado"
    blocked.add("inventario-2")
    with pytest.raises(Conflict):
        plan.read(key)
    updated = annexes.plan_annexes(library, "abc", rows)
    assert updated.notices and updated.options[0]["labels"] == ["33"]
