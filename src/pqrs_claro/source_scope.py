"""Permisos documentales y normalización para comprobaciones de evidencia."""

import re
import unicodedata
from typing import Any

# Las palabras de trámite suelen aparecer en todas las peticiones y no discriminan
# documentos. Se conservan negaciones, números y términos propios del asunto.
_STOPWORDS = frozenset(
    "a al algo ante asi bajo cada como con cual cuales cuando de del desde donde el ella "
    "ellos en entre era es esa ese esta este estos estas fue ha hasta hay la las le les "
    "lo los me mi mis o para por que quien se ser si sobre son su sus un una uno unos "
    "unas y ya yo solicitud solicitudes solicito solicitar solicitan favor porfavor "
    "atentamente cordialmente informar indique indicar informacion "
    "respetuosamente".split()
)
HISTORICAL_CATEGORIES = frozenset(
    {"historical_response", "historical_petition", "historical_attachment"}
)
_EVIDENCE_CATEGORIES = (
    frozenset({"national_norm", "institutional_norm", "case_evidence"}) | HISTORICAL_CATEGORIES
)
# Preserve every Unicode character whose combining class is zero.
_COMBINING_MARKS = dict.fromkeys(
    code for code in range(0x110000) if unicodedata.combining(chr(code))
)
_COMMON_MARKS = re.compile("[" + "".join(
    chr(code) for code in range(0x300, 0x370) if code in _COMBINING_MARKS
) + "]")
_NON_ASCII_RUNS = re.compile(r"[^\x00-\x7f]+")
_LEXICAL_RUNS = re.compile(r"[a-z]+|[0-9]+")


def _strip_run_marks(match):
    return match[0].translate(_COMBINING_MARKS)


def _plain_lexical_text(text):
    normalized = unicodedata.normalize("NFKD", text.casefold())
    if normalized.isascii():
        return normalized
    # Strip the common accent block first. Other scripts and non-ASCII
    # punctuation still use the complete combining-class table.
    plain = _COMMON_MARKS.sub("", normalized)
    return plain if plain.isascii() else _NON_ASCII_RUNS.sub(_strip_run_marks, plain)


def source_in_scope(request: dict[str, Any], source: dict[str, Any]) -> bool:
    """Una colección histórica solo es visible tras vincularla al expediente.

    El filtro también cubre normas guardadas en una colección. Ausencia de case_id
    en una fuente histórica nunca la convierte en una fuente pública compartida.
    """
    collection_id = source.get("collection_id")
    allowed = request.get("allowed_collection_ids", [])
    if not isinstance(allowed, (list, tuple, set, frozenset)):
        allowed = []
    if collection_id and collection_id not in allowed:
        return False
    if source.get("category") in HISTORICAL_CATEGORIES and not collection_id:
        return False
    return "case_id" not in request or source.get("case_id") in (None, request["case_id"])


def tokenize(text: str) -> list[str]:
    """Normaliza mayúsculas y tildes; no simula comprensión semántica."""
    # The two alternatives directly split at the same ASCII letter/digit boundaries.
    return [
        token for token in _LEXICAL_RUNS.findall(_plain_lexical_text(text))
        if token not in _STOPWORDS and (len(token) > 1 or token.isdigit())
    ]
