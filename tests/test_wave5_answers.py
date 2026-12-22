"""Controles de procedencia del ensayo con normativa pública."""

import pytest

from scripts.wave5_answers import digest, public_packet, verify_record


def packet():
    req = dict(
        id="P1",
        title="",
        label="1",
        description="¿Qué dice el artículo?",
        case_id="H",
        allowed_collection_ids=["normas"],
        request_requirements=[],
        reference_date="2026-03-03",
        personal="no enviar",
    )
    source = dict(
        category="institutional_norm",
        collection_id="normas",
        validity="current",
        source_id="d1",
        sha256="a" * 64,
        page=2,
        line_start=1,
        line_end=3,
        quote="Texto literal",
        chunk_id="bloque",
        path="privado",
    )
    return req, source


def test_only_public_candidates_and_necessary_fields():
    req, s = packet()
    candidates = [
        s,
        dict(s, origin_case_id="otro"),
        dict(s, case_id="H"),
        dict(s, collection_id="otra"),
        dict(s, category="case"),
        dict(s, validity="superseded"),
    ]
    r, rows = public_packet(req, candidates)
    assert "personal" not in r
    assert len(rows) == 1 and "path" not in rows[0]


@pytest.mark.parametrize("change", ["quote", "line_end", "sha256", "citation", "inputs"])
def test_secondary_sources_and_reused_records_are_verified(change):
    request, s = packet()
    req, rows = public_packet(request, [s, dict(s, chunk_id="otra", page=3)])
    check = dict(
        request_id="P1",
        accepted_source_ids=["d1"],
        quote="Texto literal",
        editions=[dict(page=2, source_id="d1", sha256=s["sha256"])],
    )
    ids = ["bloque", "otra"]
    record = dict(
        point="P1",
        source_match=True,
        inputs=digest([req, rows]),
        finding=dict(supports=[dict(c) for c in rows]),
        draft=dict(paragraphs=[dict(cited_chunk_ids=ids)]),
    )
    verify_record(record, req, rows, check)
    if change == "citation":
        ids.append("desconocida")
    elif change == "inputs":
        record["inputs"] = "otra"
    else:
        record["finding"]["supports"][1][change] = "modificada"
    with pytest.raises(ValueError):
        verify_record(record, req, rows, check)
