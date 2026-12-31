"""Pistas administrativas para cotejo local. No acreditan identidad ni constituyen citas."""

import re
from dataclasses import dataclass

from .dossier_conflicts import office_header, office_identifiers
from .secop_preparation import is_constancia
from .source_scope import _plain_lexical_text, source_in_scope, tokenize

# No interpretar "04­2204" como "042204", ni un año suelto como número de oficio.
_DASH = re.compile(r"[\u00ad‐‑‒–—−]")
_NUMBERED = re.compile(
    r"\b(oficio|acta|resolucion|acuerdo|convocatoria|anexo|adjunto|radicado)\s+"
    r"(?:(rectoral|decanal|superior|academico|administrativa)\s+)?"
    r"(?:(?:no\.?|n\.?[º°o]\.?|nro\.?|numero|#)\s*)?"
    r"(\d{1,12}(?:-\d{1,12}){0,3})(?![\w/-])"
    r"(?:\s*(?:(?:de|del)\s+|\(\s*|(?=\d{1,2}[/.-]))"
    r"(?:\d{1,2}\s+de\s+[a-z]+\s+de\s+|(?:\d{1,2}[/.-]){2})?((?:19|20)\d{2})\b)?"
)
_GENERIC = frozenset(
    "solicito solicitud informar indicar informe para sobre favor adjunto remitir copia "
    "documentos documento certificacion certificar anexo anexos respuesta universidad".split()
)
_HISTORICAL = {"historical_attachment", "historical_response"}
_NORMS = {"institutional_norm", "national_norm"}
_LISTING = re.compile(r"\b(?:anexo|adjunto|archivo)\s*(?:n[º°o]\.?\s*)?\d+|\.(?:pdf|docx?)\b")


def _plain(text):
    return " ".join(_plain_lexical_text(_DASH.sub("-", text)).split())


def _references(text):
    named = dict.fromkeys(m.groups("") for m in _NUMBERED.finditer(text))
    for key in office_identifiers(text):
        if not any(r[2] == key for r in named):
            named[("oficio", "", key, "")] = None
    return tuple(named)


def _words(text):
    return {s for s in tokenize(text) if len(s) >= 4 and s not in _GENERIC}


def _eligible(request, row):
    meta = row.get("retrieval_metadata") or {}
    return (
        row.get("category") in {"case_evidence", *_HISTORICAL, *_NORMS}
        and source_in_scope(request, row)
        and (row["category"] != "case_evidence" or row.get("case_id") == request["case_id"])
        and row.get("is_latest") is True and row.get("sha256") and row.get("source_id")
        and row.get("chunk_id") and row.get("quote") and row.get("method") == "native"
        and row.get("extraction_status", "ready") == "ready" and not row.get("needs_review")
        and all(type(row.get(k)) is int for k in ("page", "line_start", "line_end"))
        and row["page"] > 0 and 0 < row["line_start"] <= row["line_end"]
        and not row.get("sheet_name") and not row.get("tabular_query")
        and not is_constancia(row) and row.get("retrieval_channel") != "secop_ii"
        and not meta.get("review_only") and not meta.get("row_example")
        and "superseded" not in (row.get("validity"), meta.get("catalog_validity"))
    )


def _contains(row, loc):
    return (row["source_id"] == loc["source_id"] and row["page"] == loc["page"]
            and row["line_start"] <= loc["line_start"] <= loc["line_end"] <= row["line_end"])


def _reply_header(row):
    """Solo priorizar un oficio si el propio original se identifica como respuesta."""
    if row["category"] != "case_evidence" or row["page"] != 1 or row["line_start"] != 1:
        return False
    header = office_header(dict(number=1, text=row["quote"], method="native", needs_review=False))
    return bool(header and header[2] and header[2][1].startswith("respuesta"))


@dataclass(frozen=True)
class AdministrativeProbe:
    query: str
    references: tuple
    locations: tuple
    words: set
    allowed: set | None

    def _locations_in(self, row):
        # Revalidar el tramo original. El mapa nunca aporta texto al lector.
        if row["category"] != "case_evidence":
            return
        for loc in self.locations:
            if _contains(row, loc):
                start = loc["line_start"] - row["line_start"]
                end = loc["line_end"] - row["line_start"] + 1
                yield loc, _plain(" ".join(row["quote"].splitlines()[start:end]))

    def has_topic(self, row):
        return any(loc["kind"] == "tema" and _plain(loc["reference"]) in line
                   for loc, line in self._locations_in(row))

    def _score(self, row, replies):
        own = row["category"] == "case_evidence"
        if own and self.allowed is not None and row["source_id"] not in self.allowed:
            return None
        located = list(self._locations_in(row))
        if not self.references and not located:
            return None
        text = _plain(row["quote"])
        if self.references and not any(ref[2] in text for ref in self.references):
            return None
        shared = self.words & _words(text)
        reply = (row["source_id"], row["sha256"]) in replies
        body = not any(_LISTING.search(line) for _, line in located)
        if not self.references:
            # Una pista temática nunca cruza de expediente ni se propaga a sus demás anexos.
            if any(_plain(loc["reference"]) in line
                   and len(shared - _words(loc["reference"])) >= 2 for loc, line in located):
                return body, reply, len(shared)
            return None
        found = _references(text)
        for kind, qualifier, number, year in self.references:
            if kind in {"anexo", "adjunto"} and not own:
                continue
            if row["category"] in _NORMS and kind not in {"resolucion", "acuerdo"}:
                continue
            pinned = [ref for loc, line in located
                      if loc["kind"] == kind and loc["reference"] == number
                      for ref in _references(line) if ref[0] == kind]
            matches = pinned or [r for r in found if r[0] == kind]
            if not matches or any(n != number or (q and qualifier and q != qualifier)
                                  or (y and year and y != year) for _, q, n, y in matches):
                continue
            if any(k == kind and n == number and y and year and y != year
                   for k, _, n, y in found):
                continue
            # Un consecutivo corto sin año, fuera de la PQRS, no identifica un antecedente.
            if not own and ("-" not in number and not year and len(number) < 5
                            or any((year and y != year) or (qualifier and q != qualifier)
                                   for _, q, _, y in matches)):
                continue
            if own and not pinned and any(year and y != year for _, _, _, y in matches):
                continue
            return 2 if pinned else 1, body, reply, len(shared)
        return None

    def select(self, request, rows, candidates, seen):
        quotes = {" ".join(c.get("quote", "").split()) for c in candidates}
        ranked = []
        seen_ids = set(seen)
        eligible = [r for r in rows if _eligible(request, r)]
        replies = {(r["source_id"], r["sha256"]) for r in eligible if _reply_header(r)}
        for row in eligible:
            if row.get("chunk_id") in seen_ids:
                continue
            seen_ids.add(row["chunk_id"])
            score = self._score(row, replies)
            if score is not None:
                ranked.append((score, row))
        selected, used = [], set()
        for _, row in sorted(ranked, key=lambda pair: pair[0], reverse=True):
            quote = " ".join(row["quote"].split())
            if row["sha256"] in used or quote in quotes:
                continue
            selected.append(row)
            used.add(row["sha256"])
            quotes.add(quote)
            if len(selected) == 2:
                break
        return selected


def administrative_probe(request, document_map=None):
    """Solo el texto original de este punto puede iniciar la consulta local."""
    if not request.get("case_id"):
        return None
    own = _plain(" ".join(
        ref.get("quote") or "" for ref in request.get("source_refs", [])
        if not ref.get("needs_review") and ref.get("method", "native") == "native"
    ))
    if not own:
        return None
    refs = _references(own)
    locations, allowed = (), None
    if document_map is not None:
        if document_map.get("case_id") != request["case_id"]:
            return None
        allowed = {d["source_id"] for d in document_map["documents"]
                   if d["status"] == "readable"}
        locations = tuple(
            loc for r in document_map["requests"] if r["request_id"] == request["id"]
            for loc in r["locations"] if loc["source_id"] in allowed
            and (loc["kind"] != "tema" or _plain(loc["reference"]) in own)
        )
    if refs:
        query = " ".join(part for ref in refs[:3] for part in ref if part)
    else:
        locations = tuple(loc for loc in locations if loc["kind"] == "tema")
        if not locations:
            return None
        query = " ".join(dict.fromkeys(loc["reference"] for loc in locations))
    return AdministrativeProbe(query, refs[:3], locations, _words(own), allowed)
