"""Completar pasajes de una norma alertada antes del cotejo, sin aprobar su lectura."""

import re
from collections import defaultdict

from .directed_evidence import _concepts
from .evidence_windows import _candidate, load_pages
from .passage_confidence import assess_passages, diagnostic_eligible
from .post_confidence import _PRIVATE
from .request_parts import numbered_blocks
from .source_scope import _plain_lexical_text as plain
from .source_scope import source_in_scope

_MAX_PAGES = 4
_ACT = re.compile(
    r"\b(acuerdo|resolucion|ley|decreto)(?:\s+(?:de|la|academico|superior|rectoral|"
    r"vicerrectoria|docencia|facultad|nro|no|numero)\.?){0,5}\s+0*(\d{1,6})\b"
)
_ALSO = re.compile(r"\b(?:tras|segun|en|por|y)\s+(?:el|la)\s+0*(\d{2,6})\b")
_OPEN = re.compile(r"^(?:acuerda|resuelve|decreta|dispone)\s*[:.]?$")
_SECTION = re.compile(r"^[\"«“]?\s*(?:articulo\b|art\.|paragrafo\b)")
_EXCEPTION = re.compile(r"\b(?:no|si|salvo|excepto|excepcion|siempre que|a menos que)\b")
_END = re.compile(
    r"^(?:dad[ao] (?:en|a)\b|publiquese|comuniquese|notifiquese|ciudad universitaria|"
    r"recepcion de correspondencia|(?:el |la )?(?:pres[ií]?dente|secretari[oa]|rector|"
    r"vicerrectora?)(?:\s+(?:e|de docencia))?(?:[ .,:]*$|\s{2,}))"
)
_GENERIC = frozenset(
    "articulo articulos acuerdo decreto resolucion norma normas reglamento consulta "
    "academico vigente vigencia contenido punto solo disponible texto solicito "
    "documento respuesta presente cada todos nota orientacion".split()
)
_GUARDS = (
    "origin_case_id", "is_external_case_antecedent", "identity_conflict", "partial_extract",
    "link_source", "contradiction", "conflict", "correction", "related_role", "review_only",
    "row_example", "locator_only", "mention_only", "coverage_priority", "explicit_article",
    "tabular_query", "sheet_name", "visual_context",
)


def _roots(text):
    return {w[:5] for w in _concepts(text) if w.isalpha() and w not in _GENERIC}


def _acts(text):
    return _ACT.findall(plain(text).replace("_", " "))


def _matches_act(query, title, acts):
    named = _acts(title)[:1]
    if not named or named[0] not in acts:
        return False
    # Los órganos pueden reutilizar la misma numeración para instrumentos
    # distintos. El título del ancla tiene que identificar el órgano solicitado.
    kind, number = named[0]
    if kind == "acuerdo":
        pattern = rf"\bacuerdo\s+(academico|superior)\s+0*{number}\b"
        requested = set(re.findall(pattern, plain(query)))
        if requested and not requested.intersection(
            re.findall(pattern, plain(title).replace("_", " "))
        ):
            return False
    return True


def _eligible(row):
    meta = row.get("retrieval_metadata") or {}
    return (
        row.get("category") in {"institutional_norm", "national_norm"}
        and meta.get("lane") == "normative" and row.get("location_kind") == "page"
        and row.get("needs_review") is True and row.get("is_latest") is True
        and row.get("version") == 1 and row.get("extraction_status") in {"ready", "partial"}
        and row.get("review_status") in ("pending", None)
        and row.get("validity") in ("current", "unknown", "not_applicable")
        and not row.get("case_id") and not any(row.get(k) or meta.get(k) for k in _GUARDS)
        and meta.get("article_status") != "derogado"
        and meta.get("inferred_doc_status") != "derogada_o_sustituida"
    )


def _review(row):
    proof = row["retrieval_metadata"]["passage_confidence"]
    reasons = set(proof["review_reasons"])
    allowed = (
        reasons in ({"native_page_review"}, {"non_native_text", "ocr_page_review"})
        or (
            proof.get("document_partial") is True
            and reasons in (
                {"native_page_review", "incomplete_extraction"},
                {"non_native_text", "ocr_page_review", "incomplete_extraction"},
            )
        )
    )
    return (proof["public_norm"] and proof["status"] == "page_review"
            and proof.get("visual_scope_ok") is True
            and proof["review_scope"] in {"some_pages", "all_pages"}
            and allowed)


def _anchors(rows, query, wanted):
    acts = set(_acts(query))
    if acts:
        acts.update((kind, n) for kind in {a[0] for a in acts}
                    for n in _ALSO.findall(plain(query)))
    # No introducir una norma que solo menciona el acto en sus considerandos.
    # Sin número exigir una coincidencia temática fuerte frente a lo ya admisible.
    baseline = max((len(wanted & _roots(r["quote"])) for r in rows
                    if diagnostic_eligible(r)), default=0)
    scores, groups = {}, defaultdict(list)
    for pos, row in enumerate(rows):
        if not _eligible(row):
            continue
        title = row.get("title") or ""
        if acts and not _matches_act(query, title, acts):
            continue
        score = len(wanted & _roots(row["quote"]))
        if not acts and (pos >= 9 or score < max(4, baseline - 1)):
            continue
        sid = row["source_id"]
        scores[sid] = max(scores.get(sid, 0), score)
        groups[sid].append(row)
    docs = sorted(groups, key=scores.get, reverse=True)[:_MAX_PAGES if acts else 1]
    return [r for sid in docs for r in groups[sid]]


def _operative(lines, wanted):
    """Intervalo contiguo con encabezados, incisos y condiciones de la regla."""
    normalized = [plain(line).strip() for line in lines]
    # Una cita del tipo «artículo 37 del ...» al continuar una frase no
    # constituye un encabezado de artículo nuevo.
    sections = [i for i, s in enumerate(normalized) if _SECTION.match(s)
                and lines[i].strip().lstrip('"«“')[:1].isupper()]
    if not sections:
        return None
    first, end = sections[0], len(lines)
    # El cotejo se dirige a la disposición. Una firma o una segunda transcripción
    # automática al pie no deben confundirse con el texto de la regla.
    footer = next((i for i in range(first + 1, end) if _END.match(normalized[i])), None)
    if footer:
        end = footer
    # Si el último párrafo no está completo no cercenar una condición en mitad
    # de la oración. Eliminar solo residuos tipográficos o líneas de firma.
    while end > first:
        last = lines[end - 1].strip()
        if len(last) > 2 and last.endswith((".", "»", '"')):
            break
        letters = [c for c in last if c.isalpha()]
        signature = (footer and not _EXCEPTION.search(normalized[end-1])
                     and sum(c.isupper() for c in letters) * 2 > len(letters))
        if last and not signature and len(re.findall(r"\w", last)) > 3:
            break
        end -= 1
    if end <= first:
        return None
    marks = [i for i in sections if i < end] + [end]
    blocks = []
    for a, b in zip(marks, marks[1:]):
        hits = wanted & _roots("\n".join(lines[a:b]))
        blocks.append((a, b, hits))
    best = max(blocks, key=lambda x: len(x[2]))
    # Preferir el articulado a los antecedentes. Si es breve, conservar también
    # la regla general, los requisitos y sus excepciones aunque no repitan términos.
    a, b, hits = best
    if not hits:
        return None
    if len("\n".join(lines[first:end])) <= 2200 and len(blocks) <= 4:
        a, b = first, end
    else:
        # Adjuntar requisitos y salvedades contiguas. Otra sección distante
        # no se añade por repetir una palabra genérica del acto.
        for start, stop, terms in blocks:
            if start != b and stop != a:
                continue
            if len(terms) < 2 and not _EXCEPTION.search(normalized[start]):
                continue
            if len("\n".join(lines[min(start, a):max(stop, b)])) <= 3200:
                a, b = min(start, a), max(stop, b)
    while b > a and not normalized[b-1]:
        b -= 1
    quote = "\n".join(lines[a:b])
    if not quote or len(quote) > 4000 or len(wanted & _roots(quote)) < 2:
        return None
    bonus = 1 if any(_OPEN.match(s) for s in normalized[:first]) else 0
    return 2 * len(hits) + len(wanted & _roots(quote)) + bonus, (a + 1, b, quote)


def _proposals(retriever, anchors, query, auth):
    # La consulta solo ordena páginas del mismo ejemplar público autorizado.
    docs, pages = load_pages(retriever, anchors, radius=1, **auth)
    leaders = {}
    for r in anchors:
        did = r["source_id"]
        doc = docs.get(did)
        if not doc or any(r[k] != doc[v] for k, v in (
            ("document_id", "doc_id"), ("collection_id", "collection_id"), ("sha256", "sha256"),
            ("validity", "catalog_validity"), ("extraction_status", "extract_status"),
            ("is_latest", "is_latest"),
        )):
            raise ValueError("Cambió la autorización o el ejemplar antes del cotejo.")
        leaders.setdefault(did, r)
    topics = {}
    prefix = re.split(r"(?:^|\s)\(?1[.)]\s+", query, maxsplit=1)[0]
    if prefix == query:
        prefix = ""
    for did, r in leaders.items():
        acts = set(_acts(r.get("title") or "")[:1])
        parts = [part for part in numbered_blocks(query) if acts.intersection(_acts(part))]
        text = " ".join(parts) or query
        if prefix and not text.startswith(prefix):
            text = f"{prefix} {text}"
        focus = text[text.find("¿"):] if len(text) > 320 and "¿" in text else text
        topics[did] = _roots(focus)
    candidates = []
    for (did, n), page in pages.items():
        if not page["needs_review"] or page["method"] not in ("native", "ocr"):
            continue
        if not (found := _operative(page["literal_text"].splitlines(), topics[did])):
            continue
        score, window = found
        on_page = [r for r in anchors if r["source_id"] == did and r["page"] == n]
        anchor = on_page[0] if on_page else leaders[did]
        row = _candidate(anchor, docs[did], page, window)
        meta = row["retrieval_metadata"]
        meta["visual_context"] = dict(anchor=anchor["chunk_id"], score=score,
                                      kind=meta["window_kind"])
        candidates.append(row)
    if not candidates:
        return []
    ranked = sorted(candidates, key=lambda r: r["retrieval_metadata"]["visual_context"]["score"],
                    reverse=True)
    # No concentrar el cupo de una solicitud compuesta en la primera fuente.
    groups = defaultdict(list)
    for r in ranked:
        group = groups[r["source_id"]]
        if not group or (len(group) == 1 and
                         (topics[r["source_id"]] & _roots(r["quote"])) - _roots(group[0]["quote"])
                         and 3 * r["retrieval_metadata"]["visual_context"]["score"]
                         >= 2 * group[0]["retrieval_metadata"]["visual_context"]["score"]):
            group.append(r)
    proposed = [group[i] for i in range(2) for group in groups.values() if len(group) > i]
    return [r for r in assess_passages(retriever, proposed[:_MAX_PAGES], **auth) if _review(r)]


def prepare_visual_context(session, request, rows, *, limit=24, trace=None):
    """Proponer rangos para cotejo. No cambiar alertas ni sustituir evidencia admisible."""
    limit = max(0, min(limit, 24))
    out = list(rows[:limit])
    query = request.get("description") or ""
    if not query or _PRIVATE.search(query) or not getattr(session, "retriever", None):
        return out
    wanted = _roots(query)
    raw = _anchors(out, query, wanted)
    if not raw:
        return out
    case_id, allowed = session.scope
    auth = dict(case_id=case_id, allowed_collection_ids=allowed, input_sha=session.input_sha)
    if any(not source_in_scope(request, r) for r in raw):
        raise ValueError("Una fuente para cotejo quedó fuera del ámbito de la consulta.")
    engine = session.retriever
    checked = assess_passages(engine, raw, **auth)
    if len(checked) != len(raw):
        raise ValueError("Se perdió acceso al ejemplar antes del cotejo.")
    anchors = [r for r in checked if _review(r)]
    if not anchors:
        return out
    # Reservar solo los huecos de rangos pendientes del mismo documento.
    slots = defaultdict(list)
    ids = {r["chunk_id"] for r in anchors}
    for i, r in enumerate(out):
        if r["chunk_id"] in ids:
            slots[r["source_id"]].append(i)
    for r in _proposals(engine, anchors, query, auth):
        pool = slots[r["source_id"]]
        duplicate = next((i for i, prev in enumerate(out)
                          if prev["chunk_id"] == r["chunk_id"]), None)
        if duplicate is not None and duplicate not in pool:
            continue
        if pool:
            position = pool.pop(0)
            if duplicate is not None and duplicate != position:
                out[duplicate] = out[position]
            out[position] = r
        elif len(out) < limit:
            out.append(r)
        else:
            continue
        if trace is not None:
            trace.setdefault("proposed", []).append(dict(
                chunk_id=r["chunk_id"], **r["retrieval_metadata"]["visual_context"],
            ))
    return out
