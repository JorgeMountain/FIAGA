"""Índice de cotejo para el gestor. No produce citas, hechos ni instrucciones de entrega."""

import re
from collections import Counter, defaultdict

from .dossier_conflicts import (
    complete_reading,
    detect_conflicts,
    native_page,
    office_header,
    office_identifiers,
)
from .models import DomainError
from .secop_preparation import is_constancia
from .source_library import digest

_ANNEX = re.compile(r"^anexo[ _-]+(?:n[º°o]\.?\s*)?0*([1-9]\d{0,3})(?=[^\w]|_|$)", re.I)
_CASE = re.compile(r"\bcaso\s*#?\s*(\d{6,12})\b(?![-/]\d)", re.I)
_ACT = re.compile(r"\b(acta|resolución|resolucion|acuerdo)\s+(?:n[º°o]\.?\s*)?"
                  r"(\d{3,8})\b(?![-/]\d)", re.I)
_OBJECT = re.compile(r"\b(?:estudio de equivalencias|tabla de retención documental|"
                     r"plan de estudios|historia académica)\b", re.I)


def _own(case, doc):
    return (case.get("id") and doc.get("case_id") == case["id"]
            and doc.get("category") == "case_evidence" and doc.get("is_latest") is True
            and doc.get("validity") != "superseded" and not is_constancia(doc)
            and (not case.get("sha256") or doc.get("sha256") != case["sha256"]))


def _annex(text):
    match = _ANNEX.match(text.strip())
    return int(match[1]) if match else None


def _declared(pages):
    active = False
    seen = set()
    for page in pages:
        if not native_page(page):
            active = False
            continue
        for n, line in enumerate(page["text"].splitlines(), 1):
            if re.fullmatch(r"anexos\s*:?", line.strip(), re.I):
                active = True
            elif active and (number := _annex(line)) and number not in seen:
                seen.add(number)
                yield dict(annex=number, page=page["number"], line_start=n, line_end=n)


def _document(doc):
    pages = doc.get("pages", [])
    title = doc.get("title") or doc.get("filename", "")
    review = [p["number"] for p in pages if not native_page(p)
              and type(p.get("number")) is int and p["number"] > 0]
    status = "readable"
    if not any((p.get("text") or "").strip() for p in pages):
        status = "unread"
    elif review or not complete_reading(doc):
        status = "review"
    return dict(source_id=doc["source_id"], title=title, status=status, review_pages=review,
                annex=_annex(title) or _annex(doc.get("filename", "")))


def _keys(text):
    text = text.replace("_", " ")
    for code in office_identifiers(text):
        yield "oficio", code
    for match in _CASE.finditer(text):
        yield "caso", match[1]
    for match in _ACT.finditer(text):
        yield match[1].lower().replace("ó", "o"), match[2]
    for match in _OBJECT.finditer(text):
        yield "tema", " ".join(match[0].lower().split())


def _references(docs):
    # Las menciones no identifican al emisor. El destino exige encabezado propio único.
    targets, mentions = defaultdict(list), defaultdict(dict)
    for doc in docs:
        sid = doc["source_id"]
        for page in doc["pages"]:
            if not native_page(page):
                continue
            if header := office_header(page):
                code, line, subject = header
                targets["oficio", code].append((sid, line))
                if subject and subject[1].startswith("respuesta"):
                    cases = _CASE.findall(subject[1])
                    if len(cases) == 1:
                        targets["caso", cases[0]].append((sid, subject[0] + 1))
            for n, line in enumerate(page["text"].splitlines(), 1):
                for key in _keys(line):
                    mentions[key].setdefault(sid, (page["number"], n))
    links = []
    for key, matches in targets.items():
        if len(matches) != 1:
            continue
        target, number = matches[0]
        for sid, (page, line) in mentions[key].items():
            if sid != target:
                links.append(dict(source_id=sid, target_id=target, kind=key[0], reference=key[1],
                                  page=page, line_start=line, line_end=line,
                                  target_page=1, target_line=number))
    return links, mentions


def _requests(case, mentions):
    pages = {p["number"]: p["text"].splitlines() for p in case.get("pages", []) if native_page(p)}
    for req in (case.get("identification") or {}).get("requests", []):
        found = {}
        # Solo las líneas originales del punto. No extender una pista al resto de la PQRS.
        for ref in req.get("source_refs", []):
            lines = pages.get(ref.get("page"), [])
            start, end = ref.get("line_start"), ref.get("line_end")
            if not (type(start) is int and type(end) is int and 1 <= start <= end <= len(lines)):
                continue
            for key in _keys(" ".join(lines[start-1:end])):
                for sid, (page, line) in mentions.get(key, {}).items():
                    if sid not in found or (found[sid]["kind"] == "tema" and key[0] != "tema"):
                        found[sid] = dict(source_id=sid, page=page, line_start=line,
                                          line_end=line, kind=key[0], reference=key[1])
        yield dict(request_id=req["id"], source_ids=list(found), locations=list(found.values()))


def build_document_map(case, documents):
    """Vista determinista de adjuntos vigentes, separada de los candidatos de recuperación."""
    docs = sorted((d for d in documents if d.get("source_id") and _own(case, d)),
                  key=lambda d: d["source_id"])
    inventory = sorted((_document(d) for d in docs),
                       key=lambda d: (d["annex"] or 10000, d["source_id"]))
    declared = list(_declared(case.get("pages", [])))
    attached = Counter(d["annex"] for d in inventory)
    # Un número repetido no permite identificar sin ambigüedad el adjunto declarado.
    unmatched = [d["annex"] for d in declared if attached[d["annex"]] != 1]
    ready = [d for d in docs if complete_reading(d)]
    links, mentions = _references(ready)
    return dict(case_id=case.get("id"), documents=inventory, declared=declared,
                unmatched=unmatched, links=links,
                alerts=detect_conflicts(ready), requests=list(_requests(case, mentions)))


def _signature(case, sources, requests):
    refs = [(r["id"], r.get("source_refs", [])) for r in requests]
    return digest([case["id"], case["sha256"], refs, sorted(sources, key=lambda s: s["id"])])


def prepare_document_map(case, library, catalog):
    """Leer solo los adjuntos autorizados, sin depender del cupo de fragmentos del buscador."""
    sources = [s for s in catalog if _own(case, s)]
    documents = []
    try:
        if sources:
            library.verify_originals(sources)
        for source in sources:
            item = library.get(source["id"], case_id=case["id"])
            if item["source"] != source:
                return None
            documents.append(dict(source, source_id=source["id"], pages=item["pages"]))
    except (KeyError, DomainError):
        # Si se retiró o cambió el original no presentar un mapa parcial como vigente.
        return None
    view = build_document_map(case, documents)
    if sources or view["declared"]:
        requests = (case.get("identification") or {}).get("requests", [])
        return dict(view, inventory_signature=_signature(case, sources, requests))
    return None


def visible_pool_map(case_id, snapshot, library, store):
    """El pool conserva la lectura inicial. Una baja o sustitución invalida el cotejo entero."""
    view = snapshot.get("document_map")
    scope = snapshot.get("allowed_collection_ids")
    if (not view or view.get("case_id") != case_id or scope is None or library is None
            or snapshot.get("scope_revoked")
            or snapshot.get("stale") or snapshot.get("scope_reduced")):
        return None
    with library.lock:
        if library.scope_revoked(case_id, scope):
            return None
        case = store.get(case_id)
        current = [s for s in library.case_originals(case_id, evidence_only=False) if _own(case, s)]
        signature = _signature(case, current, snapshot.get("requests", []))
        if view.get("inventory_signature") != signature:
            return None
        try:
            library.verify_originals(current)
        except DomainError:
            return None
        return view
