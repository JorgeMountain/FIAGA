"""Un segundo intento local cuando los pasajes no cubren los términos principales."""

import re

from .retrieval_query import extract_query_tokens

_SKIP = frozenset(
    "puede deben debe puedo solo puede cuando donde como cual cuales diga indicar indique "
    "segun explique norma texto documento informacion respuesta solicita permite presente "
    "regula favor saber necesito confirmar confirmen respecto caso pregunta".split()
)


def _concepts(text):
    return [word for word in extract_query_tokens(text)
            if word not in _SKIP and (len(word) > 3 or word.isdigit())]


def _terms(row):
    return set(_concepts(row.get("quote", "")))


def _usable(row):
    meta = row.get("retrieval_metadata") or {}
    return not (row.get("needs_review") or meta.get("review_only")
                or row.get("review_status") == "rejected" or meta.get("partial_extract"))


def missing_query(query, rows):
    """Conservar anclas y cifras, sin inventar términos ni buscar datos privados por partes."""
    if re.search(r"\b(?=[\w-]{10,}\b)(?=[\w-]*\d)[\w-]+\b|@", query):
        return None
    words = _concepts(query)
    if len(words) < 4:
        return None
    top = [_terms(r) for r in rows[:10] if _usable(r)]
    best = max(top, key=lambda bag: len(bag.intersection(words)), default=set())
    missing = [w for w in words if w not in best]
    if len(missing) < max(2, len(words) // 3):
        return None
    anchors = [w for w in words if w in best or w.isdigit()]
    # Poner primero la laguna, sin perder el contexto de la búsqueda original.
    parts = [*sorted(missing, key=len, reverse=True)[:6], *anchors[:6]]
    focus = " ".join(dict.fromkeys(parts))
    return focus if len(set(parts)) >= 3 and focus != query else None


def merge_followup(query, rows, extra, limit):
    """Reservar unas pocas plazas a aportes nuevos, manteniendo la cabecera y los controles."""
    if not extra:
        return list(rows[:limit])
    wanted = set(_concepts(query))
    present = [wanted & _terms(r) for r in rows if _usable(r)]
    existing = {r["chunk_id"] for r in rows}
    chosen = []
    for row in extra:
        if row["chunk_id"] in existing or not _usable(row):
            continue
        terms = wanted & _terms(row)
        if len(terms) < 2 or any(terms <= other for other in present):
            continue
        chosen.append(row)
        existing.add(row["chunk_id"])
        present.append(terms)
        if len(chosen) >= max(1, limit // 6):
            break
    if not chosen:
        return list(rows[:limit])
    out = list(rows[:limit])
    admitted = []
    for new in chosen:
        if len(out) < limit:
            out.append(new)
            admitted.append(new)
            continue
        for i in range(len(out)-1, max(0, limit//2-1), -1):
            old = out[i]
            meta = old.get("retrieval_metadata") or {}
            if (old in chosen or old.get("case_id") or meta.get("coverage_priority")
                    or meta.get("explicit_article") or meta.get("review_only")
                    or meta.get("window_anchor") or old.get("needs_review")):
                continue
            prev = wanted & _terms(old)
            if (not prev or any(prev <= _terms(p) for p in out[:i] if _usable(p))):
                out[i] = new
                admitted.append(new)
                break
    # Intercalar las aportaciones dentro del cupo de cada apartado.
    if admitted:
        out = [row for row in out if row not in admitted]
        for i, row in enumerate(admitted):
            out.insert(3 + 4*i, row)
    return out
