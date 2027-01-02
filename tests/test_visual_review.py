from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pqrs_claro.models import DomainError
from pqrs_claro.visual_review import prepare_for_reader, reader_verifier

Q = {"id": "p1", "case_id": "local", "allowed_collection_ids": ["c"]}
ROW = {"needs_review": True, "chunk_id": "f", "category": "institutional_norm",
       "collection_id": "c", "quote": "Regla", "retrieval_metadata": {
           "visual_context": {"kind": "article"}, "passage_confidence": {"public_norm": True},
       }}


def run(rows, verifier, check=lambda: None, **options):
    return prepare_for_reader(None, Q, rows, verifier, check, case_id="local", **options)


def test_reader_no_automatic_calls_and_injected_client_not_owned():
    service = SimpleNamespace(settings=SimpleNamespace(ocr_vision_verify=False))
    with reader_verifier(service) as reader:
        assert reader is None
        assert run([ROW], reader) == [ROW]
    service.ocr_verifier = Mock()
    with reader_verifier(service) as reader:
        assert reader is service.ocr_verifier
        run([dict(ROW, needs_review=False)], reader)
    reader.verify_candidates.assert_not_called()
    reader.close.assert_not_called()


def test_public_visual_review_keeps_ranks_and_does_not_send_case_or_unselected_pages():
    private = dict(ROW, case_id="local", chunk_id="c")
    excluded = dict(ROW, retrieval_metadata={}, chunk_id="d")
    ok = dict(ROW, needs_review=False)
    verifier = Mock()
    verifier.verify_candidates.return_value = [ok]
    assert run([private, ROW, excluded], verifier, public=True) == [private, ok, excluded]
    verifier.verify_candidates.assert_called_once_with("local", [ROW])


def test_refuse_access_changes_or_candidate_substitution():
    verifier = Mock()
    with pytest.raises(DomainError):
        run([dict(ROW, collection_id="otra")], verifier)
    verifier.verify_candidates.assert_not_called()
    verifier.verify_candidates.return_value = [dict(ROW, quote="Otro texto")]
    with pytest.raises(DomainError, match="distinto"):
        run([ROW], verifier)
    verifier.verify_candidates.return_value = [ROW]
    check = Mock(side_effect=[None, None, DomainError("Cambió el expediente")])
    with pytest.raises(DomainError, match="Cambió"):
        run([ROW], verifier, check)


def test_visual_client_is_closed_even_on_failure(monkeypatch):
    make = Mock()
    monkeypatch.setattr("pqrs_claro.ocr_vision_verifier.OcrVisionVerifier", make)
    cfg = SimpleNamespace(ocr_vision_verify=True, api_key="fake", resolved_fast_model="test",
                          data_dir=None, general_service_tier="default",
                          auxiliary_reasoning_effort="low")
    service = SimpleNamespace(assessor=None, settings=cfg, library=None)
    with pytest.raises(RuntimeError):
        with reader_verifier(service) as v:
            assert v is make.return_value
            raise RuntimeError()
    make.return_value.close.assert_called_once_with()
