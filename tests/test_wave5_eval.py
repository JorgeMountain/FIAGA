"""Ensayos sintéticos del protocolo de la Ola 5, sin PQRS ni corpus privados."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from scripts.check_retrieval_benchmark import digest
from scripts.wave5_eval import Alternation, compare, load_sample, metrics
from scripts.wave5_eval_checks import Verifier, echoed, hit_reason
from scripts.wave5_eval_sample import SCHEMA


def row(request, ranks, elapsed=100):
    return dict(
        group="historico",
        id="H00",
        request=request,
        topic="normas",
        ranks=ranks,
        requirements=[str(i) for i in range(len(ranks))],
        reasons=["acierto" if r else "pasaje" for r in ranks],
        elapsed=elapsed,
        vec_ms=3,
        signature="fija",
        literal_hash="literal",
        count=24,
        review=1,
        echoes=0,
        posterior=0,
        false_link=0,
    )


def result(*rows):
    return dict(
        rows=list(rows),
        protocol="prueba",
        vector={"model": "local"},
        seal="sellado",
        code="previo",
        pair=None,
        preload_ms=50,
    )


def test_ranks_micro_complete_and_negatives_are_separate():
    data = metrics([row("p1", [1, 6]), row("p2", [0]), row("p3", [], 500)])
    assert data["tops"]["5"] == dict(localized=1, any=1, complete=0)
    assert data["tops"]["10"] == dict(localized=2, any=1, complete=1)
    assert data["mrr"] == 0.5
    assert data["requirements"] == 3 and data["negative"] == 1
    assert data["elapsed"] == dict(n=3, median_ms=100, p95_ms=500)
    assert metrics([row("none", [])])["mrr"] is None


def test_tied_totals_still_report_displaced_references():
    a = result(row("p1", [4, 0]), row("p2", [1]))
    b = result(row("p1", [0, 4]), row("p2", [2]))
    pairs = compare(a, b)["groups"]["reales"]
    assert len(pairs["changed_rank"]) == 3
    assert len(pairs["lost"]["5"]) == len(pairs["gained"]["5"]) == 1
    assert pairs["lost"]["5"] != pairs["gained"]["5"]
    with pytest.raises(ValueError):
        compare(a, dict(b, rows=b["rows"][::-1]))
    with pytest.raises(ValueError):
        compare(a, dict(b, seal="otra"))
    with pytest.raises(ValueError):
        compare(a, dict(b, query_seal="otro texto"))
    with pytest.raises(ValueError):
        compare(a, dict(b, rows=[dict(b["rows"][0], signature="otra"), b["rows"][1]]))


def test_echo_and_wrong_cell_cannot_satisfy_a_reference():
    question = "abcdef" * 20
    assert echoed(dict(filename="Reparto de Responsabilidades.xlsx", quote="algo"), [])
    assert echoed(dict(filename="anexo", quote="..." + question), [question])
    check = dict(
        accepted_source_ids=["s"], sheet_name="Hoja", sha256="abc", page=1, quote="Pagado: SI"
    )
    meta = dict(sheet_name="Hoja", row_data={"Pagado": "SIN DATOS"})
    item = dict(
        source_id="s", page=1, quote="Pagado: SIN DATOS", sha256="abc", retrieval_metadata=meta
    )
    assert hit_reason(check, item) == "celda"
    meta["row_data"] = {"Total pagado": "SI"}
    assert hit_reason(check, item) == "celda"
    meta["row_data"] = {"Pagado": "SI"}
    assert hit_reason(check, dict(item, quote="Pagado: SI")) == "acierto"
    assert hit_reason(check, dict(item, page=2)) == "ubicacion"


def test_quote_must_come_from_the_correct_page_and_version(tmp_path):
    with closing(sqlite3.connect(tmp_path / "corpus_text.sqlite")) as db:
        db.executescript("""
            CREATE TABLE document_pages(doc_id,page_no,literal_text);
            CREATE TABLE document_text_meta(doc_id,sha256);
            INSERT INTO document_pages VALUES ('s',1,'Inicio');
            INSERT INTO document_text_meta VALUES('s','A');
        """)
    for stem in ("corpus_master", "tabular_store"):
        (tmp_path / f"{stem}.sqlite").touch()
    item = dict(
        source_id="s",
        sha256="A",
        page=1,
        line_start=1,
        line_end=1,
        quote="Inicio",
        retrieval_metadata={"lane": "documental"},
    )
    with Verifier(tmp_path, []) as verifier:
        assert verifier._literal(item)
        assert not verifier._literal(dict(item, page=2))
        assert not verifier._literal(dict(item, sha256="B"))
        assert not verifier._literal(dict(item, quote="Inicio."))


def test_sample_rejects_changed_cutoff_or_scope(tmp_path):
    path = tmp_path / "sample.json"
    content = [
        dict(
            group="historico",
            case={"id": "H"},
            scope=["a"],
            reference={"cutoff": "2026"},
            requests=[
                dict(id="P1", case_id="H", allowed_collection_ids=["a"], reference_date="2026")
            ],
        )
    ]
    packet = dict(schema=SCHEMA, samples=content, seal=digest(content))
    path.write_text(json.dumps(packet))
    assert load_sample(path)[1] == packet["seal"]
    content[0]["scope"] = ["b"]
    path.write_text(json.dumps(packet))
    with pytest.raises(ValueError, match="modificada"):
        load_sample(path)
    path.write_text(json.dumps(dict(packet, seal=digest(content))))
    with pytest.raises(ValueError, match="permisos"):
        load_sample(path)


def test_alternating_order_on_two_workers(tmp_path):
    sequence = []

    def run(side):
        gate = Alternation(tmp_path, side)
        gate.ready({"token": "a"})
        for i in range(4):
            gate.before(i)
            sequence.append(side)
            gate.after(i)

    with ThreadPoolExecutor(max_workers=2) as workers:
        list(workers.map(run, ["a", "b"]))
    assert "".join(sequence) == "abbaabba"
