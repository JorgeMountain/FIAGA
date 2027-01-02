"""Borradores de alcance limitado sobre pasajes ya seleccionados y cotejados.

La selección del lector orienta el tema. Ninguna conclusión del lector sustituye
la cita literal y ninguna cita cierra los pendientes de la revisión.

No agregar plantillas ni expresiones regulares por PQRS. Extender la cobertura
con identificadores, metadatos de catálogo y comprobaciones compartidas. Si el
pasaje no permite separar el encabezado, la fecha o la norma, queda pendiente.
La fecha de un acto no prueba por sí sola sus efectos ni el ejercicio del cargo.
"""

from __future__ import annotations

import re
from collections import defaultdict

from .independent_support import secondary_source_ids
from .information_requests import awaiting_condition, conditional_copy
from .partial_records import receipt_excerpt, record_excerpt
from .retrieval_local import _EFFECTIVE, _labelled_date
from .retrieval_query import _extract_requested_articles
from .source_scope import _plain_lexical_text as plain
from .source_scope import source_in_scope, tokenize
from .source_sufficiency import coverage_uses
from .source_validity import extract_date_intervals, parse_date_text
from .text_trust import has_trusted_text, is_verified_ocr

# Texto controlado, compartido con la comprobación de atribución. Nunca se acepta
# un indicador del cliente como prueba del origen de una frase.
COPY_CONDITION = "La solicitud de copia está condicionada a una respuesta afirmativa."
COPY_PENDING = "Aún falta confirmar ese supuesto e identificar, en su caso, los documentos."
IDENTITY_CAUTIONS = (
    "La coincidencia de nombre no confirma la identidad de las partes.",
    "Antes de entregar una copia debe verificarse si corresponde al instrumento solicitado.",
)

_ARTICLE = re.compile(r"\bart(?:iculo|\.)\s*(\d+)\b")
_ACT = re.compile(
    r"\b(resolución|acuerdo|decreto)\s+(?:(?:rectoral|superior|académic[oa])\s+)?"
    r"(?:N[.°ºo]*\s*)?\d{1,7}(?:\s+del?)?\s+"
    r"\d{1,2}\s+de\s+\w+\s+del?\s+\d{4}\b",
    re.I,
)
_OFFICE = re.compile(r"\b(?:nombrar|designar|encargar)\b[^.]{25,600}", re.I)
_RESTRICTED = re.compile(
    r"@|\b(?:cedula|identificad[oa]s?|telefono|cuenta bancaria|celular|correo|dni|"
    r"direccion|domicilio|peticionari[oa]|solicitante|C\.?\s*C\.)\b|(?:\d[ .-]?){8}",
    re.I,
)


def _passage(locations, i, j, citation, source):
    """Volver a comprobar los límites locales incluso si la frase aparece varias veces."""
    loc = locations.get((i, j))
    if (not source.get("chunk_id") or not source.get("source_id")
            or not isinstance(source.get("quote"), str)
            or any(type(source.get(k)) is not int or source[k] < 1
                   for k in ("page", "line_start", "line_end"))):
        return None
    if not loc or any(
        source.get(b) is None or loc.get(a) != source[b] or type(loc[a]) is not type(source[b])
        for a, b in (
            ("chunk_id", "chunk_id"),
            ("source_id", "source_id"),
            ("page", "page"),
            ("chunk_line_start", "line_start"),
            ("chunk_line_end", "line_end"),
        )
    ):
        return None
    start, end = loc.get("passage_line_start"), loc.get("passage_line_end")
    lines = source["quote"].splitlines(True)
    if (type(start) is not int or type(end) is not int
            or not 1 <= start <= end <= len(lines)
            or source["line_start"] + end - 1 > source["line_end"]):
        return None
    quote = "".join(lines[start - 1 : end])
    if not quote.strip() or quote != citation.get("quote"):
        return None
    return quote


def _appointment(query, text, reference_date):
    """Atribuir un nombramiento a su acto sin deducir la continuidad en el cargo."""
    # El encabezado y la disposición deben constar dentro del mismo rango validado.
    acts = list(_ACT.finditer(text))
    cutoff = parse_date_text(reference_date)
    if len(acts) != 1 or not cutoff:
        return None
    act = acts[0]
    issued = parse_date_text(act[0])
    if not issued or issued[1] > cutoff[0]:
        return None
    words = set(tokenize(query))
    for appointment in _OFFICE.finditer(text, act.end()):
        if plain(text[:appointment.start()]).rstrip().endswith(" no"):
            continue
        # Citar solo los extremos que identifican el nombramiento. Se omiten
        # la identificación, la remuneración y los demás datos del personal.
        phrase = appointment[0]
        who = re.match(r"[^,]{15,120}(?=,)", phrase)
        role = re.search(
            r"\b(?:para (?:que )?(?:desempeñe|desempeñar|ocupar) el cargo de|"
            r"en el cargo de|como)\s+([^,]{4,105})",
            phrase,
            re.I,
        )
        if (not who or not role or role.start() < who.end() or not role[1].strip()
                or plain(role[1]).split()[0] not in words):
            continue
        article = "la" if plain(act[1]) == "resolucion" else "el"
        return (
            f"En {article} {act[0]} consta la siguiente disposición sobre el cargo consultado "
            f"«{who[0]} […] {role[0]}». "
            "Este acto documenta la designación. Queda por comprobar quién ejercía "
            "el cargo en la fecha consultada."
        )
    return None


def _contract(query, source, text):
    """Un encabezado relacionado es una pista de identificación, nunca una entrega."""
    from .contract_copies import _SECONDARY, copy_clues

    # La familia contract_record no distingue un encabezado de una cláusula.
    # Exigir un bloque inicial completo y aislado dentro de la cita cotejada.
    if source["page"] != 1 or source["line_start"] != 1:
        return None
    heading = text
    header = " ".join(source["quote"].split())[:220]
    normalized = plain(heading)
    if (
        not normalized.startswith(("contrato ", "convenio "))
        or {"nit", "representada", "representado"}.intersection(tokenize(heading))
        or heading not in header
        or heading not in {
            " ".join(p.split()) for p in source["quote"].replace("\r\n", "\n").split("\n\n")
        }
        or _SECONDARY.search(plain(header))
        or _SECONDARY.search(plain(source.get("title") or ""))
        or not any(f" {phrase} " in f" {normalized} " for phrase, _ in copy_clues(query))
    ):
        return None
    # Las demás pistas pueden ser alternativas o referirse al objeto. Una sola
    # coincidencia permite mostrar el candidato sin confirmar sus partes.
    return " ".join((
        f"En la búsqueda de la copia se localizó un documento con el encabezado «{heading}».",
        *IDENTITY_CAUTIONS,
    ))


def _possession(source, text, reference_date):
    """La fecha de efectos y el ejercicio actual son afirmaciones diferentes."""
    if (source.get("provenance_receipt") or {}).get("origin") != "institutional_extract":
        return None
    title = source.get("title") or ""
    if "acta de posesion" not in plain(title):
        return None
    # Citar la línea completa. La fecha del catálogo solo sirve de contraste.
    lines = (" ".join(line.split()) for line in text.splitlines())
    effects = [line for line in lines if _labelled_date(_EFFECTIVE, plain(line))]
    if len(effects) != 1 or len(effects[0]) > 300 or "no" in tokenize(effects[0]):
        return None
    dates = extract_date_intervals(effects[0], mask_norm_citations=False)
    issued = (source.get("retrieval_metadata") or {}).get("issued_on")
    cutoff = parse_date_text(reference_date)
    if (
        len(dates) != 1 or dates[0][0] != dates[0][1]
        or dates != extract_date_intervals(title, mask_norm_citations=False)
        or (issued and parse_date_text(issued) != dates[0])
        or not cutoff or dates[0][1] > cutoff[0]
    ):
        return None
    return (
        f"El acta de posesión precisa «{effects[0].rstrip('.')}». "
        "La continuidad en el cargo sigue pendiente de verificación."
    )


def _matches_norm(query, title, number, source_id):
    """Reutilizar la identificación de normas por nombre o referencia numerada."""
    from .retrieval_normative import _named_articles
    from .retrieval_query import _articles_by_norm, _extract_norm_title_refs

    requested = _articles_by_norm(query)
    if requested:
        # El catálogo separa con puntos medios el número, el año y el título.
        title = re.sub(r"(?<=\d)\s*·\s*(?=\d{4}\b)", " de ", title)
        refs = _extract_norm_title_refs([title])
        return (
            len(refs) == 1
            and plain(title).startswith(refs[0][0].split("_")[0] + " ")
            and number in requested.get(refs[0], ())
        )
    doc = {"doc_id": source_id, "titulo_original_bd": title}
    return (source_id, number) in _named_articles(query, [doc])


def _norm_heading(query, source, fragments):
    """Resolver una sigla de catálogo solo con el encabezado citado del mismo original."""
    from .retrieval_query import _expand_norm_abbreviations

    title = plain(source.get("title") or "").replace("_", " ")
    headings = set()
    for other, quote, loc in fragments:
        if (other["source_id"] != source["source_id"] or other["page"] != 1
                or other["line_start"] != 1 or loc["passage_line_start"] != 1
                or other["category"] != source["category"] or not source.get("sha256")
                or any(other.get(k) != source.get(k) for k in ("sha256", "version", "title"))):
            continue
        match = _ACT.match(" ".join(quote.split()))
        if not match:
            continue
        # Una norma mencionada en el objeto o en una derogatoria no es el encabezado.
        heading = match[0]
        aliases = _expand_norm_abbreviations([heading])
        if not any(title.split(" ", 1)[0] == plain(a).replace(" ", "") for a in aliases):
            continue
        issued = parse_date_text(heading)
        if issued and issued in extract_date_intervals(query, mask_norm_citations=False):
            headings.add((heading, other["chunk_id"]))
    return next(iter(headings)) if len(headings) == 1 else None


def _norm_excerpt(query, source, passage, supported):
    meta = source.get("retrieval_metadata") or {}
    if (
        source.get("validity") in {"superseded", "repealed"}
        or meta.get("article_status") not in (None, "vigente")
        or meta.get("inferred_doc_status") == "derogada_o_sustituida"
    ):
        return None
    text = " ".join(passage.split())
    named = _extract_requested_articles([query], lists=True)
    if named:
        # Un artículo de otra norma con la misma numeración no basta.
        direct = [i for i in _ARTICLE.finditer(plain(text)) if i[1] in named]
        if len(direct) != 1 or len(plain(text)) != len(text):
            return None
        norm = source.get("title") or source.get("filename") or ""
        number = direct[0][1]
        if meta.get("article_number") is not None and str(meta["article_number"]) != number:
            return None
        if not _matches_norm(query, norm, number, source["source_id"]):
            return None
        if {"edicion", "version"}.intersection(tokenize(query)):
            dates = extract_date_intervals(query, mask_norm_citations=False)
            edition = [d for d in dates if d[0] == d[1]]
            if edition and not set(edition) <= set(
                extract_date_intervals(norm, mask_norm_citations=False)
            ):
                return None
        # Conservar todas las frases del pasaje, incluidas condiciones y excepciones.
        # Si la cita termina en mitad de otro párrafo, solo cabe usar los anteriores
        # completos. Nunca extender la cita al resto del fragmento.
        following = _ARTICLE.search(plain(text), direct[0].end())
        end = following.start() if following else len(text)
        if not text[:end].rstrip().endswith((".", "!", "?")):
            paragraphs = passage.replace("\r\n", "\n").split("\n\n")
            end = min(end, len(" ".join(" ".join(paragraphs[:-1]).split())))
        text = text[direct[0].start():end].rstrip()
        if not text.endswith((".", "!", "?")):
            return None
        topical = {x for x in tokenize(text) if len(x) > 5 and x != "articulo"}
        topical.difference_update(tokenize(norm))
        if not topical.intersection(tokenize(query)):
            return None
    elif not supported or source.get("validity") != "current":
        return None
    if not 30 <= len(text) <= 600:
        return None
    limit = (
        "Esta regla general por sí sola no acredita una autorización para el caso consultado."
        if re.search(r"\b(?:autoric\w*|autoriz\w*|permit\w*)\b", plain(query))
        else "La aplicación de esta regla al caso consultado sigue pendiente de verificación."
    )
    return f"El pasaje normativo consultado señala «{text.rstrip('.')}». {limit}"


def _excerpt(request, source, passage, supported):
    text = " ".join(passage.split())
    query = request["description"]
    category = source["category"]
    family = source.get("doc_family") or (source.get("retrieval_metadata") or {}).get("doc_family")
    if family == "institutional_locator":
        return None
    if category == "historical_attachment" and family == "contract_record":
        return _contract(query, source, text)
    if family == "institutional_act" or category == "case_evidence":
        if family == "institutional_act":
            possession = _possession(source, passage, request.get("reference_date"))
            if possession:
                return possession
        appointment = _appointment(query, text, request.get("reference_date"))
        if appointment:
            return appointment
    if category in {"institutional_norm", "national_norm"}:
        return _norm_excerpt(query, source, passage, supported)
    if not 30 <= len(text) <= 600:
        return None
    if supported and category == "case_evidence" and source.get("case_id") == request["case_id"]:
        return (
            f"En la documentación del expediente consta «{text}». "
            "La respuesta es parcial y requiere completar la verificación de los demás puntos."
        )
    return None


def _coverage_links(summary):
    """No atribuir el pasaje a otro inciso ni aceptar índices ambiguos."""
    requirements = summary["request_requirements"]
    if not all(r.get("id") and isinstance(r.get("text"), str) and r["text"].strip()
               for r in requirements):
        return None
    required = [r["id"] for r in requirements]
    checks = summary.get("requirement_checks", [])
    if (len(required) != len(set(required)) or len(checks) != len(required)
            or {check.get("requirement_id") for check in checks} != set(required)):
        return None
    by_index = {}
    count = len(summary.get("coverage", []))
    for check in checks:
        if check.get("status") not in {"supported", "pending"}:
            return None
        indexes = check.get("coverage_indexes")
        if (not isinstance(indexes, list)
                or any(type(i) is not int or not 0 <= i < count for i in indexes)
                or len(indexes) != len(set(indexes))):
            return None
        for index in indexes:
            by_index.setdefault(index, []).append(check)
    return by_index


def _candidate(position, source, loc, text, *references):
    return (
        position, str((source.get("retrieval_metadata") or {}).get("issued_on") or ""),
        source.get("sha256") or source["source_id"], loc["page"],
        loc["chunk_line_start"], loc["passage_line_start"], loc["passage_line_end"],
        tuple(dict.fromkeys((*references, source["chunk_id"]))), text,
    )


def has_contradiction(finding):
    summary = finding.get("sufficiency") or {}
    return any(
        gap.get("basis") == "contradiction"
        for group in (finding.get("checks"), finding.get("missing"),
                      summary.get("uncertainties"), summary.get("evaluated_gaps"))
        for gap in group or ()
    )


def evidence_partial(request, finding, pending):
    """Elaborar únicamente texto atribuido, sin invocar al modelo ni aceptar datos libres."""
    summary = finding.get("sufficiency") or {}
    if (
        not request
        or not request.get("case_id")
        or request.get("id") != finding.get("request_id")
        or not request.get("request_requirements")
        or request["request_requirements"] != summary.get("request_requirements")
        or (finding.get("analysis_diagnostic") or {}).get("code") not in {
            "validated", "validated_after_repair",
        }
        or finding.get("status") != "needs_evidence"
        or finding.get("error")
        or "analysis_error" in finding.get("evidence_states", [])
        or not pending
        or not any(
            p.get("blocks_approval", True)
            and p.get("basis") != "metadata_only"
            and p.get("stage") != "fulfillment"
            for p in pending
        )
    ):
        return None
    links = _coverage_links(summary)
    supports = finding.get("supports", [])
    if (not links or any(not s.get("chunk_id") for s in supports)
            or len({s["chunk_id"] for s in supports}) != len(supports)):
        return None
    excluded = secondary_source_ids(finding)
    lookups = defaultdict(list)
    for entry in finding.get("secop_lookups", []):
        if entry.get("source_id"):
            lookups[entry["source_id"]].append(entry)
    sources = {
        s["chunk_id"]: s
        for s in supports
        if (
            s.get("source_id") not in excluded
            and not s.get("origin_case_id")
            and s.get("origin_selection") != "candidate"
            and s.get("validity") not in ("superseded", "repealed")
            and has_trusted_text(s)
            and s.get("is_latest")
            and (
                s.get("extraction_status") in (None, "ready")
                or (
                    s.get("extraction_status") == "partial"
                    and (s.get("document_needs_review") is True or is_verified_ocr(s))
                )
            )
            and source_in_scope(request, s)
            and s.get("category") not in ("historical_response", "historical_petition")
            and not s.get("secop_inventory")
            and not s.get("tabular_query")
            and not s.get("sap_citation")
            and s.get("lane") != "tabular"
            and (s.get("retrieval_metadata") or {}).get("lane") != "tabular"
            and not any((s.get("retrieval_metadata") or {}).get(key)
                        for key in ("review_only", "partial_extract", "row_example"))
        )
    }
    locations = {}
    for loc in finding.get("citation_locations", []):
        if loc.get("kind") != "coverage":
            continue
        index = (loc.get("aspect_index"), loc.get("citation_index"))
        if any(type(k) is not int or k < 0 for k in index) or index in locations:
            return None
        locations[index] = loc
    expected = {
        (i, j) for i, aspect in enumerate(summary.get("coverage", []))
        for j in range(len(aspect.get("citations", [])))
    }
    if locations.keys() != expected:
        return None
    if has_contradiction(finding) or any(p.get("basis") == "contradiction" for p in pending):
        # Las discrepancias no pasan al redactor ni al generador de extractos sueltos.
        # Solo se pueden presentar juntas las versiones cotejadas del mismo instrumento.
        from .contrast_records import contrast_paragraphs

        passages = defaultdict(list)
        for i, aspect in enumerate(summary["coverage"]):
            if not links.get(i) or aspect["use"] not in {"attributed_content", "verified_fact"}:
                continue
            for j, c in enumerate(aspect["citations"]):
                source = sources.get(c.get("chunk_id"))
                if not source or aspect["use"] not in coverage_uses(source, source.get("role")):
                    continue
                quote = _passage(locations, i, j, c, source)
                if not quote:
                    return None
                passages[source["chunk_id"]].append(quote)
        paragraphs = contrast_paragraphs(request, finding, pending, sources, passages, _RESTRICTED)
        return _partial_state(paragraphs, pending) if paragraphs else None
    positions = {r["id"]: n for n, r in enumerate(request["request_requirements"])}
    candidates = []
    receipts = defaultdict(list)
    documents = defaultdict(list)
    for i, aspect in enumerate(summary.get("coverage", [])):
        checks = links.get(i)
        if not checks or aspect.get("use") not in {"attributed_content", "verified_fact", "rule"}:
            continue
        linked = {check["requirement_id"] for check in checks}
        query = " ".join(r["text"] for r in request["request_requirements"] if r["id"] in linked)
        supported = all(c["status"] == "supported" for c in checks)
        position = min(positions[c["requirement_id"]] for c in checks)
        citations = aspect.get("citations", [])
        fragments = []
        for j, c in enumerate(citations):
            source = sources.get(c.get("chunk_id"))
            if not source or aspect["use"] not in coverage_uses(source, source.get("role")):
                break
            excerpt = _passage(locations, i, j, c, source)
            if not excerpt:
                break
            fragments.append((source, excerpt, locations[i, j]))
        if not fragments or len(fragments) != len(citations):
            continue
        # Cada transcripción procede de un solo rango, sin unir líneas omitidas.
        # Los rótulos y los datos independientes mantienen sus referencias.
        multiple = len({s["source_id"] for s, _, _ in fragments}) > 1
        for source, quote, loc in fragments:
            external = lookups.get(source["source_id"])
            if external or (source.get("origin") or "").startswith("SECOP II (datos.gov.co)"):
                # No transcribir la ficha como prosa. Identidad y campos deben estar
                # citados por el mismo inciso, aunque consten en aspectos separados.
                if (external and len(external) == len(checks) == 1
                        and source.get("case_id") == request["case_id"]
                        and not any(
                            source["source_id"] in (p.get("linked_source_ids") or [])
                            or source["chunk_id"] in (p.get("linked_chunk_ids") or [])
                            for p in pending
                        )
                        and aspect["use"] == "attributed_content"
                        and (aspect.get("application") or {}).get("status") == "not_requested"):
                    receipts[position, query, source["chunk_id"]].append((quote, loc))
                continue
            if (source["category"] == "historical_attachment"
                    and source.get("role") == "historical_evidence"):
                documents[source["chunk_id"]].append(quote)
            if multiple:
                family = source.get("doc_family") or (source.get("retrieval_metadata") or {}).get(
                    "doc_family"
                )
                if (family not in {"contract_record", "institutional_act"}
                        or not source.get("provenance_receipt")):
                    continue
            text = _excerpt({**request, "description": query}, source, quote,
                            supported and len(fragments) == 1)
            references = []
            if not text and source["category"] in {"institutional_norm", "national_norm"}:
                if header := _norm_heading(query, source, fragments):
                    text = _norm_excerpt(query, {**source, "title": header[0]}, quote, False)
                    if text:
                        text = f"El documento se identifica como «{header[0]}». {text}"
                        references.append(header[1])
            if text and not _RESTRICTED.search(plain(text)):
                candidates.append(_candidate(position, source, loc, text, *references))
            elif (not multiple and source["category"] == "historical_attachment"
                    and aspect["use"] == "attributed_content"
                    and (aspect.get("application") or {}).get("status") == "not_requested"):
                text = record_excerpt(query, source, quote, supported=supported,
                                      restricted=_RESTRICTED)
                if text:
                    candidates.append(_candidate(position, source, loc, text))
    for (position, query, chunk_id), entries in receipts.items():
        source = sources[chunk_id]
        text = receipt_excerpt(query, source, [q for q, _ in entries],
                               lookups[source["source_id"]][0], restricted=_RESTRICTED)
        if text:
            candidates.append(_candidate(position, source, entries[0][1], text))
    paragraphs = []
    seen = set()
    for *_, chunk_ids, text in sorted(candidates):
        if text in seen:
            continue
        seen.add(text)
        paragraphs.append(dict(text=text, cited_chunk_ids=list(chunk_ids)))
        if len(paragraphs) == 4:
            break
    if (not paragraphs and documents and not finding.get("tabular_result")
            and summary.get("attribution_only_allowed")
            and not any(p.get("reason_code") in {"source_identity", "provenance"}
                        for p in pending)):
        # Un pendiente de contenido, documento o aplicabilidad de otro inciso
        # tampoco invalida los campos verificados del documento original.
        from .independent_records import independent_paragraphs

        paragraphs = independent_paragraphs(request, finding, [], sources, documents, _RESTRICTED)
    if not paragraphs:
        return None
    # La condición pertenece al escrito, incluso si la tarea pasó a cumplimiento.
    if conditional_copy(request) and any(p.get("kind") == "document" for p in pending):
        paragraphs[-1]["text"] += " " + COPY_CONDITION
        if awaiting_condition(request, pending):
            paragraphs[-1]["text"] += " " + COPY_PENDING
    return _partial_state(paragraphs, pending)


def _partial_state(paragraphs, pending):
    return {
        "draft": dict(
            status="needs_evidence", paragraphs=paragraphs, pending=pending, evidence_partial=True
        ),
        "checks": dict(
            status="needs_changes",
            local_checks=[],
            issues=[
                dict(
                    code="partial_evidence",
                    paragraph_index=None,
                    description="La respuesta parcial mantiene verificaciones abiertas.",
                )
            ],
        ),
    }
