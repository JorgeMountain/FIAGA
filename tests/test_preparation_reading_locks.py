"""La confirmación de lectura y la admisión pueden coincidir sin invertir bloqueos."""

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from pqrs_claro.preparation import PreparationService
from pqrs_claro.review_service import ReviewService
from pqrs_claro.storage import CaseStore, Conflict


@pytest.fixture
def services(tmp_path):
    cases = CaseStore(tmp_path)
    cases.assert_open = lambda _: None
    cases.get = lambda key: dict(
        id=key, version=1, status="confirmed", receipt={"workflow": "fiaga"},
        identification={"requests": [{"id": "P1"}]},
    )
    library = SimpleNamespace(lock=threading.RLock())
    settings = SimpleNamespace(data_dir=tmp_path)
    review = ReviewService(settings, cases, library, None, None)
    prep = PreparationService(cases, None, SimpleNamespace(settings=settings), None, review)
    review.preparation = prep
    readings = {}
    row = dict(request_id="P1", revision=1, stale=False, status="ready",
               paragraphs=[{"text": "Texto para revisar."}])
    review.store = SimpleNamespace(
        list=lambda _: [row], reading=readings.get,
        save_reading=lambda data, _: readings.update({data["case_id"]: data}),
    )
    review._base = lambda key: (cases.get(key),)
    review._project = lambda row, *_: row
    review._visible_rows = lambda _, rows: rows
    prep.pool.submit = lambda *_: None
    prep.save(dict(case_id="A", status="ready", version=1, draft_error_ids=[]))
    try:
        yield prep, review, readings
    finally:
        prep.close()
        review.close()


@pytest.mark.parametrize("other", ["A", "B"])
def test_confirm_while_admission_waits_for_library(services, other):
    prep, review, readings = services
    content = review.get("A")["reading_confirmation"]["content_hash"]
    body = SimpleNamespace(model_dump=lambda: dict(content_hash=content, reviewed_by="Revisora"))
    entering_library = threading.Event()

    def check(_):
        entering_library.set()
        # Acotar también el bloqueo viejo para que una regresión no cuelgue la suite.
        assert review.library.lock.acquire(timeout=5), "admisión y lectura bloqueadas"
        review.library.lock.release()

    prep.initial_review = SimpleNamespace(assert_allowed=check, required=lambda _: False)
    with ThreadPoolExecutor(1) as pool:
        with review.library.lock:
            future = pool.submit(prep.start, other, 1, retry_analysis=True)
            assert entering_library.wait(5)
            if other == "A":
                with pytest.raises(Conflict):
                    review.confirm_reading("A", body)
                assert not readings
            else:
                assert review.confirm_reading("A", body)["reading_confirmation"]["confirmed"]
                assert set(readings) == {"A"}
        assert future.result(timeout=5)["status"] == "running"


@pytest.mark.parametrize("kind", ["target", "decision"])
def test_queued_followup_hides_intermediate_completion(services, kind):
    prep, review, _ = services
    prep.active.add("A")
    if kind == "decision":
        prep.decision_saved("A")
    else:
        prep.start("A", 1, target_request_ids=["P1"])
    for job in (prep.get("A"), prep.start("A", 1)):
        assert job["status"] == "running" and job["queued_followup"]
    assert not review.get("A")["reading_confirmation"]["eligible"]
