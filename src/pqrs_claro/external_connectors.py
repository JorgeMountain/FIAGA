"""Conectores de verificación externa con trazabilidad oficial (SECOP II y futuras APIs).

Cada conector consulta fuentes oficiales externas, depura cualquier dato personal
sensible (cédulas de personas naturales) y produce registros normalizados listos
para incorporarse como evidencia trazable del expediente en ``SourceLibrary``.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Protocol

import httpx
from dotenv import dotenv_values

from .config import ROOT
from .generation_cache import Versions
from .models import DomainError

BOGOTA_TZ = timezone(timedelta(hours=-5), "America/Bogota")
UDEA_NIT = "890980040"
NIT_FILTER = (
    "(nit_entidad IN (890980040,8909800408) OR documento_proveedor IN "
    "('890980040','8909800408','890980040-8','890.980.040-8','890.980.040'))"
)
SECOP_II_CONTRATOS_DATASET = "jbjy-vk9h"
SECOP_II_CONTRATOS_URL = f"https://www.datos.gov.co/resource/{SECOP_II_CONTRATOS_DATASET}.json"
SECOP_II_DATASET_WEB_URL = f"https://www.datos.gov.co/d/{SECOP_II_CONTRATOS_DATASET}"
_TOKEN_ENV = "PQRS_CLARO_SOCRATA_APP_TOKEN"

_RE_SECOP_CONTRACT = re.compile(r"\bCO1\.PCCNTR\.?(\d{5,12})\b", re.IGNORECASE)
_RE_SECOP_PROCESS = re.compile(r"\b(CO1\.(?:BDOS|NTC|REQ)\.\d{5,12})\b", re.IGNORECASE)
_RE_CONTRACT_CODE = re.compile(
    r"\b((?:ASCON|EDNOF|CESET|ECON)(?=[A-Z-]*\d)[A-Z0-9-]{3,20}"
    r"|\d{6,10}-\d{2,6}-\d{4}|45\d{8})\b",
    re.IGNORECASE,
)


def is_udea(raw):
    return re.sub(r"[.\s-]", "", str(raw or "")) in (UDEA_NIT, UDEA_NIT + "8")


def _format_cop(raw: Any) -> str:
    if raw is None or str(raw).strip() == "":
        return "No reportado"
    try:
        amount = float(str(raw).replace(",", "").strip())
    except ValueError:
        return str(raw)
    if amount.is_integer():
        return "$" + f"{int(amount):,}".replace(",", ".") + " COP"
    return "$" + f"{amount:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " COP"


def _format_iso_date(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return "No registrada"
    return text[:10] if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-" else text


def _safe_soql_literal(value: str) -> str:
    return value.replace("'", "''").strip()


def _extract_url(raw: Any) -> str:
    if isinstance(raw, dict):
        url = str(raw.get("url") or "").strip()
        if url.startswith(("https://", "http://")):
            return url
    elif isinstance(raw, str) and raw.strip().startswith(("https://", "http://")):
        return raw.strip()
    return SECOP_II_DATASET_WEB_URL


_RE_EMAIL = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
_RE_PERSONAL_ID = re.compile(
    r"\b(?:c\.?\s*[ce]\.?|c[eé]dula(?:\s+de\s+(?:ciudadan[ií]a|extranjer[ií]a))?"
    r"|identificad[oa]\s+con)[\s:.,#-]*(?:n\.?\s*(?:ro|[uú]mero|[o°º])?[\s:.#-]*)?"
    r"\d[\d.,-]{4,17}\b",
    re.IGNORECASE,
)
_RE_BOILERPLATE_CLAUSE = re.compile(
    r"(?:en\s+ejercicio\s+del\s+derecho\s+(?:fundamental\s+)?de\s+petici[oó]n"
    r"(?:\s+consagrado\s+en\s+[^,.\n]{0,90})?[,.]?|"
    r"consagrado\s+en\s+el\s+art[ií]culo\s+23(?:\s+de\s+la\s+constituci[oó]n[^,.\n]{0,50})?[,.]?|"
    r"ley\s+1755\s+de\s+2015[,.]?|"
    r"solicito\s+(?:comedidamente|respetuosamente|atentamente)?\s*"
    r"(?:dar\s+respuesta\s+documentada|informar|indicar|confirmar|verificar)?|"
    r"cordial\s+saludo|respetados\s+se[nñ]ores|se[nñ]ores\s+decanatura|"
    r"mi\s+nombre\s+es\s+[^,.\n]{2,60}|correo\s+(?:de\s+notificaci[oó]n|electr[oó]nico)\s*:?)",
    re.IGNORECASE,
)
_RE_CONTRACT_CLAUSE = re.compile(
    r"\b(?:convenio|contrato|interadministrativo|objeto|proyecto|obra|interventor[ií]a|"
    r"consultor[ií]a|suministro|estudio|patolog[ií]a|restauraci[oó]n|entidad|upme|"
    r"ministerio|gobernaci[oó]n|municipio|alcald[ií]a|agencia|epm|inv[ií]as|ani|art|"
    r"[aá]rea\s+metropolitana)\b",
    re.IGNORECASE,
)
_RE_YEAR = re.compile(r"\b((?:199|20[0-3])\d)\b")
_SECOP_STOPWORDS = frozenset(
    {
        "de", "del", "la", "las", "el", "los", "un", "una", "en", "para", "por", "con", "sobre",
        "que", "cual", "cuales", "como", "segun", "ante", "entre", "desde", "hasta", "sin",
        "informar", "indicar", "confirmar", "solicitar", "solicito", "peticion", "derecho",
        "atentamente", "respetados", "senores", "ciudad", "medellin", "facultad", "ingenieria",
        "universidad", "antioquia", "udea", "nombre", "correo", "notificacion", "respuesta",
        "documentada", "siguiente", "favor", "aclarar", "verificar", "revisar", "datos",
    }
)


def _strip_contacts(text):
    text = _RE_PERSONAL_ID.sub(" ", _RE_EMAIL.sub(" ", text))
    return re.sub(
        r"\b(?:tel(?:[eé]fono)?|cel(?:ular)?|m[oó]vil|whatsapp|contacto|identificaci[oó]n"
        r"|documento(?:\s+de\s+(?:identidad|identificaci[oó]n))?|n\.?i\.?t\.?)"
        r"(?:\s+es)?[\s:#+.()-]*(?:n\.?\s*(?:ro|[uú]mero|[o°º])?[\s:.#-]*)?"
        r"\d[\d .()-]{5,18}",
        " ",
        text,
        flags=re.I,
    )


def extract_suggested_secop_query(*texts: str) -> str:
    """Extrae el código contractual o términos clave de objeto, entidad y año para SECOP II."""
    combined = _strip_contacts("\n".join(str(t or "") for t in texts if t))
    m_contract = _RE_SECOP_CONTRACT.search(combined)
    if m_contract:
        return f"CO1.PCCNTR.{m_contract.group(1)}"
    for pattern in (_RE_SECOP_PROCESS, _RE_CONTRACT_CODE):
        m = pattern.search(combined)
        if m:
            return m.group(1).upper()

    # Sin código contractual explícito: depura correos, cédulas y fórmulas de derecho de petición,
    # y prioriza cláusulas del texto completo que mencionen objeto, entidad o convenio + año.
    sanitized = _RE_BOILERPLATE_CLAUSE.sub(" ", combined)
    segments = [seg.strip() for seg in re.split(r"[\n.;]+", sanitized) if seg.strip()]

    ranked: list[tuple[int, int, str]] = []
    for idx, seg in enumerate(segments):
        score = len(_RE_CONTRACT_CLAUSE.findall(seg)) * 3
        if _RE_YEAR.search(seg):
            score += 2
        if score > 0:
            ranked.append((score, -idx, seg))
    ranked.sort(reverse=True)

    chosen_text = " ".join(seg for _, _, seg in ranked[:2]) if ranked else sanitized
    years = list(dict.fromkeys([*_RE_YEAR.findall(chosen_text), *_RE_YEAR.findall(sanitized)]))

    tokens: list[str] = []
    seen: set[str] = set()
    for tok in re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9-]{2,}", chosen_text):
        low = (
            tok.lower()
            .replace("á", "a")
            .replace("é", "e")
            .replace("í", "i")
            .replace("ó", "o")
            .replace("ú", "u")
        )
        if low in _SECOP_STOPWORDS or low in seen:
            continue
        seen.add(low)
        tokens.append(tok)
        if len(" ".join(tokens)) >= 105:
            break

    for yr in years[:1]:
        if yr not in seen and len(" ".join([*tokens, yr])) <= 120:
            tokens.append(yr)
            seen.add(yr)

    result = " ".join(tokens).strip()
    if result:
        return result[:120]
    cleaned = " ".join(sanitized.split())
    return cleaned[:120]


class ExternalConnector(Protocol):
    provider_id: str
    label: str
    description: str

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]: ...
    def fetch_by_id(self, external_id: str) -> dict[str, Any] | None: ...


@dataclass
class SecopBudget:
    """Plazo monotónico compartido por la cola, los filtros y los reintentos."""

    deadline: float
    attempts: int = 0
    paused: bool = False
    cancelled: threading.Event = field(default_factory=threading.Event)

    def remaining(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

    def timeout_status(self) -> str:
        if self.attempts:
            return "timeout"
        return "circuit_open" if self.paused else "queue_timeout"


def _retry_after(value: str | None) -> float:
    """Retry-After admite segundos o una fecha HTTP en GMT."""
    if not value:
        return 0.0
    try:
        if value.strip().isdigit():
            return float(value)
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, OverflowError, TypeError, OSError):
        return 0.0


class _SocrataGate:
    """Cupo y pausa compartidos por consultas manuales y automáticas del proceso."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._active = 0
        self._failures = 0
        self._pause_until = 0.0

    def acquire(self, budget: SecopBudget) -> None:
        with self._condition:
            while True:
                remaining = budget.remaining()
                pause = self._pause_until - time.monotonic()
                budget.paused = pause > 0
                if not remaining or budget.cancelled.is_set():
                    raise TimeoutError
                if pause >= remaining:
                    raise DomainError("SECOP II está en pausa temporal. Intenta más tarde.")
                if not budget.paused and self._active < 2:
                    self._active += 1
                    return
                self._condition.wait(pause if budget.paused else remaining)

    def release(self, *, failed: bool, pause: float = 0.0) -> None:
        with self._condition:
            self._active -= 1
            self._failures = self._failures + 1 if failed else 0
            if self._failures >= 3:
                pause = max(pause, 2.0)
                self._failures = 0
            if pause:
                self._pause_until = max(self._pause_until, time.monotonic() + pause)
            self._condition.notify_all()


_SOCRATA = _SocrataGate()


class SecopIIConnector:
    """Conector de solo lectura sobre SECOP II - Contratos Electrónicos (datos.gov.co)."""

    provider_id = "secop_ii"
    label = "SECOP II"
    description = "Contratos Electrónicos de Colombia Compra Eficiente (datos.gov.co)"

    def __init__(
        self,
        *,
        endpoint: str = SECOP_II_CONTRATOS_URL,
        timeout: float = 15.0,
        http_get: Any = None,
        app_token: str | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.timeout = float(timeout)
        self._http_get = http_get
        self._validators = Versions(limit=24, ttl=300)
        self._app_token = (os.getenv(_TOKEN_ENV, "") if app_token is None else app_token).strip()

    def _get_json(
        self, params: dict[str, Any], *, budget: SecopBudget | None = None
    ) -> list[dict[str, Any]]:
        budget = budget or SecopBudget(time.monotonic() + self.timeout)
        headers = {"Accept": "application/json", "User-Agent": "FIAGA-UdeA/1.0"}
        url = httpx.URL(self.endpoint)
        if (
            self._app_token
            and url.scheme == "https"
            and url.host in {"www.datos.gov.co", "datos.gov.co"}
            and url.port in (None, 443)
            and not url.userinfo
        ):
            headers["X-App-Token"] = self._app_token
        # Revalidar siempre con Socrata, incluso si la consulta se acaba de hacer.
        key = (self.endpoint, str(httpx.QueryParams(params)))
        snapshot = self._validators.get(key)
        if snapshot:
            headers["If-None-Match"] = snapshot[0]
        for retry in (False, True):
            try:
                _SOCRATA.acquire(budget)
            except TimeoutError:
                raise DomainError("Se agotó la espera en la cola de SECOP II.") from None
            failed = True
            pause = 0.0
            try:
                timeout = min(self.timeout, budget.remaining())
                if not timeout or budget.cancelled.is_set():
                    failed = False
                    raise DomainError("Se agotó la espera en la cola de SECOP II.")
                budget.attempts += 1
                response = (self._http_get or httpx.get)(
                    self.endpoint, params=params, headers=headers, timeout=timeout
                )
                status = response.status_code
                if status == 304 and snapshot:
                    failed = False
                    return snapshot[1]
                if status != 200:
                    failed = status == 429 or status >= 500
                    if failed:
                        pause = _retry_after(getattr(response, "headers", {}).get("Retry-After"))
                        if status == 429 and not pause:
                            pause = 2.0
                        if not retry and 0 < pause < budget.remaining():
                            continue
                    raise DomainError(f"SECOP II respondió con estado HTTP {status}.")
                data = response.json()
                if not isinstance(data, list) or any(not isinstance(r, dict) for r in data):
                    raise DomainError("SECOP II devolvió una respuesta inesperada.")
                meta = getattr(response, "headers", {}) or {}
                tag = meta.get("ETag", "")
                if (isinstance(tag, str) and re.fullmatch(r'(?:W/)?"[\x21\x23-\x7e]{1,200}"', tag)
                        and "no-store" not in meta.get("Cache-Control", "").lower()
                        and len(data) <= 100 and len(json.dumps(data)) <= 256000):
                    self._validators.store(key, (tag, data))
                else:
                    self._validators.discard(key)
                failed = False
                return data
            except httpx.TimeoutException as exc:
                raise DomainError("La consulta a SECOP II agotó el tiempo de espera.") from exc
            except httpx.HTTPError as exc:
                raise DomainError("No se pudo conectar con SECOP II (datos.gov.co).") from exc
            except DomainError:
                raise
            except ValueError as exc:
                raise DomainError("SECOP II devolvió una respuesta ilegible.") from exc
            finally:
                _SOCRATA.release(failed=failed, pause=pause)
        raise DomainError("SECOP II no está disponible.")

    def _normalize(self, raw: dict[str, Any], *, queried_at: str) -> dict[str, Any]:
        contract_id = str(raw.get("id_contrato") or "").strip()
        reference = str(raw.get("referencia_del_contrato") or contract_id).strip()
        process_id = str(raw.get("proceso_de_compra") or "").strip()
        entity = str(raw.get("nombre_entidad") or "Entidad estatal no especificada").strip()
        entity_nit = str(raw.get("nit_entidad") or "").strip()
        provider = str(raw.get("proveedor_adjudicado") or "No reportado").strip()
        provider_doc_type = str(raw.get("tipodocproveedor") or "").strip().upper()
        provider_doc = str(raw.get("documento_proveedor") or "").strip()
        provider_nit = provider_doc if provider_doc and provider_doc_type == "NIT" else ""
        status = str(raw.get("estado_contrato") or "No reportado").strip()
        contract_type = str(raw.get("tipo_de_contrato") or "No reportado").strip()
        modality = str(raw.get("modalidad_de_contratacion") or "No reportada").strip()
        obj = str(
            raw.get("objeto_del_contrato") or raw.get("descripcion_del_proceso") or "No reportado"
        ).strip()
        duration = str(raw.get("duraci_n_del_contrato") or "No reportada").strip()
        value_cop = _format_cop(raw.get("valor_del_contrato"))
        signed_at = _format_iso_date(raw.get("fecha_de_firma"))
        start_at = _format_iso_date(raw.get("fecha_de_inicio_del_contrato"))
        end_at = _format_iso_date(raw.get("fecha_de_fin_del_contrato"))
        liq_end = _format_iso_date(raw.get("fecha_fin_liquidacion"))
        updated_at = _format_iso_date(raw.get("ultima_actualizacion"))
        url = _extract_url(raw.get("urlproceso"))

        title = f"SECOP II · {contract_id or reference} · {entity}"
        summary = (
            f"{entity} ↔ {provider} · Estado: {status} · Valor: {value_cop} · "
            f"Plazo: {start_at} a {end_at}"
        )

        # Nota de privacidad: se omiten cédulas de personas naturales (supervisor,
        # ordenador del gasto/pago, proveedor persona natural). La hora de consulta
        # se registra en el origen/metadatos para distinguir duplicados de cambios reales.
        lines = [
            "CONSULTA OFICIAL SECOP II — CONTRATOS ELECTRÓNICOS",
            "Fuente oficial: Colombia Compra Eficiente · Portal Datos Abiertos (datos.gov.co)",
            f"Conjunto de datos: {SECOP_II_CONTRATOS_DATASET} ({SECOP_II_DATASET_WEB_URL})",
            f"Enlace del proceso en SECOP II: {url}",
            "",
            f"ID del contrato SECOP II: {contract_id or 'No registrado'}",
            f"Referencia del contrato: {reference}",
            f"Proceso de compra: {process_id or 'No registrado'}",
            f"Entidad contratante: {entity}" + (f" (NIT {entity_nit})" if entity_nit else ""),
            f"Contratista / Proveedor adjudicado: {provider}"
            + (f" (NIT {provider_nit})" if provider_nit else ""),
            f"Estado del contrato: {status}",
            f"Tipo de contrato: {contract_type}",
            f"Modalidad de contratación: {modality}",
            f"Valor del contrato: {value_cop}",
            f"Duración registrada: {duration}",
            f"Fecha de firma: {signed_at}",
            f"Fecha de inicio: {start_at}",
            f"Fecha de terminación: {end_at}",
            f"Fecha de fin de liquidación: {liq_end}",
            f"Última actualización en SECOP II: {updated_at}",
            "",
            "Objeto del contrato:",
            obj,
        ]
        evidence_text = "\n".join(lines).strip() + "\n"

        return {
            "provider": self.provider_id,
            "provider_label": f"{self.label} (datos.gov.co)",
            "external_id": contract_id,
            "reference": reference,
            "process_id": process_id,
            "title": title,
            "summary": summary,
            "url": url,
            "queried_at": queried_at,
            "fields": {
                "entity": entity,
                "contractor": provider,
                "status": status,
                "type": contract_type,
                "modality": modality,
                "value": value_cop,
                "duration": duration,
                "signed_at": signed_at,
                "start_at": start_at,
                "end_at": end_at,
                "liquidation_end": liq_end,
                "updated_at": updated_at,
                "object": obj,
            },
            "evidence_text": evidence_text,
        }

    def fetch_by_id(self, external_id: str) -> dict[str, Any] | None:
        cleaned = (external_id or "").strip()
        if not cleaned or len(cleaned) > 120:
            raise DomainError("Indica un identificador de contrato SECOP II válido.")
        queried_at = datetime.now(BOGOTA_TZ).strftime("%Y-%m-%d %H:%M:%S (America/Bogota)")
        contract = _RE_SECOP_CONTRACT.fullmatch(cleaned)
        if contract:
            cleaned = f"CO1.PCCNTR.{contract.group(1)}"
        key = "id_contrato" if contract else "referencia_del_contrato"
        rows = self._get_json({key: cleaned, "$limit": 2})
        if not rows:
            return None
        if len(rows) != 1:
            raise DomainError("Hay varias coincidencias. Identifica el contrato por su ID oficial.")
        row = rows[0]
        if (
            str(row.get(key) or "").strip() != cleaned
            or not _RE_SECOP_CONTRACT.fullmatch(str(row.get("id_contrato") or "").strip())
        ):
            raise DomainError("El contrato devuelto por SECOP II no confirma el ID solicitado.")
        return self._normalize(row, queried_at=queried_at)

    def search(
        self, query: str, *, limit: int = 5, budget: SecopBudget | None = None,
        public_terms: str = "", institutional: bool = False,
    ) -> list[dict[str, Any]]:
        cleaned = " ".join((query or "").split())
        if not cleaned or len(cleaned) > 240:
            raise DomainError("Indica un número de contrato o término de búsqueda válido.")
        limit = max(1, min(10, int(limit)))
        queried_at = datetime.now(BOGOTA_TZ).strftime("%Y-%m-%d %H:%M:%S (America/Bogota)")

        def get_rows(params: dict[str, Any]) -> list[dict[str, Any]]:
            return self._get_json(params, budget=budget)

        raw_rows: list[dict[str, Any]] = []
        m_contract = _RE_SECOP_CONTRACT.search(cleaned)
        m_process = _RE_SECOP_PROCESS.search(cleaned)

        institution = {"$where": NIT_FILTER} if institutional else {}
        if m_contract:
            cid = f"CO1.PCCNTR.{m_contract.group(1)}"
            raw_rows = get_rows({"id_contrato": cid, "$limit": limit})
        elif m_process:
            pid = m_process.group(1).upper()
            raw_rows = get_rows({"proceso_de_compra": pid, "$limit": limit, **institution})
        else:
            # 1) Intenta coincidencia exacta por referencia del contrato.
            raw_rows = get_rows(
                {"referencia_del_contrato": cleaned, "$limit": limit, **institution}
            )
            # 2) Si se conoce el contexto contractual, usar solo los términos
            # públicos depurados. Sin contexto se conserva el filtro institucional.
            where_udea = NIT_FILTER
            if not raw_rows:
                raw_rows = get_rows(
                    {
                        "$q": " ".join(dict.fromkeys((cleaned + " " + public_terms).split()))[:240],
                        "$where": where_udea,
                        "$order": "fecha_de_firma DESC",
                        "$limit": limit,
                    }
                )
            # 3) Coincidencia parcial acotada a la UdeA (evita full-scan de 10M filas).
            if not raw_rows and len(cleaned) >= 5:
                safe = _safe_soql_literal(cleaned.upper())
                raw_rows = get_rows(
                    {
                        "$where": f"{where_udea} AND ("
                        f"upper(referencia_del_contrato) LIKE '%{safe}%' "
                        f"OR upper(id_contrato) LIKE '%{safe}%')",
                        "$order": "fecha_de_firma DESC",
                        "$limit": limit,
                    }
                )

        seen: set[str] = set()
        results: list[dict[str, Any]] = []
        for row in raw_rows:
            if institutional and not m_contract and not (
                is_udea(row.get("nit_entidad")) or is_udea(row.get("documento_proveedor"))
            ):
                continue
            norm = self._normalize(row, queried_at=queried_at)
            # No ocultar registros contradictorios del mismo ID.
            key = norm["evidence_text"]
            if key in seen:
                continue
            seen.add(key)
            results.append(norm)
        return results


def default_connectors() -> dict[str, ExternalConnector]:
    token = os.environ.get(_TOKEN_ENV)
    if token is None:
        token = dotenv_values(ROOT / ".env.local").get(_TOKEN_ENV)
    secop = SecopIIConnector(app_token=token)
    return {secop.provider_id: secop}
