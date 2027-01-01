"""Configuración local; lee la clave autorizada sin copiarla ni registrarla."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE_SERVICE_TIER = "fast"
DEFAULT_GENERAL_SERVICE_TIER = "default"
MAX_SOURCE_CONCURRENCY = 5


def provider_options(service_tier: str | None, effort: str | None = None) -> dict:
    """El nivel de servicio y el esfuerzo de razonamiento son independientes."""
    options = {}
    if service_tier and service_tier != "default":
        options["service_tier"] = service_tier
    if effort:
        options["reasoning"] = {"effort": effort}
    return options


@dataclass(frozen=True)
class Settings:
    data_dir: Path = ROOT / "data"
    api_key: str = field(default="", repr=False)
    model: str = "gpt-6-luna"
    port: int = 8770
    max_upload_mb: int = 20
    max_pages: int = 40
    source_concurrency: int = 5
    draft_concurrency: int = 3
    initial_review_enabled: bool = False
    management_enabled: bool = False
    initial_classification_provider: str = "openai"
    environment_label: str = "PQRS · revisión inicial y confirmación humana"
    semantic_matrix_cache_mb: int = 512
    source_service_tier: str = DEFAULT_SOURCE_SERVICE_TIER
    procedure_scope_pilot: bool = False
    independent_ocr_read: bool = True
    corpus_dir: Path | None = None
    retrieval_mode: str = "auto"
    unified_vectors: bool = True
    unified_parallel_fts: bool = field(default=True, kw_only=True)
    unified_parallel_vectors: bool = field(default=True, kw_only=True)
    unified_evidence_refinement: bool = field(default=False, kw_only=True)
    unified_ai_planner: bool = True
    unified_ai_reranker: bool = True
    ocr_vision_verify: bool = False
    ocr_vision_max_pages: int = field(default=4, kw_only=True)
    ocr_vision_expand_context: bool = field(default=False, kw_only=True)
    draft_with_advisory_checks: bool = False
    numeric_review: bool = field(default=False, kw_only=True)
    # Opt-in for isolated live_pqrs comparisons only. Never loaded from the environment.
    compact_assessment: bool = False
    low_preanalysis: bool = False
    adaptive_assessment: bool = False
    adaptive_preanalysis: bool = False
    low_assessment: bool = False
    # Opciones independientes y por nombre para preservar la firma posicional.
    fast_model: str = field(default="", kw_only=True)
    auxiliary_reasoning_effort: str | None = field(default=None, kw_only=True)
    general_service_tier: str = field(default=DEFAULT_GENERAL_SERVICE_TIER, kw_only=True)

    @property
    def resolved_fast_model(self) -> str:
        return (self.fast_model or "").strip() or self.model

    @property
    def auxiliary_profile(self) -> dict:
        """Solo existen diferencias de caché si cambia el procesamiento real."""
        if self.resolved_fast_model == self.model and not self.auxiliary_reasoning_effort:
            return {}
        return {"auxiliary_model": self.resolved_fast_model,
                "auxiliary_reasoning_effort": self.auxiliary_reasoning_effort}

    @property
    def resolved_corpus_dir(self) -> Path:
        return self.corpus_dir if self.corpus_dir is not None else self.data_dir / "corpus"

    @property
    def unified_corpus_available(self) -> bool:
        cdir = self.resolved_corpus_dir
        return (cdir / "corpus_master.sqlite").is_file() and (
            cdir / "corpus_text.sqlite"
        ).is_file()

    @property
    def effective_retrieval_mode(self) -> str:
        mode = (self.retrieval_mode or "auto").strip().lower()
        if mode == "legacy_ra":
            return "legacy_ra"
        if mode == "unified_v2":
            return "unified_v2"
        return "unified_v2" if self.unified_corpus_available else "legacy_ra"

    @classmethod
    def load(cls):
        local = dotenv_values(ROOT / ".env.local")
        key_file = Path(
            os.environ.get("PQRS_CLARO_KEY_FILE")
            or local.get("PQRS_CLARO_KEY_FILE")
            or ROOT.parent / "langgraph-pqrs" / ".env.local"
        )
        shared = dotenv_values(key_file) if key_file.is_file() else {}
        # El entorno explícito tiene prioridad sobre .env.local y claves compartidas.
        key = (
            os.environ.get("OPENAI_API_KEY")
            or local.get("OPENAI_API_KEY")
            or shared.get("OPENAI_API_KEY")
            or ""
        )
        model = (
            os.environ.get("PQRS_CLARO_MODEL")
            or local.get("PQRS_CLARO_MODEL")
            or shared.get("PQRS_MODEL_IDENTIFICATION")
            or "gpt-6-luna"
        )
        fast_model = (
            os.environ.get("PQRS_CLARO_FAST_MODEL")
            or local.get("PQRS_CLARO_FAST_MODEL")
            or ""
        ).strip()
        auxiliary_effort = (
            os.environ.get("PQRS_CLARO_AUXILIARY_REASONING_EFFORT")
            or local.get("PQRS_CLARO_AUXILIARY_REASONING_EFFORT")
            or "default"
        ).strip().lower()
        if auxiliary_effort not in {"default", "low"}:
            raise ValueError("PQRS_CLARO_AUXILIARY_REASONING_EFFORT debe ser default o low.")
        general_tier = (
            os.environ.get("PQRS_CLARO_GENERAL_SERVICE_TIER")
            or local.get("PQRS_CLARO_GENERAL_SERVICE_TIER")
            or DEFAULT_GENERAL_SERVICE_TIER
        ).strip().lower()
        if general_tier not in {"default", "fast"}:
            raise ValueError("PQRS_CLARO_GENERAL_SERVICE_TIER debe ser default o fast.")
        data = Path(
            os.environ.get("PQRS_CLARO_DATA_DIR")
            or local.get("PQRS_CLARO_DATA_DIR")
            or str(ROOT / "data")
        )
        raw_port = os.environ.get("PQRS_CLARO_PORT") or local.get("PQRS_CLARO_PORT") or 8770
        try:
            port = int(raw_port)
        except ValueError:
            raise ValueError("PQRS_CLARO_PORT debe ser un número entero.") from None
        if not 1 <= port <= 65535:
            raise ValueError("PQRS_CLARO_PORT debe estar entre 1 y 65535.")
        source_limit = (os.environ.get("PQRS_CLARO_SOURCE_CONCURRENCY")
                        or local.get("PQRS_CLARO_SOURCE_CONCURRENCY") or cls.source_concurrency)
        try:
            source_concurrency = int(source_limit)
        except ValueError:
            raise ValueError("PQRS_CLARO_SOURCE_CONCURRENCY debe ser un número entero.") from None
        if not 1 <= source_concurrency <= MAX_SOURCE_CONCURRENCY:
            raise ValueError(
                f"PQRS_CLARO_SOURCE_CONCURRENCY debe estar entre 1 y {MAX_SOURCE_CONCURRENCY}."
            )
        raw_draft = (
            os.environ.get("PQRS_CLARO_DRAFT_CONCURRENCY")
            or local.get("PQRS_CLARO_DRAFT_CONCURRENCY")
            or 3
        )
        try:
            draft_concurrency = int(raw_draft)
        except ValueError:
            raise ValueError("PQRS_CLARO_DRAFT_CONCURRENCY debe ser un número entero.") from None
        if not 1 <= draft_concurrency <= 6:
            raise ValueError("PQRS_CLARO_DRAFT_CONCURRENCY debe estar entre 1 y 6.")
        raw_cache = (
            os.environ.get("PQRS_CLARO_SEMANTIC_MATRIX_CACHE_MB")
            or local.get("PQRS_CLARO_SEMANTIC_MATRIX_CACHE_MB")
            or 512
        )
        try:
            matrix_cache_mb = int(raw_cache)
        except ValueError:
            raise ValueError(
                "PQRS_CLARO_SEMANTIC_MATRIX_CACHE_MB debe ser un número entero."
            ) from None
        if not 0 <= matrix_cache_mb <= 1024:
            raise ValueError("PQRS_CLARO_SEMANTIC_MATRIX_CACHE_MB debe estar entre 0 y 1024.")
        source_service_tier = (os.environ.get("PQRS_CLARO_SOURCE_SERVICE_TIER")
                               or local.get("PQRS_CLARO_SOURCE_SERVICE_TIER")
                               or DEFAULT_SOURCE_SERVICE_TIER).strip().lower()
        if source_service_tier not in {"fast", "default"}:
            raise ValueError("PQRS_CLARO_SOURCE_SERVICE_TIER debe ser fast o default.")
        classifier = (os.environ.get("PQRS_CLARO_CLASSIFICATION_PROVIDER")
                      or local.get("PQRS_CLARO_CLASSIFICATION_PROVIDER") or "openai").strip()
        if classifier not in {"openai", "jev"}:
            raise ValueError("PQRS_CLARO_CLASSIFICATION_PROVIDER debe ser openai o jev.")
        procedure_scope_value = (
            os.environ.get("PQRS_PROCEDURE_SCOPE_PILOT")
            or local.get("PQRS_PROCEDURE_SCOPE_PILOT") or "false"
        ).strip().lower()
        if procedure_scope_value not in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
            raise ValueError("PQRS_PROCEDURE_SCOPE_PILOT debe indicar true o false.")
        procedure_scope_pilot = procedure_scope_value in {"true", "1", "yes", "on"}
        independent = (os.environ.get("PQRS_CLARO_INDEPENDENT_OCR_READ")
                       or local.get("PQRS_CLARO_INDEPENDENT_OCR_READ") or "1").strip().lower()
        if independent not in {"0", "1", "false", "true"}:
            raise ValueError("PQRS_CLARO_INDEPENDENT_OCR_READ debe indicar 1 o 0.")
        raw_corpus = (
            os.environ.get("PQRS_CLARO_CORPUS_DIR")
            or local.get("PQRS_CLARO_CORPUS_DIR")
            or ""
        ).strip()
        corpus_dir = Path(raw_corpus) if raw_corpus else None
        retrieval_mode = (
            os.environ.get("PQRS_CLARO_RETRIEVAL_MODE")
            or local.get("PQRS_CLARO_RETRIEVAL_MODE")
            or "auto"
        ).strip().lower()
        if retrieval_mode not in {"auto", "unified_v2", "legacy_ra"}:
            raise ValueError(
                "PQRS_CLARO_RETRIEVAL_MODE debe ser auto, unified_v2 o legacy_ra."
            )

        def unified_flag(name, default="1"):
            key = f"PQRS_CLARO_UNIFIED_{name}"
            raw = (os.environ.get(key) or local.get(key) or default).strip().lower()
            if raw not in {"0", "1", "false", "true"}:
                raise ValueError(f"{key} debe indicar 1 o 0.")
            return raw in {"true", "1"}

        raw_ocr_vision = (
            os.environ.get("PQRS_CLARO_OCR_VISION_VERIFY")
            or local.get("PQRS_CLARO_OCR_VISION_VERIFY")
            or "0"
        ).strip().lower()
        if raw_ocr_vision not in {"0", "1", "false", "true"}:
            raise ValueError("PQRS_CLARO_OCR_VISION_VERIFY debe indicar 1 o 0.")
        raw_vision_pages = (
            os.environ.get("PQRS_CLARO_OCR_VISION_MAX_PAGES")
            or local.get("PQRS_CLARO_OCR_VISION_MAX_PAGES")
            or 4
        )
        try:
            ocr_vision_max_pages = int(raw_vision_pages)
        except ValueError:
            raise ValueError(
                "PQRS_CLARO_OCR_VISION_MAX_PAGES debe ser un número entero."
            ) from None
        if not 1 <= ocr_vision_max_pages <= 24:
            raise ValueError("PQRS_CLARO_OCR_VISION_MAX_PAGES debe estar entre 1 y 24.")
        raw_vision_expand = (
            os.environ.get("PQRS_CLARO_OCR_VISION_EXPAND_CONTEXT")
            or local.get("PQRS_CLARO_OCR_VISION_EXPAND_CONTEXT")
            or "0"
        ).strip().lower()
        if raw_vision_expand not in {"0", "1", "false", "true"}:
            raise ValueError("PQRS_CLARO_OCR_VISION_EXPAND_CONTEXT debe indicar 1 o 0.")
        numeric_review = (
            os.environ.get("PQRS_CLARO_NUMERIC_REVIEW")
            or local.get("PQRS_CLARO_NUMERIC_REVIEW")
            or "0"
        ).strip().lower()
        if numeric_review not in {"0", "1", "false", "true"}:
            raise ValueError("PQRS_CLARO_NUMERIC_REVIEW debe indicar 1 o 0.")
        raw_advisory_draft = (
            os.environ.get("PQRS_CLARO_DRAFT_WITH_ADVISORY_CHECKS")
            or local.get("PQRS_CLARO_DRAFT_WITH_ADVISORY_CHECKS")
            or "0"
        ).strip().lower()
        if raw_advisory_draft not in {"0", "1", "false", "true"}:
            raise ValueError("PQRS_CLARO_DRAFT_WITH_ADVISORY_CHECKS debe indicar 1 o 0.")
        return cls(data_dir=data, api_key=key, model=model, fast_model=fast_model, port=port,
                   general_service_tier=general_tier,
                   auxiliary_reasoning_effort="low" if auxiliary_effort == "low" else None,
                   source_concurrency=source_concurrency, draft_concurrency=draft_concurrency,
                   initial_classification_provider=classifier,
                   semantic_matrix_cache_mb=matrix_cache_mb,
                   source_service_tier=source_service_tier,
                   procedure_scope_pilot=procedure_scope_pilot,
                   independent_ocr_read=independent in {"true", "1"},
                   corpus_dir=corpus_dir,
                   retrieval_mode=retrieval_mode,
                   unified_vectors=unified_flag("VECTORS"),
                   unified_parallel_fts=unified_flag("PARALLEL_FTS"),
                   unified_parallel_vectors=unified_flag("PARALLEL_VECTORS"),
                   unified_evidence_refinement=unified_flag("EVIDENCE_REFINEMENT", "0"),
                   unified_ai_planner=unified_flag("AI_PLANNER"),
                   unified_ai_reranker=unified_flag("AI_RERANKER"),
                   ocr_vision_verify=raw_ocr_vision in {"true", "1"},
                   ocr_vision_max_pages=ocr_vision_max_pages,
                   ocr_vision_expand_context=raw_vision_expand in {"true", "1"},
                   numeric_review=numeric_review in {"true", "1"},
                   draft_with_advisory_checks=raw_advisory_draft in {"true", "1"})
