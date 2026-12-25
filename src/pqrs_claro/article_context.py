"""Completar artículos literales de una misma edición con una cita por página."""

import re
from contextlib import closing

from .corpus_text import open_corpus_text

_ARTICLE = re.compile(r"^\s*art(?:[ií]culo\b|[.])\s*(?:n[º°o.]?\s*)?\d+", re.I)
_BOUNDARY = re.compile(
    r"^\s*(?:art(?:[ií]culo\b|[.])|cap[ií]tulo\b|t[ií]tulo\s+(?:[ivxlcdm]+|\d+)\b|"
    r"secci[oó]n\s+(?:[ivxlcdm]+|\d+)\b|anexo\b|disposiciones (?:finales|transitorias))",
    re.I,
)


def academic_topics(folded):
    """Términos institucionales, sin presuponer la norma, su artículo ni su edición."""
    if not re.search(r"\b(?:profesor\w*|docent\w*|academi\w*|facultad|catedra)\b", folded):
        return ()
    phrases = (
        (r"plan(?:es)? de trabajo", "plan de trabajo"),
        (r"cargas? (?:academicas?|docentes?)", "carga academica"),
        (r"evaluaci[oó]n (?:profesoral|docente)", "evaluacion docente"),
        (r"comisi[oó]n de estudios", "comision de estudios"),
        (r"dedicaci[oó]n exclusiva", "dedicacion exclusiva"),
    )
    return tuple(label for pattern, label in phrases if re.search(rf"\b(?:{pattern})\b", folded))


def extend(candidate, text, max_chars=3200):
    """Si se corta una enumeración, releer la página desde el ancla hasta el límite."""
    page = candidate["page"]
    start, end = candidate["line_start"], candidate["line_end"]
    lines = text.splitlines()
    if not (1 <= start <= end <= len(lines)):
        return candidate
    literal = "\n".join(lines[start - 1 : end])
    if literal != candidate["quote"] or len(literal) >= max_chars:
        return candidate
    headings = [i for i in range(start - 1, end) if _ARTICLE.match(lines[i])]
    if len(headings) != 1 or any(_BOUNDARY.match(v) for v in lines[headings[0] + 1 : end]):
        return candidate
    stop = end
    length = len(literal)
    for i in range(end, len(lines)):
        line = lines[i]
        if _BOUNDARY.match(line) or (line.strip().isupper() and len(line.strip()) > 4):
            break
        length += 1 + len(line)
        if length > max_chars:
            break
        if line.strip():
            stop = i + 1
    if stop == end:
        return candidate
    return {
        **candidate,
        "chunk_id": f"{candidate['source_id']}:{page}:{start}:{stop}",
        "line_end": stop,
        "quote": "\n".join(lines[start - 1 : stop]),
        "retrieval_metadata": {**candidate["retrieval_metadata"], "article_context": True},
    }


def continuation(candidate, current, following, max_chars=2400):
    """Solo admitir una numeración consecutiva, nunca combinar páginas en una cita."""
    if candidate["line_end"] != len(current.rstrip().splitlines()):
        return None
    parts = re.findall(r"(?m)^\s*(\d{1,3})[.)]\s+", candidate["quote"])
    if not parts or not re.match(rf"^\s*{int(parts[-1]) + 1}[.)]\s+", following):
        return None
    lines = following.splitlines()
    stop = size = 0
    for i, line in enumerate(lines):
        size += len(line) + 1
        if (
            size > max_chars
            or _BOUNDARY.match(line)
            or (line.strip().isupper() and len(line.strip()) > 4)
        ):
            break
        if line.strip():
            stop = i + 1
    if not stop:
        return None
    info = candidate["retrieval_metadata"]
    page = candidate["page"] + 1
    return {
        **candidate,
        "page": page,
        "line_start": 1,
        "line_end": stop,
        "quote": "\n".join(lines[:stop]),
        "chunk_id": f"{candidate['source_id']}:{page}:1:{stop}",
        "retrieval_metadata": {
            **info,
            "heading": lines[0],
            "continuation_of": candidate["chunk_id"],
            "coverage_priority": True,
        },
    }


def complete_articles(path, candidates, max_per_doc=None):
    targets = []
    for index, c in enumerate(candidates):
        info = c["retrieval_metadata"]
        if (
            info.get("lane") == "normative"
            and info.get("explicit_article")
            and not info.get("unit_id")
            and not c.get("case_id")
            and c.get("location_kind") == "page"
            and c.get("method") == "native"
            and not c.get("needs_review")
            and not c.get("origin_case_id")
            and c.get("source_id")
            and c.get("quote")
        ):
            targets.append(index)
    if not targets or not path.is_file():
        return candidates
    answered = list(candidates)
    occupied = {c["chunk_id"] for c in candidates}
    extras = []
    with closing(open_corpus_text(path, readonly=True)) as db:
        for index in targets:
            c = candidates[index]
            page = db.execute(
                """SELECT p.literal_text FROM document_pages p
                JOIN document_text_meta d USING(doc_id)
                WHERE p.doc_id=? AND p.page_no=? AND d.sha256=?
                AND p.needs_review=0 AND p.method='native'""",
                (c["source_id"], c["page"], c["sha256"]),
            ).fetchone()
            if page is None:
                continue
            updated = extend(c, page[0])
            if updated["chunk_id"] not in occupied:
                occupied.add(updated["chunk_id"])
                answered[index] = updated
            current = answered[index]
            if not current["retrieval_metadata"].get("article_context"):
                continue
            if current["line_end"] != len(page[0].rstrip().splitlines()):
                continue
            next_page = db.execute(
                """SELECT literal_text FROM document_pages
                WHERE doc_id=? AND page_no=? AND method='native' AND needs_review=0""",
                (c["source_id"], c["page"] + 1),
            ).fetchone()
            if not next_page:
                continue
            more = continuation(current, page[0], next_page[0])
            if more and more["chunk_id"] not in occupied and len(extras) < 2:
                occupied.add(more["chunk_id"])
                extras.append(more)
    for more in extras:
        same = [c for c in answered if c["source_id"] == more["source_id"]]
        if len(same) >= (3 if max_per_doc is None else max_per_doc):
            old = next(
                (c for c in reversed(same) if not c["retrieval_metadata"].get("coverage_priority")),
                None,
            )
            if old is None:
                continue
            answered.remove(old)
        pos = max(
            i for i, c in enumerate(answered) if c["retrieval_metadata"].get("coverage_priority")
        )
        answered.insert(pos + 1, more)
    return answered
