"""Una relación leída de una fila o un pasaje. No contiene el texto de la fuente."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Entry:
    doc_id: str
    locator: str
    refs: tuple[tuple[str, str], ...]
    receipt: str = ""
    paid_on: str = ""
    amount: str = ""
    paid: bool = False
    review: bool = False
