"""Piloto de PQRS en una bandeja temporal con textos y proveedores ficticios."""

import hashlib
import sys
from dataclasses import replace

import httpx
import pymupdf
import pytest
from test_draft_service_api import FakeDraftEngine
from test_initial_review import FakeIntake
from test_preanalysis import FakePreanalysis
from test_review_service_api import FakeReviewEngine
from test_source_service_api import FakeSourceAssessor, TwoRequestsIdentifier

from pqrs_claro.config import Settings
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.unified_app import create_unified_app
from scripts import live_pqrs as pilot

QUESTION = "Informar requisitos de prácticas y remitir copia del acta del comité."
PREVIOUS = "Informar el estado del contrato de prueba."
SUPPORT = dict(
    title="Constancia de prácticas",
    origin="Archivo de pruebas",
    text="La decisión consta en el acta del comité del día diez.",
    reviewed=True,
)
SUPPORT["sha256"] = pilot.fingerprint(SUPPORT["text"])


def item(question=QUESTION, **changes):
    record = {
        "id": "QA1",
        "kind": "real",
        "question": question,
        "date": "2025-03-04",
        "original_sha": "a" * 64,
        "text_sha": hashlib.sha256(question.encode("utf-8")).hexdigest(),
        "criteria": "Objetivo reservado para la evaluación.",
        "deidentified": True,
    }
    return {**record, **changes}


@pytest.fixture
def baseline(tmp_path):
    path = tmp_path / "anterior.json"
    previous = {"case": {"sha256": "b" * 64}, "requests": [{"description": PREVIOUS}]}
    pilot.write(path, {"samples": [previous]})
    return path


def test_plan_distinguishes_controls_and_does_not_embed_criteria(tmp_path, baseline):
    path = tmp_path / "plan.json"
    control = item("¿Existe un convenio inexistente?", id="C1", kind="control")
    del control["original_sha"]
    plan = [item(), control]
    pilot.write(path, plan)
    assert pilot.load_plan(path, baseline) == plan
    with pymupdf.open(stream=pilot.document(QUESTION), filetype="pdf") as pdf:
        assert len(pdf) == 1
        assert " ".join(pdf[0].get_text().split()) == QUESTION
    with pytest.raises(FileExistsError):
        pilot.write(path, [])


@pytest.mark.parametrize(
    "records",
    [
        [],
        [item(original_sha="b" * 64)],
        [item(original_sha="a" * 63)],
        [item("  INFORMAR EL ESTADO\n  DEL CONTRATO DE PRUEBA.  ")],
        [item("¿InFoRmAr el estádo del contrato de prueba?")],
        [item("¿...?")],
        [item(text_sha="0" * 64)],
        [item(), item("Otra solicitud.", id="QA2")],
        [item(), item(QUESTION.upper(), id="QA2", original_sha="c" * 64)],
        [item(), item("Otro asunto.", original_sha="c" * 64)],
        [item(kind="desconocido")],
        [item(criteria=[])],
        [item(criteria="  ")],
        [item(deidentified=False)],
        [item(deidentified="false")],
        [item(deidentified=1)],
        [item(date=None)],
        [item(date="2025-02-29")],
        [item(date="20250304")],
        [item(date="04/03/2025")],
        [item(id="../QA1")],
        [item(evidence=[{**SUPPORT, "reviewed": False}])],
        [item(evidence=[{**SUPPORT, "text": "Texto nuevo"}])],
        [item(evidence=[SUPPORT, SUPPORT])],
        [item(evidence=[{**SUPPORT, "text": QUESTION, "sha256": pilot.fingerprint(QUESTION)}])],
    ],
)
def test_plan_rejects_reuse_or_unsafe_sample(tmp_path, baseline, records):
    path = tmp_path / "plan.json"
    pilot.write(path, records)
    with pytest.raises(ValueError):
        pilot.load_plan(path, baseline)


@pytest.mark.parametrize("question", ["Pregunta " * 3000, "Texto con símbolo no admitido 🧭"])
def test_pdf_rejects_truncated_or_corrupted_transcript(question):
    with pytest.raises(ValueError):
        pilot.document(question)


def command(monkeypatch, baseline, out, *, live=False):
    path = baseline.parent / "plan.json"
    pilot.write(path, [item()])
    args = ["pilot", "--plan", str(path), "--baseline", str(baseline), "--output", str(out)]
    monkeypatch.setattr(sys, "argv", args + (["--live"] if live else []))


def test_validation_without_live_never_loads_configuration(tmp_path, baseline, monkeypatch):
    out = tmp_path / "out"
    command(monkeypatch, baseline, out)
    monkeypatch.setattr(Settings, "load", lambda: pytest.fail("No leer credenciales."))
    pilot.main()
    assert not out.exists()


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("low", [False, True])
def test_pilot_records_independent_schema_and_effort(tmp_path, baseline, monkeypatch, compact, low):
    out = tmp_path / "out"
    command(monkeypatch, baseline, out, live=True)
    if compact:
        sys.argv.append("--compact-assessment")
    if low:
        sys.argv.append("--low-assessment")
    base = Settings(data_dir=tmp_path / "base", api_key="fiction", retrieval_mode="unified_v2")
    monkeypatch.setattr(Settings, "load", lambda: base)
    monkeypatch.setattr(pilot, "index_signature", lambda *args: {"status": "ready"})

    def run(settings, *_):
        assert settings.compact_assessment is compact and settings.low_assessment is low
        assert not settings.adaptive_assessment and not settings.low_preanalysis
        return "ready"

    monkeypatch.setattr(pilot, "run_one", run)
    pilot.main()
    manifest = pilot.read(out / "manifest.json")
    assert manifest["compact_assessment"] is compact and manifest["low_assessment"] is low
    assert not base.compact_assessment and not base.low_assessment


@pytest.mark.parametrize("profile", ["--compact-assessment", "--low-assessment"])
@pytest.mark.parametrize("mode", ["--freeze-assessments", "--adaptive-assessment"])
def test_fixed_profile_cannot_be_adaptive_or_a_reference(
    tmp_path, baseline, monkeypatch, profile, mode,
):
    out = tmp_path / "out"
    command(monkeypatch, baseline, out)
    sys.argv.extend([mode, profile])
    with pytest.raises(SystemExit) as caught:
        pilot.main()
    assert caught.value.code == 2 and not out.exists()


@pytest.mark.parametrize("protected", ["repo", "base", "corpus"])
def test_live_refuses_output_in_protected_locations(tmp_path, baseline, monkeypatch, protected):
    out = tmp_path / protected / "out"
    command(monkeypatch, baseline, out, live=True)
    base = Settings(
        data_dir=tmp_path / "base",
        corpus_dir=tmp_path / "corpus",
        api_key="fiction",
        retrieval_mode="unified_v2",
    )
    monkeypatch.setattr(pilot, "ROOT", tmp_path / "repo")
    monkeypatch.setattr(Settings, "load", lambda: base)
    monkeypatch.setattr(pilot, "index_signature", lambda *_: pytest.fail("No abrir el corpus."))
    with pytest.raises(SystemExit) as caught:
        pilot.main()
    assert caught.value.code == 2 and not out.exists()


def test_live_seals_plan_and_refuses_changed_index(tmp_path, baseline, monkeypatch):
    out = tmp_path / "out"
    command(monkeypatch, baseline, out, live=True)
    base = Settings(data_dir=tmp_path / "base", api_key="fiction", retrieval_mode="unified_v2")
    monkeypatch.setattr(Settings, "load", lambda: base)
    stamps = iter([{"status": "ready", "total": n} for n in (7, 8)])
    monkeypatch.setattr(pilot, "index_signature", lambda *args: next(stamps))
    monkeypatch.setattr(pilot, "run_one", lambda *args: "ready")
    with pytest.raises(RuntimeError, match="generación"):
        pilot.main()
    manifest = pilot.read(out / "manifest.json")
    assert manifest["index"]["total"] == 7
    for key, path in (("baseline", baseline), ("plan", tmp_path / "plan.json")):
        assert manifest[key] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert base.api_key not in (out / "manifest.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("evidence", [[], [SUPPORT]])
def test_run_one_uses_a_disposable_inbox_without_approval_or_delivery(
    tmp_path, monkeypatch, evidence
):
    base = Settings(data_dir=tmp_path / "base", api_key="", independent_ocr_read=False)
    models = base.data_dir / "semantic/models"
    models.mkdir(parents=True)
    (models / "sample.txt").write_bytes(b"demo")
    dest = tmp_path / "QA1"
    calls = []

    def isolated_app(settings):
        assert settings.data_dir == dest / "data"
        assert settings.resolved_corpus_dir == base.resolved_corpus_dir
        assert settings.initial_review_enabled and settings.management_enabled
        app = create_unified_app(
            replace(settings, retrieval_mode="legacy_ra"),
            identifier=TwoRequestsIdentifier(),
            extractor=PDFExtractor(),
            source_extractor=PDFExtractor(),
            preanalysis_engine=FakePreanalysis(),
            intake_engine=FakeIntake(),
            source_assessor=FakeSourceAssessor(),
            draft_engine=FakeDraftEngine(),
            review_engine=FakeReviewEngine(),
            external_connectors={},
        )
        app.state.library.add(
            "ejemplo.txt",
            "El comité define requisitos de prácticas y registra decisiones en el acta.".encode(),
            title="Prácticas y acta",
            category="institutional_norm",
            origin="Prueba",
        )
        # El índice vectorial se valida aparte. El ensayo usa solo la fuente sintética.
        app.state.sources.preload = lambda: app.state.sources._preload_state.update(
            status="ready", corpus_vectors="ready"
        )
        app.state.semantic_preparation.start = lambda: None

        @app.middleware("http")
        async def check_route(request, call_next):
            if request.method != "GET":
                assert request.headers["X-Fiaga-Actor"] == "admin"
                calls.append((request.method, request.url.path))
            return await call_next(request)

        return app

    def offline(*args, **kwargs):
        pytest.fail("La prueba aislada no debe abrir conexiones.")

    monkeypatch.setattr(pilot, "create_unified_app", isolated_app)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    assert pilot.run_one(base, item(evidence=evidence), dest) in {"ready", "waiting_review"}
    prefix = "/api/cases/" + pilot.read(dest / "upload.json")["id"]
    assert calls == [
        ("POST", "/api/cases"),
        *[("POST", "/api/sources") for _ in evidence],
        ("POST", prefix + "/preanalysis/check"),
        ("POST", prefix + "/preanalysis/start"),
        ("PUT", prefix + "/initial-review/decision"),
        ("POST", prefix + "/preparation"),
    ]
    review = pilot.read(dest / "review.json")
    assert review["requests"] and all(not r["approval"] for r in review["requests"])
    assert not (base.data_dir / "expedientes.sqlite").exists()
    assert (dest / "data/semantic/models/sample.txt").read_bytes() == b"demo"
    assert not pilot.read(dest / "trace.json")["stages"].get("secop_http")
