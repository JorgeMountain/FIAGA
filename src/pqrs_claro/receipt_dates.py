"""Distinguir la recepción registrada del encabezado del escrito y del corte de consulta."""

import re
from datetime import date

from .source_validity import case_reference_date, parse_date_text


def recorded_receipt(case, reference_date):
    """La carga de una copia por sí sola nunca acredita la fecha de recepción."""
    if case_reference_date({**case, "created_at": None}) or (
        case.get("created_at") and reference_date != case_reference_date(case)
    ):
        return reference_date
    return None


_REQUEST = r"(?:la |esta |su |nuestra |tu |presente |la presente )?(?:solicitud|petici[oó]n|pqrsd?)"
_LABEL = re.compile(
    rf"\b(?:(?:fecha de )?radicaci[oó]n(?: de {_REQUEST})?"
    rf"|(?:fecha de )?recepci[oó]n de {_REQUEST}"
    r"|fecha de recepci[oó]n|(?:^|(?<=[.:;]))\s*recepci[oó]n(?=:)"
    rf"|{_REQUEST} (?:(?:fue|se) )?(?:radicada|recibida|radic[oó]|recibi[oó]))"
    r"[,:( –—-]*\b(?:(?:es|fue|del|de fecha) )?(?:el |la del )?(?:d[ií]a )?"
    r"(?P<day>\d{4}-\d{2}-\d{2}|\d{1,2}[/.-]\d{1,2}[/.-]\d{4}"
    r"|\d{1,2} de [a-záéíóú]+ del? \d{4})\b",
    re.I,
)
RECEIPT_REVIEW = (
    "Cotejar la fecha de recepción de la petición con el registro del expediente. "
    "La fecha del escrito no acredita la radicación."
)
_RECEIPT_CUTOFF = re.compile(
    r"\b(?:fecha|d[ií]a|momento)\s+(?:de (?:la |su )?|en que se )"
    r"(?:recepci[oó]n|radicaci[oó]n|recibi[oó]|radic[oó])\b"
    rf"(?=\s+de {_REQUEST}\b|(?!\s+(?:del?|de la)\b))"
    r"|\bal (?:recibir|radicar)(?:se)? (?:la |esta |su )?(?:petici[oó]n|solicitud|pqrsd?)\b",
    re.I,
)


def needs_receipt_cutoff(text):
    """La fecha de un documento aportado no sustituye la recepción de la petición."""
    return bool(_RECEIPT_CUTOFF.search(" ".join(text.split())))


def mentions_receipt(text, received):
    """Exigir una atribución explícita, no una fecha suelta dentro del intervalo."""
    return bool(received and _LABEL.search(" ".join(text.split()))
                and not receipt_conflict(text, received))


def receipt_conflict(text, received):
    """Validar solo fechas explícitamente atribuidas a la recepción de esta petición."""
    for match in _LABEL.finditer(" ".join(text.split())):
        value = match["day"]
        try:
            if re.fullmatch(r"\d{1,2}[/.-]\d{1,2}[/.-]\d{4}", value):
                d, m, y = map(int, re.split(r"[/.-]", value))
                parsed = date(y, m, d).isoformat()
            else:
                span = parse_date_text(value)
                if not span or span[0] != span[1]:
                    return True
                parsed = span[0].isoformat()
        except ValueError:
            return True
        if parsed != received:
            return True
    return False
