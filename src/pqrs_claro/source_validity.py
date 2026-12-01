"""Validación determinista del período cubierto por la vigencia de una norma.

La marca ``validity='current'`` puede acotarse con ``validity_from`` y
``validity_until`` (AAAA-MM-DD). Cuando existe al menos un límite temporal, la
vigencia solo dispensa el pendiente de catálogo si toda fecha o período de la
consulta cae dentro del intervalo acreditado. En caso contrario —o si la
consulta carece de fecha verificable— se conserva el pendiente de vigencia.
"""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .models import DomainError

BOGOTA = timezone(timedelta(hours=-5), "America/Bogota")

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_SPANISH_MONTHS = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}
_MONTH_NAMES = "|".join(_SPANISH_MONTHS)

# Citas de identificación normativa (p. ej. «Acuerdo Superior 419 del 29 de abril de 2014»,
# «AS 419/2014» o «Ley 1755 de 2015»): su fecha identifica el acto citado, no la fecha consultada.
_NORM_HEAD = (
    r"\b(?:ley(?:es)?|"
    r"decreto(?:s)?(?:\s+(?:ley|unico|reglamentario))?|"
    r"acuerdo(?:s)?(?:\s+(?:superior(?:es)?|academico(?:s)?|de\s+facultad|"
    r"del\s+consejo(?:\s+(?:superior|academico|de\s+facultad))?|estudiantil(?:es)?))?|"
    r"resolucion(?:es)?(?:\s+(?:rectoral(?:es)?|superior(?:es)?|academica(?:s)?|"
    r"de\s+vicerrectoria(?:\s+de\s+docencia)?|administrativa(?:s)?))?|"
    r"circular(?:es)?|sentencia(?:s)?|auto(?:s)?|acto(?:s)?\s+legislativo(?:s)?|"
    r"constitucion(?:\s+politica)?|as|aa|rr|rs|af)"
)
_NORM_DATE_TAIL = (
    rf"(?:\d{{1,2}}\s+de\s+(?:{_MONTH_NAMES})\s+(?:de|del)\s+(?:19|20|21)\d{{2}}|"
    rf"(?:{_MONTH_NAMES})\s+\d{{1,2}}\s+(?:de|del)\s+(?:19|20|21)\d{{2}}|"
    r"(?:19|20|21)\d{2}[-/.]\d{1,2}[-/.]\d{1,2}|"
    r"\d{1,2}[-/.]\d{1,2}[-/.](?:19|20|21)\d{2}|"
    r"(?:19|20|21)\d{2})"
)
_NORM_CITATION_RE = re.compile(
    rf"{_NORM_HEAD}(?:\s+(?:n[o°º.]?\s*)?[a-z0-9.-]{{1,24}})?\s+"
    rf"(?:de|del)\s+{_NORM_DATE_TAIL}\b|"
    rf"{_NORM_HEAD}\s+(?:n[o°º.]?\s*)?\d{{1,6}}\s*/\s*(?:19|20|21)\d{{2}}\b"
)

_DMY_ES_RE = re.compile(
    rf"\b(\d{{1,2}})\s+de\s+({_MONTH_NAMES})\s+(?:de|del)\s+((?:19|20|21)\d{{2}})\b"
)
_MDY_ES_RE = re.compile(
    rf"\b({_MONTH_NAMES})\s+(\d{{1,2}})\s+(?:de|del)\s+((?:19|20|21)\d{{2}})\b"
)
_YMD_NUM_RE = re.compile(r"(?<!\d)((?:19|20|21)\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_DMY_NUM_RE = re.compile(r"(?<!\d)(\d{1,2})[-/.](\d{1,2})[-/.]((?:19|20|21)\d{2})(?!\d)")
_YM_NUM_RE = re.compile(r"(?<!\d)((?:19|20|21)\d{2})[-/](0[1-9]|1[0-2])(?![-/.]\d|\d)")
_ACADEMIC_PERIOD_RE = re.compile(r"(?<!\d)((?:19|20|21)\d{2})[-/]([12])(?![-/.]\d|\d)")
_SEMESTER_ES_RE = re.compile(
    r"\b(primer[oa]?|1(?:er|o|°|º)?|segund[oa]|2(?:do|o|°|º)?)\s+semestre"
    r"(?:\s+(?:academico\s+)?(?:de|del))?\s+((?:19|20|21)\d{2})\b"
)
_QUARTER_ES_RE = re.compile(
    r"\b(primer[oa]?|1(?:er|o|°|º)?|segund[oa]|2(?:do|o|°|º)?|"
    r"tercer[oa]?|3(?:er|o|°|º)?|cuart[oa]|4(?:to|o|°|º)?)\s+trimestre"
    r"(?:\s+(?:de|del))?\s+((?:19|20|21)\d{2})\b"
)
_MONTH_YEAR_RE = re.compile(
    rf"\b({_MONTH_NAMES})(?:\s+(?:de|del)\s+|[\s,/-]+)((?:19|20|21)\d{{2}})\b"
)
_YEAR_RANGE_BETWEEN_RE = re.compile(
    r"\bentre\s+(?:los\s+anos?\s+|el\s+ano\s+|el\s+)?((?:19|20|21)\d{2})\s+y\s+"
    r"(?:el\s+ano\s+|el\s+)?((?:19|20|21)\d{2})\b"
)
_YEAR_RANGE_FROM_TO_RE = re.compile(
    r"\b(?:de|del|desde)\s+(?:el\s+ano\s+|el\s+)?((?:19|20|21)\d{2})\s+"
    r"(?:a|al|hasta)\s+(?:el\s+ano\s+|el\s+)?((?:19|20|21)\d{2})\b"
)
_YEAR_RANGE_DASH_RE = re.compile(
    r"(?<!\d)((?:19|20|21)\d{2})\s*[-–—/]\s*((?:19|20|21)\d{2})(?!\d)"
)
_YEAR_PAIR_RE = re.compile(
    r"\b(?:en|para|durante)\s+(?:los\s+anos?\s+)?((?:19|20|21)\d{2})\s+y\s+"
    r"((?:19|20|21)\d{2})\b"
)
_EXPLICIT_YEAR_RE = re.compile(
    r"\b(?:en|para|durante|desde|hasta|a\s+partir\s+de(?:l)?|antes\s+de(?:l)?|"
    r"despues\s+de(?:l)?|posterior\s+a(?:l)?|anterior\s+a(?:l)?|vigente\s+en|"
    r"vigencias?(?:\s+de)?|gestion(?:\s+de)?|ano|periodo(?:\s+academico)?|"
    r"semestre|convocatoria|corte|calendario(?:\s+academico)?(?:\s+de)?|"
    r"edicion\s+de|version\s+de)\s+(?:el\s+(?:ano\s+)?)?((?:19|20|21)\d{2})\b"
)


def _plain(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    stripped = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(stripped.split())


def parse_iso_date(value: Any, *, label: str = "una fecha") -> str | None:
    """Valida una fecha calendario estricta AAAA-MM-DD (o None/vacío)."""
    if value is None:
        return None
    if type(value) is date:
        return value.isoformat()
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if _ISO_DATE_RE.fullmatch(text):
            try:
                return date.fromisoformat(text).isoformat()
            except ValueError:
                pass
    raise DomainError(f"Indica {label} válida en formato AAAA-MM-DD.")


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _month_bounds(year: int, month: int) -> tuple[date, date] | None:
    if not 1 <= month <= 12:
        return None
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def parse_date_text(value: Any) -> tuple[date, date, str] | None:
    """Convierte un metadato de fecha (ISO, timestamp o español) en intervalo calendario."""
    if value is None:
        return None
    if type(value) is date:
        iso = value.isoformat()
        return value, value, iso
    if isinstance(value, datetime):
        parsed = (
            value.astimezone(BOGOTA).date() if value.tzinfo is not None else value.date()
        )
        return parsed, parsed, parsed.isoformat()
    text = str(value).strip()
    if not text:
        return None
    if _ISO_DATE_RE.fullmatch(text):
        try:
            d = date.fromisoformat(text)
            return d, d, d.isoformat()
        except ValueError:
            return None
    if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", text):
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            d = dt.replace(tzinfo=dt.tzinfo or timezone.utc).astimezone(BOGOTA).date()
            return d, d, d.isoformat()
        except ValueError:
            pass
    intervals = extract_date_intervals(text, mask_norm_citations=False)
    if intervals:
        return intervals[0]
    return None


def case_reference_date(case: dict[str, Any]) -> str | None:
    """Fecha de recepción/radicación del expediente en formato AAAA-MM-DD, si existe."""
    if not isinstance(case, dict):
        return None
    management = case.get("management")
    if isinstance(management, dict) and management.get("received_date"):
        parsed = parse_date_text(management["received_date"])
        if parsed:
            return parsed[0].isoformat()
    explicit = (case.get("receipt") or {}).get("received_date")
    if explicit:
        parsed = parse_date_text(explicit)
        if parsed:
            return parsed[0].isoformat()
    origin = case.get("origin") or {}
    timestamp = origin.get("email_received_at") if origin.get("kind") == "gmail" else None
    for value in (timestamp, case.get("received_at"), case.get("created_at")):
        parsed = parse_date_text(value)
        if parsed:
            return parsed[0].isoformat()
    return None


def effective_case_reference_date(case: dict[str, Any], cases: Any = None) -> str | None:
    """Fecha efectiva de recepción, respetando correcciones registradas en Gestión."""
    if not isinstance(case, dict):
        return None
    case_id = case.get("id")
    if case_id and cases is not None and callable(getattr(cases, "connect", None)):
        try:
            with cases.connect() as db:
                row = db.execute(
                    "SELECT body FROM case_management WHERE case_id=?", (case_id,)
                ).fetchone()
                if row:
                    record = json.loads(row[0])
                    source = record.get("received_date_source")
                    if source is None:
                        edited = db.execute(
                            "SELECT 1 FROM management_events WHERE case_id=? "
                            "AND json_extract(body, '$.action')='metadata' LIMIT 1",
                            (case_id,),
                        ).fetchone()
                        source = "manual" if edited else "origin"
                    if source == "manual" and record.get("received_date"):
                        parsed = parse_date_text(record["received_date"])
                        if parsed:
                            return parsed[0].isoformat()
        except (sqlite3.Error, ValueError, TypeError):
            pass
    return case_reference_date(case)


def _overlaps(span: tuple[int, int], used: list[tuple[int, int]]) -> bool:
    start, end = span
    return any(not (end <= u_start or start >= u_end) for u_start, u_end in used)


def extract_date_intervals(
    text: str, *, mask_norm_citations: bool = True
) -> list[tuple[date, date, str]]:
    """Extrae intervalos (inicio, fin, etiqueta) de fechas o períodos en texto español."""
    plain = _plain(text)
    if not plain:
        return []
    if mask_norm_citations:
        plain = _NORM_CITATION_RE.sub(lambda m: " " * len(m.group(0)), plain)

    used: list[tuple[int, int]] = []
    intervals: list[tuple[date, date, str]] = []

    def add(span: tuple[int, int], start: date | None, end: date | None, label: str) -> None:
        if start is None or end is None or _overlaps(span, used):
            return
        used.append(span)
        intervals.append((start, end, label))

    for match in _DMY_ES_RE.finditer(plain):
        d = _safe_date(int(match.group(3)), _SPANISH_MONTHS[match.group(2)], int(match.group(1)))
        add(match.span(), d, d, d.isoformat() if d else "")
    for match in _MDY_ES_RE.finditer(plain):
        d = _safe_date(int(match.group(3)), _SPANISH_MONTHS[match.group(1)], int(match.group(2)))
        add(match.span(), d, d, d.isoformat() if d else "")
    for match in _YMD_NUM_RE.finditer(plain):
        d = _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        add(match.span(), d, d, d.isoformat() if d else "")
    for match in _DMY_NUM_RE.finditer(plain):
        d = _safe_date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        add(match.span(), d, d, d.isoformat() if d else "")
    for match in _YM_NUM_RE.finditer(plain):
        year, month = int(match.group(1)), int(match.group(2))
        bounds = _month_bounds(year, month)
        if bounds:
            add(match.span(), bounds[0], bounds[1], f"{year}-{month:02d}")
    for match in _ACADEMIC_PERIOD_RE.finditer(plain):
        year, sem = int(match.group(1)), int(match.group(2))
        start, end = (date(year, 1, 1), date(year, 6, 30)) if sem == 1 else (
            date(year, 7, 1), date(year, 12, 31)
        )
        add(match.span(), start, end, f"{year}-{sem}")
    for match in _SEMESTER_ES_RE.finditer(plain):
        year = int(match.group(2))
        sem = 1 if match.group(1).startswith(("primer", "1")) else 2
        start, end = (date(year, 1, 1), date(year, 6, 30)) if sem == 1 else (
            date(year, 7, 1), date(year, 12, 31)
        )
        add(match.span(), start, end, f"{year}-{sem}")
    for match in _QUARTER_ES_RE.finditer(plain):
        year = int(match.group(2))
        q_tok = match.group(1)
        if q_tok.startswith(("primer", "1")):
            start, end, qn = date(year, 1, 1), date(year, 3, 31), 1
        elif q_tok.startswith(("segund", "2")):
            start, end, qn = date(year, 4, 1), date(year, 6, 30), 2
        elif q_tok.startswith(("tercer", "3")):
            start, end, qn = date(year, 7, 1), date(year, 9, 30), 3
        else:
            start, end, qn = date(year, 10, 1), date(year, 12, 31), 4
        add(match.span(), start, end, f"T{qn} {year}")
    for match in _MONTH_YEAR_RE.finditer(plain):
        bounds = _month_bounds(int(match.group(2)), _SPANISH_MONTHS[match.group(1)])
        if bounds:
            add(match.span(), bounds[0], bounds[1], f"{match.group(1)} de {match.group(2)}")
    for pattern in (
        _YEAR_RANGE_BETWEEN_RE,
        _YEAR_RANGE_FROM_TO_RE,
        _YEAR_RANGE_DASH_RE,
        _YEAR_PAIR_RE,
    ):
        for match in pattern.finditer(plain):
            y1, y2 = int(match.group(1)), int(match.group(2))
            lo, hi = min(y1, y2), max(y1, y2)
            add(match.span(), date(lo, 1, 1), date(hi, 12, 31), f"{lo}-{hi}")
    for match in _EXPLICIT_YEAR_RE.finditer(plain):
        year = int(match.group(1))
        add(match.span(), date(year, 1, 1), date(year, 12, 31), str(year))

    return intervals


def request_consultation_intervals(request: dict[str, Any]) -> list[tuple[date, date, str]]:
    """Reúne las fechas y períodos de consulta de la solicitud y su contexto inmediato."""
    intervals: list[tuple[date, date, str]] = []
    if not isinstance(request, dict):
        return intervals

    context = request.get("context") if isinstance(request.get("context"), dict) else {}
    for meta in (
        request.get("reference_date"),
        context.get("received_date"),
        context.get("document_date"),
    ):
        parsed = parse_date_text(meta)
        if parsed:
            intervals.append(parsed)

    texts: list[str] = [
        str(request.get("title") or ""),
        str(request.get("description") or ""),
        *[
            str(ref.get("quote") or "")
            for ref in request.get("source_refs") or []
            if isinstance(ref, dict)
        ],
    ]
    if context.get("subject"):
        texts.append(str(context["subject"]))
    for group_name in ("ancestors", "referenced_requests"):
        for entry in context.get(group_name) or []:
            if isinstance(entry, dict):
                texts.append(str(entry.get("title") or ""))
                texts.append(str(entry.get("description") or ""))

    for text in texts:
        intervals.extend(extract_date_intervals(text, mask_norm_citations=True))

    return intervals


def _coverage_label(v_from: date | None, v_until: date | None) -> str:
    if v_from and v_until:
        return f"del {v_from.isoformat()} al {v_until.isoformat()}"
    if v_until:
        return f"hasta {v_until.isoformat()}"
    if v_from:
        return f"desde {v_from.isoformat()}"
    return ""


def validity_check_outcome(
    source: dict[str, Any], request: dict[str, Any]
) -> dict[str, Any]:
    """Determina si una norma requiere conservar el pendiente de vigencia de catálogo.

    Devuelve ``{"required": bool, "message": str | None, "catalog_check": str | None}``.
    """
    if source.get("category") not in {"national_norm", "institutional_norm"}:
        return {"required": False, "message": None, "catalog_check": None}

    title = str(source.get("title") or source.get("filename") or source.get("source_id") or "")
    if source.get("validity") != "current":
        return {
            "required": True,
            "message": f"Comprobar la vigencia aplicable de «{title}».",
            "catalog_check": None,
        }

    raw_from = source.get("validity_from")
    raw_until = source.get("validity_until")
    if not raw_from and not raw_until:
        return {"required": False, "message": None, "catalog_check": None}

    try:
        iso_from = parse_iso_date(raw_from)
        iso_until = parse_iso_date(raw_until)
        v_from = date.fromisoformat(iso_from) if iso_from else None
        v_until = date.fromisoformat(iso_until) if iso_until else None
    except DomainError:
        return {
            "required": True,
            "message": (
                f"Comprobar la vigencia aplicable de «{title}»: "
                "el período de vigencia registrado no es válido."
            ),
            "catalog_check": "validity_period",
        }

    if v_from and v_until and v_from > v_until:
        return {
            "required": True,
            "message": (
                f"Comprobar la vigencia aplicable de «{title}»: "
                "el período de vigencia registrado es inconsistente."
            ),
            "catalog_check": "validity_period",
        }

    intervals = request_consultation_intervals(request)
    if not intervals:
        return {
            "required": True,
            "message": (
                f"Comprobar la vigencia aplicable de «{title}»: la edición solo acredita vigencia "
                f"{_coverage_label(v_from, v_until)} y la consulta no precisa una fecha "
                "de referencia."
            ),
            "catalog_check": "validity_period",
        }

    if v_until is not None:
        after = [item for item in intervals if item[1] > v_until]
        if after:
            latest = max(after, key=lambda item: item[1])
            return {
                "required": True,
                "message": (
                    f"Comprobar la vigencia aplicable de «{title}»: la edición acredita vigencia "
                    f"hasta {v_until.isoformat()} y la consulta incluye una fecha o período "
                    f"posterior ({latest[2]})."
                ),
                "catalog_check": "validity_period",
            }

    if v_from is not None:
        before = [item for item in intervals if item[0] < v_from]
        if before:
            earliest = min(before, key=lambda item: item[0])
            return {
                "required": True,
                "message": (
                    f"Comprobar la vigencia aplicable de «{title}»: la edición acredita vigencia "
                    f"desde {v_from.isoformat()} y la consulta incluye una fecha o período "
                    f"anterior ({earliest[2]})."
                ),
                "catalog_check": "validity_period",
            }

    return {"required": False, "message": None, "catalog_check": None}
