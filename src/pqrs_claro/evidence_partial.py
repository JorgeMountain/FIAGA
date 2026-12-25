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

from .independent_support import secondary_source_ids
from .information_requests import awaiting_condition
from .retrieval_local import _EFFECTIVE, _labelled_date
from .source_scope import _plain_lexical_text as plain
from .source_scope import source_in_scope, tokenize
from .source_sufficiency import coverage_uses
from .source_validity import extract_date_intervals, parse_date_text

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
    if not loc or any(
        loc.get(a) != source.get(b)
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
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines):
        return None
    quote = "".join(lines[start - 1 : end])
    if not quote.strip() or quote != citation.get("quote"):
        return None
    return " ".join(quote.split())


def _appointment(query, text, reference_date, original):
    """Atribuir un nombramiento a su acto sin deducir la continuidad en el cargo."""
    # En un mismo bloque el encabezado puede estar unas líneas más arriba del
    # artículo seleccionado. Un segundo acto en ese bloque sería ambiguo.
    acts = list(_ACT.finditer(text))
    if not acts:
        acts = list(_ACT.finditer(" ".join(original.split())))
    cutoff = parse_date_text(reference_date)
    if len(acts) != 1 or not cutoff:
        return None
    act = acts[0]
    issued = parse_date_text(act[0])
    if not issued or issued[1] > cutoff[0]:
        return None
    words = set(tokenize(query))
    for appointment in _OFFICE.finditer(text):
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
        if not who or not role or plain(role[1]).split()[0] not in words:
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
    heading = text.split(" […] ")[0]
    header = " ".join(source["quote"].split())[:220]
    normalized = plain(heading)
    if (
        not normalized.startswith(("contrato ", "convenio "))
        or {"nit", "representada", "representado"}.intersection(tokenize(heading))
        or heading not in header
        or heading not in {" ".join(p.split()) for p in source["quote"].split("\n\n")}
        or _SECONDARY.search(plain(header))
        or _SECONDARY.search(plain(source.get("title") or ""))
        or not any(f" {phrase} " in f" {normalized} " for phrase, _ in copy_clues(query))
    ):
        return None
    # Las demás pistas pueden ser alternativas o referirse al objeto. Una sola
    # coincidencia permite mostrar el candidato sin confirmar sus partes.
    return (
        f"En la búsqueda de la copia se localizó un documento con el encabezado «{heading}». "
        "La coincidencia de nombre no confirma la identidad de las partes. "
        "Antes de entregar una copia debe verificarse si corresponde al instrumento solicitado."
    )


def _possession(source, text, reference_date):
    """La fecha de efectos y el ejercicio actual son afirmaciones diferentes."""
    if (source.get("provenance_receipt") or {}).get("origin") != "institutional_extract":
        return None
    title = source.get("title") or ""
    if "acta de posesion" not in plain(title):
        return None
    # Citar la línea completa. La fecha del catálogo solo sirve de contraste.
    lines = (" ".join(line.split()) for line in (source.get("quote") or text).splitlines())
    effects = [line for line in lines if line in text and _labelled_date(_EFFECTIVE, plain(line))]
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
        refs = _extract_norm_title_refs([title])
        return (
            len(refs) == 1
            and plain(title).startswith(refs[0][0].split("_")[0] + " ")
            and number in requested.get(refs[0], ())
        )
    doc = {"doc_id": source_id, "titulo_original_bd": title}
    return (source_id, number) in _named_articles(query, [doc])


def _norm_excerpt(query, source, text, supported):
    meta = source.get("retrieval_metadata") or {}
    if (
        source.get("validity") in {"superseded", "repealed"}
        or meta.get("article_status") not in (None, "vigente")
        or meta.get("inferred_doc_status") == "derogada_o_sustituida"
    ):
        return None
    named = set(_ARTICLE.findall(plain(query)))
    if named:
        # Un artículo de otra norma con la misma numeración no basta.
        heading = " ".join(source["quote"].split())
        direct = [i for i in _ARTICLE.finditer(plain(heading)) if i[1] in named]
        if not direct:
            return None
        norm = source.get("title") or source.get("filename") or ""
        number = direct[0][1]
        if meta.get("article_number") is not None and str(meta["article_number"]) != number:
            return None
        if not _matches_norm(query, norm, number, source["source_id"]):
            return None
        start = direct[0].start()
        passage = heading[start:]
        following = _ARTICLE.search(plain(passage), direct[0].end() - start)
        if following:
            passage = passage[: following.start()]
        if not any(piece in passage for piece in text.split(" […] ")):
            return None
        # No cortar a mitad de frase ni presentar el inciso siguiente como parte del artículo.
        end = re.search(r"(?<=\w)\.(?=\s|$)", passage[65:600])
        text = passage[: 65 + end.end()] if end else passage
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


def _excerpt(request, source, text, supported):
    query = request["description"]
    category = source["category"]
    family = source.get("doc_family") or source.get("retrieval_metadata", {}).get("doc_family")
    if family == "institutional_locator":
        return None
    if category == "historical_attachment" and family == "contract_record":
        return _contract(query, source, text)
    if family == "institutional_act" or category == "case_evidence":
        if family == "institutional_act":
            possession = _possession(source, text, request.get("reference_date"))
            if possession:
                return possession
        appointment = _appointment(query, text, request.get("reference_date"), source["quote"])
        if appointment:
            return appointment
    if category in {"institutional_norm", "national_norm"}:
        return _norm_excerpt(query, source, text, supported)
    if not 30 <= len(text) <= 600:
        return None
    if supported and category == "case_evidence" and source.get("case_id") == request["case_id"]:
        return (
            f"En la documentación del expediente consta «{text}». "
            "La respuesta es parcial y requiere completar la verificación de los demás puntos."
        )
    return None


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
        or any(p.get("basis") == "contradiction" for p in pending)
        or not any(
            p.get("blocks_approval", True)
            and p.get("basis") != "metadata_only"
            and p.get("stage") != "fulfillment"
            for p in pending
        )
    ):
        return None
    excluded = secondary_source_ids(finding)
    sources = {
        s["chunk_id"]: s
        for s in finding.get("supports", [])
        if (
            s.get("source_id") not in excluded
            and not s.get("origin_case_id")
            and not s.get("needs_review")
            and s.get("is_latest")
            and s.get("method") == "native"
            and s.get("extraction_status") in (None, "ready")
            and source_in_scope(request, s)
            and s.get("category") not in ("historical_response", "historical_petition")
            and not (s.get("retrieval_metadata") or {}).get("review_only")
        )
    }
    locations = {
        (p["aspect_index"], p["citation_index"]): p
        for p in finding.get("citation_locations", [])
        if p.get("kind") == "coverage"
    }
    paragraphs = []
    seen = set()
    for i, aspect in enumerate(summary.get("coverage", [])):
        checks = [
            c for c in summary.get("requirement_checks", []) if i in c.get("coverage_indexes", [])
        ]
        if not checks or aspect.get("use") not in {"attributed_content", "verified_fact", "rule"}:
            continue
        supported = any(c.get("status") == "supported" for c in checks)
        citations = aspect.get("citations", [])
        fragments = []
        for j, c in enumerate(citations):
            source = sources.get(c.get("chunk_id"))
            if not source or aspect["use"] not in coverage_uses(source, source.get("role")):
                break
            excerpt = _passage(locations, i, j, c, source)
            if not excerpt:
                break
            fragments.append((source, excerpt))
        if not fragments or len(fragments) != len(citations):
            continue
        # Una afirmación puede citar el instrumento y su otrosí. Solo extraer
        # hechos autosuficientes de cada original, sin trasladar atributos entre ellos.
        groups = {}
        for source, quote in fragments:
            groups.setdefault(source["source_id"], []).append((source, quote))
        for group in groups.values():
            source = group[0][0]
            if len(groups) > 1:
                family = source.get("doc_family") or (source.get("retrieval_metadata") or {}).get(
                    "doc_family"
                )
                if family not in {"contract_record", "institutional_act"} or not all(
                    s.get("provenance_receipt") for s, _ in group
                ):
                    continue
            body = " […] ".join(t for _, t in group)
            text = _excerpt(request, source, body, supported and len(groups) == 1)
            if not text or text in seen or _RESTRICTED.search(plain(text)):
                continue
            seen.add(text)
            paragraphs.append(
                dict(text=text, cited_chunk_ids=list(dict.fromkeys(
                    s["chunk_id"] for s, _ in group
                )))
            )
            if len(paragraphs) == 4:
                break
        if len(paragraphs) == 4:
            break
    if not paragraphs:
        return None
    if awaiting_condition(request, pending):
        paragraphs[-1]["text"] += (
            " La solicitud de copia está condicionada a una respuesta afirmativa. "
            "Aún falta confirmar ese supuesto e identificar, en su caso, los documentos."
        )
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
