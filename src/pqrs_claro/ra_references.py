"""Conservar originales numerados que pueden quedar detrás de copias de la pregunta."""

import re
from collections import defaultdict

from .ra_replies import ReplyIndex
from .source_documents import (
    _DOCUMENT_KIND_SET,
    _named_objects,
    _numbered_header_identity,
    document_matches,
    referenced_document,
)
from .source_scope import _EVIDENCE_CATEGORIES, _plain_lexical_text, source_in_scope

_PAGE = re.compile(r"\b(?:pagina|pag\.)\s*(\d{1,4})\b")
_LITERAL = re.compile(r"""\bliteral\s+["'«]?([a-z])\b""")
_NUMBER = re.compile(r"(?<![a-z0-9])\d+(?![a-z0-9])")
_CATEGORIES = _EVIDENCE_CATEGORIES - {"historical_petition"}


def _key(number):
    """El nombre de un oficio puede contener solo el consecutivo central."""
    parts = number.split("-")
    if re.search(r"[a-z]", number):
        return parts[0]
    return parts[-2] if len(parts) > 1 and len(parts[-1]) == 4 else parts[-1]


def _references(request):
    description = request.get("description") or ""
    title = request.get("title") or ""
    if not any(c.isdigit() for c in description + title):
        return "", []
    # Un título abreviado no abre una búsqueda sin año. En el texto original sí
    # se admiten dos ediciones expresas con el mismo consecutivo.
    references = _named_objects(description.replace("\u00ad", ""))
    seen = {(obj["kind"], _key(obj["number"])) for obj in references}
    references.extend(obj for obj in _named_objects(title.replace("\u00ad", ""))
                      if (obj["kind"], _key(obj["number"])) not in seen)
    return description + "\n" + title, [
        obj for obj in references if obj["kind"] in _DOCUMENT_KIND_SET
    ]


def _eligible(request, row):
    return (
        source_in_scope(request, row)
        and row["category"] in _CATEGORIES
        and row.get("validity") != "superseded"
        and row.get("is_latest", True)
        and row.get("extraction_status", "ready") in ("ready", "partial")
        and (row.get("quote") or "").strip()
    )


def _matches(request, row, ref, mail):
    kind, number = ref["kind"], ref["number"]
    if not _eligible(request, row):
        return False
    if mail:
        name = _plain_lexical_text(f"{row.get('title', '')} {row.get('filename', '')}")
        return bool(re.search(rf"(?<![\d-]){re.escape(number)}(?![\d-])", name)) and (
            document_matches(request, row, "correo", document_number=number)
        )
    if not document_matches(request, row, kind, document_number=number):
        return False
    # No tomar el año ni el tipo de otro acto mencionado en el cuerpo.
    header = _numbered_header_identity(row, kind)
    if header:
        if header["number"] != number:
            return False
        if ref["year"] and header["year"] != ref["year"]:
            return False
        if not set(ref["modifiers"]).issubset(header["modifiers"]):
            return False
    elif kind not in {"oficio", "respuesta"} or ref["year"] or ref["modifiers"]:
        return False
    allowed_numbers = {number, _key(number)}
    if kind in {"oficio", "respuesta"} and number.count("-") >= 2:
        allowed_numbers.add("-".join(number.split("-")[-2:]))
    for field in ("title", "filename"):
        name = (row.get(field) or "").replace("_", " ")
        named = next((item for item in _named_objects(name) if item["kind"] == kind), None)
        if named and (
            named["number"] not in allowed_numbers
            or (ref["year"] and named["year"] and named["year"] != ref["year"])
            or (ref["modifiers"] and named["modifiers"] and named["modifiers"] != ref["modifiers"])
        ):
            return False
    return True


def _location(text, rows):
    """El rango de página y el literal no se transfieren entre referencias."""
    plain = _plain_lexical_text(text)
    pages = {int(p) for p in _PAGE.findall(plain)}
    letters = set(_LITERAL.findall(plain))
    if len(pages) > 1 or len(letters) > 1 or not (pages or letters):
        return None
    marker = None
    if letters:
        letter = letters.pop()
        marker = re.compile(rf"(?im)^\s*(?:\(\s*{letter}\s*\)|{letter}\s*[.)])\s+")
    return next((row for row in rows
                 if (not pages or row.get("page") in pages)
                 and (not marker or marker.search(row["quote"]))), None)


class ReferenceIndex:
    """Índice inmutable del ámbito autorizado. No guarda consultas ni copia textos."""

    def __init__(self, rows):
        documents = {}
        self._lookup = defaultdict(list)
        self._replies = ReplyIndex()
        for i, row in enumerate(rows):
            if row["category"] == "historical_response":
                self._replies.consider(rows, i)
            source = row["source_id"]
            if source not in documents:
                name = _plain_lexical_text(f"{row.get('title', '')} {row.get('filename', '')}")
                numbers = set(_NUMBER.findall(name))
                kinds = set(re.findall(r"[a-z]+", name)) & _DOCUMENT_KIND_SET
                documents[source] = [] if numbers and kinds else None
                for kind in kinds:
                    for number in numbers:
                        self._lookup[kind, number].append(documents[source])
            if documents[source] is not None:
                documents[source].append(row)

    def supplement(self, request, selected):
        """Añade solo citas ausentes. Los ocho primeros lugares conservan su orden."""
        from .source_ra import channel

        result = list(selected[:24])
        text, references = _references(request)
        if not references:
            return result
        desired = {}
        requested = referenced_document(request)
        wants_mail = requested == "correo"
        for ref in references:
            key = ref["kind"], _key(ref["number"])
            mail = wants_mail and ref["kind"] == "oficio"
            for rows in self._lookup.get(key, ()):
                header = rows[0]
                if not _matches(request, header, ref, mail):
                    continue
                if len(references) == 1 and not mail:
                    target = _location(text, rows)
                    if target and _eligible(request, target):
                        desired[target["chunk_id"]] = target
                desired[header["chunk_id"]] = header
                break
        present = {row["chunk_id"] for row in result}
        additions = [row for key, row in desired.items() if key not in present]
        for i in range(len(result) - 1, 7, -1):
            if len(result) + len(additions) <= 24:
                break
            if (result[i]["chunk_id"] not in desired
                    and not result[i].get("retrieval_channel", "").endswith(
                        ("_requirement", "_reference", "_calendar", "_answer")
                    )):
                result.pop(i)
        for row in additions[:24 - len(result)]:
            result.append({**row, "retrieval_channel": f"ra_{channel(row)}_reference"})
        if len(references) == 1 and requested == references[0]["kind"]:
            self._replies.supplement(request, result, references[0])
        return result
