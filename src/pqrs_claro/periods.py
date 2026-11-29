"""Canonical period parsing and normalization (YYYY-N) shared by catalog, retrieval and OCR."""

from __future__ import annotations

import re

# Supports ASCII hyphen (-), slash (/), Unicode hyphens/dashes (‐ ‑ ‒ – — ―) and minus (−).
PERIOD_SEP_CLASS = r"[-/\u2010-\u2015\u2212]"
PERIOD_RE = re.compile(
    rf"(?<!\d)((?:19|20|21)\d{{2}})\s*{PERIOD_SEP_CLASS}\s*([1-4])"
    rf"(?![\d/\-\u2010-\u2015\u2212])"
)
PERIOD_FULL_RE = re.compile(
    rf"^\s*((?:19|20|21)\d{{2}})\s*{PERIOD_SEP_CLASS}\s*([1-4])\s*$"
)


def normalize_period_token(value: str) -> str:
    """Normalize a standalone period token (e.g. '2027–2', '2027/2', '2027 - 2') to '2027-2'."""
    match = PERIOD_FULL_RE.match(str(value or ""))
    if match:
        return f"{match[1]}-{match[2]}"
    return str(value or "")


def extract_periods_list(text: str) -> list[str]:
    """Extract normalized YYYY-N periods in order of appearance."""
    if not text:
        return []
    return [f"{year}-{term}" for year, term in PERIOD_RE.findall(str(text))]


def extract_periods(text: str) -> frozenset[str]:
    """Extract the unique set of normalized YYYY-N periods."""
    return frozenset(extract_periods_list(text))
