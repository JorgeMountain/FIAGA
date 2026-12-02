"""Canal piloto para preguntas que nombran una obra y delimitan su ámbito."""

import re
from collections import Counter, defaultdict

from pqrs_claro.source_retrieval import _eligible_chunks, _requirement_substantive_terms, tokenize

_WORK_TYPES = {
    "reglamento",
    "estatuto",
    "manual",
    "guia",
    "protocolo",
    "instructivo",
    "politica",
    "directriz",
    "cartilla",
    "compendio",
}


def _work_title(value):
    stem = re.sub(r"\.(?:pdf|docx?)$", "", str(value or ""), flags=re.I).replace("_", " ")
    words = re.sub(r"^\s*[0-9]+[.) -]+", "", stem).split()
    # An institutional acronym at the end of a file name is not a subject qualifier.
    if (
        words
        and len(words[-1]) <= 6
        and any(c.islower() for c in words[-1])
        and sum(c.isupper() for c in words[-1]) >= 2
    ):
        words.pop()
    parts = tuple(tokenize(" ".join(words)))
    return parts if 3 <= len(parts) <= 12 and parts[0] in _WORK_TYPES else ()


def _catalog(index):
    if not hasattr(index, "_obras_por_titulo_explicito"):
        titles = {}
        pages = defaultdict(list)
        for row in index.chunks:
            sid = row["source_id"]
            if sid not in titles:
                titles[sid] = _work_title(row.get("title"))
            if titles[sid]:
                pages[sid].append(row)
        index._obras_por_titulo_explicito = (
            {sid: terms for sid, terms in titles.items() if terms},
            pages,
        )
    return index._obras_por_titulo_explicito


def _scope(request):
    descriptions = (
        request.get("title"),
        request.get("description"),
        request.get("retrieval_context"),
    )
    sentences = []
    for text in dict.fromkeys(str(v or "") for v in descriptions):
        for sentence in re.split(r"[.!?;\n]", text):
            # Edition/date-specific queries need the channels that check those constraints.
            if re.search(r"\b(?:19|20)\d{2}\b", sentence):
                return []
            if re.search(r"\b(?:no|excepto|exclu(?:ir|ido|ida|ye|ya|yendo))\b", sentence, re.I):
                continue
            if re.search(
                r"\b(?:edici[oó]n|versi[oó]n|vigencia\s+actual|actualmente\s+vigente)\b",
                sentence,
                re.I,
            ):
                return []
            words = tokenize(sentence)
            if _WORK_TYPES.intersection(words):
                sentences.append(words)
    return sentences


def _named(parts, sentence):
    return set(parts).issubset(sentence) and any(
        sentence[i : i + 2] == list(parts[:2]) for i in range(len(sentence) - 1)
    )


def _match(term, word):
    if term == word:
        return True
    head, tail = sorted((term, word), key=len)
    return (
        len(head) >= 5
        and tail.startswith(head)
        and tail[len(head) :] in {"s", "es", "ra", "ran", "ria", "rian"}
    )


def _overlap(query_terms, words):
    return {term for term in query_terms if any(_match(term, word) for word in words)}


def _passages(rows, clauses, primary):
    choices = []
    for row in rows:
        for paragraph in re.split(r"\n\s*\n", row["quote"]):
            # Scoring a paragraph at a time keeps evidence from unrelated clauses apart.
            words = _requirement_substantive_terms(paragraph)
            topic = _overlap(primary, words)
            if len(topic) < 2:
                continue
            for i, clause in enumerate(clauses):
                matches = _overlap(clause, words)
                if len(matches) >= 2 and len(matches) * 2 >= len(clause):
                    score = (len(matches) / len(clause), len(matches), len(topic))
                    choices.append((i, score, row))
    return choices


def aplicar(request, encontrados, index, limit=24):
    selected = _eligible_chunks(request, encontrados)[: max(0, min(limit, 24))]
    clauses = [
        terms
        for req in request.get("request_requirements", ())
        if isinstance(req, dict)
        and len(terms := _requirement_substantive_terms(str(req.get("text") or ""))) >= 3
    ]
    sentences = _scope(request)
    if not selected or len(clauses) < 2 or not sentences:
        return selected
    titles, pages = _catalog(index)
    named = [
        sid
        for sid, label in titles.items()
        if any(_named(label, sentence) for sentence in sentences)
        and _eligible_chunks(request, pages[sid][:1])
    ]
    if len(named) != 1:
        return selected
    sid = named[0]
    candidates = _eligible_chunks(request, pages[sid])
    choices = _passages(candidates, clauses, clauses[0])
    ids = {r["chunk_id"] for r in selected}
    represented = {i for i, score, row in choices if row["chunk_id"] in ids}
    counts = Counter(r["source_id"] for r in selected)
    protected = {r.get("adjacent_to") for r in selected}
    added = 0
    for requirement in range(len(clauses)):
        if requirement in represented or added == 2:
            continue
        options = [(score, row) for i, score, row in choices if i == requirement]
        if not options:
            continue
        best_score = max(score for score, _ in options)
        best = {r["chunk_id"]: r for score, r in options if score == best_score}
        if len(best) != 1:
            continue
        row = next(iter(best.values()))
        extra = {**row, "retrieval_channel": "named_work_requirement"}
        if len(selected) < min(limit, 24):
            selected.append(extra)
        else:
            replace = next(
                (
                    pos
                    for pos in reversed(range(8, len(selected)))
                    if selected[pos].get("retrieval_channel") == "document_content"
                    and counts[selected[pos]["source_id"]] > 1
                    and selected[pos]["source_id"] != sid
                    and not selected[pos].get("adjacent_to")
                    and not selected[pos].get("document_identity_rank")
                    and selected[pos]["chunk_id"] not in protected
                ),
                None,
            )
            if replace is None:
                continue
            counts[selected[replace]["source_id"]] -= 1
            selected[replace] = extra
        added += 1
        represented.update(i for i, _, hit in choices if hit["chunk_id"] == row["chunk_id"])
    return selected
