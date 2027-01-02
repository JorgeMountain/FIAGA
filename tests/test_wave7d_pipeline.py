"""Pruebas sin red de selección institucional, búsquedas dirigidas y cotejo OCR."""

import hashlib
import json
import threading
from types import SimpleNamespace

import pytest

from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.corpus_text import init_corpus_text
from pqrs_claro.corpus_vectors import _stamp
from pqrs_claro.directed_search import followup_query
from pqrs_claro.ocr_vision_verifier import OcrVisionVerifier, _VisionOcrVerdict
from pqrs_claro.retrieval_normative import _named_articles
from pqrs_claro.unified_retriever import UnifiedRetriever
from scripts.install_institutional import COLLECTION, install, records


def test_named_articles_are_linked_only_to_the_requesting_title():
    titles = [
        dict(doc_id="a", titulo_original_bd="Reglamento Estudiantil de Posgrado"),
        dict(doc_id="b", titulo_original_bd="Acto 2 de 2015 - Reglamento Estudiantil de Pregrado"),
        dict(doc_id="c", titulo_original_bd="Manual de compras"),
    ]
    query = "Artículo 11 del Reglamento de Pregrado y art. 6 del Manual de compras."
    assert list(_named_articles(query, titles)) == [("b", "11"), ("c", "6")]
    assert not list(_named_articles("Remitir el texto del reglamento de pregrado", titles))


def test_followup_avoids_citations_unrelated_to_missing_evidence():
    request = dict(title="Copia", description="Copia del convenio celebrado en el municipio.")
    hit = dict(quote="De conformidad con la Ley 342 de 2013 y el Acuerdo Superior 202.")
    gap = dict(description="Falta comprobar el programa de los anexos de la capacitación.")
    finding = dict(supports=[hit], missing=[gap])
    assert followup_query(request, finding) is None
    gap.update(description="Falta el artículo 4 de la Ley 342 de 2014.")
    assert followup_query(request, finding) is None
    gap.update(description="Revisar artículo 4 del Acuerdo Superior 202.")
    assert followup_query(request, finding) == "acuerdo superior 202 articulo 4"
    hit.update(quote="La Resolución Rectoral 00048 de 2020 determina el procedimiento.")
    gap.update(description="Copia de la Resolución Rectoral 48 de 2020.")
    assert followup_query(request, finding) == "resolucion rectoral 00048 de 2020"


def test_visual_checks_do_not_mix_verdicts_or_send_the_same_excerpt_twice(tmp_path, monkeypatch):
    barrier = threading.Barrier(2, timeout=8)
    calls = []

    def parse(**kw):
        text = kw["input"][0]["content"][0]["text"]
        calls.append(text)
        barrier.wait()
        if text.endswith("texto dos"):
            raise RuntimeError("Sin servicio")
        answer = _VisionOcrVerdict(status="verified", confidence=1.0, summary="Coincide.")
        return SimpleNamespace(output_parsed=answer)

    monkeypatch.setattr(
        "pqrs_claro.ocr_vision_verifier._render_pdf_page_png_b64", lambda *_: "example"
    )
    verifier = OcrVisionVerifier(
        "",
        "fake",
        tmp_path,
        SimpleNamespace(original=lambda *args: b"test"),
        client=SimpleNamespace(responses=SimpleNamespace(parse=parse)),
    )
    base = dict(source_id="a", sha256=hashlib.sha256(b"test").hexdigest(),
                page=1, needs_review=True)
    rows = [dict(base, quote=t) for t in ("texto uno", "texto dos", "texto uno")]
    try:
        result = verifier.verify_candidates("case", rows)
        assert len(calls) == 2 and [r["needs_review"] for r in result] == [False, True, False]
        assert all(r["needs_review"] for r in rows)
        verifier.verify_candidates("case", rows[:1])
        assert len(calls) == 2
    finally:
        verifier.close()


def sample(tmp_path):
    folder = tmp_path / "corpus"
    folder.mkdir()
    src = tmp_path / "previous"
    src.mkdir()
    (folder / "origen.json").write_text(json.dumps(dict(stamp=_stamp(src), source=str(src))))
    with CorpusCatalog(folder / "corpus_master.sqlite"):
        pass
    init_corpus_text(folder / "corpus_text.sqlite").close()
    acts = tmp_path / "acts"
    acts.mkdir()
    rows = []
    for n in range(2):
        title = "Resolución Rectoral 32 - Decano - Facultad de Artes"
        data = (
            "Resolución Rectoral 32 del 12 de febrero de 2024. "
            "Nombrar a la persona indicada en el cargo de Decano de la Facultad de Artes."
        )
        original = tmp_path / f"sample{n}.pdf"
        original.write_text(data + str(n), encoding="utf-8")
        text = acts / f"sample{n}.txt"
        text.write_text(data, encoding="utf-8")
        rows.append(
            dict(
                filename=text.name,
                title=title,
                scope="appointment",
                kind="Resolución",
                pages=[1],
                ranges=[dict(page=1, line_start=1, line_end=2)],
                doc_date="2024-02-12",
                topic="Decano de Artes",
                year=2024,
                original_path=str(original),
                sha256=hashlib.sha256(text.read_bytes()).hexdigest(),
                original_sha256=hashlib.sha256(original.read_bytes()).hexdigest(),
            )
        )
    manifest = tmp_path / "input.jsonl"
    manifest.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return folder, acts, manifest


def test_install_and_retrieve_respects_dates_hash_and_permission(tmp_path):
    folder, acts, manifest = sample(tmp_path)
    stats = install(folder, acts, manifest)
    assert stats["documents"] == 1 and stats["locations"] == 2
    with UnifiedRetriever(folder, use_vectors=False) as engine:

        def look(scope=COLLECTION, when="2025-01-01", sha=None):
            return engine.retrieve(
                "¿Quién ejerce el cargo de Decano de la Facultad de Artes?",
                lanes=("documental",),
                allowed_collection_ids=[scope],
                input_sha=sha,
                reference_date=when,
                use_ai_planner=False,
                use_ai_reranker=False,
            ).candidates

        hit = look()[0]
        assert hit["retrieval_metadata"]["appointment"]
        assert not look("otra") and not look(when="2023-01-01") and not look(sha=hit["sha256"])
    with pytest.raises(ValueError, match="instalado"):
        install(folder, acts, manifest)


def test_altered_original_is_rejected(tmp_path):
    _, acts, manifest = sample(tmp_path)
    (tmp_path / "sample0.pdf").write_bytes(b"changed")
    with pytest.raises(ValueError, match="huella"):
        list(records(acts, manifest))
