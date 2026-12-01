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
_SHARED_YEAR_DAYS_RE = re.compile(
    rf"\b(?:entre\s+(?:el\s+)?|desde\s+(?:el\s+)?|del?\s+(?:el\s+)?|los\s+dias\s+)"
    rf"(?P<first>\d{{1,2}})(?:\s+de\s+(?P<month>{_MONTH_NAMES})"
    rf"(?:\s+(?:de|del)\s+(?P<first_year>(?:19|20|21)\d{{2}}))?)?\s+"
    rf"(?:y|a|al|hasta)\s+(?:el\s+)?(?P<last>\d{{1,2}})\s+de\s+"
    rf"(?P<last_month>{_MONTH_NAMES})(?:\s+(?:de|del)\s+"
    rf"(?P<last_year>(?:19|20|21)\d{{2}}))?\b"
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
_BARE_YEAR = r"(?:19|20|21)\d{2}\b(?![-/.]\d)"
_YEAR_SERIES_RE = re.compile(
    rf"\b(?:en|para|durante|entre|desde|anos?|vigencias?(?:\s+fiscales?)?|"
    rf"periodos?(?:\s+academicos?)?)(?:\s+(?:de|del))?(?:\s*:\s*|\s+)"
    rf"(?P<years>{_BARE_YEAR}(?:(?:\s*,\s*(?:y\s+)?|\s+(?:y|a|al|hasta)\s+)"
    rf"(?:el\s+(?:ano\s+)?)?"
    rf"{_BARE_YEAR})+)"
)
_ALL_REQUESTS_RE = re.compile(
    r"(?:para )?tod[ao]s (?:l[ao]s |mis |nuestr[ao]s )?(?:preguntas|consultas|peticiones|"
    r"numerales|puntos|solicitudes)\b"
)
_SCOPE_STATEMENT_RE = re.compile(
    r"(?:(?:esta|la|mi|nuestra) (?:consulta|solicitud|peticion) "
    r"(?:se refiere|se limita|corresponde|abarca|comprende|versa)|"
    r"(?:para|durante) (?:el |los |la |las )?(?:semestres?|periodos?|vigencias?)|"
    r"(?:periodo|periodos|fecha|fechas|semestre|vigencia) (?:consultad[oa]s?|solicitad[oa]s?|"
    r"de referencia|objeto de (?:la |esta )?consulta))\b"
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

    # En «del 20 de diciembre al 5 de enero de 2026», diciembre corresponde a 2025.
    for match in _SHARED_YEAR_DAYS_RE.finditer(plain):
        if not (match["first_year"] or match["last_year"]):
            continue
        last_month = _SPANISH_MONTHS[match["last_month"]]
        first_month = _SPANISH_MONTHS[match["month"]] if match["month"] else last_month
        crosses_year = first_month > last_month
        first_year = (int(match["first_year"]) if match["first_year"]
                      else int(match["last_year"]) - crosses_year)
        last_year = int(match["last_year"]) if match["last_year"] else first_year + crosses_year
        first = _safe_date(first_year, first_month, int(match["first"]))
        last = _safe_date(last_year, last_month, int(match["last"]))
        if first and last and first <= last:
            add(match.span(), first, last, f"{first.isoformat()} – {last.isoformat()}")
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
    ):
        for match in pattern.finditer(plain):
            y1, y2 = int(match.group(1)), int(match.group(2))
            lo, hi = min(y1, y2), max(y1, y2)
            add(match.span(), date(lo, 1, 1), date(hi, 12, 31), f"{lo}-{hi}")
    for match in _YEAR_SERIES_RE.finditer(plain):
        for token in re.finditer(_BARE_YEAR, match["years"]):
            year = int(token.group())
            start = match.start("years") + token.start()
            add((start, start + 4), date(year, 1, 1), date(year, 12, 31), str(year))
    for match in _EXPLICIT_YEAR_RE.finditer(plain):
        year = int(match.group(1))
        add(match.span(), date(year, 1, 1), date(year, 12, 31), str(year))

    return intervals


def _shared_period_statements(context: dict[str, Any]) -> list[str]:
    """Use explicit scope declarations from the original, outside aligned question lines."""
    from .source_context import _scope_quotes

    document = context.get("document_context")
    if not isinstance(document, dict) or document.get("origin") != "original_petition":
        return []
    try:
        quotes = _scope_quotes(document)
    except (AttributeError, KeyError, TypeError):
        # Older contexts may contain excerpts without original line coordinates.
        return []
    aligned = bool(document.get("question_ranges")) and not document.get(
        "unverified_request_reference_count"
    )
    statements = []
    for quote in quotes:
        # A PDF often wraps one sentence over several lines and leaves standalone
        # headings unpunctuated. Keep continuations, but stop at the next heading or item.
        for block in re.split(r"\n\s*\n|\n(?=\s*(?:[A-ZÁÉÍÓÚÜÑ¿]|\d{1,3}[.)]))", quote):
            if re.match(r"\s*(?:\d{1,3}[.)]|¿)", block):
                continue
            for sentence in re.split(r"(?<=[.!?;])\s+", block):
                plain = _plain(sentence)
                if "¿" not in plain and "?" not in plain and (
                    _ALL_REQUESTS_RE.match(plain) or (aligned and _SCOPE_STATEMENT_RE.match(plain))
                ):
                    statements.append(sentence)
    return statements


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
    texts.extend(_shared_period_statements(context))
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

    Un pendiente temporal identifica ambos límites y todos los intervalos por cotejar.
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

    intervals = request_consultation_intervals(request)
    # The same period can appear in the request, its quotation and the receipt.
    # Keep one label for display but identify each period by its actual bounds.
    by_dates = {(start.isoformat(), end.isoformat()): label for start, end, label in intervals}

    def period_check(message, from_date, until_date, periods):
        return {
            "required": True,
            "message": message,
            "catalog_check": "validity_period",
            "period_scope": {
                "from": from_date,
                "until": until_date,
                "intervals": [list(bounds) for bounds in sorted(periods)],
            },
        }

    try:
        iso_from = parse_iso_date(raw_from)
        iso_until = parse_iso_date(raw_until)
        v_from = date.fromisoformat(iso_from) if iso_from else None
        v_until = date.fromisoformat(iso_until) if iso_until else None
    except DomainError:
        return period_check(
            f"Comprobar la vigencia aplicable de «{title}»: "
            "el período de vigencia registrado no es válido.",
            raw_from, raw_until, by_dates,
        )

    if v_from and v_until and v_from > v_until:
        return period_check(
            f"Comprobar la vigencia aplicable de «{title}»: "
            "el período de vigencia registrado es inconsistente.",
            iso_from, iso_until, by_dates,
        )

    if not intervals:
        # The original key already captured both bounds and the absence of dates.
        return {
            "required": True,
            "message": (
                f"Comprobar la vigencia aplicable de «{title}»: la edición solo acredita vigencia "
                f"{_coverage_label(v_from, v_until)} y la consulta no precisa una fecha "
                "de referencia."
            ),
            "catalog_check": "validity_period",
        }

    outside = sorted(
        (start, end) for start, end in by_dates
        if (iso_from and start < iso_from) or (iso_until and end > iso_until)
    )
    if outside:
        labels = ", ".join(by_dates[bounds] for bounds in outside)
        return period_check(
            f"Comprobar la vigencia aplicable de «{title}»: la edición acredita vigencia "
            f"{_coverage_label(v_from, v_until)}. Fechas o períodos por cotejar: {labels}.",
            iso_from, iso_until, outside,
        )

    return {"required": False, "message": None, "catalog_check": None}
