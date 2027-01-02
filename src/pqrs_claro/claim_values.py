"""Comparación de valores completos dentro de cada pasaje autorizado."""

from __future__ import annotations

import re
from datetime import date

_MONTHS = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
    "septiembre", "octubre", "noviembre", "diciembre",
)
_CURRENCY = r"(?:COP|USD|EUR|MXN|ARS|CLP|CAD|AUD|PEN|BRL)"
_VALUE = re.compile(
    r"(?<!\w)(?:"
    r"(?P<day>\d{1,2})\s+de\s+(?P<month>" + "|".join(_MONTHS) + r")\s+del?\s+(?P<year>\d{4})"
    r"|(?P<sign>[+−-]?)"
    rf"(?:(?P<prefix>{_CURRENCY}(?:\s*\$)?|US\$|[$€])\s*(?P<inner>[+−-]?))?"
    r"(?P<number>\d+(?:[.,:/-]\d+)*)"
    rf"(?:\s*(?P<suffix>%|{_CURRENCY}|d[oó]lares|euros))?"
    r")(?!\w)", re.I,
)
_COP = re.compile(r"(?P<pesos>\d{1,3}(?:\.\d{3})+|\d+)(?:,(?P<cents>\d{2}))?")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")


def _value(match: re.Match) -> tuple[str, str]:
    number = match["number"]
    prefix = "".join((match["prefix"] or "").upper().split())
    suffix = (match["suffix"] or "").upper()
    sign = (match["sign"] or "") + (match["inner"] or "")
    if match["day"] or (not (prefix or suffix or sign) and _ISO.fullmatch(number)):
        try:
            if match["day"]:
                month = 1 + _MONTHS.index(match["month"].lower())
                day = date(int(match["year"]), month, int(match["day"]))
            else:
                day = date.fromisoformat(number)
            return "date", day.isoformat()
        except ValueError:
            return "literal", match[0]
    if suffix == "%" and not prefix:
        return "percent", sign + number
    if not (prefix or suffix):
        # No reinterpretar identificadores, años o cantidades sin moneda como pesos.
        return "number", sign + number
    if prefix in {"", "$", "COP", "COP$"} and suffix in {"", "COP"}:
        # En algunas actas también aparece .00 tras grupos de miles separados
        # por punto. Admitirlo solo con moneda y grupos completos, sin redondear.
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+\.00", number):
            number = number[:-3]
        if amount := _COP.fullmatch(number):
            return "cop", sign + amount["pesos"].replace(".", "") + (amount["cents"] or "00")
    return "literal", match[0]


def claim_values(text: str) -> set[tuple[str, str]]:
    """No combinar componentes de fechas, importes o códigos de pasajes distintos."""
    return {_value(match) for match in _VALUE.finditer(text)}
