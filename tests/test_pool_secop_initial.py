"""La preparación provisional del pool consulta SECOP sin alterar la identificación."""

from collections import Counter
from types import SimpleNamespace

import pymupdf
import pytest
from test_pool_drafts import engine_and_case  # noqa: F401

from pqrs_claro import pool_drafts
from pqrs_claro.models import DomainError, Identification, Request, SourceRef, source_quote
from pqrs_claro.pool_progress import observe_progress

CID = "CO1.PCCNTR.1234501"
OTHER = "CO1.PCCNTR.1234502"


class Records:
    def __init__(self):
        self.calls = Counter()
        self.available = True

    def search(self, query, *, limit):
        self.calls[query] += 1
        if not self.available:
            return []
        official = query if query.startswith("CO1.") else OTHER
        return [
            {
                "external_id": official,
                "reference": query,
                "title": f"SECOP II convenio {official}",
                "url": "https://ejemplo.invalid/registro",
                "provider_label": "SECOP II",
                "queried_at": "2025-06-01T12:00:00-05:00",
                "fields": {"status": "Activo", "state": "Activo", "value": "400"},
                "evidence_text": f"Convenio {official}. Estado del contrato: Activo. Valor: 400.",
            }
        ]


class Reader:
    def __init__(self):
        self.calls = []

    def assess(self, request, candidates):
        self.calls.append((request["id"], [c["title"] for c in candidates]))
        supports = [dict(c, role="fact", reason="Soporte comprobado.") for c in candidates]
        missing = []
        if supports and all(s["filename"] == "minuta.txt" for s in supports):
            missing = [{"description": "Falta localizar el otrosí de adición."}]
        return {
            "request_id": request["id"],
            "supports": supports,
            "missing": missing,
            "summary": "Resultado de prueba",
            "status": "references_found" if supports else "no_matches",
            "warnings": [],
        }


def _pool(test_env, *questions):
    _, _, drafts = test_env

    def identify(pages):
        return Identification(
            subject="Peticiones independientes",
            requests=[
                Request(
                    id=f"P{i}",
                    label=str(i),
                    title=q,
                    description=q,
                    source_refs=[
                        SourceRef(
                            page=1, line_start=i, line_end=i, quote=source_quote(pages, 1, i, i)
                        )
                    ],
                )
                for i, q in enumerate(questions, 1)
            ],
        )

    with pymupdf.open() as doc:
        doc.new_page().insert_text((30, 60), "\n".join(questions), fontsize=10)
        case = drafts.cases.create("peticion.pdf", doc.tobytes())
    drafts.identification.identifier = SimpleNamespace(identify=identify)
    drafts.sources.assessor = Reader()
    connector = drafts.sources.secop_connector = Records()
    return drafts, case["id"], connector


def test_pool_refreshes_per_attempt_and_isolates_requests(engine_and_case):  # noqa: F811
    engine, case_id, connector = _pool(
        engine_and_case,
        f"Revisar el estado del convenio {CID}.",
        f"Confirmar el estado del contrato {OTHER}.",
        f"Solicito además el estado del contrato {CID}.",
        "Informar requisitos de admisión.",
    )
    version = engine.cases.get(case_id)["version"]
    seen = []

    def observe(progress, **kwargs):
        if any(r.get("secop_pending") for r in progress["requests"]):
            seen.append("pending")
        output = kwargs.get("output")
        if output and output[0] == "sources":
            for src in output[2].get("sources", []):
                assert src["source_id"] in {s["id"] for s in engine.library.list(case_id)}

    with observe_progress("preparing", observe):
        initial = engine.initial(case_id)
    assert seen and connector.calls == {CID: 1, OTHER: 1}
    assert not engine.cases.get(case_id).get("confirmed_at")
    assert engine.cases.get(case_id)["version"] == version
    assert len(engine.library.list(case_id)) == 2
    for row, expected in zip(initial["requests"][:3], (CID, OTHER, CID), strict=True):
        assert row["answer"]
        assert row["secop_lookups"][0]["status"] == "verified"
        assert all(expected in src["quote"] for src in row["sources"])
    assert not initial["requests"][3]["sources"]
    assert "secop_lookups" not in initial["requests"][3]
    assert engine.initial(case_id)["requests"][0]["secop_lookups"][0]["duplicate"]
    assert len(engine.library.list(case_id)) == 2
    connector.available = False
    rows = engine.initial(case_id)["requests"]
    assert connector.calls == {CID: 3, OTHER: 3}
    assert rows[0]["secop_lookups"][0]["status"] == "not_found"
    assert all(not row["sources"] and not row["answer"] and row["gaps"] for row in rows)


def test_ambiguous_reference_never_reaches_writer(engine_and_case):  # noqa: F811
    engine, case_id, records = _pool(
        engine_and_case, "Consultar en SECOP II el contrato número 123-2025."
    )
    row = engine.initial(case_id)["requests"][0]
    assert records.calls == {"123-2025": 1}
    assert row["secop_lookups"][0]["status"] == "ambiguous"
    assert not row["answer"] and row["gap"] and not row["sources"]
    assert not engine.drafts.engine.calls and not engine.library.list(case_id)


def test_pool_discovers_id_in_directed_search(engine_and_case, monkeypatch):  # noqa: F811
    engine, case_id, records = _pool(
        engine_and_case, "Informar el valor final y las adiciones del pedido 4500134128."
    )
    for name, text in (
        ("minuta", "Minuta del pedido 4500134128. Se suscribió el contrato 123-2025."),
        ("otrosi", f"Otrosí del contrato 123-2025, identificación en SECOP II {CID}."),
    ):
        engine.library.add(
            name + ".txt",
            text.encode(),
            case_id=case_id,
            title=name,
            category="case_evidence",
            origin="Documento de prueba",
        )
    queries = []

    def select(request, chunks, *, followup=None, **kwargs):
        queries.append(followup)
        target = "otrosi.txt" if followup else "minuta.txt"
        return [row for row in chunks if row["filename"] == target]

    monkeypatch.setattr(pool_drafts, "retrieve", select)
    first = engine.initial(case_id)["requests"][0]
    assert len(queries) == 2 and queries[0] is None and "123-2025" in queries[1]
    assert records.calls == {CID: 1}
    assert first["secop_lookups"][0]["status"] == "verified"
    assert any(CID in source["quote"] for source in first["sources"])
    assert first["answer"]
    engine.initial(case_id)
    assert records.calls == {CID: 2}


def test_changed_case_prevents_publication(engine_and_case, monkeypatch):  # noqa: F811
    engine, case_id, _ = _pool(engine_and_case, f"Indicar el estado del convenio {CID}.")
    original = engine.sources.assessor.assess

    def change(request, candidates):
        assert candidates and not engine.library.list(case_id)
        engine.cases.update(case_id, event="Cambio durante la búsqueda")
        return original(request, candidates)

    monkeypatch.setattr(engine.sources.assessor, "assess", change)
    with pytest.raises(DomainError, match="Cambió el expediente"):
        engine.initial(case_id)
    assert not engine.library.list(case_id)
