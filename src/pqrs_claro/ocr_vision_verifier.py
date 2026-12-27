"""Verificación automática de pasajes OCR mediante OpenAI Vision con caché por SHA-256.

Coteja visualmente la transcripción OCR de una página escaneada frente a la imagen
renderizada del PDF original verificado por SHA-256. Solo levanta ``needs_review``
cuando Vision confirma con alta confianza que no hay errores sustantivos en cifras,
artículos, fechas ni condiciones; si detecta discrepancias o baja legibilidad,
conserva ``needs_review=True`` y adjunta el hallazgo para revisión humana.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import pymupdf
from openai import OpenAI, OpenAIError
from pydantic import Field

from .config import DEFAULT_GENERAL_SERVICE_TIER, provider_options
from .models import StrictModel
from .performance_metrics import metrics_http_client, provider_call

logger = logging.getLogger(__name__)

_PROMPT_VERSION = "ocr_vision_v3"
MAX_VISION_CHARS = 4000
_VISION_CAPACITY = threading.BoundedSemaphore(3)

_VISION_INSTRUCTIONS = (
    "Eres un verificador jurídico-documental de OCR para la Facultad de Ingeniería (UdeA). "
    "Recibirás la imagen de UNA página escaneada de un documento oficial y la transcripción OCR "
    "de un FRAGMENTO o artículo específico de esa página (no necesariamente toda la página). "
    "Compara únicamente el fragmento transcrito contra su texto visible en la imagen.\n"
    "Reglas estrictas:\n"
    "- NO reportes como error que falten encabezados, pies de página ni otros artículos que estén "
    "fuera del fragmento transcrito.\n"
    "- Responde status='verified' (con mismatches=[]) si el fragmento en la imagen es claramente "
    "legible y la transcripción reproduce fielmente números, porcentajes, códigos, fechas, "
    "nombres, números de artículos y obligaciones sustantivas. Erratas menores de puntuación, "
    "tildes, saltos de línea o letras aisladas que no alteran cifras ni el sentido jurídico "
    "NO impiden status='verified'.\n"
    "- Responde status='minor_typos' SOLO si hay erratas que podrían generar ambigüedad en un "
    "término clave o cifra y descríbelas en mismatches.\n"
    "- Responde status='unreadable_or_mismatch' si el fragmento en la imagen es borroso/ilegible "
    "o hay una discrepancia sustantiva en cifras, fechas, porcentajes, nombres o reglas.\n"
    "- Nunca inventes texto que no sea visible en la imagen."
)


class _VisionOcrVerdict(StrictModel):
    status: Literal["verified", "minor_typos", "unreadable_or_mismatch"]
    confidence: float = Field(ge=0.0, le=1.0)
    mismatches: list[str] = Field(default_factory=list, max_length=12)
    summary: str = Field(min_length=1, max_length=600)


def _quote_hash(text: str) -> str:
    return hashlib.sha256(" ".join((text or "").split()).encode("utf-8")).hexdigest()


def _cache_key(source_sha256: str, page: int, quote: str, model: str,
               reasoning_effort: str | None = None) -> str:
    # Los registros anteriores no identificaban el esfuerzo con el que fueron revisados.
    payload = json.dumps([
        source_sha256, page, _quote_hash(quote), model, _PROMPT_VERSION, reasoning_effort
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _read_original_bytes(raw: Any) -> bytes | None:
    if isinstance(raw, tuple) and raw:
        raw = raw[0]
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw)
    if isinstance(raw, (str, Path)):
        path = str(Path(raw).resolve())
        if os.name == "nt" and len(path) >= 248 and not path.startswith("\\\\?\\"):
            path = "\\\\?\\" + path
        with open(path, "rb") as fh:
            return fh.read()
    return None


def _render_pdf_page_png_b64(pdf_bytes: bytes, page_number: int, dpi: int = 150) -> str | None:
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            if not 1 <= page_number <= len(doc):
                return None
            page = doc[page_number - 1]
            pix = page.get_pixmap(dpi=dpi)
            return base64.b64encode(pix.tobytes("png")).decode("ascii")
    except Exception:
        logger.warning(
            "No se pudo renderizar la página %s del PDF para cotejo Vision.", page_number
        )
        return None


class OcrVisionVerifier:
    """Coteja pasajes OCR ``needs_review`` con OpenAI Vision y caché persistente en SQLite."""

    def __init__(
        self,
        api_key: str,
        model: str,
        data_dir: Path,
        library: Any,
        *,
        max_pages_per_request: int = 4,
        min_confidence: float = 0.85,
        timeout: float = 35.0,
        client: Any = None,
        service_tier: str = DEFAULT_GENERAL_SERVICE_TIER,
        reasoning_effort: str | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.library = library
        self.max_pages_per_request = max(1, int(max_pages_per_request))
        self.min_confidence = float(min_confidence)
        self.timeout = float(timeout)
        self.service_tier = service_tier
        self.reasoning_effort = reasoning_effort
        self._client = client
        self._owns_client = client is None
        self._http_client = None
        self.db_path = Path(data_dir) / "ocr_vision_cache.sqlite"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        # El semáforo también limita peticiones de expedientes concurrentes.
        # Solo las llamadas de red salen del hilo que abrió el PDF.
        self._vision_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="fiaga-vision")
        self._init_db()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ocr_vision_cache (
                    cache_key TEXT PRIMARY KEY,
                    source_sha256 TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    model TEXT NOT NULL,
                    verdict_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _get_client(self) -> Any:
        with self.lock:
            if self._client is None:
                self._http_client = metrics_http_client(timeout=self.timeout)
                self._client = OpenAI(
                    api_key=self.api_key,
                    timeout=self.timeout,
                    max_retries=1,
                    http_client=self._http_client,
                )
            return self._client

    def close(self) -> None:
        self._vision_pool.shutdown(wait=True)
        with self.lock:
            if self._owns_client and self._client is not None:
                close_fn = getattr(self._client, "close", None)
                if callable(close_fn):
                    close_fn()
                self._client = None
            if self._http_client is not None:
                self._http_client.close()
                self._http_client = None

    def _get_cached(self, key: str) -> dict[str, Any] | None:
        with self.lock, self._connect() as conn:
            row = conn.execute(
                "SELECT verdict_json FROM ocr_vision_cache WHERE cache_key = ?", (key,)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def _save_cached(
        self, key: str, source_sha256: str, page_number: int, verdict: dict[str, Any]
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO ocr_vision_cache("
                "cache_key, source_sha256, page_number, model, verdict_json, created_at"
                ") VALUES (?, ?, ?, ?, ?, ?)",
                (key, source_sha256, page_number, self.model, json.dumps(verdict), now_iso),
            )

    @staticmethod
    def _split_quote_parts(quote: str, max_chars: int = MAX_VISION_CHARS) -> list[str]:
        """Divide una cita larga en partes completas sin omitir ningún sufijo."""
        if len(quote) <= max_chars:
            return [quote]
        parts: list[str] = []
        remaining = quote
        while remaining:
            if len(remaining) <= max_chars:
                parts.append(remaining)
                break
            cut = remaining.rfind("\n", 0, max_chars)
            if cut < max_chars // 2:
                cut = max_chars
            else:
                cut += 1
            parts.append(remaining[:cut])
            remaining = remaining[cut:]
        return parts

    def _verify_part(
        self,
        title: str,
        page_number: int,
        part_text: str,
        image_b64: str,
        *,
        part_index: int = 1,
        total_parts: int = 1,
    ) -> dict[str, Any] | None:
        client = self._get_client()
        part_label = f" (parte {part_index} de {total_parts})" if total_parts > 1 else ""
        user_content: list[dict[str, Any]] = [
            {
                "type": "input_text",
                "text": (
                    f"Documento: {title}\n"
                    f"Página: {page_number}{part_label}\n\n"
                    f"Transcripción OCR a verificar:\n{part_text}"
                ),
            },
            {
                "type": "input_image",
                "image_url": f"data:image/png;base64,{image_b64}",
            },
        ]
        api_options = provider_options(
            getattr(self, "service_tier", DEFAULT_GENERAL_SERVICE_TIER),
            getattr(self, "reasoning_effort", None),
        )
        try:
            with _VISION_CAPACITY:
                response = provider_call(
                    "sources.ocr_vision",
                    client.responses.parse,
                    model=self.model,
                    **api_options,
                    store=False,
                    instructions=_VISION_INSTRUCTIONS,
                    input=[{"role": "user", "content": user_content}],
                    text_format=_VisionOcrVerdict,
                )
            parsed: _VisionOcrVerdict | None = response.output_parsed
            if parsed is None:
                return None
            return parsed.model_dump()
        except (OpenAIError, Exception) as exc:
            logger.warning("Cotejo OCR con Vision omitido (%s).", type(exc).__name__)
            return None

    def _verify_one(
        self,
        title: str,
        page_number: int,
        quote: str,
        image_b64: str,
    ) -> dict[str, Any] | None:
        parts = self._split_quote_parts(quote)
        total = len(parts)
        part_verdicts: list[dict[str, Any]] = []
        for idx, part in enumerate(parts, 1):
            verdict = self._verify_part(
                title,
                page_number,
                part,
                image_b64,
                part_index=idx,
                total_parts=total,
            )
            if verdict is None:
                return None
            part_verdicts.append(verdict)
            if (
                verdict.get("status") != "verified"
                or verdict.get("mismatches")
                or float(verdict.get("confidence", 0.0)) < self.min_confidence
            ):
                break

        all_examined = len(part_verdicts) == total
        all_verified = all_examined and all(
            v.get("status") == "verified"
            and not v.get("mismatches")
            and float(v.get("confidence", 0.0)) >= self.min_confidence
            for v in part_verdicts
        )
        mismatches = [m for v in part_verdicts for m in (v.get("mismatches") or [])]
        if all_verified:
            status = "verified"
        elif any(v.get("status") == "unreadable_or_mismatch" for v in part_verdicts):
            status = "unreadable_or_mismatch"
        else:
            status = "minor_typos"
        return {
            "status": status,
            "confidence": min(float(v.get("confidence", 0.0)) for v in part_verdicts),
            "mismatches": mismatches,
            "summary": " ".join(
                str(v.get("summary") or "").strip() for v in part_verdicts if v.get("summary")
            ).strip(),
            "parts_verified": len(part_verdicts),
            "parts_total": total,
        }

    def verify_candidates(
        self,
        case_id: str,
        candidates: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Verifica pasajes OCR ``needs_review`` en PDF y devuelve copias actualizadas."""
        if not candidates or (not self.api_key and self._client is None):
            return candidates

        # Selecciona hasta max_pages_per_request páginas únicas (source_id, page) en orden de rango.
        pages_to_check: list[tuple[str, int]] = []
        seen_pages: set[tuple[str, int]] = set()
        for cand in candidates:
            if not cand.get("needs_review"):
                continue
            if cand.get("location_kind", "page") != "page":
                continue
            sid = cand.get("source_id")
            page_no = int(cand.get("page") or 0)
            if not sid or page_no < 1 or not cand.get("quote"):
                continue
            pair = (sid, page_no)
            if pair not in seen_pages:
                seen_pages.add(pair)
                pages_to_check.append(pair)
                if len(pages_to_check) >= self.max_pages_per_request:
                    break

        if not pages_to_check:
            return candidates

        target_set = set(pages_to_check)
        rendered_pages: dict[tuple[str, int], str | None] = {}
        verdicts: dict[str, dict[str, Any]] = {}
        pending = {}

        for cand in candidates:
            if not cand.get("needs_review"):
                continue
            sid = cand.get("source_id")
            page_no = int(cand.get("page") or 0)
            pair = (sid, page_no)
            if pair not in target_set:
                continue
            sha = str(cand.get("sha256") or sid)
            quote = str(cand.get("quote") or "")
            key = _cache_key(sha, page_no, quote, self.model, self.reasoning_effort)
            if key in verdicts or key in pending:
                continue
            cached = self._get_cached(key)
            if cached is not None:
                verdicts[key] = cached
                continue
            if pair not in rendered_pages:
                try:
                    raw = self.library.original(sid, case_id)
                    raw_bytes = _read_original_bytes(raw)
                except Exception as exc:
                    logger.warning("No se pudo abrir original %s para cotejo Vision: %s", sid, exc)
                    rendered_pages[pair] = None
                else:
                    rendered_pages[pair] = (
                        _render_pdf_page_png_b64(raw_bytes, page_no) if raw_bytes else None
                    )
            image_b64 = rendered_pages.get(pair)
            if not image_b64:
                continue
            title = str(cand.get("title") or cand.get("filename") or sid)
            pending[key] = (
                sha,
                page_no,
                self._vision_pool.submit(
                    copy_context().run, self._verify_one, title, page_no, quote, image_b64
                ),
            )

        for key, (sha, page_no, task) in pending.items():
            try:
                verdict = task.result()
            except Exception as exc:
                logger.warning("No se completó el cotejo de página (%s).", type(exc).__name__)
                continue
            if verdict is not None:
                self._save_cached(key, sha, page_no, verdict)
                verdicts[key] = verdict

        if not verdicts:
            return candidates

        updated: list[dict[str, Any]] = []
        for cand in candidates:
            if not cand.get("needs_review"):
                updated.append(cand)
                continue
            sid = cand.get("source_id")
            page_no = int(cand.get("page") or 0)
            sha = str(cand.get("sha256") or sid)
            key = _cache_key(
                sha, page_no, str(cand.get("quote") or ""), self.model, self.reasoning_effort
            )
            verdict = verdicts.get(key)
            if verdict is None:
                updated.append(cand)
                continue
            passed = (
                verdict.get("status") == "verified"
                and float(verdict.get("confidence", 0.0)) >= self.min_confidence
                and not verdict.get("mismatches")
            )
            audit = {
                "method": "openai_vision",
                "model": self.model,
                "reasoning_effort": self.reasoning_effort,
                "status": verdict["status"],
                "confidence": verdict["confidence"],
                "mismatches": verdict.get("mismatches", []),
                "summary": verdict.get("summary", ""),
                "verified": passed,
            }
            if passed:
                updated.append(
                    {
                        **cand,
                        "needs_review": False,
                        "ocr_vision_verified": True,
                        "ocr_verification": audit,
                    }
                )
            else:
                updated.append({**cand, "ocr_verification": audit})
        return updated
