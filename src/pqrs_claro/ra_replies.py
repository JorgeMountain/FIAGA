"""Una contestación histórica literal entre repeticiones de una misma petición."""

import re
from collections import defaultdict

from .request_intent import _DELIVERY, _FUTURE, _INFORMATION
from .source_documents import _named_objects
from .source_scope import _plain_lexical_text, source_in_scope

_PETITION = re.compile(
    r"^[ \t]*(?:petici[oó]n|peticiones|solicitud(?:es)?|preguntas?)[ \t]*:?[ \t]*\r?\n",
    re.I | re.M,
)
_BOUNDARY = re.compile(
    r"^[ \t]*(?:(?:damos respuesta|respondemos|en respuesta|respuesta|contestaci[oó]n)"
    r" a (?:su|la) (?:solicitud|petici[oó]n|pregunta)|respuesta|contestaci[oó]n)"
    r"[.:]?[ \t]*(?:\n[ \t]*(?:primero|1)[.:][ \t]*)?$",
    re.I | re.M,
)
_ASK = re.compile(
    r"[¿?]|\b(?:solicit\w*|peticion(?:es)?|pregunt\w*|requier\w*|pido|pedimos|ruego|"
    r"quier\w*|dese\w*|por favor|agrade\w*|necesit\w*|sirv\w*|quisiera|debe(?:ra)?n?|"
    r"podria\w*|exij\w*|exig\w*|pide\w*|suplic\w*|insta(?:mos|n)?)\b"
)
_DECLARATION = re.compile(
    r"\b(?:es|son|estan?|fue|fueron|constan?|obran?|se [a-z]{3,}[aeo]n?|"
    r"han? [a-z]+(?:ado|ido|to|cho))\b"
)
_IDENTITY = (
    "source_id", "document_id", "collection_id", "case_id", "version", "sha256",
    "category", "title", "filename",
)
_MAX_SEQUENCES = 8


def _parts(group):
    """Reconstrucción solo para verificar el corte, jamás para publicar una cita."""
    first = group[0]
    if first["category"] != "historical_response" or not all(
        first.get(k) for k in ("source_id", "document_id", "collection_id")
    ):
        return None
    if len({row["chunk_id"] for row in group}) != len(group):
        return None
    if any(not row["quote"].strip() or len(row["quote"]) > 6500 for row in group):
        return None
    lines = first["quote"].splitlines()
    for left, right in zip(group, group[1:]):
        if not all(first.get(k) == right.get(k) for k in _IDENTITY):
            return None
        page, start = left.get("page"), right.get("line_start")
        if not page or not start:
            return None
        following = right["quote"].splitlines()
        if page == right.get("page") and left.get("line_end"):
            overlap = left["line_end"] - start + 1
            if overlap not in (0, 1, 2) or overlap >= len(following):
                return None
            if overlap and lines[-overlap:] != following[:overlap]:
                return None
            lines.extend(following[overlap:])
        elif right.get("page") == page + 1 and start == 1:
            lines.extend(following)
        else:
            return None
    text = "\n".join(lines)
    heading = _PETITION.search(text, 0, 384)
    boundary = _BOUNDARY.search(text, heading.end()) if heading else None
    if not boundary:
        return None
    request = text[heading.end():boundary.start()].strip()
    reply = text[boundary.end():].strip()
    # La declaración completa tiene que estar en un único pasaje original.
    if request and reply and reply in "\n".join(group[-1]["quote"].splitlines()):
        return request, reply
    return None


def _declaration(quote, ref):
    # No rescatar un nuevo mandato, una pregunta ni otra edición del mismo acto.
    text = _plain_lexical_text(quote)
    if any(pattern.search(text) for pattern in (_ASK, _DELIVERY, _FUTURE, _INFORMATION)):
        return False
    if not _DECLARATION.search(text):
        return False
    return any(item["text"] == ref["text"] for item in _named_objects(quote))


def _allowed(request, row):
    return (
        source_in_scope(request, row)
        and row.get("validity") != "superseded"
        and row.get("is_latest", True)
        and row.get("extraction_status", "ready") in ("ready", "partial")
    )


class ReplyIndex:
    """Se alimenta durante el recorrido de ReferenceIndex, sin copiar las citas."""

    def __init__(self):
        self._sequences = defaultdict(list)

    def consider(self, rows, i):
        if not _PETITION.search(rows[i]["quote"], 0, 384):
            return
        for stop in range(i + 1, min(i + 3, len(rows)) + 1):
            group = tuple(rows[i:stop])
            parts = _parts(group)
            if parts:
                key = hash(parts[0])
                if len(self._sequences[key]) < _MAX_SEQUENCES:
                    self._sequences[key].append(group)
                break

    def supplement(self, request, result, ref):
        """Reemplaza como máximo una copia redundante. El origen sigue siendo histórico."""
        from .source_ra import channel

        text = (request.get("description") or "").strip().replace("\r\n", "\n")
        candidates = self._sequences.get(hash(text))
        if not text or not candidates:
            return
        repeats = [
            i for i, row in enumerate(result)
            if row.get("retrieval_channel") == "ra_H"
            and row["category"] in ("historical_attachment", "historical_petition")
            and row.get("source_id") and row.get("document_id")
            and row["quote"].strip().replace("\r\n", "\n") == text and _allowed(request, row)
            and ref["kind"] not in _plain_lexical_text(
                f"{row.get('title', '')} {row.get('filename', '')}"
            )
        ]
        if any(len({result[i][key] for i in repeats}) < 2 for key in ("source_id", "document_id")):
            return
        if len(result) == 24 and repeats[-1] < 8:
            return
        if not any(item["text"] == ref["text"] for item in _named_objects(text)):
            return
        for group in candidates:
            # Verificar la cita completa incluso ante colisiones de hash.
            if not all(_allowed(request, r) for r in group):
                continue
            parts = _parts(group)
            if not parts or parts[0] != text or not _declaration(parts[1], ref):
                continue
            answer = group[-1]
            if any(row["chunk_id"] == answer["chunk_id"] for row in result):
                return
            fresh = {**answer, "retrieval_channel": f"ra_{channel(answer)}_answer"}
            if len(result) < 24:
                result.append(fresh)
            else:
                result[repeats[-1]] = fresh
            return
