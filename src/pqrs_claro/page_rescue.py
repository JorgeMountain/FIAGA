"""Buscar en el mismo ejemplar público la evidencia que no llegó a las ventanas iniciales."""

import re
from collections import Counter, defaultdict

from .directed_evidence import _concepts
from .evidence_windows import _candidate, _matches, _window, load_pages
from .passage_confidence import assess_passages, diagnostic_eligible
from .retrieval_query import _extract_requested_articles
from .source_scope import _plain_lexical_text

_GENERIC = frozenset(
    "articulo articulos reglamento ley decreto acuerdo resolucion consulta explique "
    "vigencia cada actual solo norma respuesta todas todos debe puede".split()
)
_CONTROL = (
    "explicit_article", "coverage_priority", "review_only", "window_anchor",
    "row_example", "identity_conflict", "partial_extract", "is_external_case_antecedent",
    "contradiction", "correction", "conflict", "related_role", "mention_only", "locator_only",
    "sheet_name", "tabular_query", "origin_case_id", "needs_review", "case_id", "link_source",
    "direct_norm_match", "act_heading", "document_heading", "visual_context",
    "object_scope", "appointment", "related_key", "document_identity_rank", "contract_match",
)


def _expressions(query):
    # Las raíces y coocurrencias solo ordenan páginas, nunca justifican una cita.
    if re.search(r"\b(?=[\w-]{10,}\b)(?=[\w-]*\d)[\w-]+\b|@", query):
        return None
    roots = list(dict.fromkeys(t[:6] for t in _concepts(query)
                               if t not in _GENERIC and t.isalpha()))[:48]
    if len(roots) < 2:
        return None
    articles = _extract_requested_articles([query], lists=True)
    terms = [re.escape(t) for t in roots]
    if articles:
        ids = "|".join(re.escape(a) for a in sorted(articles))
        terms.insert(0, rf"(?:articulo|art\.?)\s+(?:{ids})\b")
    return re.compile(r"\b(?:" + "|".join(terms) + ")")


def _replaceable(row):
    meta = row.get("retrieval_metadata") or {}
    return (row.get("category") in {"institutional_norm", "national_norm"}
            and row.get("validity") in {"current", "unknown", "not_applicable"}
            and row.get("is_latest") is True
            and meta.get("article_status") != "derogado"
            and meta.get("inferred_doc_status") != "derogada_o_sustituida"
            and not re.search(r"\b(?:corr[íi]g|correcci[oó]n|rectifi|modif[ií]c|der[oó]g|"
                              r"sustit[uú]|fe de erratas)", row.get("quote") or "", re.I)
            and row.get("review_status") in {"pending", None}
            and not any(row.get(key) or meta.get(key) for key in _CONTROL)
            and not any((meta.get("passage_confidence") or {}).get(flag)
                        for flag in ("fragment_review", "page_review", "extraction_risk")))


def _rank(pattern, bodies, selected, *, gaps=False):
    """Favorecer conceptos distintivos cercanos y el encabezado del artículo buscado."""
    matches = {key: list(pattern.finditer(text)) for key, text in bodies.items()}
    counts = Counter(t for ms in matches.values() for t in {m[0] for m in ms})
    weight = {t: (5 if " " in t else 1 + (n <= max(2, len(matches) // 8)))
              for t, n in counts.items()}
    covered = defaultdict(list)
    for row in selected:
        covered[row["source_id"]].append(set(pattern.findall(_plain_lexical_text(row["quote"]))))
    # Una referencia numérica en otro reglamento no es evidencia de ese artículo.
    articles = {r["source_id"] for r in selected
                if (r.get("retrieval_metadata") or {}).get("explicit_article")
                and any(" " in t for t in pattern.findall(_plain_lexical_text(r["quote"])))}

    def score(terms):
        return sum(weight.get(t, 0) for t in terms)

    baseline = max((score(hit) for group in covered.values() for hit in group), default=0)
    if gaps:
        relevance = {did: max(map(len, sets)) for did, sets in covered.items()}
        leader = max(relevance.values(), default=0)
    for key, found in matches.items():
        did = key[0]
        if (articles and did not in articles) or len(found) < 2:
            continue
        # Densidad local en vez del recuento bruto, que premia páginas largas o repetitivas.
        left, total, recent = 0, 0, Counter()
        best, center, terms = 0, 0, set()
        for right, match in enumerate(found):
            while left < right and match.start() - found[left].start() > 950:
                t = found[left][0]
                recent[t] -= 1
                if not recent[t]:
                    total -= weight[t]
                    del recent[t]
                left += 1
            if not recent[match[0]]:
                total += weight[match[0]]
            recent[match[0]] += 1
            if total > best:
                best, center, terms = total, (match.start() + found[left].start()) // 2, set(recent)
        if len(terms) < 2 or best < 4 or any(terms <= prior for prior in covered[did]):
            continue
        if gaps:
            # Una misma palabra en otra norma no completa el apartado. Medir
            # novedades frente al conjunto del ejemplar, no al primer resultado.
            prior = set().union(*covered[did])
            new = terms - prior
            nearby = any(r["source_id"] == did and abs(r["page"] - key[1]) <= 1
                         for r in selected)
            # Exigir un ancla del apartado en ese ejemplar. Una página vecina
            # puede reunir por primera vez dos condiciones antes separadas.
            if (relevance.get(did, 0) < max(2, leader - 1)
                    or not terms & prior or len(terms) < 3
                    or (not new and (not nearby or len(terms) < 4))
                    or (not nearby and len(new) < 2)):
                continue
            best += 3 * score(new) + 6 * nearby + relevance[did]
        elif (len(terms) < 3 and not articles) or 3 * best < 2 * baseline:
            continue
        number = bodies[key].count("\n", 0, center) + 1
        yield best, key, number


def recover_pages(retriever, parts, rows, limit, *, gaps=False, **auth):
    """Hasta dos ventanas más. Mantener cabecera, controles, anclas y el límite global."""
    limit = max(0, limit)
    out = list(rows[:limit])
    anchors = {(r.get("retrieval_metadata") or {}).get("window_anchor") for r in out}
    slots = [i for i in range(max(1, limit // 2), len(out))
             if _replaceable(out[i]) and out[i]["chunk_id"] not in anchors]
    patterns = [p for query in parts if (p := _expressions(query))]
    if not patterns or (len(out) == limit and not slots):
        return out, 0
    leaders = {}
    for row in out:
        meta = row.get("retrieval_metadata") or {}
        if (row.get("version") == 1 and row.get("is_latest") is True
                and row.get("validity") not in {"repealed", "superseded"}
                and meta.get("lane") == "normative" and meta.get("article_status") != "derogado"
                and meta.get("inferred_doc_status") != "derogada_o_sustituida"
                and diagnostic_eligible(row)):
            leaders.setdefault(row["source_id"], row)
        if len(leaders) >= 5:
            break
    if not leaders:
        return out, 0
    # Cada apartado conserva su mejor coincidencia y las pistas léxicas únicas.
    protected = {i for i, r in enumerate(out) if r is leaders.get(r["source_id"])}
    for pattern in patterns:
        hits = {i: set(pattern.findall(_plain_lexical_text(row["quote"])))
                for i, row in enumerate(out) if diagnostic_eligible(row)}
        counts = Counter(t for terms in hits.values() for t in terms)
        protected.add(max(hits, key=lambda i: len(hits[i])))
        protected.update(i for i, terms in hits.items() if any(counts[t] == 1 for t in terms))
    slots = [i for i in slots if i not in protected]
    if len(out) == limit and not slots:
        return out, 0
    docs, pages = load_pages(retriever, leaders.values(), **auth, radius=1, survey=True)
    for did, row in leaders.items():
        doc = docs.get(did)
        if not doc or any(row[k] != doc[v] for k, v in (
            ("document_id", "doc_id"), ("collection_id", "collection_id"), ("sha256", "sha256"),
            ("validity", "catalog_validity"), ("extraction_status", "extract_status"),
            ("is_latest", "is_latest"),
        )):
            raise ValueError("Cambió el ejemplar durante la búsqueda de páginas.")
    bodies = {key: _plain_lexical_text(page["literal_text"]) for key, page in pages.items()
              if page["method"] == "native" and _matches(page, docs[key[0]])
              and leaders[key[0]]["extraction_revision"] == page["extractor_version"]}
    # Si el artículo explícito llega hasta el pie y la página siguiente empieza
    # fuera de la ventana, cotejar el encabezado de esa segunda página por separado.
    continuation = []
    for r in out:
        did, n = r["source_id"], r.get("page")
        if (did not in leaders or not (r.get("retrieval_metadata") or {}).get("explicit_article")
                or not diagnostic_eligible(r)
                or (did, n) not in bodies or (did, n + 1) not in bodies
                or len(bodies[did, n].splitlines()) - r["line_end"] > 5):
            continue
        head = "\n".join(bodies[did, n + 1].splitlines()[:16])
        if any(len(set(p.findall(head))) >= 2 for p in patterns):
            continuation.append((100, (did, n + 1), 1))
    ranked = [sorted(_rank(p, bodies, out, gaps=gaps), reverse=True) for p in patterns]
    proposed, seen = [], {row["chunk_id"] for row in out}
    if continuation:
        ranked.insert(0, continuation)
    for rank in range(1 if gaps else 2):
        for choices in ranked:
            if len(proposed) >= 2:
                break
            for _, key, line in choices[rank:]:
                did, page = key
                lines = pages[key]["literal_text"].splitlines()
                if line > len(lines):
                    continue
                window = _window(lines, line, line)
                if not window:
                    continue
                row = _candidate(leaders[did], docs[did], pages[key], window)
                if row["chunk_id"] in seen or any(
                    r["source_id"] == did and r["page"] == page
                    and r["line_start"] <= window[0] and r["line_end"] >= window[1]
                    for r in out
                ):
                    continue
                seen.add(row["chunk_id"])
                proposed.append(row)
                break
    if not proposed:
        return out, 0
    added = 0
    for extra in assess_passages(retriever, proposed, **auth):
        if not diagnostic_eligible(extra):
            continue
        if len(out) < limit:
            if gaps:
                out.append(extra)
            else:
                anchor = leaders.get(extra["source_id"])
                pos = next((i for i, r in enumerate(out) if r is anchor), len(out) - 1)
                out.insert(pos + 1, extra)
        elif slots:
            if gaps:
                out[slots.pop()] = extra
            else:
                # Colocar la página rescatada junto a su ancla, igual que evidence_windows,
                # para que el cupo de lectura del lector no la recorte al final de la lista.
                out.pop(slots.pop())
                anchor = leaders.get(extra["source_id"])
                pos = next((i for i, r in enumerate(out) if r is anchor), len(out) - 1)
                out.insert(pos + 1, extra)
                slots = [s + 1 if s >= pos + 1 else s for s in slots]
        else:
            break
        added += 1
    return out, added
