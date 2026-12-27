"""Pruebas de aceleración segura de llamadas OpenAI y paralelismo de ingreso."""

from __future__ import annotations

import threading
from dataclasses import replace
from types import SimpleNamespace

import pymupdf
import pytest
from fastapi.testclient import TestClient
from test_draft_service_api import FakeDraftEngine
from test_preanalysis import CountingExtractor
from test_source_service_api import FakeSourceAssessor, upload_source
from test_unified_retriever import _build_full_synthetic_corpus

from pqrs_claro import config
from pqrs_claro.app import create_app
from pqrs_claro.draft_engine import OpenAIDraftEngine
from pqrs_claro.identification import OpenAIIdentifier, _IdentificationSelection
from pqrs_claro.intake_service import IntakeService
from pqrs_claro.models import DomainError, Identification, Page, Request, SourceRef
from pqrs_claro.ocr_vision_verifier import OcrVisionVerifier, _VisionOcrVerdict
from pqrs_claro.performance_metrics import read_metrics, track_case
from pqrs_claro.petition_classification import (
    CLASSIFICATION_SCOPE,
    Classification,
    OpenAIPetitionClassifier,
)
from pqrs_claro.pool_drafts import PoolDrafts
from pqrs_claro.pool_integration import IntegratedAnswer, OpenAIPoolIntegration
from pqrs_claro.preanalysis_engine import (
    DocumentReview,
    OpenAIPreanalysisEngine,
    PreanalysisAssessment,
)
from pqrs_claro.retrieval_query import build_deterministic_plan
from pqrs_claro.review_engine import OpenAIReviewEngine
from pqrs_claro.secop_classifier import ReviewBatch, model_batch
from pqrs_claro.source_service import SourceService, _matches_reader
from pqrs_claro.unified_retriever import (
    OpenAIQueryPlanner,
    OpenAIReranker,
    UnifiedRetriever,
    _AIQueryPlanSchema,
    _AIRerankPick,
    _AIRerankSchema,
    _should_skip_ai_planner,
)


def test_fast_model_defaults_to_main_model_and_reads_env(tmp_path, monkeypatch):
    local_env = tmp_path / ".env.local"
    read_env = config.dotenv_values
    monkeypatch.setattr(
        config,
        "dotenv_values",
        lambda path: read_env(local_env if path == config.ROOT / ".env.local" else path),
    )
    monkeypatch.setenv("PQRS_CLARO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PQRS_CLARO_KEY_FILE", str(tmp_path / "unused"))
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("PQRS_CLARO_MODEL", raising=False)
    monkeypatch.delenv("PQRS_CLARO_FAST_MODEL", raising=False)
    monkeypatch.delenv("PQRS_CLARO_GENERAL_SERVICE_TIER", raising=False)
    monkeypatch.delenv("PQRS_CLARO_AUXILIARY_REASONING_EFFORT", raising=False)

    s = config.Settings.load()
    assert s.resolved_fast_model == s.model
    assert config.Settings(tmp_path, "fake", "model", 8874).port == 8874
    assert s.auxiliary_profile == {}
    assert s.general_service_tier == "default"

    local_env.write_text("PQRS_CLARO_FAST_MODEL=gpt-fast-local\n", encoding="utf-8")
    assert config.Settings.load().resolved_fast_model == "gpt-fast-local"

    monkeypatch.setenv("PQRS_CLARO_FAST_MODEL", "gpt-fast-env")
    assert config.Settings.load().resolved_fast_model == "gpt-fast-env"

    monkeypatch.setenv("PQRS_CLARO_SOURCE_SERVICE_TIER", "default")
    assert config.Settings.load().auxiliary_reasoning_effort is None
    monkeypatch.setenv("PQRS_CLARO_GENERAL_SERVICE_TIER", "fast")
    monkeypatch.setenv("PQRS_CLARO_AUXILIARY_REASONING_EFFORT", "low")
    trial = config.Settings.load()
    assert trial.auxiliary_reasoning_effort == "low"
    assert trial.source_service_tier == "default" and trial.general_service_tier == "fast"
    for name in ("PQRS_CLARO_GENERAL_SERVICE_TIER", "PQRS_CLARO_AUXILIARY_REASONING_EFFORT"):
        with monkeypatch.context() as m:
            m.setenv(name, "unknown")
            with pytest.raises(ValueError, match=name):
                config.Settings.load()


def test_auxiliary_profile_isolates_cache_without_invalidating_default_history(tmp_path):
    original = config.Settings(data_dir=tmp_path, api_key="fake", model="principal",
                               retrieval_mode="unified_v2", unified_vectors=False)
    corpus = SimpleNamespace(is_ready=lambda: True, fingerprint=lambda: "corpus")
    sources = SourceService.__new__(SourceService)
    sources.library = SimpleNamespace(corpus=corpus)
    sources.assessor = sources.ocr_verifier = None
    intake = IntakeService.__new__(IntakeService)
    intake.cases = SimpleNamespace(get=lambda _: {"sha256": "document"})
    intake.preanalysis = lambda _: {}

    def signatures(settings):
        sources.settings = intake.settings = settings
        return (
            sources.reader_policy(), sources.retrieval_signature(),
            intake.fingerprint("case", scope=CLASSIFICATION_SCOPE),
        )

    baseline = signatures(original)
    saved = {"status": "ready", "reader_policy": dict(baseline[0], reader_version=27)}
    assert _matches_reader(saved, baseline[0], viewing_saved=True)
    assert not _matches_reader(saved, baseline[0])
    assert signatures(replace(original, fast_model=original.model)) == baseline
    for alternative in (replace(original, fast_model="otro"),
                        replace(original, auxiliary_reasoning_effort="low")):
        trial = signatures(alternative)
        assert all(old != new for old, new in zip(baseline, trial, strict=True))
        assert not _matches_reader(saved, trial[0], viewing_saved=True)
        assert signatures(replace(alternative, initial_classification_provider="jev"))[2] == (
            signatures(replace(original, initial_classification_provider="jev"))[2]
        )


@pytest.mark.parametrize(
    ("query", "expected_reason"),
    [
        ("Informar el valor del convenio CO1.PCCNTR.5502417", "exact_identifier"),
        ("Estado del proyecto ASCON23-652 y modificatorio", "exact_identifier"),
        ("Liquidación del expediente BUPPE2023-60331", "exact_identifier"),
        ("Copia del pedido SAP 4500134128", "exact_identifier"),
        ("Pago al proveedor por 4500000000 pesos", None),
        ("Pago en SAP 4500000000 COP", None),
        ("¿Se cumplió el plazo del contrato 2024 o del contrato 2025?", None),
        ("Cruzar el pedido 4500134128 en ASCON25-734", None),
        ("Comparar CO1.PCCNTR.5502417 con CO1.PCCNTR.5502418", None),
        ("Ver artículo 2 del Acuerdo Superior 10", None),
        ("Artículo 1 del Acuerdo Superior 10 de 1994 y el proyecto ASCON25-734", None),
        ("Artículos 2 y 3 de la Resolución Rectoral 51525 de 2024", "explicit_norm_article"),
        ("Artículo 1 del Acuerdo Superior 10 de 1994", "explicit_norm_article"),
        ("Descuentos en Educación Continua para instituciones y agremiaciones", None),
        ("¿Hasta cuándo se extendió el término del proyecto?", None),
    ],
)
def test_should_skip_ai_planner_only_with_unambiguous_anchors(query, expected_reason):
    plan = build_deterministic_plan(query)
    assert _should_skip_ai_planner(query, plan) == expected_reason


def test_unified_retriever_skips_ai_planner_on_exact_anchors_and_uses_it_on_open_queries(tmp_path):
    corpus_dir = _build_full_synthetic_corpus(tmp_path)
    calls = []

    class CountingPlanner:
        def close(self) -> None:
            pass

        def plan(self, query_text, base_plan):
            calls.append(query_text)
            return base_plan

    with UnifiedRetriever(corpus_dir, planner=CountingPlanner()) as retriever:
        exact = retriever.retrieve(
            "Valor y prórroga del pedido 4500134128",
            limit=6,
            use_ai_planner=True,
            use_ai_reranker=False,
        )
        assert exact.diagnostics["planner_skipped_reason"] == "exact_identifier"
        assert exact.diagnostics["planner_used"] == "deterministic"
        assert calls == []

        norm = retriever.retrieve(
            "¿Qué establece el Artículo 2 del Acuerdo Superior 10 de 1994?",
            limit=6,
            use_ai_planner=True,
            use_ai_reranker=False,
        )
        assert norm.diagnostics["planner_skipped_reason"] == "explicit_norm_article"
        assert calls == []

        open_res = retriever.retrieve(
            "¿Cuál es la regla para ampliar plazos contractuales?",
            limit=6,
            use_ai_planner=True,
            use_ai_reranker=False,
        )
        assert "planner_skipped_reason" not in open_res.diagnostics
        assert len(calls) == 1


@pytest.mark.parametrize("options", [{}, {"service_tier": "fast", "reasoning_effort": "low"}])
def test_planner_and_reranker_respect_explicit_options_and_metrics(tmp_path, monkeypatch, options):
    seen = []

    def fake_parse(**kwargs):
        seen.append(kwargs)
        if kwargs["text_format"] is _AIQueryPlanSchema:
            parsed = _AIQueryPlanSchema(
                lanes=["documental"], search_queries=["prorroga plazo"],
                tabular_queries=[], normative_queries=[], extra_identifiers=[],
            )
        else:
            parsed = _AIRerankSchema(selected=[_AIRerankPick(chunk_id="c1", reason="ok")])
        return SimpleNamespace(
            status="completed",
            model=kwargs["model"],
            service_tier=kwargs.get("service_tier"),
            usage={
                "input_tokens": 50,
                "output_tokens": 12,
                "output_tokens_details": {"reasoning_tokens": 4},
            },
            output_parsed=parsed,
        )

    sdk = SimpleNamespace(responses=SimpleNamespace(parse=fake_parse), close=lambda: None)
    monkeypatch.setattr("pqrs_claro.unified_retriever.OpenAI", lambda **_: sdk)
    monkeypatch.setattr("pqrs_claro.unified_retriever.metrics_http_client", lambda **_: None)

    planner = OpenAIQueryPlanner("test-key", "fast-model", **options)
    reranker = OpenAIReranker("test-key", "fast-model", **options)

    class Runner:
        def __init__(self, data_dir):
            self.settings = SimpleNamespace(data_dir=data_dir)

        @track_case("sources", "case_id")
        def run(self, case_id):
            base = build_deterministic_plan("descuentos educacion continua")
            planner.plan("descuentos educacion continua", base)
            reranker.rerank(
                "descuentos educacion continua",
                [
                    {"chunk_id": "c1", "title": "A", "quote": "Uno", "page": 1},
                    {"chunk_id": "c2", "title": "B", "quote": "Dos", "page": 1},
                ],
                limit=2,
            )

    (tmp_path / "files" / "case-metrics").mkdir(parents=True)
    Runner(tmp_path).run("case-metrics")
    planner.close()
    reranker.close()

    assert len(seen) == 2
    assert all(call["model"] == "fast-model" for call in seen)
    assert all(call.get("service_tier") == options.get("service_tier") for call in seen)
    assert all(call.get("reasoning") == ({"effort": "low"} if options else None) for call in seen)

    events = read_metrics(tmp_path, "case-metrics")["events"]
    ops = {e["operation"]: e for e in events}
    assert ops["retrieval.plan"]["kind"] == "provider"
    effort = ops["retrieval.plan"].get("requested_reasoning_effort")
    assert effort == options.get("reasoning_effort")
    assert ops["retrieval.rerank"]["kind"] == "provider"
    assert ops["retrieval.rerank"].get("requested_service_tier") == options.get("service_tier")


@pytest.mark.parametrize("effort", [None, "low"])
def test_selecting_model_does_not_lower_auxiliary_reasoning(tmp_path, monkeypatch, effort):
    seen = []

    def fake_parse(**kwargs):
        seen.append(kwargs)
        fmt = kwargs["text_format"]
        if fmt is Classification:
            parsed = Classification(
                requests=[{"request_id": "P1", "petition_type": "information"}]
            )
        elif fmt is _VisionOcrVerdict:
            parsed = _VisionOcrVerdict(
                verdict="verified", confidence=0.95, discrepancy_summary="",
            )
        elif fmt is ReviewBatch:
            parsed = ReviewBatch(fichas=[])
        else:
            raise AssertionError(f"Unexpected schema: {fmt}")
        return SimpleNamespace(status="completed", output_parsed=parsed)

    sdk = SimpleNamespace(
        responses=SimpleNamespace(parse=fake_parse),
        with_options=lambda **_: SimpleNamespace(responses=SimpleNamespace(parse=fake_parse)),
        close=lambda: None,
    )
    monkeypatch.setattr("pqrs_claro.petition_classification.OpenAI", lambda **_: sdk)
    monkeypatch.setattr("pqrs_claro.petition_classification.metrics_http_client", lambda **_: None)

    settings = config.Settings(
        data_dir=tmp_path, api_key="test", model="main-model",
        fast_model="fast-model", auxiliary_reasoning_effort=effort,
    )
    clf = OpenAIPetitionClassifier(settings)
    clf.classify({
        "pages": [{"number": 1, "method": "native", "needs_review": False, "text": "Hola"}],
        "identification": {"requests": [{
            "id": "P1", "title": "T", "description": "D",
            "source_refs": [{"page": 1, "line_start": 1, "line_end": 1}],
        }]},
    })

    verifier = OcrVisionVerifier(
        "test", settings.resolved_fast_model, tmp_path, None,
        client=sdk, reasoning_effort=effort,
    )
    try:
        verifier._verify_part("Doc", 1, "Texto", "AA==")
    finally:
        verifier.close()

    assessor = SimpleNamespace(
        model="main-model", fast_model="fast-model", service_tier="fast", client=sdk,
        auxiliary_reasoning_effort=effort,
    )
    model_batch(assessor, {"fichas": []})

    assert len(seen) == 3
    assert "service_tier" not in seen[0] and "service_tier" not in seen[1]
    assert seen[2]["service_tier"] == "fast"  # La clasificación SECOP conserva el nivel previo.
    for call in seen:
        assert call["model"] == "fast-model"
        assert call.get("reasoning") == ({"effort": "low"} if effort else None)


def test_judgment_engines_use_fast_tier_without_downgrading_reasoning(tmp_path, monkeypatch):
    seen = []

    def fake_parse(**kwargs):
        seen.append(kwargs)
        fmt = kwargs["text_format"]
        if fmt is DocumentReview:
            parsed = DocumentReview(
                requester=dict(state="attention", name=None, contact=None, summary="S", refs=[]),
                respect=dict(readable=True, summary="R", passages=[]),
                integrity=dict(state="pass", summary="I", refs=[]),
            )
        elif fmt is _IdentificationSelection:
            parsed = _IdentificationSelection(
                subject="Asunto",
                requester=None,
                document_date=None,
                requests=[{
                    "label": "1",
                    "title": "Petición",
                    "description": "Texto",
                    "parent_index": None,
                    "source_refs": [{"page": 1, "line_start": 1, "line_end": 1}],
                }],
                warnings=[],
            )
        elif fmt is IntegratedAnswer:
            parsed = IntegratedAnswer(answer="Respuesta", gaps=[], citations=[])
        else:
            parsed = fmt(objective="Obj", points=[])
        return SimpleNamespace(status="completed", output_parsed=parsed)

    sdk = SimpleNamespace(responses=SimpleNamespace(parse=fake_parse), close=lambda: None)
    for mod in (
        "pqrs_claro.preanalysis_engine",
        "pqrs_claro.identification",
        "pqrs_claro.draft_engine",
        "pqrs_claro.review_engine",
        "pqrs_claro.pool_integration",
    ):
        monkeypatch.setattr(f"{mod}.OpenAI", lambda **_: sdk)
        monkeypatch.setattr(f"{mod}.metrics_http_client", lambda **_: None)

    settings = config.Settings(
        data_dir=tmp_path, api_key="test", model="main-model",
        fast_model="fast-model", general_service_tier="fast", auxiliary_reasoning_effort="low",
    )
    page = Page(number=1, method="native", needs_review=False, text="Solicito información.")

    OpenAIPreanalysisEngine(settings).assess([page])
    OpenAIIdentifier("test", "main-model", service_tier="fast").identify([page])
    OpenAIPoolIntegration("test", "main-model", service_tier="fast").integrate({}, [])
    draft_engine = OpenAIDraftEngine("test", "main-model", service_tier="fast")
    draft_engine._call("instr", {"k": "v"}, IntegratedAnswer)
    review_engine = OpenAIReviewEngine("test", "main-model", service_tier="fast")
    assert review_engine.service_tier == "fast"

    assert len(seen) == 4
    for call in seen:
        assert call["model"] == "main-model"
        assert call["service_tier"] == "fast"
        assert "reasoning" not in call

    # Respetar service_tier="default" omitiendo el parámetro.
    seen.clear()
    default_settings = config.Settings(
        data_dir=tmp_path, api_key="test", model="main-model",
    )
    OpenAIPreanalysisEngine(default_settings).assess([page])
    OpenAIIdentifier("test", "main-model").identify([page])
    assert len(seen) == 2
    assert all("service_tier" not in call for call in seen)


def test_pool_read_runs_preanalysis_and_identification_concurrently(tmp_path):
    barrier = threading.Barrier(2, timeout=4.0)
    pre_calls = 0
    id_calls = 0

    class BarrierPreanalysis:
        def assess(self, pages):
            nonlocal pre_calls
            pre_calls += 1
            if pre_calls == 1:
                barrier.wait()
            return PreanalysisAssessment(
                requester={
                    "state": "attention",
                    "summary": "Sin remitente.",
                    "refs": [],
                    "name": None,
                    "contact": None,
                },
                respect={"state": "pass", "summary": "Respetuoso.", "refs": []},
                integrity={"state": "pass", "summary": "Legible.", "refs": []},
            )

    class BarrierIdentifier:
        def identify(self, pages):
            nonlocal id_calls
            id_calls += 1
            if id_calls == 1:
                barrier.wait()
            return Identification(
                subject="Solicitud paralela",
                requests=[Request(
                    id="P1",
                    label="1",
                    title="Requisitos",
                    description="Informar los requisitos de practicas.",
                    source_refs=[SourceRef(
                        page=1, line_start=1, line_end=1,
                        quote=pages[0].text.splitlines()[0],
                    )],
                )],
            )

    settings = config.Settings(data_dir=tmp_path / "data")
    app = create_app(
        settings,
        extractor=CountingExtractor(),
        identifier=BarrierIdentifier(),
        source_assessor=FakeSourceAssessor(),
        draft_engine=FakeDraftEngine(pending=True),
    )
    with TestClient(app) as client:
        with pymupdf.open() as doc:
            doc.new_page().insert_text((40, 80), "Informar los requisitos de practicas.")
            case = app.state.store.create("paralela.pdf", doc.tobytes())
        assert upload_source(client).status_code == 201
        engine = PoolDrafts(
            settings, app.state.store, app.state.service, app.state.sources,
            app.state.drafts, preanalysis_engine=BarrierPreanalysis(),
        )
        first = engine.initial(case["id"])
        assert pre_calls == 1 and id_calls == 1
        assert first["checks"]["integrity"]["state"] == "pass"
        assert first["requests"][0]["id"] == "P1"

        # Segunda ejecución reutiliza ambos checkpoints sin repetir llamadas.
        second = engine.initial(case["id"])
        assert second == first
        assert pre_calls == 1 and id_calls == 1


def test_pool_read_preserves_identification_when_parallel_checks_fail(tmp_path):
    class FailingPreanalysis:
        def assess(self, pages):
            raise DomainError("Fallo simulado de preanálisis.")

    class SimpleIdentifier:
        def identify(self, pages):
            return Identification(
                subject="Solicitud con fallback",
                requests=[Request(
                    id="P1",
                    label="1",
                    title="Consulta",
                    description="Informar requisitos.",
                    source_refs=[SourceRef(
                        page=1, line_start=1, line_end=1,
                        quote=pages[0].text.splitlines()[0],
                    )],
                )],
            )

    settings = config.Settings(data_dir=tmp_path / "data")
    app = create_app(
        settings,
        extractor=CountingExtractor(),
        identifier=SimpleIdentifier(),
        source_assessor=FakeSourceAssessor(),
        draft_engine=FakeDraftEngine(pending=True),
    )
    with TestClient(app) as client:
        with pymupdf.open() as doc:
            doc.new_page().insert_text((40, 80), "Informar requisitos.")
            case = app.state.store.create("fallback.pdf", doc.tobytes())
        assert upload_source(client).status_code == 201
        engine = PoolDrafts(
            settings, app.state.store, app.state.service, app.state.sources,
            app.state.drafts, preanalysis_engine=FailingPreanalysis(),
        )
        result = engine.initial(case["id"])
        assert result["requests"][0]["id"] == "P1"
        assert all(v["state"] == "unverified" for v in result["checks"].values())
