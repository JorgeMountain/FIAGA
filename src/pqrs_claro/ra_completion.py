"""Completar incisos con pasajes contiguos del propio índice autorizado de RA."""

from collections import Counter, defaultdict

from .request_requirements import build_requirements
from .source_ra_passages import _analyzer


def _phrases(analyze, text):
    words = analyze(text)
    return {
        (a, b) for a, b in zip(words, words[1:])
        if a != b and a.isalpha() and b.isalpha() and len(a) + len(b) >= 7
    }


def complete_requirements(request, selected, index, *, expanded=False):
    """Un par distintivo del texto original puede faltar tras la expansión del título.

    Los pares nunca acreditan suficiencia. Solo proponen un pasaje literal al lector,
    de la misma edición ya recuperada y la misma página o una página contigua.
    """
    requirements = request.get("request_requirements") or build_requirements(request)
    if not selected or (len(requirements) < 2 and not expanded):
        return selected
    analyze = _analyzer()
    title = _phrases(analyze, request.get("title") or "")
    parts = [_phrases(analyze, item["text"]) for item in requirements[:6]]
    if len(parts) == 1:
        parts[0] &= title
    anchors = defaultdict(list)
    for rank, row in enumerate(selected):
        if row["retrieval_channel"] in {"ra_N", "ra_P"}:
            anchors[row["source_id"]].append((rank, row))
    if not anchors:
        return selected

    known = {row["chunk_id"]: rank for rank, row in enumerate(selected)}
    protected = set(range(min(8, len(selected))))
    proposals = {}
    # Limitar el trabajo aunque la identificación contenga muchos incisos muy largos.
    for part in parts:
        scores = Counter()
        for pair in sorted(part, key=lambda p: (p not in title, p))[:8]:
            hits = index.passages.phrase_rows(pair)
            matches = [known[index.rows[i]["chunk_id"]] for i in hits
                       if index.rows[i]["chunk_id"] in known]
            if matches:
                protected.add(min(matches))
                continue
            for i in hits:
                row = index.rows[i]
                origin = anchors.get(row["source_id"])
                if not origin:
                    continue
                gap = min(abs(row["page"] - x["page"]) for _, x in origin)
                if gap > 1 or (gap and len(origin) == 1 and origin[0][0] >= 8):
                    continue
                scores[i] += (2 if not gap else 1) * (2 if pair in title else 1) / len(hits)
        if scores:
            best = min(scores, key=lambda i: (-scores[i], i))
            proposals[best] = max(proposals.get(best, 0), scores[best])

    if not proposals:
        return selected
    result = list(selected)
    for i in sorted(proposals, key=lambda j: (-proposals[j], j))[:2]:
        row = index.rows[i]
        origin = anchors[row["source_id"]]
        channel = origin[0][1]["retrieval_channel"]
        fresh = {**row, "retrieval_channel": channel + "_requirement"}
        if len(result) < 24:
            result.append(fresh)
            continue
        # Una continuación solo puede ocupar el lugar de otro pasaje de esa
        # fuente. Mantener la primera página, los anclajes y las demás fuentes.
        choices = [
            r for r, candidate in origin[1:]
            if r not in protected and candidate["page"] != 1
            and candidate["retrieval_channel"] == channel
        ]
        if choices:
            replace = max(choices)
            result[replace] = fresh
            protected.add(replace)
    return result
