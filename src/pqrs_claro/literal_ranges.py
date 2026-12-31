"""Materializar citas del lote ya autorizado, incluso si se presentó anonimizado.

Los alias y las líneas son locales a la petición. Una cita literal no acredita la
interpretación de la norma ni sustituye los controles institucionales de entrega.
"""

import hashlib
import json
import re

_MARK = re.compile(r"\[([1-9][0-9]{0,4})\]")
_STOP = re.compile(r"""[.!?][»”’"')\]]*$""")
_EXCEPTION = re.compile(
    r"^(?:salvo|excepto|a menos que|a excepci[oó]n|sin embargo|no obstante|"
    r"se except[uú]a[n]?|se excluye[n]?|siempre que|a condici[oó]n de|"
    r"lo anterior no|esta (?:regla|disposici[oó]n) no)\b", re.I,
)
_HEADING = re.compile(r"^(?:art[ií]culo|cap[ií]tulo|t[ií]tulo)\s+(?:\d|[IVXL]+\b)", re.I)
_DANGLING = re.compile(
    r"(?:[,;:\-(/]|\b(?:no|ni|de|con|el|la|para|salvo|excepto|y|o|en ning[uú]n caso|"
    r"a menos que|a excepci[oó]n de|siempre que|sin perjuicio de))$", re.I,
)
_SEAL = "_literal_range_seal"


def _valid(n):
    return type(n) is int and 0 < n < 100000


def _window(row, n, limits):
    if limits is None:
        return 1, len(row["quote"].splitlines())
    return limits.get(n) if isinstance(limits, dict) else None


def _digest(n, row, limits):
    # La fuente y la edición se vinculan al texto efectivamente mostrado. No
    # comparar la huella de un PDF con la del texto parcial o anonimizado.
    fields = ("source_id", "document_id", "version", "sha256", "extraction_revision",
              "chunk_id", "case_id", "collection_id", "category", "page", "line_start",
              "line_end", "quote", "title", "validity", "review_status", "is_latest",
              "needs_review", "extraction_status", "method")
    payload = [n, _window(row, n, limits), [row.get(k) for k in fields],
               row.get("retrieval_metadata")]
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def seal_ranges(candidates, limits=None):
    """Sellar una copia del lote antes de invocar al lector, tras la anonimización."""
    return {n: {**row, _SEAL: _digest(n, row, limits)} for n, row in candidates.items()}


def _line_count_matches(row, lines, proof):
    size = row["line_end"] - row["line_start"] + 1
    if size == len(lines):
        return True
    # La vista del corpus une las líneas originales con LF. Al terminar en
    # una línea vacía, splitlines() omite esa última posición. Contarla solo
    # para cotejar la metadata verificada, nunca como una línea citable.
    return (
        _SEAL in row and proof.get("literal") is True and proof.get("public_norm") is True
        and size == len(lines) + 1 and row["quote"].endswith("\n")
        and size == len(row["quote"].split("\n"))
        and row["chunk_id"] == (
            f"{row['source_id']}:{row['page']}:{row['line_start']}:{row['line_end']}"
        )
    )


def _metadata_ok(row, lines):
    meta = row.get("retrieval_metadata") or {}
    if not isinstance(meta, dict):
        return False
    proof = meta.get("passage_confidence") or {}
    return (
        isinstance(proof, dict)
        and all(isinstance(row.get(k), str) and row[k].strip()
                for k in ("source_id", "document_id", "chunk_id"))
        and re.fullmatch(r"[a-f0-9]{64}", str(row.get("sha256") or ""))
        and all(type(row.get(k)) is int and row[k] > 0
                for k in ("page", "line_start", "line_end", "version"))
        and _line_count_matches(row, lines, proof)
        and row.get("is_latest") is True and row.get("review_status") != "rejected"
        and not row.get("review_only") and not meta.get("review_only")
        and proof.get("status") in (None, "clean", "document_review_only")
        and not any(proof.get(k) for k in ("page_review", "fragment_review", "extraction_risk"))
        and (row.get("needs_review") is False or (
            row.get("needs_review") is True and proof.get("status") == "document_review_only"
            and proof.get("literal") is True and proof.get("other_page_review") is True
        ))
    )


def _joined(left, right):
    """Incluir las restricciones aunque se hayan separado con un punto."""
    if _EXCEPTION.match(right):
        return True
    if _STOP.search(left):
        return False
    return bool(_DANGLING.search(left) or not _HEADING.match(right))


def _complete(lines, start, end):
    # No unir dos pasajes ni consultar páginas externas. La ventana del lector
    # se vuelve a comprobar después de identificar el contexto imprescindible.
    while start > 1:
        prev = start - 1
        while prev and not lines[prev - 1].strip():
            prev -= 1
        if not prev or not _joined(lines[prev - 1].strip(), lines[start - 1].strip()):
            break
        start = prev
    while end < len(lines):
        following = end + 1
        while following <= len(lines) and not lines[following - 1].strip():
            following += 1
        if (following > len(lines)
                or not _joined(lines[end - 1].strip(), lines[following - 1].strip())):
            break
        end = following
    return start, end


def _range(item, row, limits):
    n, first, last = item["n"], item.get("inicio"), item.get("fin")
    if not isinstance(row, dict) or not isinstance(row.get("quote"), str):
        return None, "invalid_metadata"
    lines = row["quote"].splitlines(True)
    if not _metadata_ok(row, lines):
        return None, "invalid_metadata"
    if _SEAL in row and row[_SEAL] != _digest(n, row, limits):
        return None, "changed_passage"
    if not (_valid(first) and _valid(last) and first <= last <= len(lines)):
        return None, "invalid_passage_range"
    window = _window(row, n, limits)
    if not (isinstance(window, (list, tuple)) and len(window) == 2
            and all(_valid(k) for k in window)
            and window[0] <= first <= last <= window[1] <= len(lines)):
        return None, "outside_window"
    if not "".join(lines[first - 1:last]).strip():
        return None, "empty_passage"
    while not lines[first - 1].strip():
        first += 1
    while not lines[last - 1].strip():
        last -= 1
    start, end = _complete(lines, first, last)
    if (start < window[0] or end > window[1]
            or _DANGLING.search(lines[end - 1].strip())
            or (start == 1 and row["line_start"] > 1 and (
                _EXCEPTION.match(lines[0].strip()) or lines[0].strip()[:1].islower()
            ))):
        return None, "incomplete_context"
    literal = "".join(lines[start - 1:end])
    if len(literal) > 10000:
        return None, "passage_too_long"
    info = {key: row[key] for key in ("chunk_id", "source_id", "document_id", "version",
                                      "sha256", "page", "needs_review")}
    info.update(n=n, inicio=start, fin=end, line_start=row["line_start"] + start - 1,
                line_end=row["line_start"] + end - 1,
                extraction_revision=row.get("extraction_revision"),
                selected_start=item["inicio"], selected_end=item["fin"],
                quote_sha256=hashlib.sha256(literal.encode()).hexdigest())
    return (literal, info), None


def materialize_with_trace(answer, candidates, limits=None):
    """Devolver borrador, incidencias y localizaciones. Una incidencia requiere revisión."""
    issues, evidence, trace = [], [], []

    def report(n, code):
        issue = {"n": n if _valid(n) else 0, "code": code}
        if issue not in issues:
            issues.append(issue)

    text = answer.get("respuesta") if isinstance(answer, dict) else None
    if not (isinstance(text, str) and text.strip()
            and answer.get("estado") in ("abstencion", "parcial", "completa")
            and isinstance(answer.get("evidencia"), list)
            and isinstance(candidates, dict) and all(_valid(n) for n in candidates)):
        return (dict(respuesta="", estado="abstencion", evidencia=[]),
                [dict(n=0, code="invalid_answer")], [])
    markers = set(map(int, _MARK.findall(text)))
    if re.search(r"[\[\]]", _MARK.sub("", text)):
        report(0, "invalid_marker")
    selected = set()
    for item in answer["evidencia"]:
        n = item.get("n") if isinstance(item, dict) else None
        if not _valid(n) or n not in candidates:
            report(n, "unknown_candidate")
            continue
        selected.add(n)
        if n not in markers:
            report(n, "missing_marker")
        result, error = _range(item, candidates[n], limits)
        if error:
            report(n, error)
            continue
        literal, info = result
        trace.append(info)
        citation = {"n": n, "cita": literal}
        if citation not in evidence:
            evidence.append(citation)
    for n in sorted(markers - selected):
        report(n, "missing_evidence" if n in candidates else "unknown_candidate")
    if not markers and not answer["evidencia"] and answer["estado"] == "completa":
        report(0, "missing_evidence")
    return dict(respuesta=text, estado=answer["estado"], evidencia=evidence), issues, trace


def materialize_ranges(answer, candidates, limits=None):
    draft, issues, _ = materialize_with_trace(answer, candidates, limits)
    return draft, issues
