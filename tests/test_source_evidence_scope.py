from pqrs_claro import source_heading_evidence, source_named_work_evidence
from pqrs_claro.source_retrieval import RetrievalIndex, retrieve


def passage(key, collection):
    return {
        "source_id": key,
        "document_id": key,
        "version": 1,
        "sha256": key,
        "page": 1,
        "line_start": 1,
        "line_end": 2,
        "chunk_id": key + ":1:1:2",
        "title": "Manual de operación de equipos",
        "quote": "Se calibra la balanza con una pesa certificada.",
        "category": "institutional_norm",
        "collection_id": collection,
    }


def test_retrieve_reuses_the_same_scope_and_limits_both_stages_on_subset(monkeypatch):
    kept, other_sector, restricted = corpus = [
        passage("sector-1", "principal"),
        passage("sector-2", "principal"),
        passage("sector-3", "archivo"),
    ]
    index = RetrievalIndex(corpus)
    question = {
        "title": "¿Cómo se calibra la balanza?",
        "allowed_collection_ids": ["principal", "archivo"],
    }
    calls = []

    def observer(stage):
        apply = stage.aplicar

        def observed(request, selected, scoped, limit):
            result = apply(request, selected, scoped, limit)
            calls.append((stage.__name__, scoped, {r["source_id"] for r in scoped.chunks}))
            return result

        return observed

    for stage in (source_heading_evidence, source_named_work_evidence):
        monkeypatch.setattr(stage, "aplicar", observer(stage))

    def search(rows, req, expected):
        found = retrieve(req, rows, index=index)
        assert {r["source_id"] for r in found} == expected
        heading, work = calls[-2:]
        assert [heading[0], work[0]] == [
            source_heading_evidence.__name__,
            source_named_work_evidence.__name__,
        ]
        assert heading[1] is work[1]
        assert heading[2] == work[2] == expected
        return heading[1]

    full = {r["source_id"] for r in corpus}
    shared = search(corpus, question, full)
    assert search(corpus, question, full) is shared
    assert search([kept], question, {kept["source_id"]}) is not shared
    limited = {**question, "allowed_collection_ids": ["principal"]}
    assert search(corpus, limited, {kept["source_id"], other_sector["source_id"]}) is not shared
    assert search(corpus, question, full) is shared

    # A source may be replaced without changing its lexical identity.
    restricted["sha256"] = "revised"
    assert search(corpus, question, full) is not shared
