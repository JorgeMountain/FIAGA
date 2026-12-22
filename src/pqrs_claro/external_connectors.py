"""Conectores de verificación externa con trazabilidad oficial (SECOP II y futuras APIs).

Cada conector consulta fuentes oficiales externas, depura cualquier dato personal
sensible (cédulas de personas naturales) y produce registros normalizados listos
para incorporarse como evidencia trazable del expediente en ``SourceLibrary``.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

import httpx

from .models import DomainError

BOGOTA_TZ = timezone(timedelta(hours=-5), "America/Bogota")
UDEA_NIT = "890980040"
SECOP_II_CONTRATOS_DATASET = "jbjy-vk9h"
SECOP_II_CONTRATOS_URL = f"https://www.datos.gov.co/resource/{SECOP_II_CONTRATOS_DATASET}.json"
SECOP_II_DATASET_WEB_URL = f"https://www.datos.gov.co/d/{SECOP_II_CONTRATOS_DATASET}"

_RE_SECOP_CONTRACT = re.compile(r"\bCO1\.PCCNTR\.?(\d{5,12})\b", re.IGNORECASE)
_RE_SECOP_PROCESS = re.compile(r"\b(CO1\.(?:BDOS|NTC|REQ)\.\d{5,12})\b", re.IGNORECASE)
_RE_CONTRACT_CODE = re.compile(
    r"\b((?:ASCON|EDNOF|CESET|ECON)[A-Z0-9-]{3,20}|\d{6,10}-\d{2,6}-\d{4}|45\d{8})\b",
    re.IGNORECASE,
)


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
    r"\b(?:c\.?\s*c\.?|c[eé]dula(?:\s+de\s+ciudadan[ií]a)?|identificad[oa]\s+con)\s*"
    r"(?:n[o°º.]?\s*)?[\d.,-]{5,15}\b",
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


def extract_suggested_secop_query(*texts: str) -> str:
    """Extrae el código contractual o términos clave de objeto, entidad y año para SECOP II."""
    combined = "\n".join(str(t or "") for t in texts if t)
    m_contract = _RE_SECOP_CONTRACT.search(combined)
    if m_contract:
        return f"CO1.PCCNTR.{m_contract.group(1)}"
    for pattern in (_RE_SECOP_PROCESS, _RE_CONTRACT_CODE):
        m = pattern.search(combined)
        if m:
            return m.group(1).upper()

    # Sin código contractual explícito: depura correos, cédulas y fórmulas de derecho de petición,
    # y prioriza cláusulas del texto completo que mencionen objeto, entidad o convenio + año.
    sanitized = _RE_EMAIL.sub(" ", combined)
    sanitized = _RE_PERSONAL_ID.sub(" ", sanitized)
    sanitized = _RE_BOILERPLATE_CLAUSE.sub(" ", sanitized)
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
    ) -> None:
        self.endpoint = endpoint
        self.timeout = float(timeout)
        self._http_get = http_get

    def _get_json(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        headers = {"Accept": "application/json", "User-Agent": "FIAGA-UdeA/1.0"}
        try:
            if self._http_get is not None:
                response = self._http_get(
                    self.endpoint, params=params, headers=headers, timeout=self.timeout
                )
            else:
                response = httpx.get(
                    self.endpoint, params=params, headers=headers, timeout=self.timeout
                )
        except httpx.TimeoutException as exc:
            raise DomainError(
                "La consulta a SECOP II (datos.gov.co) agotó el tiempo de espera. "
                "Vuelve a intentarlo en unos segundos."
            ) from exc
        except httpx.HTTPError as exc:
            raise DomainError(
                "No se pudo conectar con SECOP II (datos.gov.co). "
                "Verifica la conexión a internet e intenta de nuevo."
            ) from exc
        if response.status_code != 200:
            raise DomainError(
                f"SECOP II respondió con estado HTTP {response.status_code}. "
                "Intenta de nuevo en unos momentos."
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise DomainError("SECOP II devolvió una respuesta ilegible.") from exc
        return data if isinstance(data, list) else []

    def _normalize(self, raw: dict[str, Any], *, queried_at: str) -> dict[str, Any]:
        contract_id = str(
            raw.get("id_contrato") or raw.get("referencia_del_contrato") or ""
        ).strip()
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
            f"ID del contrato SECOP II: {contract_id}",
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
            "external_id": contract_id or reference,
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
        rows = self._get_json({"id_contrato": cleaned, "$limit": 3})
        if not rows:
            rows = self._get_json({"referencia_del_contrato": cleaned, "$limit": 3})
        if not rows:
            return None
        return self._normalize(rows[0], queried_at=queried_at)

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        cleaned = " ".join((query or "").split())
        if not cleaned or len(cleaned) > 240:
            raise DomainError("Indica un número de contrato o término de búsqueda válido.")
        limit = max(1, min(10, int(limit)))
        queried_at = datetime.now(BOGOTA_TZ).strftime("%Y-%m-%d %H:%M:%S (America/Bogota)")

        raw_rows: list[dict[str, Any]] = []
        m_contract = _RE_SECOP_CONTRACT.search(cleaned)
        m_process = _RE_SECOP_PROCESS.search(cleaned)

        if m_contract:
            cid = f"CO1.PCCNTR.{m_contract.group(1)}"
            raw_rows = self._get_json({"id_contrato": cid, "$limit": limit})
            if not raw_rows:
                raw_rows = self._get_json({"referencia_del_contrato": cid, "$limit": limit})
        elif m_process:
            pid = m_process.group(1).upper()
            raw_rows = self._get_json({"proceso_de_compra": pid, "$limit": limit})
        else:
            # 1) Intenta coincidencia exacta por referencia del contrato.
            raw_rows = self._get_json({"referencia_del_contrato": cleaned, "$limit": limit})
            # 2) Búsqueda textual acotada a la Universidad de Antioquia (NIT 890980040).
            where_udea = f"(documento_proveedor='{UDEA_NIT}' OR nit_entidad='{UDEA_NIT}')"
            if not raw_rows:
                raw_rows = self._get_json(
                    {
                        "$q": cleaned,
                        "$where": where_udea,
                        "$order": "fecha_de_firma DESC",
                        "$limit": limit,
                    }
                )
            # 3) Coincidencia parcial acotada a la UdeA (evita full-scan de 10M filas).
            if not raw_rows and len(cleaned) >= 5:
                safe = _safe_soql_literal(cleaned.upper())
                raw_rows = self._get_json(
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
            norm = self._normalize(row, queried_at=queried_at)
            key = norm["external_id"]
            if key and key in seen:
                continue
            seen.add(key)
            results.append(norm)
        return results


def default_connectors() -> dict[str, ExternalConnector]:
    secop = SecopIIConnector()
    return {secop.provider_id: secop}
