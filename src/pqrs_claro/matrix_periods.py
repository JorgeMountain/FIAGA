"""Cotejo local de periodos explícitos en objetos de instrumentos de una matriz."""

import json
import re
import sqlite3
from collections import Counter
from contextlib import closing

from .contrast_records import _INSTRUMENT, _NUMBER_YEAR, _matches_instrument, matrix_conflicts
from .corpus_text import open_corpus_text
from .evidence_contract import normalize_item
from .models import DomainError
from .source_scope import _plain_lexical_text as plain
from .source_scope import source_in_scope
from .tabular_report import norm

_YEAR = re.compile(r"\b20\d{2}\b")
_PERIOD = re.compile(
    r"\b(?:durante(?: el ano| la vigencia)?|(?:en |para )?(?:la )?vigencia(?: fiscal)?"
    r"(?: (?:del?|del ano))?) (20\d{2})\b"
)
_OBJECT = re.compile(r"^[\s,.–—-]*objeto\s*:\s*")


def _period(text):
    """Un número de contrato, una fecha, una norma o varios años no fijan la vigencia."""
    text = " ".join(plain(str(text or "")).split())
    match = _PERIOD.search(text)
    if (not match or len(_YEAR.findall(text)) != 1
            or re.search(r"\b(?:no|excepto|excluye|anterior|posterior)\b", text)):
        return None
    return match[1]


def _identity(row, cols):
    data = row.get("data") or {}
    ref, party, obj = (data.get(cols.get(k)) for k in ("id", "party", "object"))
    instrument = _NUMBER_YEAR.fullmatch(str(ref).strip())
    year = _period(obj)
    if instrument and year and len(norm(party)) >= 5:
        return instrument.groups(), norm(party), year
    return None


def _difference(quote, row, cols):
    """Comparar solo objetos del mismo número, año y contraparte dentro de una entrada."""
    wanted = _identity(row, cols)
    if not wanted:
        return None
    ref, party, year = wanted
    text = " ".join(plain(quote).split())
    matches = list(_INSTRUMENT.finditer(text))
    if len(matches) != 1 or matches[0].groups() != ref:
        return None
    body = text[matches[0].end():]
    obj = _OBJECT.match(body)
    if not obj or f" {party} " not in f" {norm(body)} ":
        return None
    # No confundir una mención en los antecedentes con el periodo del objeto.
    purpose, separator, signer = body[obj.end():].partition("suscrito con")
    if separator and signer.strip():
        named = norm(signer)
        if not ((named + " ").startswith(party + " ")
                or ((party + " ").startswith(named + " ") and party in norm(purpose))):
            return None
    purpose = re.split(r"[.;]", purpose, maxsplit=1)[0]
    other = _period(purpose)
    words = {w for w in norm(row["data"][cols["object"]]).split() if len(w) >= 6}
    common = (words - set(party.split())) & set(norm(purpose).split())
    if other and other != year and len(common) >= 3:
        return year, other
    return None


def _pairs(finding, supports):
    """Pares de citas literales del mismo aspecto, nunca del bloque completo."""
    from .evidence_partial import _passage as literal

    locations = {}
    for loc in finding.get("citation_locations", []):
        if loc.get("kind") != "coverage":
            continue
        index = loc.get("aspect_index"), loc.get("citation_index")
        if any(type(n) is not int or n < 0 for n in index) or index in locations:
            return
        locations[index] = loc
    for i, aspect in enumerate(finding["sufficiency"].get("coverage", [])):
        citations = aspect.get("citations", [])
        if aspect.get("use") != "attributed_content" or len(citations) != 2:
            continue
        pair = {}
        for j, citation in enumerate(citations):
            cid = citation.get("chunk_id")
            source = supports.get(cid) or {}
            if (not source.get("provenance_receipt") or not source.get("is_latest")
                    or not source.get("sha256") or not source.get("version")
                    or source.get("category") != "historical_attachment"
                    or source.get("role") != "historical_evidence"
                    or source.get("method") != "native" or source.get("needs_review")
                    or source.get("validity") in ("superseded", "repealed")):
                break
            if quote := literal(locations, i, j, citation, source):
                pair[cid] = quote
        if len(pair) == 2:
            yield pair


def period_citations(finding, supports, gap, linked, row, cols):
    """Probar la misma diferencia de vigencia que se verificaría en el cotejo local."""
    claim = gap.get("affected_claim")
    words = set(norm(claim).split())
    identity = _identity(row, cols)
    if (len(linked) != 2 or gap.get("reason_code") != "fact_confirmation"
            or gap.get("kind") != "fact" or gap.get("stage") != "evidence"
            or not identity or set(_INSTRUMENT.findall(plain(claim or ""))) != {identity[0]}
            or "objeto" not in words or not words.intersection({"vigencia", "periodo"})
            or words.intersection({"valor", "estado", "plazo", "pago"})
            or not any(g.get("basis") == "contradiction" and g.get("affected_claim") == claim
                       and set(g.get("source_chunk_ids") or []) == linked
                       for g in (finding.get("sufficiency") or {}).get("evaluated_gaps", []))):
        return None
    pairs = list(_pairs(finding, supports))
    for pair in pairs:
        if linked != pair.keys():
            continue
        for cid, quote in pair.items():
            if not (difference := _difference(quote, row, cols)):
                continue
            year, other = difference
            second, = linked - {cid}
            excerpt = pair[second]
            phrase = norm(excerpt).removeprefix("objeto ").removesuffix(" " + year)
            if (supports[cid]["source_id"] == supports[second]["source_id"]
                    or supports[cid].get("sha256") == supports[second].get("sha256")
                    or not _OBJECT.match(plain(excerpt)) or _period(excerpt) != year
                    or len(phrase.split()) < 7 or f" {phrase} {other} " not in f" {norm(quote)} "):
                continue
            # Un objeto partido entre páginas requiere otra cita del mismo
            # original y versión que identifique el contrato y la contraparte.
            for companion in pairs:
                if not companion.get(second, "").startswith(excerpt):
                    continue
                witness, = companion.keys() - {second}
                if (all(supports[second].get(k) and supports[second][k] == supports[witness].get(k)
                        for k in ("source_id", "sha256", "version"))
                        and _matches_instrument([companion[witness]], row, cols)
                        and " ".join(phrase.split()[:7]) in norm(companion[witness])):
                    return {**pair, witness: companion[witness]}
    return None


def _passage(lines, row, cols):
    """Devolver las líneas estrictamente necesarias, sin cruzar al siguiente contrato."""
    for start, line in enumerate(lines):
        if not re.search(r"\b(?:convenio|contrato|instrumento)\b", line, re.I):
            continue
        for end in range(start + 1, min(start + 12, len(lines)) + 1):
            excerpt = "\n".join(lines[start:end])
            if len(excerpt) > 1200:
                break
            # Una línea truncada justo después del año puede ocultar un intervalo.
            if end < len(lines) and not re.search(r"\b20\d\d[.;]|\bsuscrito con\b", excerpt, re.I):
                continue
            if _difference(excerpt, row, cols):
                return start + 1, end
    return None


def _locate(db, row, cols, collections, input_sha, cutoff):
    ref, party, _ = _identity(row, cols)
    query = " AND ".join(f'"{term}"' for term in (*ref, party))
    # Solo documentos institucionales vigentes y autorizados, antes de LIMIT.
    # FTS localiza la página. Nunca se usa su texto normalizado como fuente.
    rows = db.execute(
        """SELECT DISTINCT d.doc_id, p.page_no, p.literal_text
           FROM blocks_fts b JOIN master.documents d ON d.doc_id=b.doc_id
           JOIN document_pages p ON p.doc_id=b.doc_id AND p.page_no=b.page_no
           WHERE blocks_fts MATCH ? AND d.lane='documental' AND d.case_id IS NULL
           AND d.sensitivity IN ('contractual_general','institutional_general')
           AND d.is_latest=1 AND d.catalog_validity IN ('current','unknown')
           AND d.extract_status='ready' AND d.needs_review=0 AND d.sha256!=?
           AND p.method='native' AND p.needs_review=0
           AND (d.doc_date IS NULL OR d.doc_date<=?)
           AND EXISTS(SELECT 1 FROM master.document_locations l
                      WHERE l.doc_id=d.doc_id AND l.is_active=1
                      AND l.sensitivity_override!='restricted_pii'
                      AND +l.collection_id IN (SELECT value FROM json_each(?)))
           ORDER BY d.doc_id,p.page_no LIMIT 12""",
        (query, input_sha or "", cutoff or "9999-12-31", json.dumps(collections)),
    )
    for sid, page, text in rows:
        if span := _passage(text.splitlines(), row, cols):
            yield sid, f"{sid}:{page}:{span[0]}:{span[1]}"


def _materialize(library, request, allowed, sid, cid):
    _, chunks = library.corpus.resolve_selected(
        [sid], request["case_id"], allowed, chunk_ids=[cid], verify_sha=True,
    )
    chunk = next((c for c in chunks if c["chunk_id"] == cid), None)
    if (not chunk or chunk["category"] != "historical_attachment"
            or chunk.get("origin_case_id") or chunk.get("needs_review")
            or not chunk.get("is_latest") or chunk.get("method") != "native"
            or chunk.get("extraction_status") != "ready" or not source_in_scope(request, chunk)):
        return None
    return {**chunk, "role": "historical_evidence",
            "reason": "Cotejo de la vigencia mencionada en el objeto del instrumento."}


def _check_row(library, request, finding, row, candidates, allowed):
    cols = finding["tabular_result"]["columns"]
    supports = {s["chunk_id"]: s for s in finding["supports"]}
    anchor = finding["supports"][0]
    number = row["excel_row_num"]
    rid = f"{anchor['source_id']}:s{anchor['page']}:r{number}"
    for sid, cid in candidates:
        if len(set(supports) | {rid, cid}) > 8:
            return _incomplete(finding, row_number=number)
        source = _materialize(library, request, allowed, sid, cid)
        if not source or not (years := _difference(source["quote"], row, cols)):
            continue
        receipt = library.provenance_receipt(request["case_id"], source)
        if not receipt:
            continue
        direct = _materialize(library, request, allowed, anchor["source_id"], rid)
        if not direct or direct["sha256"] != anchor["sha256"]:
            continue
        if any(s["chunk_id"] in supports and s["quote"] != supports[s["chunk_id"]]["quote"]
               for s in (source, direct)):
            continue
        existing = supports.get(cid, source)
        extra = dict(existing, provenance_receipt=receipt, retrieval_metadata={
            **(existing.get("retrieval_metadata") or {}), "lane": "documental",
            "doc_family": source.get("doc_family"), "matrix_period_check": True,
        })
        selected = {**supports, rid: supports.get(rid, direct), cid: extra}
        pending = normalize_item(request, {
            "kind": "fact", "stage": "evidence", "reason_code": "fact_confirmation",
            "basis": "contradiction",
            "description": (
                f"Cotejar el periodo del objeto del instrumento de la fila {number}. "
                f"La matriz menciona {years[0]} y el pasaje documental menciona {years[1]}."
            ),
            "linked_source_ids": [anchor["source_id"], sid],
            "linked_chunk_ids": [rid, cid],
        }, [direct, source])
        updated = {
            **finding, "supports": list(selected.values()),
            "missing": [*finding.get("missing", []), pending],
            "checks": [*finding.get("checks", []), pending],
        }
        if number in matrix_conflicts(updated):
            return updated
    return finding


def _incomplete(finding, *, row_number=None):
    notice = "El cotejo documental de periodos fue limitado. Verificar la cobertura de la matriz."
    if row_number is not None:
        # Aún no se ha validado el candidato. Señalar la fila sin afirmar que
        # exista una discrepancia ni descartar las referencias seleccionadas.
        notice = (f"No se pudo cotejar el periodo de la fila {row_number} por el límite de "
                  "soportes. Verificar esa fila antes de usar la matriz.")
    return {**finding, "warnings": list(dict.fromkeys([*finding.get("warnings", []), notice]))}


def check_periods(library, request, finding, input_sha):
    """Agregar verificaciones locales sin modificar la evaluación ni su cobertura."""
    bridge = getattr(library, "corpus", None)
    report = finding.get("tabular_result") or {}
    cols, rows = report.get("columns") or {}, report.get("records") or []
    case_id = request.get("case_id")
    if (not getattr(bridge, "text_db", None) or not bridge.text_db.is_file()
            or not getattr(bridge, "master_db", None) or not bridge.master_db.is_file()
            or not callable(getattr(library, "provenance_receipt", None))
            or not case_id or not request.get("allowed_collection_ids")
            or not request.get("id") or finding.get("request_id") != request["id"]
            or not (finding.get("sufficiency") or {}).get("attribution_only_allowed")
            or finding.get("human_decisions") or not finding.get("supports")
            or report.get("mode") != "records" or not rows or not cols.get("id")
            or not all(r.get("excel_row_num") and r.get("data") for r in rows)):
        return finding
    result = finding
    try:
        counts = Counter(str(r["data"].get(cols["id"])).strip() for r in rows)
        flagged = matrix_conflicts(finding)
        targets = [r for r in rows if _identity(r, cols) and r["excel_row_num"] not in flagged
                   and counts[str(r["data"][cols["id"]]).strip()] == 1]
        if not targets:
            return finding
        allowed = sorted(set(request["allowed_collection_ids"]) &
                         set(library.linked_collections(case_id)))
        if not allowed or finding["supports"][0].get("collection_id") not in allowed:
            return finding
        with closing(open_corpus_text(bridge.text_db, readonly=True)) as db:
            db.execute("ATTACH DATABASE ? AS master",
                       (bridge.master_db.resolve().as_uri() + "?mode=ro",))
            for row in targets[:8]:
                matches = _locate(db, row, cols, allowed, input_sha, request.get("reference_date"))
                result = _check_row(library, request, result, row, matches, allowed)
        if library.scope_revoked(case_id, allowed):
            return finding
    except (sqlite3.Error, OSError, DomainError, KeyError, ValueError):
        return _incomplete(finding)
    return _incomplete(result) if len(targets) > 8 else result
