"""Títulos internos de búsqueda RA, separados de las solicitudes y las citas."""

import hashlib
import json
import re


def _expanded_title(request, extra):
    """Aplica los filtros de la entrada C antes de conservar términos de búsqueda."""
    original = " ".join(
        [request.get("description") or "", *(r["quote"] for r in request.get("source_refs", []))]
    )
    numbers = set(re.findall(r"\d+", original))
    phrases = []
    for value in (extra.get("concepto", ""), *extra.get("equivalentes", [])[:3]):
        phrase = " ".join(value.split())
        if (
            phrase
            and len(phrase) <= 320
            and not re.search(r"https?://|@", phrase, re.I)
            and numbers.issuperset(re.findall(r"\d+", phrase))
            and phrase not in phrases
        ):
            phrases.append(phrase)
    return " · ".join(phrases)[:210].strip()


def query_text(request, extra=None):
    """Acepta términos de C o un título ya filtrado y validado por search_titles."""
    description = (request.get("description") or "").strip()
    title = _expanded_title(request, extra) if isinstance(extra, dict) else extra
    title = (title or request.get("title") or "").strip()
    if not description:
        return title
    return description if description.startswith(title) else title + "\n" + description


def _signature(case_id, request, title):
    content = json.dumps([case_id, request, title], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()


def capture_titles(case_id, identification):
    """Vincula títulos a las solicitudes conservadas tras la renumeración de Python."""
    result = {}
    for request in identification.requests:
        title = getattr(request, "_ra_title", "")
        if title:
            signature = _signature(case_id, request.model_dump(mode="json"), title)
            result[request.id] = {"title": title, "signature": signature}
    return result


def search_titles(case, titles):
    """Descarta entradas ajenas o anteriores a una corrección, incluidas las citas."""
    result = {}
    if not isinstance(titles, dict) or not titles:
        return result
    for request in (case.get("identification") or {}).get("requests", []):
        record = titles.get(request["id"])
        if not isinstance(record, dict):
            continue
        title = record.get("title")
        if (
            isinstance(title, str)
            and 0 < len(title) <= 210
            and record.get("signature") == _signature(case["id"], request, title)
        ):
            result[request["id"]] = title
    return result
