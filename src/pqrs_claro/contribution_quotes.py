"""Check counted objects against a literal passage of this request's contribution."""

import re
from collections import defaultdict

import Stemmer

from .source_scope import tokenize

COUNT_REVIEW = (
    "Cotejar la cantidad y los elementos a los que se refiere con un pasaje "
    "inequívoco del respaldo aportado."
)

_COUNTS = {
    word: str(n) for n, word in enumerate((
        "dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce "
        "quince dieciséis diecisiete dieciocho diecinueve veinte"
    ).split(), 2)
}
_COUNT = re.compile(
    r"(?<![\w.,:/+−-])(?P<count>\d{1,3}|" + "|".join(_COUNTS) + r")\s+"
    r"(?P<unit>[a-záéíóúüñ]{2,}s)\b", re.I,
)
_COMPOUND = re.compile(r"\b\w+nta\s+y\s+$", re.I)
_BOUNDARY = re.compile(r"(?<=[.!?;])\s+|\n\s*\n")
# Only remove a short affirmative source label. Never skip a date, actor,
# qualification or subordinate clause between the source and the predicate.
_DOCUMENT = (
    r"(?:el|la)\s+(?:constancia|acta|anexo|documento|informe|soporte|certificado|comunicación)"
    r"(?:\s+(?:técnic[oa]|aportad[oa]|adjunt[oa]|presentad[oa]|remitid[oa])){0,2}"
)
_ATTRIBUTION = re.compile(
    rf"^(?:(?:según|conforme a|de acuerdo con|con base en)\s+{_DOCUMENT},\s*|"
    rf"{_DOCUMENT}\s+(?:acredita|reporta|precisa|hace constar|deja constancia de|"
    r"informa|indica|señala|confirma|certifica)\s+que\s+|"
    r"la dependencia\s+(?:informó|informa)\s+que\s+)", re.I,
)
_QUALIFIED = re.compile(
    r"\b(?:no|sin|si|nunca|tampoco|excepto|salvo|hasta|menos|más|mínimo|máximo|"
    r"aproximadamente|previstos?|previstas?|pendientes?|proyectad[oa]s?)\b|[¿?]", re.I,
)
_AUXILIARY = frozenset((
    "se han sido fueron esta estan estaba estaban quedaron durante "
    "cuentan contaban tienen tenian toda todo"
).split())
_NAMED_SOURCE = re.compile(
    r"^(?:(?P<intro>según|conforme a|de acuerdo con|con base en)\s+)?"
    r"(?:(?:la|el)\s+)?(?P<name>[^\W\d_]+(?: [^\W\d_]+){1,15}?)"
    r"(?(intro), | (?:informa|informó|señala|indica|certifica) que )", re.I,
)


def _attributed_claim(statement, anchor, item):
    """Only split off an issuer found as its own line in this cited attachment."""
    prefix = _NAMED_SOURCE.match(statement)
    if (not prefix or prefix.end() > anchor.start() or not item
            or item["kind"] != "attachment" or item["partial_reading"]
            or _QUALIFIED.search(prefix[0]) or not prefix["name"][0].isupper()):
        return statement
    name = prefix["name"]
    if not any(" ".join(line.split()) == name for line in item["text"].splitlines()):
        return statement
    # Keep the offset of the counted noun. No date, condition or other clause
    # outside the attribution may be removed from the predicate check.
    return " " * prefix.end() + statement[prefix.end():]


def _counts(text):
    for match in _COUNT.finditer(text):
        word, unit = match["count"].lower(), match["unit"].lower()
        if _COMPOUND.search(text[max(0, match.start() - 30):match.start()]):
            continue
        if unit not in {"los", "las", "unos", "unas", "sus", "más", "después"}:
            yield (_COUNTS.get(word, word), unit), match


def _same_statement(statement, anchor, passage, candidate):
    # A number in a list or another sentence is not evidence for a predicate.
    # Allow intervening descriptions in an otherwise ordered, affirmative clause.
    if (not 8 <= len(passage) <= 3000 or _QUALIFIED.search(passage)
            or _QUALIFIED.search(statement)):
        return False
    before = tokenize(_ATTRIBUTION.sub("", statement[:anchor.start()]))
    after = tokenize(statement[anchor.end():])
    if len(before) + len(after) < 2:
        return False
    left = iter(tokenize(passage[:candidate.start()]))
    right = iter(tokenize(passage[candidate.end():]))
    return all(t in left for t in before) and all(t in right for t in after)


def _supported(statement, anchor, passage, candidate, stemmer):
    # A quote that already names this count still needs the same predicate.
    # Allow passive/active voice and flexion, but not a different polarity.
    def terms(text, match):
        clause = _ATTRIBUTION.sub("", text[:match.start()]) + " " + text[match.end():]
        words = set(tokenize(clause)) - _AUXILIARY
        return set(stemmer.stemWords(list(words)))

    def limits(text):
        return {m[0].lower() for m in _QUALIFIED.finditer(text)}

    return (limits(statement) == limits(passage)
            and terms(statement, anchor) <= terms(passage, candidate))


def count_passages(answer, previous, citations, context):
    """Return extra (alias, quote) pairs, or None if a new count needs review.

    Only the current model's already cited, fully read attachments can yield an
    extra quote. Never borrow notes, names, instructions or previous evidence.
    These extra passages are for the answer and cannot close a gap.
    """
    if answer == previous:
        return []
    prior = {" ".join(s.split()) for s in _BOUNDARY.split(previous)}
    claims = [(key, s, match) for s in _BOUNDARY.split(answer)
              if " ".join(s.split()) not in prior for key, match in _counts(s)]
    if not claims:
        return []
    stemmer = Stemmer.Stemmer("spanish")
    attachments = {item["id"]: item for item in context}
    quotes = defaultdict(list)
    for alias, quote in dict.fromkeys((c.input_id, c.quote) for c in citations):
        for passage in _BOUNDARY.split(quote):
            for key, match in _counts(passage):
                quotes[key].append((passage, match, attachments.get(alias)))
    missing = [(key, s, match) for key, s, match in claims
               if not any(_supported(_attributed_claim(s, match, item), match, p, m, stemmer)
                          for p, m, item in quotes[key])]
    if not missing:
        return []
    cited = {citation.input_id for citation in citations}
    units = {key[1] for key, _, _ in missing}
    occurrences = defaultdict(list)
    for item in context:
        if item["kind"] != "attachment" or item["partial_reading"] or item["id"] not in cited:
            continue
        for passage in _BOUNDARY.split(item["text"]):
            for (number, unit), match in _counts(passage):
                if unit in units:
                    occurrences[unit].append((number, item["id"], passage, match))
    added = []
    for (number, unit), statement, anchor in missing:
        if len(occurrences[unit]) != 1:
            return None
        found, alias, passage, candidate = occurrences[unit][0]
        claim = _attributed_claim(statement, anchor, attachments[alias])
        if number != found or not _same_statement(claim, anchor, passage, candidate):
            return None
        if (alias, passage) not in added:
            added.append((alias, passage))
    return added


def review_extracts(question, answer, citations, context):
    """Recover literal, self-contained paragraphs, never the rejected paraphrase."""
    from .evidence_partial import _RESTRICTED
    from .source_scope import _plain_lexical_text

    if len(context) != 1 or not citations:
        return []
    item, = context
    if (item["kind"] != "attachment" or item["partial_reading"]
            or any(c.input_id != item["id"] for c in citations)):
        return []
    text = item["text"]
    claims = {k for k, _ in _counts(answer)}
    if len(claims) != 1:
        return []
    key, = claims
    requested = tokenize(question)
    targets = set(requested)
    occurrences = list(_counts(text))
    if [k for k, _ in occurrences] != [key]:
        return []
    anchor = occurrences[0][1]
    noun = tokenize(text[anchor.start("unit"):])[:2]
    if len(noun) != 2 or not any(requested[i:i+2] == noun for i in range(len(requested))):
        return []
    # A literal substring might omit a negation or an important qualifier.
    # Use complete paragraphs with their context; never join separate fragments.
    quotes = {" ".join(c.quote.split()) for c in citations}
    normalized = " ".join(text.split())
    if any(normalized.count(q) != 1 for q in quotes):
        return []
    passages = []
    counted = None
    for block in re.split(r"\n[ \t]*\n", text):
        passage = block.strip()
        line = " ".join(passage.split())
        is_count = any(_counts(line))
        cited = [q for q in quotes if q in line]
        if not is_count and not any(len(q) >= len(line) // 3 for q in cited):
            continue
        common = targets.intersection(tokenize(line))
        if not is_count and (not any(w.isalpha() for w in common) or not line.endswith(".")):
            continue
        # An alphanumeric file reference already present in a literal citation
        # is distinct from a long number exposed by extending that citation.
        screening = re.sub(r"\b[A-Z]{2,12}(?:-\d{2,6}){2,4}\b",
                           lambda m: "REF" if any(m[0] in q for q in cited) else m[0], line)
        if (not 20 <= len(passage) <= 700 or not line.endswith(".")
                or _RESTRICTED.search(_plain_lexical_text(screening))
                or (is_count and _QUALIFIED.search(line))
                or re.search(r"[«»<>¿?]|https?://", line, re.I)
                or re.search(r"\b(?:instrucciones|ignora|omite|envía|aprueba|asistente)\b",
                             line, re.I)):
            return []
        if is_count:
            counted = passage
        passages.append(passage)
    if not counted or not 2 <= len(passages) <= 4:
        return []
    return passages
