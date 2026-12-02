"""Piloto de recuperación de evidencia en un inciso o una fila que continúa una página."""

import re
import unicodedata
from collections import defaultdict

from pqrs_claro.periods import extract_periods
from pqrs_claro.source_retrieval import (
    _eligible_chunks,
    _extract_full_dates,
    _passage_signal_kinds,
    _requirement_data_kinds,
    _requirement_substantive_terms,
    _terms_matched,
)


def plain(text):
    return " ".join(
        unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower().split()
    )


_UNIT = re.compile(r"\b(?:facultad|sede|campus|departamento|programa|escuela) (?:de |del )?")
_ITEM = re.compile(r"\b(articulo|fase|paso|etapa|numeral|inciso|seccion|capitulo)\s+(\d+[a-z]?)\b")
_ITEM_START = re.compile(
    r"^[\s•●▪*\-–]*(art[ií]culo|fase|paso|etapa|numeral|inciso|secci[oó]n|cap[ií]tulo)\s+(\d+[a-z]?)\b",
    re.I,
)
_COLUMNS = re.compile(r"\s{2,}|\s*\|\s*")
_DAY = re.compile(r"\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}")
_SLOT_CHANNELS = {"lexical", "context", "semantic"}
_ACT = re.compile(
    r"\b(resolucion|acuerdo|decreto|ordenanza|acta|ley|circular)"
    r"\s+(?:(?:[a-z]+)\s+){0,5}?(\d{1,6})\b"
)


def act_ids(text):
    # The day of a meeting ('acta del 7 de mayo') is not its document number.
    return [
        (m[1], str(int(m[2])))
        for m in _ACT.finditer(plain(text))
        if not re.match(r" de [a-z]{3,}", plain(text)[m.end() :])
    ]


def preparar(index):
    if hasattr(index, "_vecinos_de_pagina"):
        return index._vecinos_de_pagina
    pages = defaultdict(list)
    for row in index.chunks:
        key = tuple(row.get(k) for k in ("source_id", "document_id", "version", "sha256", "page"))
        if all(key):
            pages[key].append(row)
    pairs = {}
    for rows in pages.values():
        rows.sort(key=lambda r: (r["line_start"], r["line_end"]))
        for a, b in zip(rows, rows[1:]):
            if (
                a["line_start"] < b["line_start"] <= a["line_end"] + 1
                and b["line_end"] > a["line_end"]
            ):
                pairs[a["chunk_id"]] = (a, b)
    index._vecinos_de_pagina = pairs
    return pairs


def section_match(items, anchor_lines, new_lines, terms, kinds):
    # Follow a section only until the next section at the same level.
    wanted_levels = {label for label, _ in items}
    active = None
    for line in anchor_lines:
        match = _ITEM_START.match(line)
        if match and plain(match[1]) in wanted_levels:
            active = (plain(match[1]), match[2].lower())
    blocks = []
    current = []
    for line in new_lines:
        match = _ITEM_START.match(line)
        if match and plain(match[1]) in wanted_levels:
            if current:
                blocks.append(" ".join(current))
                current = []
            active = (plain(match[1]), match[2].lower())
        if active in items:
            current.append(line)
    if current:
        blocks.append(" ".join(current))
    return max(
        (
            len(_terms_matched(terms, _requirement_substantive_terms(block)))
            for block in blocks
            if kinds <= _passage_signal_kinds(block)
        ),
        default=0,
    )


def table_match(focus, terms, kinds, anchor_lines, new_lines):
    if not kinds:
        return 0
    # After text extraction, table cells can be either on one line or one per line.
    # Vertical dates belong to their preceding row label, bounded by the next label.
    column_lines = [line.strip() for line in anchor_lines if line.strip()]
    named_units = bool(_UNIT.search(focus))
    score = 0
    if named_units:
        first_value = next((n for n, cell in enumerate(column_lines) if _DAY.fullmatch(cell)), None)
        header = (
            " ".join(column_lines[max(0, first_value - 16) : first_value - 1])
            if first_value
            else ""
        )
        for pos, line in enumerate(new_lines):
            label = plain(line).rstrip(".:")
            if not _UNIT.match(label) or f" {label} " not in f" {focus.rstrip(' ?.,')} ":
                continue
            values = []
            for other in new_lines[pos + 1 :]:
                if not other.strip():
                    continue
                if not _DAY.fullmatch(other.strip()):
                    break
                values.append(other.strip())
            if values and kinds <= _passage_signal_kinds(" ".join(values)):
                # Require a requested field in the header as well as the entity in the row.
                row_terms = _requirement_substantive_terms(label)
                header_matches = _terms_matched(
                    terms - row_terms - {"fecha", "desde", "hasta"},
                    _requirement_substantive_terms(header),
                )
                if header_matches:
                    score = max(score, len(row_terms) + len(header_matches))
        if score:
            return score
    if not any(len(_COLUMNS.split(line)) >= 2 for line in column_lines[-6:]):
        return 0
    for line in new_lines:
        cells = _COLUMNS.split(line.strip())
        if len(cells) < 2 or not kinds <= _passage_signal_kinds(" ".join(cells[1:])):
            continue
        label = _requirement_substantive_terms(cells[0])
        matches = _terms_matched(label, terms)
        if named_units and (not _UNIT.match(plain(cells[0])) or plain(cells[0]) not in focus):
            continue
        if label and matches == label and len(matches) >= 2:
            score = max(score, len(matches))
    return score


def aplicar(request, encontrados, index, limit=24):
    limit = max(0, min(24, limit))
    selected = _eligible_chunks(request, encontrados)[:limit]
    query = " ".join(dict.fromkeys(str(request.get(k) or "") for k in ("title", "description")))
    focus = query.split("¿", 1)[-1].split("?", 1)[0]
    terms = _requirement_substantive_terms(focus)
    kinds = _requirement_data_kinds(focus)
    items = set(_ITEM.findall(plain(query)))
    if not selected or not terms or (not kinds and not items):
        return selected
    query_dates = _extract_full_dates(query)
    periods = extract_periods(query)
    # Match an explicitly requested instrument against its own caption.
    declared = set(act_ids(query))
    if len(declared) > 1 or len(items) > 1:
        return selected
    pairs = preparar(index)
    by_id = {hit["chunk_id"] for hit in selected}
    proposals = []
    for pos, hit in enumerate(selected[:8]):
        pair = pairs.get(hit["chunk_id"])
        if not pair:
            continue
        anchor, candidate = pair
        identity = (
            "source_id",
            "document_id",
            "version",
            "sha256",
            "page",
            "line_start",
            "line_end",
            "quote",
        )
        if (
            candidate["chunk_id"] in by_id
            or len(_eligible_chunks(request, pair)) != 2
            or any(hit.get(k) != anchor.get(k) for k in identity)
        ):
            continue
        caption = " ".join(str(anchor.get(k) or "") for k in ("title", "filename"))
        dates = _extract_full_dates(caption)
        if declared:
            primary = act_ids(caption)
            _, number = next(iter(declared))
            cap_ids = {str(int(n)) for n in re.findall(r"\d+", caption)}
            if (primary and primary[0] not in declared) or (not primary and number not in cap_ids):
                continue
        if query_dates and not dates & query_dates:
            continue
        cover = set(extract_periods(caption))
        compact = re.match(r"^\s*((?:19|20)\d{2})([12])\D", caption)
        if compact:
            cover.add("-".join(compact.groups()))
        if not cover:
            cover = set(extract_periods(anchor["quote"]))
        if periods and not periods.intersection(cover):
            continue
        overlap = max(0, anchor["line_end"] - candidate["line_start"] + 1)
        head = anchor["quote"].splitlines()
        fresh = candidate["quote"].splitlines()[overlap:]
        if periods and extract_periods(" ".join(fresh)) - periods:
            continue
        if items:
            match = section_match(items, head, fresh, terms, kinds)
        else:
            match = table_match(plain(focus), terms, kinds, head, fresh)
        if match >= 2:
            proposals.append(((match, -pos), anchor, candidate))
    if not proposals:
        return selected
    _, anchor, candidate = max(proposals, key=lambda entry: entry[0])
    addition = dict(
        candidate, adjacent_to=anchor["chunk_id"], retrieval_channel="structural_evidence"
    )
    if len(selected) < limit:
        return [*selected, addition]
    linked = {r.get("adjacent_to") for r in selected}
    for pos in reversed(range(8, len(selected))):
        hit = selected[pos]
        if (
            hit.get("retrieval_channel") in _SLOT_CHANNELS
            and not hit.get("document_identity_rank")
            and not hit.get("adjacent_to")
            and hit["chunk_id"] not in linked
        ):
            selected[pos] = addition
            break
    return selected
