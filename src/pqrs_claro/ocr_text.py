"""Valida la existencia de texto OCR sin modificar la transcripción original."""

import re
import unicodedata

_PLACEHOLDER = re.compile(
    r"\[\s*(?:ilegible|p[áa]gina\s+en\s+blanco|sin\s+texto|texto\s+ilegible)\s*\]",
    re.IGNORECASE,
)


def has_ocr_text(text: object) -> bool:
    """La puntuación y los marcadores sin contenido no acreditan una lectura."""
    if not isinstance(text, str):
        return False
    visible = _PLACEHOLDER.sub("", unicodedata.normalize("NFC", text))
    return any(char.isalnum() for char in visible)
