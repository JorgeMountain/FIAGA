"""Ampliaciones limitadas a vacíos con pistas distintas en originales verificados."""

import re
from collections import Counter
from dataclasses import dataclass

from .administrative_search import administrative_probe
from .document_links import _CODE, _CONTRACT
from .external_connectors import _strip_contacts
from .reading_continuity import preserve_passages
from .secop_preparation import _references, contract_ids, is_constancia, request_text
from .source_scope import _plain_lexical_text, source_in_scope, tokenize

_DOCUMENT = re.compile(
    r"\b(?:otrosi(?:es)?|adicion(?:es)?|modificacion(?:es)?|prorrogas?|"
    r"acta (?:de )?(?:inicio|recibo|suspension|reinicio|liquidacion|terminacion)|"
    r"informes? (?:de )?(?:supervision|interventoria)|minuta|liquidacion|"
    r"acta (?:de )?posesion|acta (?:de )?evaluacion|criterios de evaluacion|"
    r"relacion de cobros?|plan de actividades|anexo\s+\d+|articulo\s+\d{1,4})\b"
)
_NORM = re.compile(
    r"\b(ley|acuerdo(?: superior| academico)?|decreto|resolucion(?: rectoral| decanal)?)"
    r"\s+(?:(?:no\.?|n[º°]|numero)\s*)?(\d{1,6})(?:\s+de\s+(\d{4}))?\b"
)
_RECORD = re.compile(
    r"\b(?:evaluacion|calificacion|factura|comprobante|egreso|certificacion|"
    r"resolucion|nombramiento|posesion|informe|anexo)\b"
)
_SEARCHABLE = {"source_identity", "search_incomplete", "document_search",
               "specific_gap", "fact_confirmation"}


def _literal_refs(text):
    # Misma gramática que document_links. Contar también referencias en conflicto,
    # que el índice omite. Una cifra sin rótulo nunca identifica un contrato.
    plain = " ".join(_plain_lexical_text(_strip_contacts(text)).split())
    plain = re.sub(r"\bn\.\s*o\b", "no", plain)
    return {*_CODE.findall(plain), *_CONTRACT.findall(plain)}


def _eligible(request, source):
    meta = source.get("retrieval_metadata") or {}
    return (
        source_in_scope(request, source)
        and source.get("category") in {"case_evidence", "historical_attachment"}
        and source.get("is_latest", True)
        and "superseded" not in (source.get("validity"), meta.get("catalog_validity"))
        and not any(source.get(k) for k in ("needs_review", "sheet_name", "tabular_query"))
        and not (meta.get("review_only") or meta.get("row_example"))
    )


@dataclass(frozen=True)
class LocalProbe:
    """Una pista local no acredita identidad ni autoriza una consulta externa."""

    anchor: str
    hints: tuple[str, ...]
    order_only: bool = False

    @property
    def query(self):
        key = f"contrato {self.anchor}" if self.anchor.isdigit() else self.anchor
        if self.order_only:
            key = f"pedido SAP {self.anchor}"
        return " ".join((key, *self.hints))

    def select(self, request, rows, candidates, seen):
        quotes = {" ".join(r.get("quote", "").split()) for r in candidates}
        selected = []
        for row in rows:
            if row["chunk_id"] in seen or not _eligible(request, row):
                continue
            quote = " ".join(row.get("quote", "").split())
            if quote in quotes or _literal_refs(quote) != {self.anchor}:
                continue
            if set(s.casefold() for s in _references(quote)) - {self.anchor}:
                continue
            plain = _plain_lexical_text(quote)
            if self.hints and not {*_DOCUMENT.findall(plain), *_RECORD.findall(plain)}.intersection(
                self.hints
            ):
                continue
            selected.append(row)
            quotes.add(quote)
            if len(selected) == 4:
                break
        return selected


def contract_review(request, finding, feedback):
    """Separar cotejos de originales ya encontrados de una búsqueda documental pendiente."""
    if (not feedback or feedback.get("matrix") or not feedback.get("verified_secop")
            or finding.get("status") != "needs_evidence"):
        return None, None
    raw = request_text(request)
    ids = set(contract_ids(raw))
    gaps = finding.get("missing") or []
    summary = finding.get("sufficiency") or {}
    checks = summary.get("requirement_checks") or []
    if (len(ids) != feedback["verified_secop"] or not gaps or finding.get("checks") != gaps
            or not checks or not all(c.get("coverage_indexes") for c in checks)
            or not all(g.get("blocks_approval") and g.get("stage") == "evidence" for g in gaps)):
        return None, None
    from .claim_grounding import _passages

    sources = {s["chunk_id"]: s for s in finding.get("supports", []) if _eligible(request, s)}
    cited = {key for key, _ in _passages(finding, sources) if key in sources}
    official = {k for k in cited if is_constancia(sources[k])
                and sources[k].get("retrieval_channel") == "secop_ii"}
    if {cid for k in official for cid in contract_ids(sources[k]["quote"])} != ids:
        return None, None
    # La ficha de otra entidad no debe propagar sus códigos de proceso a una segunda
    # consulta. Un pedido adicional explícito conserva su propia búsqueda local.
    if (len(ids) == 1 and len(official) == len(finding["supports"]) == 1
            and any(g.get("reason_code") == "source_identity" and g.get("basis") == "contradiction"
                    and set(g.get("linked_chunk_ids", [])) == official for g in gaps)):
        original = "\n".join(r.get("quote") or "" for r in request.get("source_refs", []))
        own = original.strip() or request.get("description", "")
        refs = _references(raw)
        if (len(refs) == 1 and re.fullmatch(r"45\d{8}", refs[0])
                and re.search(r"\b(?:sap|pedido)\s+(?:sap\s+)?45\d{8}\b", own, re.I)
                and _literal_refs(own) == {refs[0]}):
            return LocalProbe(refs[0], (), order_only=True), None
        if not refs and not _literal_refs(own) and all(g.get("linked_chunk_ids") for g in gaps):
            return None, "identity_review"
        return None, None
    if _references(raw):
        return None, None
    for gap in gaps:
        linked = set(gap.get("linked_chunk_ids", []))
        if (not linked <= sources.keys() or not linked.intersection(cited)
                or gap.get("reason_code") not in {"fact_confirmation", "applicability"}):
            return None, None
        if gap.get("basis") == "contradiction":
            if len({sources[k]["source_id"] for k in linked}) < 2:
                return None, None
            continue
        text = _plain_lexical_text(gap.get("description", ""))
        if (gap.get("basis") != "content_gap" or not linked - official
                or not re.search(r"\bfirmas?\b", text)
                or not re.search(r"\b(?:original|pdf|paginas?|bloques?)\b", text)):
            return None, None
    return None, "document_review"


def local_probe(request, finding, feedback=None, *, document_map=None):
    """Solo la propia petición o una cita por líneas pueden proporcionar la clave."""
    if finding.get("status") not in {"needs_evidence", "no_matches"}:
        return None, "not_pending"
    if (feedback or {}).get("matrix"):
        return None, "matrix_requires_link"
    gaps = [
        gap for gap in finding.get("missing", [])
        if gap.get("stage", "evidence") == "evidence" and gap.get("basis") != "metadata_only"
        and gap.get("reason_code") in _SEARCHABLE
    ]
    if not gaps:
        return None, "no_searchable_gap"
    gap_text = "\n".join(str(g.get(k) or "") for g in gaps
                         for k in ("description", "why_unresolved", "affected_claim"))
    mentioned = _literal_refs(gap_text)
    original = "\n".join(r.get("quote") or "" for r in request.get("source_refs", []))
    own = original.strip() or request.get("description", "")
    refs = _literal_refs(own)
    if not refs and mentioned:
        from .claim_grounding import _passages

        sources = {s["chunk_id"]: s for s in finding.get("supports", []) if _eligible(request, s)}
        for _, passage in _passages(finding, sources):
            if passage["use"] not in {"manual", "written_fact"}:
                refs.update(_literal_refs(passage["text"]))
    if not refs:
        if not mentioned and not contract_ids(own):
            if probe := administrative_probe(request, document_map):
                # Un número de oficio compuesto también puede coincidir con la
                # gramática de SECOP. No arrastrar identificadores contractuales.
                if not set(_references(own)) - {ref[2] for ref in probe.references}:
                    return probe, "local_literal"
        return None, "no_literal_anchor"
    if (len(refs | mentioned) != 1 or contract_ids(own)
            or {s.casefold() for s in _references(own)} - refs):
        return None, "ambiguous_reference"
    plain = _plain_lexical_text(gap_text)
    hints = tuple(dict.fromkeys([*_DOCUMENT.findall(plain), *_RECORD.findall(plain)]))[:3]
    if not hints and not any(g.get("reason_code") == "source_identity" for g in gaps):
        return None, "no_document_hint"
    return LocalProbe(refs.pop(), hints), "local_literal"


def _keys(text):
    return list(
        dict.fromkeys(
            [
                *contract_ids(text),
                *_references(text),
                *(m[0] for m in _NORM.finditer(_plain_lexical_text(text))),
            ]
        )
    )


def _relevant_keys(keys, gaps):
    """Una norma citada como fundamento incidental no dirige la búsqueda de un anexo."""
    named = [m.groups() for m in _NORM.finditer(_plain_lexical_text(gaps))]
    result = []
    for key in keys:
        match = _NORM.fullmatch(key)
        if match:
            kind, number, year = match.groups()
            if not any(
                kind == target and int(number) == int(n) and (not year or not y or year == y)
                for target, n, y in named
            ):
                continue
        result.append(key)
    return result


def followup_query(request, finding, *, feedback=None):
    if feedback:
        # Un vínculo documental ya descubierto prima sobre las pistas genéricas por campo.
        previous = followup_query(request, finding)
        if previous and not feedback.get("matrix"):
            return previous
        from .field_review import field_followup

        raw = request_text(request)
        anchors = list(dict.fromkeys([*contract_ids(raw), *_references(raw)]))
        if not anchors:
            # Solo admitir claves de un soporte inequívoco, nunca de filas de muestra.
            sources = [
                s
                for s in finding.get("supports", [])
                if not s.get("needs_review")
                and s.get("category") not in {"historical_petition", "historical_response"}
                and not s.get("tabular_query")
                and not s.get("sheet_name")
                and not (s.get("retrieval_metadata") or {}).get("row_example")
            ]
            if not feedback.get("matrix"):
                # Los campos contractuales no vuelven a introducir normas incidentales
                # que ya se descartaron por no corresponder al faltante.
                keys = {k for s in sources for k in _keys(s.get("quote", ""))
                        if not _NORM.fullmatch(k)}
                if len(keys) == 1:
                    anchors = list(keys)
        if query := field_followup(request, finding, feedback, anchors):
            return query
        return None if feedback.get("matrix") else previous
    if finding.get("status") == "error" or not finding.get("supports"):
        return None
    sufficiency = finding.get("sufficiency") or {}
    gaps = [
        item
        for item in finding.get("missing", [])
        if item.get("stage", "evidence") == "evidence"
        and item.get("basis") != "metadata_only"
        and item.get("reason_code")
        not in {"transcription", "issued_version", "validity", "provenance", "applicability"}
    ]
    if not gaps and not any(
        row.get("status") == "pending" for row in sufficiency.get("requirement_checks", [])
    ):
        return None
    source = "\n".join(
        row.get("quote", "")
        for row in finding["supports"]
        if not row.get("needs_review")
        and row.get("category") not in {"historical_petition", "historical_response"}
        and not row.get("sheet_name") and not row.get("tabular_query")
        and not (row.get("retrieval_metadata") or {}).get("review_only")
    )
    anchors = _keys(source)
    if not anchors:
        return None
    asked = set(_keys(request_text(request)))
    linked = [key for key in anchors if key in asked]
    if asked and not linked:
        return None
    new = [key for key in anchors if key not in asked]
    if len(contract_ids(source)) > 1:
        new = [key for key in new if not contract_ids(key)]
    gap_text = " ".join(
        str(g.get(k) or "")
        for g in gaps
        for k in ("description", "why_unresolved", "affected_claim")
    )
    # El vínculo debe constar en el pasaje y corresponder al faltante.
    # Nunca construir una ampliación solo con una norma sugerida por la IA.
    new = _relevant_keys(new, gap_text)
    wanted = list(dict.fromkeys(_DOCUMENT.findall(_plain_lexical_text(gap_text))))
    if not new and not (wanted and linked):
        return None
    return " ".join([*linked[:3], *new[:2], *wanted[:3]])[:300]


def _covered(finding):
    return {
        r["requirement_id"]
        for r in (finding.get("sufficiency") or {}).get("requirement_checks", [])
        if r.get("status") == "supported"
    }


def _citations(finding):
    """La relectura puede reordenar aspectos, pero no mover líneas ni su atribución."""
    summary = finding.get("sufficiency") or {}
    aspects = summary.get("coverage", [])
    result = Counter()
    for loc in finding.get("citation_locations", []):
        key = tuple(loc.get(k) for k in (
            "kind", "chunk_id", "source_id", "page", "chunk_line_start", "chunk_line_end",
            "passage_line_start", "passage_line_end",
        ))
        result[key] += 1
        if loc.get("kind") == "coverage":
            i = loc["aspect_index"]
            aspect = aspects[i]
            quote = aspect["citations"][loc["citation_index"]]["quote"]
            key += (aspect.get("use"), quote)
            result[key] += 1
            for check in summary.get("requirement_checks", []):
                if i in check.get("coverage_indexes", []):
                    result[key + (check["requirement_id"],)] += 1
    return result


def _controls(finding):
    # Un localizador adicional no resuelve por sí solo contradicciones, identidad,
    # atribución, vigencia ni verificaciones independientes.
    controls = Counter()
    for item in finding.get("checks") or finding.get("missing", []):
        if (item.get("blocks_approval") and item.get("reason_code") not in
                {"search_incomplete", "document_search", "specific_gap"}):
            controls[(item.get("reason_code"), item.get("basis"), item.get("stage"),
                      tuple(sorted(item.get("linked_chunk_ids", []))))] += 1
    for item in (finding.get("sufficiency") or {}).get("uncertainties", []):
        controls[(item.get("basis"), tuple(sorted(item.get("requirement_ids", []))))] += 1
    return controls


_OFFICE_CHANGE = re.compile(
    r"\b(?:actual\w*|vigente|vigencia|ejer\w*|continu\w*|retir\w*|ces[aeo]\w*|vacan\w*|"
    r"renunci\w*|revoc\w*|suspend\w*|suspension|encarg\w*|supl\w*|reemplaz\w*|"
    r"termin\w*|prorrog\w*|remov\w*|remocion|anul\w*|corrig\w*|titular\w*|"
    r"asum\w*|sustitu\w*|relev\w*|dejo|desvincul\w*|fin del cargo|insubsisten\w*|"
    r"sin efecto\w*|no (?:tom\w*|surte|asum\w*|se posesion\w*))\b"
)
_OFFICE_ACT = re.compile(r"\b(?:nombr\w*|design\w*|posesion\w*|cargo\w*|empleo\w*)\b")
_SIGNATURE_LOG_LINE = re.compile(
    r"(?:\d{4}-\d{1,2}-\d{1,2}\s+-?\s*\d{1,2}:\d\d:\d\d\b|fecha de firma\b|"
    r"(?=.*@\S+).*\b(?:visualiz\w*|firm\w*|documento|correo)\b|"
    r"(?:documento completado|para su firma)\.?$)"
)


def _signature_log(body):
    """Solo avisos y sellos horarios de la auditoría de firma, nunca un texto mixto."""
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    return ("@" in body and "firm" in body and re.search(r"\d{1,2}:\d\d:\d\d", body)
            and all(_SIGNATURE_LOG_LINE.match(line) for line in lines))


def _repeated_act(item, body, supports, shared):
    from .source_validity import extract_date_intervals, parse_date_text

    sha = item.get("sha256") or ""
    if (not re.fullmatch("[a-f0-9]{64}", sha) or not shared
            or not body.lstrip().startswith("acta de posesion")
            or not shared <= set(tokenize(body)) or re.search(r"\bmodific\w*", body)):
        return False
    for source in supports:
        meta = source.get("retrieval_metadata") or {}
        # Los extractos de posesión conservan el prefijo de la huella del original.
        # La coincidencia solo orienta la comparación, no prueba ningún hecho.
        if (meta.get("logical_path") or "").endswith(f"-{sha[:20]}.txt") and (
            item.get("page") == source.get("page") == 1
        ):
            known = _plain_lexical_text(source["quote"])
            issued = parse_date_text(meta.get("issued_on"))
            dates = extract_date_intervals(body)
            refs = _NORM.findall(known)
            return bool(issued and dates and all(d[:2] == issued[:2] for d in dates)
                        and refs and _NORM.findall(body) == refs
                        and extract_date_intervals(body, mask_norm_citations=False)
                        == extract_date_intervals(known, mask_norm_citations=False))
    return False


def _continuity_only(request, finding, new):
    """Descartar solo ruido o el mismo acto ya extractado, nunca dar por vigente el cargo."""
    from .evidence_contract import normalize_item
    from .institutional_acts import _OFFICE, current_office_gap

    gaps = finding.get("missing") or []
    summary = finding.get("sufficiency") or {}
    supports = finding.get("supports") or []
    if (finding.get("status") != "needs_evidence" or len(gaps) != 1
            or gaps[0].get("reason_code") != "fact_confirmation"
            or gaps[0].get("basis") != "content_gap" or not gaps[0].get("blocks_approval")
            or len(summary.get("requirement_checks", [])) != 1 or summary.get("uncertainties")
            or not finding.get("citation_locations") or finding.get("checks") != gaps):
        return None
    # current_office_gap actualiza su argumento de cobertura. Nunca mutar la lectura previa.
    gap = current_office_gap(request, supports, {}, [])
    if not gap or len(supports) < 2:
        return None
    offices = set(_OFFICE.findall(_plain_lexical_text(request["description"])))
    anchors = set().union(*(_NORM.findall(_plain_lexical_text(s["quote"])) for s in supports))
    shared = set.intersection(*(
        {t for t in tokenize(s["quote"]) if t.isalpha() and len(t) >= 4} for s in supports
    ))
    shared -= {"extracto", "pagina", "resolucion", "rectoral", "fecha", "partir"}
    for item in new:
        if item.get("category") not in {"national_norm", "institutional_norm",
                                       "historical_attachment"} or item.get("needs_review"):
            return None
        body = _plain_lexical_text(item.get("quote", ""))
        text = _plain_lexical_text(item.get("title", "")) + " " + body
        if not body.strip() or _OFFICE_CHANGE.search(text):
            return None
        if item["category"] == "historical_attachment" and _repeated_act(
            item, body, supports, shared
        ):
            continue
        if (offices.intersection(_OFFICE.findall(text)) or _OFFICE_ACT.search(text)
                or anchors.intersection(_NORM.findall(text))
                or shared.intersection(tokenize(text))):
            return None
        if _signature_log(body):
            continue
        # Solo descartar glosarios y relaciones de otras normas. Ante la duda, releer.
        if item["category"] == "historical_attachment" or not (
            body.lstrip().startswith("abreviaturas") or len(_NORM.findall(body)) >= 2
        ):
            return None
    # No dejar a la segunda lectura la responsabilidad de abrir el cotejo temporal.
    check = normalize_item(request, {
        **gap, "reason_code": "applicability",
        "description": "Comprobar la aplicabilidad de los actos en la fecha solicitada.",
    }, supports)
    return {**finding, "checks": [*finding["checks"], check], "missing": [*gaps, check]}


def supplement(
    request, first, candidates, query, retrieve, assess, check_scope, *,
    external=(), accepted=None, seen=(), local=False,
):
    trace = {"status": "no_new_candidates", "added_candidates": 0, "added_supports": 0}
    retained = {**first, "second_search": trace}
    try:
        if check_scope:
            check_scope()
        extra = retrieve(request, query) if query else []
        if check_scope:
            check_scope()
        old = {r["chunk_id"] for r in candidates}
        # La búsqueda local puede incluir la misma constancia que encontró el lector.
        by_chunk = {r["chunk_id"]: r for r in [*(external or ()), *extra]}
        new = [r for key, r in by_chunk.items()
               if key not in old and key not in seen and source_in_scope(request, r)]
        if not new:
            return retained
        protected = {r["chunk_id"] for r in first.get("supports", [])}
        keep = [r for r in candidates if r["chunk_id"] in protected]
        if len(keep) >= 24 or {r["chunk_id"] for r in keep} != protected:
            trace["status"] = "retained"
            return retained
        rest = [r for r in candidates if r["chunk_id"] not in protected]
        merged = (keep + new + rest)[:24]
        if not all(source_in_scope(request, r) for r in merged):
            trace["status"] = "retained"
            return retained
        trace["added_candidates"] = sum(r["chunk_id"] not in old for r in merged)
        if check_scope:
            check_scope()
        if not external and not local and (verified := _continuity_only(request, first, new)):
            trace.update(status="no_new_evidence", skipped_assessment=True)
            return {**verified, "second_search": trace}
        updated = assess(request, merged)
        if check_scope:
            check_scope()
        if not _citations(first) <= _citations(updated):
            updated = preserve_passages(request, first, updated, merged)
        chosen = {s["chunk_id"]: s for s in updated.get("supports", [])}
        if (
            updated.get("status") not in {"needs_evidence", "no_matches", "references_found"}
            or (local and not (chosen.keys() - old))
            or not _covered(first) <= _covered(updated)
            or not protected <= chosen.keys()
            or not chosen.keys() <= {c["chunk_id"] for c in merged}
            or not _citations(first) <= _citations(updated)
            or not _controls(first) <= _controls(updated)
            or any(item not in updated.get(k, []) for k in (
                "verifications", "independent_verifications", "independent_read_conflicts"
            ) for item in first.get(k, []))
            or any(
                prior.get(k) != chosen[prior["chunk_id"]].get(k)
                for prior in first.get("supports", [])
                for k in ("source_id", "sha256", "page", "line_start", "line_end", "quote", "role")
            )
        ):
            # Nunca trasladar índices de cobertura o citas entre dos evaluaciones.
            trace["status"] = "retained"
            return retained
        if accepted is not None:
            accepted.extend(merged)
        if recovered := updated.get("revalidated_coverage_indexes"):
            trace["revalidated_passages"] = len(recovered)
        trace.update(status="completed", added_supports=len(chosen.keys() - protected))
        return {**updated, "second_search": trace}
    except Exception:
        if check_scope:
            check_scope()  # Los cambios de permisos o de catálogo invalidan ambas rondas.
        trace["status"] = "failed"
        retained["warnings"] = [
            *first.get("warnings", []),
            "No se completó la búsqueda adicional. Se conservó la evaluación anterior.",
        ]
        return retained
