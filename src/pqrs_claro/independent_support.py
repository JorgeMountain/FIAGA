"""Una transcripción opcional no debe impedir citar otra fuente suficiente."""

from __future__ import annotations

import re
import unicodedata
from copy import deepcopy

from .evidence_contract import source_version
from .models import DomainError
from .performance_metrics import operation
from .periods import (
    PERIOD_RE,
    PERIOD_SEP_CLASS,
    extract_periods_list,
    normalize_period_token,
)
from .request_intent import classify_request_intent
from .source_documents import numbered_document_references
from .source_scope import source_in_scope


def secondary_source_ids(finding):
    return {sid for c in finding.get("secondary_source_checks", [])
            for sid in c["linked_source_ids"]}


def _coverage_matches(request, finding, *, pending=None):
    """Check every requirement, optionally allowing one named pending OCR gap."""
    coverage = finding.get("sufficiency") or {}
    requirements = request.get("request_requirements") or []
    checks = coverage.get("requirement_checks") or []

    def matches(check):
        disputed = pending is not None and check["requirement_id"] == pending
        missing = check.get("missing_indexes")
        return (
            check["status"] == ("pending" if disputed else "supported")
            and check["coverage_indexes"]
            and (missing == [0] if disputed else not missing)
            and not check.get("uncertainty_indexes")
        )

    return bool(
        finding.get("request_id") == request["id"]
        and finding.get("status") in {"references_found", "needs_evidence"}
        and not finding.get("error")
        and requirements
        and coverage.get("request_requirements") == requirements
        and coverage.get("coverage_complete") is (pending is None)
        and coverage.get("attribution_only_allowed") is True
        and not coverage.get("uncertainties")
        and (pending is not None or not coverage.get("evaluated_gaps"))
        and len(checks) == len(requirements)
        and {c["requirement_id"] for c in checks} == {r["id"] for r in requirements}
        and all(matches(c) for c in checks)
        and coverage.get("coverage")
        and all(
            row["use"] in {"attributed_content", "rule"}
            and row["application"]["status"] == "not_requested"
            and row.get("citations")
            for row in coverage["coverage"]
        )
    )


def _explicit_transcription(request, finding, candidates):
    """A single unresolved OCR fact must have literal, otherwise usable coverage.

    Require the reader's own gap and the normalized passage check to agree. A
    search failure, a second unresolved component or a private fact is ineligible.
    """
    coverage = finding.get("sufficiency") or {}
    if finding.get("status") != "needs_evidence" or coverage.get("coverage_complete") is not False:
        return None
    gaps = coverage.get("evaluated_gaps") or []
    missing = finding.get("missing") or []
    checks = coverage.get("requirement_checks") or []
    pending = [c for c in checks if c.get("status") == "pending"]
    if (
        finding.get("actions") or "analysis_error" in finding.get("evidence_states", [])
        or len(gaps) != 1 or len(missing) != 1 or len(pending) != 1
        or not _coverage_matches(request, finding, pending=pending[0]["requirement_id"])
    ):
        return None
    gap, check = gaps[0], missing[0]
    chunks = gap.get("source_chunk_ids") or []
    if (
        gap.get("kind") != "fact" or gap.get("reason_code") != "transcription"
        or gap.get("stage") != "evidence" or gap.get("basis") not in {"unspecified", "content_gap"}
        or not gap.get("affected_claim") or not gap.get("why_unresolved")
        or any(check.get(key) != value for key, value in gap.items() if key != "source_chunk_ids")
        or len(chunks) != 1 or check.get("linked_chunk_ids") != chunks
        or check.get("scope_key") != "passage" or check.get("state") != "confirmation_pending"
        or check.get("request_ids") != [request["id"]] or not check.get("blocks_approval")
        or (check.get("resolution") or {}).get("status") != "open"
    ):
        return None
    supports = finding.get("supports", [])
    source = next((s for s in supports if s["chunk_id"] == chunks[0]), None)
    if (
        not source or not source.get("document_id") or not source.get("sha256")
        or source.get("method") != "ocr" or source.get("needs_review") is not True
        or source.get("is_latest") is not True or source.get("validity") == "superseded"
        or check.get("linked_source_ids") != [source["source_id"]]
        or check.get("source_versions") != [source_version(source)]
        or any(s.get("case_id") or s.get("category") == "case_evidence"
               or not source_in_scope(request, s) for s in supports)
        or not _citations_match(finding, candidates)
    ):
        return None
    rows = coverage["coverage"]
    if {i for c in checks for i in c["coverage_indexes"]} != set(range(len(rows))):
        return None
    if not any(
        rows[i]["use"] == "attributed_content"
        and any(c["chunk_id"] == chunks[0] for c in rows[i]["citations"])
        for i in pending[0]["coverage_indexes"]
    ):
        return None
    return source


def _fallback_source(check, selected):
    chunks = check.get("linked_chunk_ids") or []
    source = selected.get(chunks[0]) if len(chunks) == 1 else None
    if (
        not source or not source.get("sha256") or not source.get("document_id")
        or not source.get("needs_review")
        or source.get("method") != "ocr"
        or check.get("linked_source_ids") != [source["source_id"]]
        or check.get("stage") != "evidence"
        or check.get("scope_key") != "passage"
        or check.get("reason_code") != "transcription"
        or check.get("kind") != "clarification"
        or check.get("basis") not in {None, "unspecified"}
        or check.get("affected_claim")
        or check.get("why_unresolved")
        or (check.get("resolution") or {}).get("status") != "open"
    ):
        return None
    location = "sección" if source.get("location_kind") == "section" else "página"
    title = source.get("title") or source.get("filename") or source["source_id"]
    expected = (
        f"Contrastar la transcripción de «{title}», {location} {source['page']}, con su original."
    )
    return source if check.get("description") == expected else None


def _document_name_tokens(value):
    text = unicodedata.normalize("NFKD", value.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.findall(r"[^\W_]+", text))


def _native_candidates(request, finding, candidates, *, explicit=None):
    checks = finding.get("missing") or []
    if (
        not checks
        or (explicit is None and not _coverage_matches(request, finding))
    ):
        return []
    own_texts = [
        str(request.get("title") or ""), str(request.get("description") or ""),
        *(r["text"] for r in request.get("request_requirements", [])),
        *(r.get("quote") or "" for r in request.get("source_refs", [])),
    ]
    # A shortened identification may omit a separate mandate in the original.
    # Do not inherit mandates from other requests in the case context.
    if any(classify_request_intent({"description": text})["intents"] != ["information"]
           for text in own_texts if text):
        return []
    question = " ".join(own_texts)
    # A guide cannot substitute for the text of an explicitly requested authority.
    # «De acuerdo con» introduces a reference; its object may itself name an Acuerdo.
    authority_text = re.sub(r"\bde\s+acuerdo\s+con\b", " ", question, flags=re.I)
    if numbered_document_references(question) or re.search(
        r"\b(resoluci[oó]n|acuerdo|decreto|ley|circular|acto administrativo)\b",
        authority_text, re.I,
    ):
        return []
    if re.search(
        r"\b(?:original|adjunt[oa]|anex[oa]|firmad[oa]|autenticidad|transcripci[oó]n|"
        r"cotej(?:ar|o|e)|firma)\b",
        question, re.I,
    ):
        return []
    if explicit and re.search(
        r"\b(?:originales|resoluciones|decretos|acuerdos|circulares|leyes|sentencia|"
        r"actas?|mi (?:expediente|caso|historial))\b", authority_text, re.I,
    ):
        return []
    selected = {s["chunk_id"]: s for s in finding["supports"]}
    transcription_sources = (
        [explicit] if explicit else [_fallback_source(c, selected) for c in checks]
    )
    if not all(transcription_sources):
        return []
    explicit_names = {
        _document_name_tokens(s[k])
        for s in transcription_sources for k in ("title", "filename") if s.get(k)
    }
    if any(f" {name} " in f" {_document_name_tokens(text)} "
           for text in own_texts for name in explicit_names if text and name):
        return []
    excluded = {s["source_id"] for s in transcription_sources}
    documents = {s.get("document_id") for s in transcription_sources}
    hashes = {s.get("sha256") for s in transcription_sources}
    available = {
        c["chunk_id"]: c
        for c in candidates
        if c.get("document_id") and c.get("sha256")
        and c["sha256"] not in hashes
        and c["source_id"] not in excluded
        and c.get("document_id") not in documents
        and (not explicit or (not c.get("case_id") and c.get("category") != "case_evidence"))
        and source_in_scope(request, c)
        and c.get("method") == "native"
        and c.get("needs_review") is False
        and c.get("is_latest") is True
        and c.get("review_status") == "reviewed"
        and (
            (c.get("category") in {"institutional_norm", "national_norm"}
             and c.get("validity") == "current")
            or (c.get("category") == "case_evidence" and request.get("case_id")
                and c.get("case_id") == request["case_id"]
                and c.get("validity") in {"current", "not_applicable"})
        )
    }
    # Pass all authorized native passages from retrieval in order so multi-page
    # documents preserve context and competing native sources can expose conflicts.
    return list(available.values())


_ATTRIBUTION_VERBS = (
    r"consignaba|consigna|indicaba|indica|señalaba|señala|"
    r"establecía|establece|fijaba|fija|disponía|dispone|preveía|prevé|"
    r"contemplaba|contempla|definía|define|determinaba|determina|"
    r"precisaba|precisa|especificaba|especifica|mencionaba|menciona"
)
_SUBJECT_FRAMED_VERBS = (
    r"permite|permitía|autoriza|autorizaba|otorga|otorgaba|reconoce|reconocía|"
    r"prohíbe|prohibía|impide|impedía|exige|exigía|requiere|requería|obliga|obligaba|"
    r"regula|regulaba|aplica|aplicaba|incluye|incluía|excluye|excluía"
)
_PERIOD_TOKEN = PERIOD_RE
_PERIOD_MODIFIER = (
    r"(?:\s+(?:(?:de|del|para|en)\s+)?"
    r"(?:(?:el|la)\s+)?(?:(?:per[ií]odo|semestre|convocatoria|proceso(?:\s+de\s+admisión)?)"
    r"(?:\s+académic[oa])?\s+)?"
    rf"(?:19|20|21)\d{{2}}\s*{PERIOD_SEP_CLASS}\s*[1-4])?"
)
_GENERIC_DOC = (
    r"(?:la\s+(?:guía(?:\s+técnica)?|normativa|tabla|directriz)"
    r"|el\s+(?:calendario|manual|instructivo|reglamento|cronograma|documento|procedimiento))"
)
_DOCUMENT_SUBJECT = _GENERIC_DOC + r"(?:\s+de\s+admisión)?" + _PERIOD_MODIFIER
_GENERIC_FRAME = re.compile(
    r"^(?:según\s+" + _DOCUMENT_SUBJECT + r",\s*|" + _DOCUMENT_SUBJECT
    + r"\s+(?:" + _ATTRIBUTION_VERBS + r")\s+(?:que\s+)?)"
)
_REPORTED_IN_PAST = re.compile(
    r"^(" + _DOCUMENT_SUBJECT + r")\s+(?:consignó|indicó|señaló|estableció|fijó|dispuso|"
    r"previó|contempló|definió|determinó|precisó|especificó|mencionó)(?=\s)"
)
_PERIOD_CLAUSE = re.compile(
    r"\b(?:en|para|de|del)\s+"
    r"(?:(?:el|la)\s+)?(?:(?:periodo|semestre|convocatoria|proceso(?:\s+de\s+admisión)?)"
    r"(?:\s+académic[oa])?\s+)?"
    rf"((?:19|20|21)\d{{2}}\s*{PERIOD_SEP_CLASS}\s*[1-4])"
    r"(?![\d/\-\u2010-\u2015\u2212]),?"
)
_POPULATION_LEVEL_QUALIFIERS = {
    "pregrado": "pregrado",
    "posgrado": "posgrado",
    "postgrado": "posgrado",
    "maestria": "maestria",
    "doctorado": "doctorado",
    "especializacion": "especializacion",
    "tecnologia": "tecnologia",
    "tecnologico": "tecnologico",
}
_MODALITY_SCOPE_QUALIFIERS = {
    "virtual": "virtual",
    "presencial": "presencial",
    "semipresencial": "semipresencial",
    "distancia": "distancia",
    "hibrido": "hibrid",
    "hibrida": "hibrid",
}
_AUDIENCE_SCOPE_QUALIFIERS = {
    "reingreso": "reingreso",
    "transferencia": "transferencia",
    "extranjero": "extranjer",
    "extranjeros": "extranjer",
    "extranjera": "extranjer",
    "extranjeras": "extranjer",
    "indigena": "indigena",
    "indigenas": "indigena",
    "regional": "regional",
    "regiones": "regional",
}
_PREFIX_SCOPE_MAP = {
    **_POPULATION_LEVEL_QUALIFIERS,
    **_MODALITY_SCOPE_QUALIFIERS,
    **_AUDIENCE_SCOPE_QUALIFIERS,
}
_SCOPE_DISPLAY_LABEL = {
    "pregrado": "pregrado",
    "posgrado": "posgrado",
    "maestria": "maestría",
    "doctorado": "doctorado",
    "especializacion": "especialización",
    "tecnologia": "tecnología",
    "tecnologico": "tecnológico",
    "virtual": "modalidad virtual",
    "presencial": "modalidad presencial",
    "semipresencial": "modalidad semipresencial",
    "distancia": "educación a distancia",
    "hibrid": "modalidad híbrida",
    "reingreso": "reingreso",
    "transferencia": "transferencia",
    "extranjer": "aspirantes extranjeros",
    "indigena": "población indígena",
    "regional": "sedes regionales",
}
_EXCLUSIVE_SCOPE_MARKER = re.compile(
    r"\b(?:unicamente|solamente|solo|exclusivamente)\b"
)


def _normalize_period(value):
    return normalize_period_token(value)


def _extract_periods(text):
    return extract_periods_list(text)


def _extract_scope_set(text, mapping):
    plain = _strip_accents(str(text or ""))
    return frozenset(mapping[w] for w in re.findall(r"[a-z]+", plain) if w in mapping)
_PERIOD_BOUNDARY_WORDS = frozenset({
    "antes", "después", "partir", "desde", "hasta", "fuera",
    "salvo", "excepto", "distinto", "distinta", "diferente", "no",
})
_SPANISH_MONTHS = frozenset({
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "setiembre", "octubre", "noviembre", "diciembre",
})
_DATE_THEN_EVENT = re.compile(
    r"(\d{1,2}(?: (?:y|al) \d{1,2})? de (?:" + "|".join(sorted(_SPANISH_MONTHS)) +
    r") de \d{4}) para ([^\d]+)"
)
_WRITTEN_NUMBERS = {
    "cero": "0", "dos": "2", "tres": "3", "cuatro": "4", "cinco": "5",
    "seis": "6", "siete": "7", "ocho": "8", "nueve": "9", "diez": "10",
    "once": "11", "doce": "12", "trece": "13", "catorce": "14", "quince": "15",
    "veinte": "20", "treinta": "30", "cuarenta": "40", "cincuenta": "50",
    "sesenta": "60", "setenta": "70", "ochenta": "80", "noventa": "90", "cien": "100",
}
_STRICT_NEGATIONS = frozenset({
    "no", "nunca", "jamas", "tampoco", "ningun", "ninguno", "ninguna",
    "sin", "prohibido", "prohibida", "prohibe", "prohibia", "impide",
    "impedia", "imposibilita", "niega", "excluye", "excluia",
})
_BOUNDARY_WORDS = frozenset({
    "salvo", "excepto", "unicamente", "solamente", "solo", "exclusivamente",
    "menos", "antes", "despues", "desde", "hasta", "minimo", "maximo",
    "superior", "inferior", "mayor", "menor", "distinto", "distinta", "diferente",
})
_RESCHEDULE_STEMS = (
    "reprogram", "aplaz", "cancel", "suspend", "modific", "derog", "revoc",
)
_OCCURRED_PAST = re.compile(
    r"\b(?:se\s+(?:realizo|efectuo|celebro|presento|llevo\s+a\s+cabo|"
    r"aplico|ejecuto|cumplio|otorgo|entrego)"
    r"|tuvo\s+lugar|ocurrio"
    r"|fue\s+(?:realizad[oa]|efectuad[oa]|celebrad[oa]|aplicad[oa]|entregad[oa]))\b"
)
_AUTHORITY_PHRASES = (
    "consejo academico", "consejo superior", "consejo de facultad", "rectoria",
    "vicerrectoria", "decanatura", "secretaria general", "comite de admision",
    "ministerio", "corte", "juzgado", "tribunal", "procuraduria",
    "contraloria", "superintendencia",
)
_UNSTRIPPED_ACT_NOUNS = re.compile(
    r"\b(?:resolucion|acuerdo|decreto|ley|circular|acta|sentencia)\b"
)
_QUALIFIER_EXACT = frozenset({
    "virtual", "presencial", "semipresencial", "sede", "campus", "regional",
    "pregrado", "posgrado", "maestria", "doctorado", "especializacion",
    "externo", "externa", "interno", "interna", "habil", "habiles",
    "opcional", "narp", "otra", "otro", "otros", "otras",
    "descuento", "recargo", "cobro", "devolucion", "reembolso",
    "multa", "sancion", "exencion", "exoneracion", "aprobacion",
    "rechazo", "anulacion", "perdida", "prorroga", "renovacion",
    "transferencia", "reingreso",
})
_QUALIFIER_STEMS = (
    "hibrid", "extemporane", "ordinari", "obligatori", "voluntari",
    "gratuit", "exent", "indigena", "extranjer",
)
_TOPIC_STOPWORDS = frozenset({
    "a", "al", "ante", "bajo", "cada", "caso", "como", "con", "contra", "cual",
    "cuales", "cuando", "de", "del", "debe", "deben", "deber", "debera", "deberan",
    "dentro", "dia", "dias", "donde", "durante", "el", "ella", "ellas", "ello",
    "ellos", "en", "entre", "era", "eran", "es", "esa", "esas", "ese", "eses",
    "eso", "esos", "esta", "estaba", "estaban", "estan", "estar", "este", "estos",
    "fecha", "fechas", "forma", "fue", "fueron", "ha", "haber", "hacia", "han",
    "hay", "la", "las", "le", "les", "lo", "los", "manera", "mas", "mediante",
    "mes", "meses", "mismo", "misma", "muy", "ni", "o", "para", "parte", "pero",
    "plazo", "por", "puede", "pueden", "podra", "podran", "que", "quien", "quienes",
    "se", "sea", "sean", "segun", "ser", "sera", "seran", "seria", "serian", "si",
    "sido", "sobre", "son", "su", "sus", "tambien", "tan", "tendra", "tendran",
    "tendria", "tendrian", "tener", "termino", "tiene", "tienen", "tipo", "todo",
    "todos", "toda", "todas", "u", "un", "una", "unas", "uno", "unos", "valor",
    "vez", "y", "ya",
    "aplica", "aplican", "aplicar", "asciende", "cabo", "celebrar", "celebrara",
    "celebraria", "consigna", "consignaba", "consiste", "corresponde", "corresponden",
    "dispone", "disponia", "efectua", "efectuar", "efectuara", "efectuaria",
    "establece", "establecia", "fija", "fijaba", "indica", "indicaba", "lleva",
    "llevara", "llevaria", "lugar", "otorga", "otorgan", "permite", "permiten",
    "presenta", "presentan", "presentar", "presentara", "presentaria", "presentarse",
    "preve", "preveia", "programado", "programada", "programados", "programadas",
    "realiza", "realizar", "realizara", "realizaria", "senala", "senalaba",
    "convocatoria", "periodo", "semestre", "proceso", "academico", "academica",
    "vigente", "vigentes",
})


def _strip_accents(value):
    text = unicodedata.normalize("NFKD", value.casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def _normalize_claim_text(value):
    return " ".join(unicodedata.normalize("NFC", value).casefold().split()).replace(
        "período", "periodo"
    )


def _support_titles(finding):
    titles = set()
    for support in finding.get("supports", []):
        raw = _normalize_claim_text(str(support.get("title") or ""))
        if not raw:
            continue
        titles.add(raw)
        without_version = re.sub(r"\s*[-–·]\s*v\d+\s*$", "", raw).strip()
        if without_version:
            titles.add(without_version)
        head = raw.split(" · ", 1)[0].strip()
        if head and len(head.split()) >= 2:
            titles.add(head)
    return titles


_COORDINATED_FRAME_VERBS = (
    r"presenta|presentaba|contiene|contenía|adopta|adoptaba|fija|fijaba|"
    r"establece|establecía|recoge|recogía|publica|publicaba|incluye|incluía"
)


def _strip_attribution_prefixes(text, source_titles):
    prefixes = []
    for _ in range(2):
        attributed = re.match(
            r"^(?:según|conforme al?|de acuerdo con)\s+(?:la |el )?([^,]+),\s*", text
        )
        if attributed and attributed[1] in source_titles:
            prefixes.append(attributed[0])
            text = text[attributed.end() :]
            continue
        coord_attr = re.match(
            rf"^(?:la |el )?(.+?)\s+(?:{_COORDINATED_FRAME_VERBS})\s+"
            rf"({_GENERIC_DOC}(?:\s+de\s+admisión)?{_PERIOD_MODIFIER})\s+"
            rf"y\s+(?:{_ATTRIBUTION_VERBS})\s+(?:que\s+)?",
            text,
        )
        if coord_attr and coord_attr[1] in source_titles:
            prefixes.append(coord_attr[0])
            text = text[coord_attr.end() :]
            continue
        appos_attr = re.match(
            rf"^(?:la |el )?(.+?),\s*que\s+(?:{_COORDINATED_FRAME_VERBS})\s+"
            rf"({_GENERIC_DOC}(?:\s+de\s+admisión)?{_PERIOD_MODIFIER}),\s+"
            rf"(?:{_ATTRIBUTION_VERBS})\s+(?:que\s+)?",
            text,
        )
        if appos_attr and appos_attr[1] in source_titles:
            prefixes.append(appos_attr[0])
            text = text[appos_attr.end() :]
            continue
        verb_attr = re.match(
            rf"^(?:la |el )?(.+?)\s+(?:{_ATTRIBUTION_VERBS})\s+(?:que\s+)?",
            text,
        )
        if verb_attr and verb_attr[1] in source_titles:
            prefixes.append(verb_attr[0])
            text = text[verb_attr.end() :]
            continue
        subj_attr = re.match(
            rf"^((?:la |el )?(.+?)\s+)(?=(?:{_SUBJECT_FRAMED_VERBS})\b)",
            text,
        )
        if subj_attr and subj_attr[2] in source_titles:
            prefixes.append(subj_attr[1])
            text = text[subj_attr.end() :]
            continue
        generic = _GENERIC_FRAME.match(text)
        if generic:
            prefixes.append(generic[0])
            text = text[generic.end() :]
            continue
        break
    return " ".join(prefixes), text


def _capitalize_first(text):
    text = text.strip()
    return text[0].upper() + text[1:] if text else text


def _restore_stripped_scope(
    original, stripped_prefix, rewritten, primary_titles, *, narrowed_periods=()
):
    """Re-attach period, admission, or level/modality scope from the stripped title."""
    prefix_lower = stripped_prefix.casefold()
    if "de admisión" in prefix_lower or "de admision" in prefix_lower:
        rewritten = re.sub(
            r"\b([Ee]l examen)"
            r"(?=\s+(?:para|se|estaba|est[aá]|tendr|en|el|los|d[ií]as?|\d)|[.,;:]?$)",
            r"\1 de admisión",
            rewritten,
        )
    orig_periods = list(dict.fromkeys(_extract_periods(stripped_prefix)))
    present_periods = set(_extract_periods(rewritten))
    if present_periods and present_periods <= set(orig_periods):
        missing_periods = []
    elif not present_periods and len(orig_periods) > 1 and narrowed_periods:
        narrowed = [p for p in orig_periods if p in set(narrowed_periods)]
        missing_periods = narrowed or orig_periods
    else:
        missing_periods = [p for p in orig_periods if p not in present_periods]
    if len(missing_periods) > 2:
        return original
    orig_scopes = []
    for tok in re.findall(r"[a-z]+", _strip_accents(stripped_prefix)):
        canon = _PREFIX_SCOPE_MAP.get(tok)
        if canon and canon not in orig_scopes:
            orig_scopes.append(canon)
    present_scopes = _extract_scope_set(rewritten, _PREFIX_SCOPE_MAP)
    missing_scopes = [s for s in orig_scopes if s not in present_scopes]
    if len(missing_scopes) > 3:
        return original
    prefix_parts = []
    if missing_scopes:
        labels = [_SCOPE_DISPLAY_LABEL.get(s, s) for s in missing_scopes]
        prefix_parts.append("para " + " y ".join(labels))
    if missing_periods:
        if len(missing_periods) == 1:
            period_phrase = (
                f"en el período {missing_periods[0]}"
                if prefix_parts
                else f"para el período {missing_periods[0]}"
            )
        else:
            period_phrase = (
                f"en los períodos {missing_periods[0]} y {missing_periods[1]}"
                if prefix_parts
                else f"para los períodos {missing_periods[0]} y {missing_periods[1]}"
            )
        prefix_parts.append(period_phrase)
    if prefix_parts:
        body = rewritten.strip()
        if body and body[0].isupper() and not body[:2].isupper():
            body = body[0].lower() + body[1:]
        rewritten = f"{_capitalize_first(' '.join(prefix_parts))}, {body}"
    else:
        rewritten = _capitalize_first(rewritten)
    # Self-check: never return a rewrite that alters any factual invariant.
    orig_inv = _claim_invariants(original, primary_titles, narrowed_periods=narrowed_periods)
    new_inv = _claim_invariants(rewritten, set())
    p_periods, a_periods = orig_inv["periods"], new_inv["periods"]
    if len(set(p_periods)) > 1 or len(set(a_periods)) > 1:
        if p_periods != a_periods:
            return original
    elif set(p_periods) != set(a_periods):
        return original
    for key in ("numbers_dates", "negations", "modality", "authorities", "qualifiers"):
        if orig_inv[key] != new_inv[key]:
            return original
    if not (orig_inv["topic"] <= new_inv["topic"]):
        return original
    return rewritten


def _hypothesis_claim_for_verification(claim, primary_titles, *, narrowed_periods=()):
    """Remove only the primary OCR source's own title framing from a hypothesis.

    Only called after _native_candidates confirmed the user did not request a
    specific act/document. Preserves every period, date, number, negation,
    qualifier and any non-source authority unchanged.
    """
    raw = " ".join(unicodedata.normalize("NFC", str(claim)).split())
    if not raw or not primary_titles:
        return claim
    coord = re.match(
        rf"^(?:la |el )?(.+?)\s+(?:{_COORDINATED_FRAME_VERBS})\s+"
        rf"({_GENERIC_DOC}(?:\s+de\s+admisi[oó]n)?{_PERIOD_MODIFIER})\s+"
        rf"y\s+((?:{_ATTRIBUTION_VERBS})\s+(?:que\s+)?)",
        raw,
        re.IGNORECASE,
    )
    if coord and _normalize_claim_text(coord[1]) in primary_titles:
        rewritten = _capitalize_first(f"{coord[2]} {raw[coord.start(3) :]}")
        return _restore_stripped_scope(
            claim,
            raw[: coord.start(2)],
            rewritten,
            primary_titles,
            narrowed_periods=narrowed_periods,
        )
    appos = re.match(
        rf"^(?:la |el )?(.+?),\s*que\s+(?:{_COORDINATED_FRAME_VERBS})\s+"
        rf"({_GENERIC_DOC}(?:\s+de\s+admisi[oó]n)?{_PERIOD_MODIFIER}),\s+"
        rf"((?:{_ATTRIBUTION_VERBS})\s+(?:que\s+)?)",
        raw,
        re.IGNORECASE,
    )
    if appos and _normalize_claim_text(appos[1]) in primary_titles:
        rewritten = _capitalize_first(f"{appos[2]} {raw[appos.start(3) :]}")
        return _restore_stripped_scope(
            claim,
            raw[: appos.start(2)],
            rewritten,
            primary_titles,
            narrowed_periods=narrowed_periods,
        )
    attributed = re.match(
        r"^(?:seg[uú]n|conforme al?|de acuerdo con)\s+(?:la |el )?([^,]+),\s*",
        raw,
        re.IGNORECASE,
    )
    if attributed and _normalize_claim_text(attributed[1]) in primary_titles:
        return _restore_stripped_scope(
            claim,
            attributed[0],
            raw[attributed.end() :],
            primary_titles,
            narrowed_periods=narrowed_periods,
        )
    verb_que = re.match(
        rf"^(?:la |el )?(.+?)\s+(?:{_ATTRIBUTION_VERBS})\s+que\s+",
        raw,
        re.IGNORECASE,
    )
    if verb_que and _normalize_claim_text(verb_que[1]) in primary_titles:
        return _restore_stripped_scope(
            claim,
            verb_que[0],
            raw[verb_que.end() :],
            primary_titles,
            narrowed_periods=narrowed_periods,
        )
    verb_direct = re.match(
        rf"^(?:la |el )?(.+?)\s+((?:{_ATTRIBUTION_VERBS}|{_SUBJECT_FRAMED_VERBS})\b)",
        raw,
        re.IGNORECASE,
    )
    if verb_direct and _normalize_claim_text(verb_direct[1]) in primary_titles:
        return _restore_stripped_scope(
            claim,
            raw[: verb_direct.start(2)],
            f"La normativa {raw[verb_direct.start(2) :]}",
            primary_titles,
            narrowed_periods=narrowed_periods,
        )
    return claim


def _claim_words(claim, source_titles, *, narrowed_periods=()):
    """Only normalize simple attribution and scheduling paraphrases.

    Keep the event, actor, periods, conditions, negation, time values and their
    order. A rescheduling, an actual occurrence, or another event must differ.
    """
    text = _normalize_claim_text(claim)
    prefixes, text = _strip_attribution_prefixes(text, source_titles)
    if "de admisión" in prefixes:
        text = re.sub(
            r"\bel examen(?=\s+(?:para|se|estaba|está|tendr|en|el|los|días?|\d)|[.,;:]?$)",
            "el examen de admisión",
            text,
        )
    prefix_periods = _extract_periods(prefixes)
    body_periods = _extract_periods(text)
    if body_periods and set(body_periods) <= set(prefix_periods):
        effective_prefix_periods = []
    elif not body_periods and len(set(prefix_periods)) > 1 and narrowed_periods:
        narrowed = [p for p in prefix_periods if p in set(narrowed_periods)]
        effective_prefix_periods = narrowed or prefix_periods
    else:
        effective_prefix_periods = prefix_periods
    extracted_periods = list(effective_prefix_periods)
    if len(set(effective_prefix_periods) | set(body_periods)) == 1:
        def _extract_period(match):
            before = text[: match.start()].rstrip().rsplit(None, 1)
            prev_word = before[-1].strip(",.;:") if before else ""
            if prev_word in _PERIOD_BOUNDARY_WORDS:
                return match[0]
            extracted_periods.append(_normalize_period(match[1]))
            return ""

        text = _PERIOD_CLAUSE.sub(_extract_period, text)
    text = PERIOD_RE.sub(lambda match: f"{match[1]}-{match[2]}", text)
    # Equivalencia acotada a una previsión (se efectuaría el 26). Fechas
    # anteriores, cancelaciones, cambios de sede o de sujeto conservan su léxico.
    text = re.sub(r"\ben(?=\s+(?:(?:el|los)\s+)?días?\s+\d)", "", text)
    day = r"(?=\s+(?:(?:el|los)\s+)?(?:días?\s+)?\d)"
    text = re.sub(
        r"\b(?:se (?:efectuar|realizar|celebrar|presentar)(?:á|ía)"
        r"|se llevar(?:á|ía) a cabo|tendr(?:á|ía) lugar"
        r"|est(?:á|aba) programad[oa] para|para)" + day,
        "",
        text,
    )
    text = re.sub(r"\b(?:(?:el|los)\s+(?:días?\s+)?|días?\s+)(?=\d)", "", text)
    tokens = tuple(re.findall(r"\d+(?:[.,:]\d+)?|[^\W\d_]+|[%$€£+−<>=/–-]", text))
    return (tokens, tuple(sorted(set(extracted_periods))))


def _claim_values(finding):
    """Compare whole assertions individually inside each requirement."""
    sufficiency = finding["sufficiency"]
    titles = _support_titles(finding)
    values = {}
    for check in sufficiency["requirement_checks"]:
        assertions = []
        for index in check["coverage_indexes"]:
            row = sufficiency["coverage"][index]
            narrowed = _row_narrowed_periods(row, finding)
            assertions.append(
                (row["use"], _claim_words(row["claim"], titles, narrowed_periods=narrowed))
            )
        values[check["requirement_id"]] = sorted(assertions)
    return values


def _reported_fact_words(claim, titles, *, narrowed_periods=()):
    # Only a recognized document can introduce this reporting verb. Keep the event verb.
    normalized, substitutions = _REPORTED_IN_PAST.subn(
        r"\1 indica", _normalize_claim_text(claim), count=1
    )
    tokens, periods = _claim_words(normalized, titles, narrowed_periods=narrowed_periods)
    words = " ".join(tokens)
    # A single date may precede its event ("15 de mayo de 2025 para la visita").
    # Keep word order within the date and the event, including all modifiers.
    date_first = _DATE_THEN_EVENT.fullmatch(words)
    if date_first:
        words = f"{date_first[2]} {date_first[1]}"
    return (words, periods), bool(substitutions)


def _light_stem(word):
    if len(word) >= 6:
        return word[:6]
    if len(word) >= 5 and word.endswith("es"):
        return word[:-2]
    if len(word) >= 4 and word.endswith("s"):
        return word[:-1]
    return word


def _claim_invariants(claim, source_titles, *, narrowed_periods=()):
    """Extract domain-agnostic factual invariants from a claim."""
    normalized = _normalize_claim_text(claim)
    prefixes, body = _strip_attribution_prefixes(normalized, source_titles)
    if "de admisión" in prefixes:
        body = re.sub(
            r"\bel examen(?=\s+(?:para|se|estaba|está|tendr|en|el|los|días?|\d)|[.,;:]?$)",
            "el examen de admisión",
            body,
        )
    prefix_periods = _extract_periods(prefixes)
    body_periods = _extract_periods(body)
    if body_periods and set(body_periods) <= set(prefix_periods):
        all_periods = body_periods
    elif not body_periods and len(set(prefix_periods)) > 1 and narrowed_periods:
        narrowed = [p for p in prefix_periods if p in set(narrowed_periods)]
        all_periods = narrowed or prefix_periods
    else:
        all_periods = prefix_periods + body_periods
    plain_body = _strip_accents(body)
    body_without_periods = _PERIOD_TOKEN.sub(" ", plain_body)

    numbers = []
    for tok in re.findall(r"\d+(?:[.,:]\d+)*|[%$€£<>=\+]|[a-z]+", body_without_periods):
        if tok[0].isdigit() or tok in {"%", "$", "€", "£", "<", ">", "=", "+"}:
            numbers.append(tok)
        elif tok in _WRITTEN_NUMBERS:
            numbers.append(_WRITTEN_NUMBERS[tok])
        elif tok in _SPANISH_MONTHS:
            numbers.append("septiembre" if tok == "setiembre" else tok)

    words = re.findall(r"[a-z]+", body_without_periods)
    negations = (
        tuple(sorted(w for w in words if w in _STRICT_NEGATIONS)),
        frozenset(w for w in words if w in _BOUNDARY_WORDS),
    )
    reschedule = frozenset(
        stem for w in words for stem in _RESCHEDULE_STEMS if w.startswith(stem)
    )
    occurred_past = bool(_OCCURRED_PAST.search(plain_body))

    authorities = set()
    for ref in numbered_document_references(body):
        authorities.add(_strip_accents(ref))
    for phrase in _AUTHORITY_PHRASES:
        if re.search(rf"\b{re.escape(phrase)}\b", plain_body):
            authorities.add(phrase)
    for match in _UNSTRIPPED_ACT_NOUNS.findall(plain_body):
        authorities.add(match)

    qualifiers = set(_extract_scope_set(prefixes, _PREFIX_SCOPE_MAP))
    if re.search(r"\bdias?\s+calendario\b", plain_body):
        qualifiers.add("dias_calendario")
    for w in words:
        if w in _PREFIX_SCOPE_MAP:
            qualifiers.add(_PREFIX_SCOPE_MAP[w])
        elif w in _QUALIFIER_EXACT:
            qualifiers.add("habil" if w == "habiles" else w)
        else:
            for stem in _QUALIFIER_STEMS:
                if w.startswith(stem):
                    qualifiers.add(stem)
                    break

    topic_words = set(words)
    for tok in re.findall(r"[a-z]+", _strip_accents(prefixes)):
        if tok in _PREFIX_SCOPE_MAP:
            topic_words.add(_PREFIX_SCOPE_MAP[tok])
    topic = frozenset(
        _light_stem(w)
        for w in topic_words
        if len(w) >= 3
        and w not in _TOPIC_STOPWORDS
        and w not in _SPANISH_MONTHS
        and w not in _WRITTEN_NUMBERS
        and w not in _STRICT_NEGATIONS
        and w not in _BOUNDARY_WORDS
    )
    return {
        "periods": tuple(all_periods),
        "numbers_dates": tuple(sorted(numbers)),
        "ordered_values": tuple(numbers),
        "negations": negations,
        "modality": (occurred_past, reschedule),
        "authorities": frozenset(authorities),
        "qualifiers": frozenset(qualifiers),
        "topic": topic,
    }


def _invariant_mismatches(
    primary_claim,
    alternate_claim,
    primary_titles,
    alternate_titles,
    *,
    primary_narrowed_periods=(),
):
    left = _claim_invariants(
        primary_claim, primary_titles, narrowed_periods=primary_narrowed_periods
    )
    right = _claim_invariants(alternate_claim, alternate_titles)
    mismatches = []

    p_periods, a_periods = left["periods"], right["periods"]
    if len(set(p_periods)) > 1 or len(set(a_periods)) > 1:
        if p_periods != a_periods:
            mismatches.append("periods")
    elif set(p_periods) != set(a_periods):
        mismatches.append("periods")

    for key in ("numbers_dates", "negations", "modality", "authorities", "qualifiers"):
        if left[key] != right[key]:
            mismatches.append(key)

    p_topic, a_topic = left["topic"], right["topic"]
    if p_topic or a_topic:
        if not p_topic or not a_topic:
            mismatches.append("topic_mismatch")
        else:
            overlap = len(p_topic & a_topic)
            if overlap / len(p_topic) < 0.6 or overlap / len(a_topic) < 0.5:
                mismatches.append("topic_mismatch")
    if mismatches == ["topic_mismatch"]:
        primary_words, primary_reported = _reported_fact_words(
            primary_claim, primary_titles, narrowed_periods=primary_narrowed_periods
        )
        alternate_words, alternate_reported = _reported_fact_words(
            alternate_claim, alternate_titles
        )
        if (primary_reported or alternate_reported) and primary_words == alternate_words:
            return []
    return mismatches


def _cited_support_texts(rows, finding):
    by_chunk = {s["chunk_id"]: s for s in finding.get("supports", [])}
    quotes, titles = [], []
    for row in rows:
        for citation in row.get("citations", []):
            if citation.get("quote"):
                quotes.append(str(citation["quote"]))
            support = by_chunk.get(citation.get("chunk_id"))
            if support and support.get("title"):
                titles.append(str(support["title"]))
    return " ".join(quotes), " ".join(titles)


def _row_narrowed_periods(row, finding):
    quotes, titles = _cited_support_texts([row], finding)
    title_periods = set(_extract_periods(titles))
    if len(title_periods) <= 1:
        return ()
    quote_periods = _extract_periods(quotes)
    if quote_periods and set(quote_periods) < title_periods:
        return tuple(dict.fromkeys(quote_periods))
    return ()


def _native_evidence_scope_mismatches(primary_row, primary, alt_rows, alternate):
    """Ensure cited native evidence does not contradict primary period or population scope."""
    primary_titles = _support_titles(primary)
    narrowed_periods = _row_narrowed_periods(primary_row, primary)
    primary_inv = _claim_invariants(
        primary_row["claim"], primary_titles, narrowed_periods=narrowed_periods
    )
    primary_quotes, primary_cited_titles = _cited_support_texts([primary_row], primary)
    alt_quotes, alt_cited_titles = _cited_support_texts(alt_rows, alternate)
    alt_combined = f"{alt_quotes} {alt_cited_titles}"
    mismatches = []

    claim_periods = set(primary_inv["periods"])
    title_periods = set(_extract_periods(primary_cited_titles))
    if claim_periods:
        req_periods = (
            claim_periods | title_periods
            if len(title_periods) == 1 and title_periods.isdisjoint(claim_periods)
            else claim_periods
        )
    else:
        quote_periods_primary = set(_extract_periods(primary_quotes))
        if quote_periods_primary:
            req_periods = (
                quote_periods_primary | title_periods
                if len(title_periods) == 1 and title_periods.isdisjoint(quote_periods_primary)
                else quote_periods_primary
            )
        else:
            req_periods = title_periods
    if req_periods:
        quote_periods = set(_extract_periods(alt_quotes))
        all_alt_periods = set(_extract_periods(alt_combined))
        if not (req_periods <= all_alt_periods) or (
            quote_periods and not (req_periods <= quote_periods)
        ):
            mismatches.append("periods")

    plain_alt_quotes = _strip_accents(alt_quotes)
    exclusive_quote = bool(_EXCLUSIVE_SCOPE_MARKER.search(plain_alt_quotes))
    for mapping in (_POPULATION_LEVEL_QUALIFIERS, _MODALITY_SCOPE_QUALIFIERS):
        valid_values = frozenset(mapping.values())
        req_scope = (
            (primary_inv["qualifiers"] & valid_values)
            | _extract_scope_set(primary_cited_titles, mapping)
        )
        quote_scope = _extract_scope_set(alt_quotes, mapping)
        all_alt_scope = _extract_scope_set(alt_combined, mapping)
        if req_scope:
            if (quote_scope and req_scope.isdisjoint(quote_scope)) or (
                all_alt_scope and req_scope.isdisjoint(all_alt_scope)
            ):
                if "qualifiers" not in mismatches:
                    mismatches.append("qualifiers")
        elif exclusive_quote and quote_scope:
            if "qualifiers" not in mismatches:
                mismatches.append("qualifiers")
    return mismatches


def _verify_independent_hypotheses(primary, alternate):
    """Verify explicit hypothesis confirmations against domain-agnostic invariants."""
    verifications = alternate.get("independent_verifications") or []
    by_key = {}
    for item in verifications:
        key = (item.get("requirement_id"), item.get("hypothesis_index"))
        if key in by_key:
            return "unconfirmed_hypothesis", {"error": "duplicate_hypothesis"}
        by_key[key] = item

    primary_suff = primary["sufficiency"]
    alt_suff = alternate["sufficiency"]
    alt_req_indexes = {
        check["requirement_id"]: set(check["coverage_indexes"])
        for check in alt_suff["requirement_checks"]
    }
    primary_titles = _support_titles(primary)
    alternate_titles = _support_titles(alternate)

    for check in primary_suff["requirement_checks"]:
        req_id = check["requirement_id"]
        allowed_indexes = alt_req_indexes.get(req_id, set())
        for h_index, cov_index in enumerate(check["coverage_indexes"]):
            verification = by_key.get((req_id, h_index))
            if not verification or verification.get("status") != "confirmed":
                return "unconfirmed_hypothesis", {
                    "requirement_id": req_id,
                    "hypothesis_index": h_index,
                    "status": verification.get("status") if verification else "missing",
                }
            linked = verification.get("coverage_indexes") or []
            if not linked or not set(linked) <= allowed_indexes:
                return "unconfirmed_hypothesis", {
                    "requirement_id": req_id,
                    "hypothesis_index": h_index,
                    "status": "unlinked",
                }
            primary_row = primary_suff["coverage"][cov_index]
            alt_rows = [alt_suff["coverage"][idx] for idx in linked]
            if any(row["use"] != primary_row["use"] for row in alt_rows):
                return "use_mismatch", {
                    "requirement_id": req_id,
                    "hypothesis_index": h_index,
                }
            combined_alt = " ".join(row["claim"] for row in alt_rows)
            mismatches = _invariant_mismatches(
                primary_row["claim"],
                combined_alt,
                primary_titles,
                alternate_titles,
                primary_narrowed_periods=_row_narrowed_periods(primary_row, primary),
            )
            for code in _native_evidence_scope_mismatches(
                primary_row, primary, alt_rows, alternate
            ):
                if code not in mismatches:
                    mismatches.append(code)
            if mismatches:
                return "invariant_mismatch", {
                    "requirement_id": req_id,
                    "hypothesis_index": h_index,
                    "failed_invariants": mismatches,
                }
    return None, None


_DESCRIBED_DOCUMENT = re.compile(
    rf"^(?:la |el )?(.+?),\s*(?:identificad[oa]|descrit[oa]|presentad[oa])"
    rf"(?: en el (?:fragmento|pasaje|texto|documento))? como ({_DOCUMENT_SUBJECT}),\s*"
    rf"(?:{_ATTRIBUTION_VERBS})\s+(?:que\s+)?"
)
_DATED_MONTH = re.compile(
    r"\b(" + "|".join(sorted(_SPANISH_MONTHS)) + r") de ((?:19|20|21)\d{2})\b"
)


def _transcription_claim(row, primary):
    """Discard a source label only for comparison, never rewrite a reader's citation."""
    text = _normalize_claim_text(row["claim"])
    frame = _DESCRIBED_DOCUMENT.match(text)
    if frame:
        cited = {c["chunk_id"] for c in row["citations"]}
        ocr = [s for s in primary["supports"] if s["chunk_id"] in cited and s["method"] == "ocr"]
        if frame[1] in _support_titles({"supports": ocr}):
            return f"según {frame[2]}, {text[frame.end():]}"
    return text


def _independent_row_mismatches(question, row, primary, other, alternate):
    """Check two independent readings against each other and the literal native passage."""
    claim = _transcription_claim(row, primary)
    answer = _normalize_claim_text(other["claim"])
    titles, other_titles = _support_titles(primary), _support_titles(alternate)
    quoted, _ = _cited_support_texts([row], primary)
    native, native_titles = _cited_support_texts([other], alternate)
    native = _normalize_claim_text(native)
    left = _claim_invariants(claim, titles)
    right = _claim_invariants(answer, other_titles)
    failures = _native_evidence_scope_mismatches(
        {**row, "claim": claim}, primary, [other], alternate
    )
    periods = set(_extract_periods(question))
    if periods and not periods <= set(_extract_periods(native + " " + native_titles)):
        failures.append("periods")
    # A native source may spell out an omitted calendar year. Do not derive it
    # from the semester, publication date or file name. A competing year blocks.
    dates = list(_DATED_MONTH.finditer(answer))
    if len(dates) == 1 and dates[0][0] in native:
        month, year = dates[0].groups()
        years = set(re.findall(
            r"\b(?:19|20|21)\d{2}\b", PERIOD_RE.sub(" ", f"{question} {quoted}")
        ))
        if (len(left["ordered_values"]) > 1 and left["ordered_values"][-1] == month
                and left["ordered_values"] + (year,) == right["ordered_values"]
                and years <= {year}):
            answer = _DATED_MONTH.sub(r"\1", answer)

    failures.extend(_invariant_mismatches(claim, answer, titles, other_titles))
    if left["ordered_values"] != _claim_invariants(answer, other_titles)["ordered_values"]:
        failures.append("numbers_dates")
    if left["topic"] != right["topic"]:
        failures.append("topic_mismatch")
    native_evidence = _claim_invariants(native, set())
    for facts, evidence in ((left, _claim_invariants(quoted, set())), (right, native_evidence)):
        if evidence["periods"] and not set(facts["periods"]) <= set(evidence["periods"]):
            failures.append("periods")
        values, literal = facts["ordered_values"], evidence["ordered_values"]
        if not any(literal[i:i + len(values)] == values for i in range(len(literal) + 1)):
            failures.append("literal_values")
        for key in ("negations", "modality"):
            if facts[key] != evidence[key]:
                failures.append(key)
    # A native citation must itself identify the event. A shared date or a
    # broad subject in the document title cannot ground a different event.
    if not right["topic"] or not right["topic"] <= native_evidence["topic"]:
        failures.append("literal_topic")
    # Offering two delivery modes in a passage about a date need not change
    # the date. Keep requested conditions and reject mutually exclusive scopes
    # on the same axis, without treating an incidental detail as an obligation.
    for axis in (
        _POPULATION_LEVEL_QUALIFIERS, _MODALITY_SCOPE_QUALIFIERS, _AUDIENCE_SCOPE_QUALIFIERS,
    ):
        requested = _extract_scope_set(question, axis)
        original = _extract_scope_set(quoted, axis)
        scope = _extract_scope_set(native, axis) or _extract_scope_set(native_titles, axis)
        if not requested <= scope or (original and scope and original.isdisjoint(scope)):
            failures.append("qualifiers")
    return list(dict.fromkeys(failures))


def _compare_independent_readings(request, primary, alternate):
    # All components must be present; compare assertions within the same
    # requirement only. Ambiguous splits or merges need manual review.
    first, second = primary["sufficiency"], alternate["sufficiency"]
    by_id = {c["requirement_id"]: c["coverage_indexes"] for c in second["requirement_checks"]}
    linked = {i for indexes in by_id.values() for i in indexes}
    if linked != set(range(len(second["coverage"]))):
        return "incomplete_coverage", None
    requirements = {r["id"]: r["text"] for r in request["request_requirements"]}
    for check in first["requirement_checks"]:
        rid = check["requirement_id"]
        indexes = check["coverage_indexes"]
        if len(indexes) != len(by_id[rid]):
            return "claim_mismatch", {"requirement_id": rid}
        for i, j in zip(indexes, by_id[rid], strict=True):
            row, other = first["coverage"][i], second["coverage"][j]
            if row["use"] != other["use"]:
                return "use_mismatch", {"requirement_id": rid}
            failures = _independent_row_mismatches(
                requirements[rid], row, primary, other, alternate
            )
            if failures:
                return "invariant_mismatch", {"requirement_id": rid, "failed_invariants": failures}
    return None, None


def _citations_match(finding, candidates):
    by_id = {c["chunk_id"]: c for c in candidates}
    citations = [c for row in finding["sufficiency"]["coverage"] for c in row["citations"]]
    cited = {c["chunk_id"] for c in citations}
    selected = {s["chunk_id"] for s in finding["supports"]}
    if not cited or not cited <= selected <= by_id.keys():
        return False

    def literal(value):
        return " ".join(unicodedata.normalize("NFC", value).split())

    return all(
        literal(c["quote"]) and literal(c["quote"]) in literal(by_id[c["chunk_id"]]["quote"])
        for c in citations
    ) and all(
        s.get(key) == by_id[s["chunk_id"]].get(key)
        for s in finding["supports"]
        for key in ("source_id", "document_id", "version", "sha256", "extraction_revision",
                    "method", "page", "line_start", "line_end", "quote")
    )


def _native_conflicts(request, alternate, native):
    """Keep evidenced disagreements auditable outside the primary finding's citations."""
    coverage = alternate.get("sufficiency") or {}
    conflicts = [
        item for item in alternate.get("missing", []) if item.get("basis") == "contradiction"
    ]
    if (not conflicts or alternate.get("request_id") != request["id"]
            or coverage.get("request_requirements") != request.get("request_requirements")
            or not _citations_match(alternate, native)):
        return []
    sources = {c["chunk_id"]: c for c in native}
    records = []
    for check in conflicts:
        linked = set(check.get("linked_chunk_ids") or [])
        quotes = dict.fromkeys(
            (c["chunk_id"], c["quote"])
            for row in coverage["coverage"] for c in row["citations"] if c["chunk_id"] in linked
        )
        if len(quotes) < 2 or {key for key, _ in quotes} != linked:
            continue
        records.append({
            "affected_claim": check.get("affected_claim"),
            "reason": check.get("why_unresolved"),
            "required_check": check["description"],
            "requirement_ids": check.get("requirement_ids", []),
            "citations": [
                {**{k: sources[cid][k] for k in ("source_id", "document_id", "version", "sha256",
                                                  "page", "line_start", "line_end")},
                 "chunk_id": cid, "quote": quote}
                for cid, quote in quotes
            ],
        })
    return records


def _hypotheses(primary):
    sufficiency = primary["sufficiency"]
    primary_titles = _support_titles(primary)
    return [
        {
            "requirement_id": check["requirement_id"],
            "claims": [
                {
                    "claim": _hypothesis_claim_for_verification(
                        sufficiency["coverage"][index]["claim"],
                        primary_titles,
                        narrowed_periods=_row_narrowed_periods(
                            sufficiency["coverage"][index], primary
                        ),
                    ),
                    "use": sufficiency["coverage"][index]["use"],
                }
                for index in check["coverage_indexes"]
            ],
        }
        for check in sufficiency["requirement_checks"]
    ]


def assess_with_independent_support(request, candidates, assess, *, check_scope=None):
    primary = assess(request, candidates)
    explicit = _explicit_transcription(request, primary, candidates)
    native = _native_candidates(request, primary, candidates, explicit=explicit)
    if not native:
        return primary
    if check_scope:
        check_scope()
    sufficiency = primary["sufficiency"]
    # A disputed reading must not be lent to the second reader as a hypothesis.
    # Give it the entire original question and compare the independent results locally.
    second_request = dict(request)
    if explicit:
        second_request.pop("_claims_to_verify", None)
    else:
        second_request["_claims_to_verify"] = _hypotheses(primary)
    try:
        with operation("sources.read_independent"):
            alternate = assess(second_request, native)
    except DomainError:
        # A failed optional reading cannot invalidate the completed primary one.
        return {
            **primary,
            "independent_read_status": "error",
            "independent_read_reason": "provider_error",
        }
    finally:
        if check_scope:
            check_scope()
    reason, detail = None, None
    if alternate.get("missing"):
        reason = "alternate_missing"
        detail = {
            "missing_count": len(alternate["missing"]),
            "reason_codes": list(
                dict.fromkeys(
                    item.get("reason_code") or "unspecified" for item in alternate["missing"]
                )
            ),
        }
    elif alternate.get("status") != "references_found":
        reason = "alternate_status"
        detail = {"status": alternate.get("status")}
    elif not _coverage_matches(request, alternate):
        reason = "incomplete_coverage"
    elif not _citations_match(alternate, native):
        reason = "citation_mismatch"
    elif explicit:
        reason, detail = _compare_independent_readings(request, primary, alternate)
    elif "independent_verifications" in alternate:
        reason, detail = _verify_independent_hypotheses(primary, alternate)
    elif _claim_values(alternate) != _claim_values(primary):
        reason = "claim_mismatch"
    else:
        alt_suff = alternate["sufficiency"]
        alt_by_req = {
            c["requirement_id"]: [alt_suff["coverage"][i] for i in c["coverage_indexes"]]
            for c in alt_suff["requirement_checks"]
        }
        for check in sufficiency["requirement_checks"]:
            alt_rows = alt_by_req.get(check["requirement_id"], [])
            for cov_index in check["coverage_indexes"]:
                mismatches = _native_evidence_scope_mismatches(
                    sufficiency["coverage"][cov_index], primary, alt_rows, alternate
                )
                if mismatches:
                    reason = "invariant_mismatch"
                    detail = {
                        "requirement_id": check["requirement_id"],
                        "failed_invariants": mismatches,
                    }
                    break
            if reason:
                break

    if reason:
        retained = {
            **primary,
            "independent_read_status": "insufficient",
            "independent_read_reason": reason,
        }
        if detail:
            retained["independent_read_detail"] = detail
        conflicts = _native_conflicts(request, alternate, native)
        if conflicts:
            retained["independent_read_conflicts"] = conflicts
        return retained
    checks = [{**deepcopy(c), "blocks_approval": False} for c in primary["missing"]]
    # Retain the primary candidate inventory for audit. The review cannot cite
    # an excluded transcription through the manual candidate picker.
    documents = deepcopy(primary.get("candidate_documents", []))
    selected_docs = {s["source_id"] for s in alternate["supports"]}
    excluded_docs = {sid for check in checks for sid in check["linked_source_ids"]}
    for doc in documents:
        doc["selected_as_support"] = doc["source_id"] in selected_docs
    return {
        **alternate,
        "independent_read_status": "supported",
        "candidate_documents": documents,
        "secondary_source_checks": checks,
        "selection_status": (
            "additional_candidates_available"
            if any(d["source_id"] not in selected_docs | excluded_docs for d in documents)
            else "all_candidates_selected"
        ),
    }
