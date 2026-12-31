"""Pruebas locales de la frontera entre cotejo visual, confianza y cita."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from pqrs_claro.literal_ranges import materialize_with_trace, seal_ranges
from pqrs_claro.ocr_vision_verifier import (
    OcrVisionVerifier,
    _anchors,
    _critical_check,
    _VisionOcrVerdict,
    _VisualReading,
)
from pqrs_claro.passage_confidence import diagnostic_eligible
from pqrs_claro.public_answer import public_candidates
from tests import test_passage_confidence as fixtures
from tests.test_passage_confidence import inspect, write

corpus = fixtures.corpus
sample = fixtures.sample


def _flagged(engine, row, method="native"):
    sid = row["source_id"]
    write(engine.master_db, "UPDATE documents SET needs_review=1 WHERE doc_id=?", sid)
    write(engine.text_db, "UPDATE document_text_meta SET any_page_needs_review=1 WHERE doc_id=?",
          sid)
    write(engine.text_db, "UPDATE document_pages SET needs_review=1, method=? WHERE doc_id=?",
          method, sid)
    write(engine.norm_db, "UPDATE norm_unit_segments SET needs_review=1, method=?", method)
    item, = inspect(engine, dict(row, needs_review=True, method=method))
    assert not diagnostic_eligible(item)
    return item


@pytest.fixture
def vision(tmp_path, sample):
    pdf = sample[0].parent / "src_norm" / "Acuerdo_Superior_10_de_1994.pdf"
    state = SimpleNamespace(permitted=True, pdf=pdf, calls=[], override=None, second=None,
                            retries=[])

    def authorize(row, case_id):
        assert case_id == "case"
        if not state.permitted or row.get("collection_id") == "forbidden":
            raise KeyError("No autorizado")

    def read(**kw):
        assert not kw["store"]
        if kw["text_format"] is _VisualReading:
            state.retries.append(kw["input"][0]["content"][0]["text"])
            return SimpleNamespace(output_parsed=state.second)
        text = kw["input"][0]["content"][0]["text"].split("a verificar:\n", 1)[1]
        state.calls.append(text)
        reading = state.override if state.override is not None else " ".join(_anchors(text))
        verdict = _VisionOcrVerdict(visual_anchors=reading, status="verified",
                                    confidence=0.98, summary="El modelo aprueba.")
        return SimpleNamespace(output_parsed=verdict)

    library = SimpleNamespace(authorize_original=authorize,
                              original_for_candidate=lambda row, case: state.pdf)
    client = SimpleNamespace(responses=SimpleNamespace(parse=read))
    verifier = OcrVisionVerifier("", "fake", tmp_path, library, client=client)
    try:
        yield state, lambda *rows: verifier.verify_candidates("case", list(rows))
    finally:
        verifier.close()


@pytest.mark.parametrize("method", ["native", "ocr"])
def test_proof_survives_authorized_projection_and_only_that_range(corpus, vision, method):
    engine, row = corpus
    candidate = _flagged(engine, row, method)
    before = deepcopy(candidate)
    state, verify = vision
    checked, = verify(candidate)
    assert candidate == before and not diagnostic_eligible(candidate)
    assert diagnostic_eligible(json.loads(json.dumps(checked)))
    assert not checked["needs_review"] and checked["review_status"] == row["review_status"]
    assert checked["validity"] == row["validity"]
    proof = checked["retrieval_metadata"]["passage_confidence"]
    assert proof["status"] == "vision_verified" and proof["original_review"]["page_review"]
    assert proof["original_review"] == before["retrieval_metadata"]["passage_confidence"]
    assert not checked["ocr_verification"]["cache_hit"]
    assert len(state.calls) == 1
    request = dict(case_id="case", description="¿Qué establece el artículo 1?",
                   allowed_collection_ids=[row["collection_id"]])
    selected = public_candidates(request, [checked])
    answer = dict(estado="completa", respuesta="Objeto [1].",
                  evidencia=[dict(n=1, inicio=1, fin=1)])
    sealed = seal_ranges(selected)
    _, issues, trace = materialize_with_trace(answer, sealed)
    assert not issues and trace[0]["line_start"] == row["line_start"]
    assert trace[0]["line_end"] <= row["line_end"]
    assert materialize_with_trace(answer, selected)[1]  # Sin sello de lo mostrado al lector.
    sealed[1]["ocr_verification"] = dict(checked["ocr_verification"], confidence=0.99)
    assert materialize_with_trace(answer, sealed)[1]
    for ev in (dict(needs_review=True), dict(version=2), dict(page=2), dict(line_start=1),
               dict(line_end=95), dict(quote="Otro texto"), dict(ocr_verification={}),
               dict(ocr_vision_verified=False), dict(validity="repealed"),
               dict(collection_id="forbidden")):
        assert not diagnostic_eligible(dict(checked, **ev))


def test_cache_cannot_authorize_other_version_lines_or_permissions(corpus, vision):
    engine, row = corpus
    candidate = _flagged(engine, row)
    state, verify = vision
    first, denied = verify(candidate, dict(candidate, collection_id="forbidden"))
    assert diagnostic_eligible(first) and denied["needs_review"]
    hit, = verify(candidate)
    assert hit["ocr_verification"]["cache_hit"] and len(state.calls) == 1
    for edit in (dict(version=2), dict(line_end=95), dict(quote=candidate["quote"]+" ")):
        changed, = verify(dict(candidate, **edit))
        assert not changed["ocr_verification"]["cache_hit"]
        assert changed["needs_review"] and not diagnostic_eligible(changed)
    state.permitted = False
    assert verify(candidate) == [candidate]
    state.permitted = True
    state.pdf = b"different"
    assert verify(candidate) == [candidate]
    assert len(state.calls) == 4


@pytest.mark.parametrize("guard", ["invalid_counts", "derogated", "restriction", "wrong_version"])
def test_visual_pass_is_not_an_override_for_other_reasons(corpus, vision, guard):
    engine, row = corpus
    if guard == "invalid_counts":
        write(engine.text_db, "UPDATE document_pages SET char_count=0")
    elif guard == "derogated":
        write(engine.norm_db, "UPDATE norm_units SET article_status='derogado'")
    elif guard == "restriction":
        row["retrieval_metadata"]["review_only"] = True
    else:
        write(engine.norm_db, "UPDATE norm_documents SET version=2")
    candidate = _flagged(engine, row)
    _, verify = vision
    checked, = verify(candidate)
    assert checked["ocr_verification"]["verified"]
    assert checked["needs_review"] and not diagnostic_eligible(checked)


@pytest.mark.parametrize("text, reading, reason", [
    ("Acuerdo 531 de 22-0312018.", "531 22-0312018", "malformed_date"),
    ("Acto de 31/02/2020.", "31/02/2020", "invalid_date"),
    ("Rige el 03/04/2020.", "04/03/2020", "critical_mismatch"),
    ("No procede, salvo pago del 10 %.", "salvo 10 %", "critical_mismatch"),
    ("Pagar 50,5 %.", "50.5 %", "critical_mismatch"),
    ("Límite 05. No se amplía.", "5 No", "critical_mismatch"),
    ("Requisitos A y B, excepto si es docente.", "si", "critical_mismatch"),
    ("Se exige entrega en 10 días hábiles.", "10 días calendario", "critical_mismatch"),
    ("Las normas que 10 modifiquen.", "10", "ambiguous_number"),
    ("Se permite, sí\nlas condiciones lo permiten.", "sí", "ambiguous_condition"),
])
def test_critical_anchors_can_veto_a_confident_model(corpus, vision, text, reading, reason):
    _, row = corpus
    state, verify = vision
    state.override = reading
    candidate = dict(row, needs_review=True, quote=text)
    checked, = verify(candidate)
    audit = checked["ocr_verification"]
    assert audit["model_status"] == "verified" and audit["confidence"] == 0.98
    assert audit["critical_check"] == reason and not audit["verified"]
    assert checked["needs_review"]
    assert len(state.retries) == int(reason == "critical_mismatch")
    again, = verify(candidate)
    assert again["ocr_verification"]["cache_hit"] and again["needs_review"]
    assert len(state.retries) == int(reason == "critical_mismatch")


@pytest.mark.parametrize("outcome", ["matched", "critical_mismatch", "wrong_range", "unconfirmed"])
def test_only_one_literal_retry_and_no_missing_critical_value(corpus, vision, outcome):
    _, row = corpus
    state, verify = vision
    text = ("Estos son los requisitos de la convocatoria vigente de la entidad. "
            "Si se solicita en 30 días, se admite el trámite conforme al procedimiento.")
    state.override = "si días"  # El primer modelo omitió la cifra al enumerar las fichas.
    reading = text
    if outcome == "critical_mismatch":
        reading = text.replace("30", "20")
    elif outcome == "wrong_range":
        reading = "Si la entrega se hace en 30 días."
    state.second = _VisualReading(
        visual_reading=reading, status="verified",
        confidence=0.40 if outcome == "unconfirmed" else 0.97,
    )
    candidate = dict(row, needs_review=True, quote=text)
    checked, = verify(candidate)
    audit = checked["ocr_verification"]
    assert audit["critical_retry"]["result"] == outcome
    assert audit["verified"] == (outcome == "matched")
    assert verify(candidate)[0]["needs_review"] == (outcome != "matched")
    assert len(state.calls) == len(state.retries) == 1
    assert "30 días" not in state.retries[0]
    assert reading not in json.dumps(audit, ensure_ascii=False)


def test_critical_anchors_match_without_correcting_or_losing_repetitions():
    text = "Si inicia el 29/02/2024, no debe exceder el 5 % ni el 5 %."
    assert _critical_check(text, "si 29/02/2024 no 5 % ni 5 %") == "matched"
    assert _critical_check(text, "si 29/02/2024 no 5 % ni") == "critical_mismatch"
