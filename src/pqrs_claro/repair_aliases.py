"""Reparación local de referencias al mismo ejemplar, antes del cotejo independiente."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from .citation_binding import _MARKER, _clean, _literal, _target

# Una coordenada ya escrita en la prosa no se puede corregir cambiando solo [n].
_COORD = re.compile(
    r"\b(?:pp?\.|p[áa]gs?|p[áa]ginas?|folios?|l[íi]neas?|renglones?|pasajes?|fragmentos?)"
    r"\.?\s*(?:n[º°o.]*\s*|#\s*)?\d", re.I,
)
_CLUSTER = re.compile(r"\[[1-9]\d*\](?:[ \t]*\[[1-9]\d*\])*")
_QUALIFIER = re.compile(
    r"\b(?:no|ni|nunca|jamás|ning[uú]n[ao]?|sin|tampoco|proh[ií]be|prohibid[oa]|"
    r"excepto|salvo|únicamente|siempre que|a menos que|a excepción de)\b", re.I,
)
_BOUNDARY = re.compile(r"[.!?;](?=\s|$)")
_UNSAFE = re.compile(r"[@\[\]<>\ufffd…]|\.\.\.|\d{7,}|https?://", re.I)


def _destination(n, snippets, candidates):
    """Para resolver [n] se necesita el mismo destino para todas sus citas."""
    targets = {_target(n, text, candidates) for text in snippets}
    if len(targets) != 1 or None in targets:
        return None
    dst, = targets
    old, new = candidates[n], candidates[dst]
    # _target ya cotejó identidad, captura, versión, ámbito, alertas y unicidad.
    for key in ("title", "role", "verification_status", "document_status"):
        if old.get(key) != new.get(key):
            return None
    return dst


def _mapping(text, groups, candidates):
    markers = Counter(_MARKER.findall(text))
    if (_COORD.search(text) or re.search(r"[\[\]]", _MARKER.sub("", text))
            or re.search(r"\]\(|\\\[|!\[", text)
            or set(markers) != {str(n) for n in groups}):
        return {}
    mapping = {}
    unresolved = set()
    for n, snippets in groups.items():
        source = _literal(candidates[n]["quote"])
        if all(_literal(c) in source for c in snippets):
            continue
        dst = _destination(n, snippets, candidates) if markers[str(n)] <= len(snippets) else None
        if dst is not None:
            mapping[n] = dst
        else:
            unresolved.add(n)
    # No hacer converger las referencias en un marcador que tiene citas sin resolver.
    # En un intercambio A→B y B→A todos los marcadores cambian a la vez.
    while blocked := {n for n, dst in mapping.items() if dst in unresolved}:
        unresolved.update(blocked)
        for n in blocked:
            del mapping[n]
    return mapping


def _markers(text, mapping):
    labels = {str(n): str(dst) for n, dst in mapping.items()}

    def cluster(match):
        pieces = []
        last = None
        start = 0
        for part in _MARKER.finditer(match[0]):
            new = labels.get(part[1], part[1])
            # Solo plegar marcadores contiguos, sin unir párrafos ni suprimir texto.
            if last != new or new not in labels.values():
                pieces.append(match[0][start:part.start()] + f"[{new}]")
            last, start = new, part.end()
        return "".join(pieces)

    return _CLUSTER.sub(cluster, text)


def _restore(quote, row):
    """Reponer condiciones omitidas en la misma oración sin cambiar la respuesta."""
    source, needle = _literal(row["quote"]), _literal(quote)
    pos = source.find(needle)
    if pos < 0:
        return quote, None
    if source.find(needle, pos + 1) >= 0:
        return quote, "context_review" if _QUALIFIER.search(source) else None
    end = pos + len(needle)
    left = max((b.end() for b in _BOUNDARY.finditer(source, 0, pos)), default=0)
    stop = _BOUNDARY.search(source, end)
    right = end if needle.endswith((".", "?", "!", ";")) else (
        stop.end() if stop else len(source)
    )
    if not (_QUALIFIER.search(source[left:pos]) or _QUALIFIER.search(source[end:right])):
        return quote, None
    whole = source[left:right].strip()
    if (not _clean(row) or len(whole) > 1000 or _UNSAFE.search(whole)
            or len(needle.split()) < 4
            or (pos and source[pos-1].isalnum() and needle[0].isalnum())
            or (end < len(source) and source[end].isalnum() and needle[-1].isalnum())
            or not whole.endswith((".", "?", "!", ";"))):
        return quote, "context_review"
    # La normalización solo sirvió para localizar la oración. Entregar los
    # caracteres originales, incluidos saltos de línea y diacríticos del PDF.
    words = list(re.finditer(r"\S+", row["quote"]))
    start = len(source[:left].split())
    stop = start + len(whole.split())
    exact = row["quote"][words[start].start():words[stop-1].end()]
    if _literal(exact) != whole:
        return quote, "context_review"
    return exact, "context_restored"


def repair_aliases(answer, candidates):
    """Recibe los pasajes autorizados mostrados al lector y sus alias originales.

    El llamador vuelve a validar el borrador. Una condición recuperada requiere
    comprobar el sentido de la afirmación incluso cuando ya coincide el literal.
    """
    text, evidence = answer.get("respuesta"), answer.get("evidencia")
    if (answer.get("estado") not in {"completa", "parcial"}
            or not isinstance(text, str) or not isinstance(evidence, list)
            or not isinstance(candidates, dict)
            or any(type(n) is not int or n <= 0 or not isinstance(r, dict)
                   or not isinstance(r.get("quote"), str) for n, r in candidates.items())):
        return answer, []
    groups = defaultdict(list)
    for item in evidence:
        if (not isinstance(item, dict) or type(item.get("n")) is not int
                or item["n"] not in candidates or not isinstance(item.get("cita"), str)
                or not item["cita"].strip()):
            return answer, []
        groups[item["n"]].append(item["cita"])
    mapping = _mapping(text, groups, candidates)
    trace = [dict(code="alias_rebound", n=n, to=dst) for n, dst in mapping.items()]
    adjusted = []
    for item in evidence:
        n = mapping.get(item["n"], item["n"])
        quote, code = _restore(item["cita"], candidates[n])
        if code:
            trace.append(dict(code=code, n=n, review_required=True))
        adjusted.append({**item, "n": n, "cita": quote})
    if mapping:
        text = _markers(text, mapping)
    return {**answer, "respuesta": text, "evidencia": adjusted}, trace
