"""Decisiones por petición y constancias SECOP II de una sola preparación."""

from __future__ import annotations

import re
from dataclasses import replace
from threading import RLock
from uuid import uuid4

from .external_connectors import (
    _RE_CONTRACT_CODE,
    _RE_EMAIL,
    _RE_SECOP_CONTRACT,
    _RE_SECOP_PROCESS,
    _RE_YEAR,
    UDEA_NIT,
    _strip_contacts,
)
from .external_evidence import stage_record
from .secop_citations import cite_receipt_ids
from .secop_listing import inventory_scope_gap, listing_query, matrix_only
from .secop_lookup import SecopLookups
from .secop_review import ReviewJobs
from .source_library import make_chunks
from .source_scope import _plain_lexical_text, source_in_scope

# Solo identificadores o vocabulario contractual acotado. Nunca se envía el escrito,
# el texto de una cláusula, una respuesta libre del modelo ni el nombre del ciudadano.
_PUBLIC = re.compile(
    r"\b(?:estatal(?:es)?|public[oa]s?|interadministrativ[oa]s?|alcaldia|gobernacion|"
    r"ministerio|municipio|universidad de antioquia|udea|upme|epm|invias|ani|art)\b"
)
_OBJECT = re.compile(
    r"\b(?:interventoria|obra|consultoria|suministro|mantenimiento|construccion|"
    r"restauracion|estudios|patologia|disenos|infraestructura|puente|carretera|"
    r"adecuacion|acueducto|alcantarillado|asesoria|servicios profesionales)\b"
)
_CONTRACT = re.compile(r"\b(?:contratos?|convenios?|contractual(?:es)?|licitacion)\b")
_FACT = re.compile(
    r"\b(?:estado|objeto|valor|plazo|contratista|prorroga|adicion|otrosi|liquidacion|"
    r"suspension|ejecucion|fecha|vigencia|modificacion|listado|suscritos?|firmados?)\b"
)
_REFERENCE = re.compile(
    r"\b(?:contrato|convenio|proceso|licitacion)\s*(?:n(?:ro|umero|o)?[.°º]?\s*|#\s*)?"
    r"((?:[a-z]{1,10}[-/])?\d{1,7}(?:[-/][a-z0-9]{1,10}){1,4}"
    r"|\d{1,6}\s+de\s+(?:19|20)\d{2}|\d{1,6})\b"
)
_EXPLICIT = re.compile(r"\bsecop(?:\s*ii|\s*2)?\b(?!\s+(?:i|1)\b)")
_LIST = re.compile(r"\b(?:listado|todos los contratos|relacion de contratos|contratos suscritos)\b")
_FIELDS = {
    "value": r"\b(?:valor|monto|cuantia)\b",
    "status": r"\bestado\b",
    "object": r"\bobjeto\b",
    "contractor": r"\b(?:contratista|proveedor)\b",
    "start_at": r"\bfecha de inicio\b",
    "end_at": r"\bfecha (?:de fin|de terminacion|final)\b",
}


def _own_text(request):
    return "\n".join(
        filter(
            None,
            [
                request.get("title"),
                request.get("description"),
                *(r.get("quote") for r in request.get("source_refs", [])),
            ],
        )
    )


def request_text(request):
    # Depurar antes de detectar incluso los ID directos y los procesos de compra.
    own = _strip_contacts(_own_text(request))
    if contract_ids(own) or _references(own) or not _FACT.search(_plain_lexical_text(own)):
        return own
    context = request.get("context") or {}
    # Nunca heredar contratos de un hermano o de todo el cuerpo del escrito.
    linked = [*context.get("ancestors", []), *context.get("referenced_requests", [])]
    related = "\n".join(_own_text(r) for r in linked)
    if not linked and _CONTRACT.search(_plain_lexical_text(own)):
        related = context.get("subject") or ""
    related = _strip_contacts(related)
    if len(contract_ids(related)) == 1:
        return own + "\n" + related
    return own


def contract_ids(text):
    text = _RE_EMAIL.sub(" ", text)
    return list(dict.fromkeys(f"CO1.PCCNTR.{n}" for n in _RE_SECOP_CONTRACT.findall(text)))


def _references(text):
    clean = _plain_lexical_text(_strip_contacts(text))
    return list(
        dict.fromkeys(
            [s.upper() for s in _RE_SECOP_PROCESS.findall(clean)]
            + [s.upper() for s in _RE_CONTRACT_CODE.findall(clean)]
            + [s.upper() for s in _REFERENCE.findall(clean)]
        )
    )


def _excluded(text):
    """Recibe texto normalizado y conserva la solicitud expresa de contraste en SECOP II."""
    return not _EXPLICIT.search(text) and bool(
        re.search(
            r"\b(?:secop (?:i|1)|exclusivamente privad[oa]|entre privados|"
            r"(?:contrato|convenio) privad[oa])\b",
            text,
        )
    )


def criteria(request):
    raw = request_text(request)
    text = _plain_lexical_text(raw)
    ids = contract_ids(raw)
    direct = [(cid, "", "Identificador oficial en la petición") for cid in ids]
    process = list(dict.fromkeys(p.upper() for p in _RE_SECOP_PROCESS.findall(text)))
    if not ids:
        direct.extend((p, "", "Proceso de compra identificado") for p in process)
    if direct:
        # Un identificador no dispensa de buscar otro contrato solicitado.
        other = [ref.upper() for ref in _REFERENCE.findall(text)]
        return direct + [
            (ref, "", "Otra referencia contractual solicitada") for ref in dict.fromkeys(other)
        ]
    explicit = _EXPLICIT.search(text)
    if _excluded(text):
        return []
    refs = _references(raw)
    public = list(dict.fromkeys(_PUBLIC.findall(text)))
    years = list(dict.fromkeys(_RE_YEAR.findall(text)))
    objects = list(dict.fromkeys(_OBJECT.findall(text)))
    specific = _CONTRACT.search(text) and (
        refs
        and (public or _REFERENCE.search(text))
        or public
        and _FACT.search(text)
        and (
            years
            or objects
            or _LIST.search(text)
            or re.search(r"\b(?:del|este|ese|el) (?:contrato|convenio)\b", text)
        )
    )
    if not specific and not explicit:
        return []
    if (
        explicit
        and not refs
        and not public
        and not objects
        and re.search(r"\b(?:que es|como funciona|reglamento|normas generales)\b", text)
    ):
        return []
    scope = " ".join([*public, *years, *objects])
    reason = "Consulta expresa de SECOP II" if explicit else "Dato de contratación pública"
    usable = refs or ([scope] if public or objects else [""])
    return [(ref, scope, reason) for ref in usable]


def needs_external(requests, previous=None):
    return any(criteria(req) or _inventory(req) for req in requests) or any(
        row.get("secop_lookups") for row in (previous or {}).get("results", [])
    )


def _inventory(request):
    raw = request_text(request)
    if _excluded(_plain_lexical_text(raw)) or contract_ids(raw) or _references(raw):
        return None
    return listing_query(request, raw)


_AGENCIES = {
    "upme": "unidad de planeacion minero energetica",
    "epm": "empresas publicas de medellin",
    "invias": "instituto nacional de vias",
    "ani": "agencia nacional de infraestructura",
    "art": "agencia de renovacion del territorio",
    "udea": "universidad de antioquia",
}


def _agencies(raw):
    text = _plain_lexical_text(raw).replace("-", " ")
    text = re.sub(r"\bart\.\s*\d+", " ", text)
    return {
        key
        for key, name in _AGENCIES.items()
        if name in text or re.search(r"\b" + key + r"\b", text)
    }


def _matches_scope(request, record, refs):
    """Una ficha por ID confirma su identidad, no su relación con un número local."""
    refs = refs - {"candidate"}
    if all(
        _RE_SECOP_PROCESS.fullmatch(ref) or ref.startswith(("ASCON", "EDNOF", "CESET", "ECON"))
        for ref in refs
    ):
        return False
    raw = request_text(request)
    fields = record.get("fields") or {}
    expected = _agencies(raw)
    if expected:
        parties = f"{fields.get('entity', '')} {fields.get('contractor', '')}"
        if not expected <= _agencies(parties):
            return False
    text = _plain_lexical_text(raw)
    years = set(_RE_YEAR.findall(text))
    if len(years) == 1 and _REFERENCE.search(text) and refs.intersection(_references(raw)):
        # Una fecha de corte o de ejecución puede ser posterior a la firma.
        year = next(iter(years))
        if re.search(r"(?:[-/]|(?:\bde(?:l)?|vigencia)\s+)" + year + r"\b", text) and not re.search(
            r"\b(?:al corte|con corte|a diciembre|a la fecha)\b", text
        ):
            if year != str(fields.get("signed_at", ""))[:4]:
                return False
    if all(ref.isdigit() and len(ref) < 5 for ref in refs):
        reference = record.get("reference") or ""
        if not (expected or years) or not any(
            re.search(r"(?<!\d)0*" + ref + r"(?!\d)", reference) for ref in refs
        ):
            return False
    return True


def _linked_ids(request, candidates, followup=None):
    """Solo aceptar vínculos del pedido/contrato, sin combinar filas de una matriz."""
    raw = request_text(request)
    if _excluded(_plain_lexical_text(raw)):
        return {}
    refs = _references(raw)
    specific = [ref for ref in refs if not re.match(r"^(ASCON|EDNOF|CESET|ECON)", ref)]
    anchors = specific or refs
    if followup:
        # La consulta complementaria contiene solo claves vistas en soportes de la ronda 1.
        anchors = [*anchors, *re.findall(r"\b\d{1,7}[-/]\d{2,6}\b", followup)]
    if not anchors:
        return {}
    found = {}
    for row in candidates:
        if row.get("needs_review") or row.get("category") in {
            "historical_petition",
            "historical_response",
        }:
            continue
        quote = _strip_contacts(row.get("quote", ""))
        if "CO1.PCCNTR" not in quote.upper():
            continue
        lines = quote.splitlines()
        meta = row.get("retrieval_metadata") or {}
        table = meta.get("lane") == "tabular" or meta.get("sheet_name") or "fila Excel" in quote
        if not table and len(contract_ids(quote)) == 1 and len(_references(quote)) <= 1:
            lines = [quote]
        for line in lines:
            orders = set(re.findall(r"\b45\d{8}\b", line))
            requested_orders = {ref for ref in refs if re.fullmatch(r"45\d{8}", ref)}
            if orders and requested_orders and not orders <= requested_orders:
                continue
            for ref in anchors:
                if not re.search(r"(?<!\w)" + re.escape(ref) + r"(?!\w)", line, re.I):
                    continue
                if len(ref) < 5 and ref not in _references(line):
                    continue
                expected, observed = _agencies(raw), _agencies(line)
                if expected and observed and expected.isdisjoint(observed):
                    continue
                for cid in contract_ids(line):
                    found.setdefault(cid, set()).add(ref)
    return found


def _linked_queries(request, candidates):
    """Una matriz puede aportar referencia y entidad pública antes que el ID oficial."""
    raw = request_text(request)
    if _excluded(_plain_lexical_text(raw)):
        return
    refs = set(_references(raw))
    orders = {r for r in refs if re.fullmatch(r"45\d{8}", r)}
    anchors = orders or {r for r in refs if r.startswith(("ASCON", "EDNOF", "CESET", "ECON"))}
    if not anchors:
        return
    for row in candidates:
        if (
            row.get("needs_review")
            or row.get("category") in {"historical_petition", "historical_response"}
            or is_constancia(row)
        ):
            continue
        for line in row.get("quote", "").splitlines():
            text = _plain_lexical_text(_strip_contacts(line))
            if _excluded(text) or not (_PUBLIC.search(text) or _EXPLICIT.search(text)):
                continue
            linked = set(_references(text))
            if not anchors.intersection(linked) or contract_ids(text):
                continue
            if orders and any(re.fullmatch(r"45\d{8}", r) and r not in orders for r in linked):
                continue
            public_refs = [
                s.upper() for s in _REFERENCE.findall(text) if not re.fullmatch(r"45\d{8}", s)
            ]
            public_refs.extend(s.upper() for s in _RE_SECOP_PROCESS.findall(text))
            if not public_refs and not (_CONTRACT.search(text) and _OBJECT.search(text)):
                continue
            scope = " ".join(
                dict.fromkeys(
                    _PUBLIC.findall(text) + _RE_YEAR.findall(text) + _OBJECT.findall(text)
                )
            )
            for query in public_refs or [scope]:
                yield query, scope


def is_constancia(row):
    return bool(row.get("case_id") and row.get("filename", "").startswith("SECOP_II_"))


def _project_hint(request, finding, logs):
    """Tras una búsqueda fallida, dos originales pueden sugerir un ID, nunca probar el cruce."""
    from .claim_grounding import _passages
    from .retrieval_local import _identifiers

    if len(logs) != 1 or logs[0].get("status") != "not_found":
        return None
    reference = logs[0]["query"]
    project = _identifiers(reference).get("project_code")
    if not project or len(project) != 1:
        return None
    original = "\n".join(r.get("quote") or "" for r in request.get("source_refs", []))
    raw = _strip_contacts(original.strip() or request.get("description", ""))
    if (_identifiers(raw).get("project_code") != project or _references(raw) != [reference]
            or contract_ids(raw) or _excluded(_plain_lexical_text(raw))):
        return None
    sources = {}
    for row in finding.get("supports", []):
        meta = row.get("retrieval_metadata") or {}
        if (row.get("category") not in {"historical_attachment", "case_evidence"}
                or not source_in_scope(request, row) or is_constancia(row)
                or not row.get("is_latest") or "superseded" in (
                    row.get("validity"), meta.get("catalog_validity"))
                or row.get("needs_review") or row.get("sheet_name") or row.get("tabular_query")
                or meta.get("lane") == "tabular" or meta.get("sheet_name")
                or meta.get("review_only") or meta.get("partial_extract") or meta.get("row_example")
                or not re.fullmatch("[a-f0-9]{64}", row.get("sha256") or "")):
            continue
        sources[row["chunk_id"]] = row
    # El lector puede citar el ID una sola vez y omitirlo al describir el
    # otro documento. Para buscar (nunca para acreditar) admitir corroboración
    # por título y cuerpo del segundo original en el mismo alcance autorizado.
    cited = {
        key: set(matches) for key, passage in _passages(finding, sources)
        if passage["use"] == "attributed_content"
        and (matches := contract_ids(_strip_contacts(passage["text"])))
    }
    ids, documents, hashes, agencies = set(), set(), set(), {}
    has_citation = False
    for key, row in sources.items():
        title = _identifiers(_strip_contacts(row.get("title", "")))
        if title.get("project_code") != project:
            continue
        quote = _strip_contacts(row["quote"])
        linked = _identifiers(quote)
        if linked.get("project_code", project) != project:
            return None
        ids.update(linked.get("secop_id", ()))
        ids.update(title.get("secop_id", ()))
        if len(ids) > 1:
            return None
        document = row.get("document_id") or row["source_id"]
        agencies.setdefault(document, set()).update(_agencies(quote))
        body = linked.get("secop_id")
        if not body:
            continue
        if cited.get(key) == body:
            has_citation = True
        elif (row["category"] != "historical_attachment" or title.get("secop_id") != body
              or set(contract_ids(quote)) != body):
            continue
        documents.add(document)
        hashes.add(row["sha256"])
    if (has_citation and len(ids) == 1 and len(documents) >= 2 and len(hashes) >= 2
            and _agencies(raw) <= set().union(*(agencies[d] for d in documents))):
        return ids.pop()
    return None


def _discard_withdrawn(finding, withdrawn):
    """Una pista posterior puede invalidar el enlace aceptado durante la primera lectura."""
    result = dict(finding)
    for name in ("supports", "candidate_documents", "verifications"):
        if name in result:
            result[name] = [row for row in finding[name] if row.get("source_id") not in withdrawn]
    for name in ("checks", "missing", "actions", "secondary_source_checks"):
        if name in result:
            result[name] = [
                row
                for row in finding[name]
                if not withdrawn.intersection(row.get("linked_source_ids") or ())
                and row.get("source_id") not in withdrawn
            ]
    if len(result.get("supports", [])) < len(finding.get("supports", [])):
        # Los índices de cobertura pertenecían a la selección anterior. El
        # contrato de evidencia recalculará los estados con los pasajes válidos.
        result.update(
            status="needs_evidence",
            summary="Se encontraron contratos distintos para una misma referencia.",
            sufficiency={},
            gap_decisions=[],
            analysis_notices=[],
            warnings=[],
        )
        result.pop("selection_status", None)
    return result


class AutomaticSecop:
    """La red y los textos provisionales se aíslan del catálogo activo."""

    def __init__(
        self,
        library,
        connector,
        case_id,
        requests,
        *,
        timeout=9.0,
        received_date=None,
        assessor=None,
    ):
        self.library = library
        self.case_id = case_id
        self._lock = RLock()
        self._pool = SecopLookups(
            connector,
            timeout=timeout,
            institutional=True,
            review_listings=callable(getattr(assessor, "classify_secop", None)),
        )
        self._requests = {r["id"]: r for r in requests}
        self._handles = {rid: {} for rid in self._requests}
        self._operations = {}
        self._links = {rid: {} for rid in self._requests}
        self._direct = {r["id"]: contract_ids(request_text(r)) for r in requests}
        self._items = {}
        self._logs = {}
        self._inventories = set()
        self._summaries = {}
        # Peticiones con el mismo filtro comparten páginas. Si una pide los nombres
        # publicados, el anexo común los incluye sin duplicar la consulta.
        plans = {r["id"]: _inventory({**r, "secop_received_date": received_date}) for r in requests}
        self._scope_gaps = {
            rid: gap
            for rid, plan in plans.items()
            if plan and (gap := inventory_scope_gap(self._requests[rid]))
        }
        named = {
            p for rid, p in plans.items() if p and p.public_roles and rid not in self._scope_gaps
        }
        for request in requests:
            rid = request["id"]
            inventory = plans[rid]
            if inventory:
                roles = replace(inventory, public_roles=True) in named
                inventory = replace(inventory, public_roles=roles)
                self._inventories.add(rid)
                handle = self._pool.submit(inventory.label, listing=inventory)
                self._operations.setdefault(handle.key, uuid4().hex)
                self._handles[rid][handle.key] = (handle, "Listado por NIT y vigencia en SECOP II")
                continue
            for query, scope, reason in criteria(request):
                self._submit(request["id"], query, scope, reason)

        # La clasificación de tipos contractuales no determina pertenencia a una unidad,
        # contraparte o matriz. Evitar esa lectura de IA para los puntos incompatibles.
        eligible = [r for r in requests if r["id"] not in self._scope_gaps]
        self._reviews = ReviewJobs(
            self._pool, self._handles, eligible, assessor, connector, library, case_id
        )

    def _submit(self, rid, query, scope, reason):
        # Separar el ámbito de deduplicación de los términos públicos para $q.
        terms = " ".join(
            dict.fromkeys(_PUBLIC.findall(scope) + _RE_YEAR.findall(scope) + _OBJECT.findall(scope))
        )
        handle = self._pool.submit(query, scope=scope, public_terms=terms)
        self._operations.setdefault(handle.key, uuid4().hex)
        self._handles[rid].setdefault(handle.key, (handle, reason))

    def discover(self, request, candidates, followup=None):
        rid = request["id"]
        if rid not in self._requests or rid in self._inventories:
            return
        ids = _linked_ids(request, candidates, followup)
        if not ids:
            if not self._direct[rid]:
                for query, scope in _linked_queries(request, candidates):
                    with self._lock:
                        self._submit(rid, query, scope, "Referencia pública en un documento local")
            return
        with self._lock:
            for cid, references in ids.items():
                if self._direct[rid] and not references.intersection(
                    handle.query for handle, _ in self._handles[rid].values()
                ):
                    continue
                self._links[rid].setdefault(cid, set()).update(references)
                self._submit(rid, cid, "", "Vínculo documental con la referencia de la petición")

    def _ambiguous(self, rid, query, record):
        if query in self._direct[rid]:
            return False
        matches = self._links[rid].get(query, set())
        if not _matches_scope(self._requests[rid], record, matches):
            return True
        return any(
            matches.intersection(refs) for cid, refs in self._links[rid].items() if cid != query
        )

    def requested(self, rid):
        return bool(self._handles.get(rid))

    def review(self, request, finding):
        """Registrar la necesidad hallada por el lector, con claves de la evidencia.

        Un texto generado puede pedir el contraste, pero nunca proporciona términos
        para la API ni acredita identidad. Esas claves deben estar en los originales.
        """
        rid = request["id"]
        if rid not in self._requests or self._direct[rid] or rid in self._inventories:
            return []
        raw = request_text(request)
        text = _plain_lexical_text(raw)
        if _excluded(text):
            return []
        needs_check = any(
            _EXPLICIT.search(_plain_lexical_text(str(gap.get("description", ""))))
            for gap in finding.get("missing", [])
        )
        supports = [
            s
            for s in finding.get("supports", [])
            if not is_constancia(s)
            and s.get("category") not in {"historical_petition", "historical_response"}
            and not s.get("needs_review")
        ]
        before = len(self._handles[rid])
        hint = _project_hint(request, finding, self._logs.get(rid, []))
        if hint:
            with self._lock:
                # Un código de proyecto no identifica inequívocamente un contrato.
                self._links[rid].setdefault(hint, set()).add("candidate")
                self._submit(rid, hint, "", "ID localizado en dos documentos del proyecto")
        if not needs_check and not (_CONTRACT.search(text) and _FACT.search(text)):
            return self.enrich(request, []) if hint else []
        self.discover(request, supports)
        if not _references(raw):
            # Aceptar un ID solo si aparece en un soporte seleccionado por el lector
            # con una entidad o un objeto en común. Nunca usar el de otra petición.
            anchored = set(_PUBLIC.findall(text) + _OBJECT.findall(text)) - {
                "publica",
                "publico",
                "estatal",
                "interadministrativo",
            }
            for support in supports:
                quote = support.get("quote", "")
                if not anchored.intersection(
                    _PUBLIC.findall(_plain_lexical_text(quote))
                    + _OBJECT.findall(_plain_lexical_text(quote))
                ):
                    continue
                for cid in contract_ids(quote):
                    with self._lock:
                        self._links[rid].setdefault(cid, set()).add("candidate")
                        self._submit(rid, cid, "", "Posible ID encontrado en el soporte")
        if needs_check and not self.requested(rid):
            refs = _references(raw)
            with self._lock:
                for ref in refs or [""]:
                    self._submit(rid, ref, "", "Contraste requerido al evaluar la evidencia")
        if len(self._handles[rid]) != before:
            return self.enrich(request, [])
        return []

    def pending(self):
        with self._lock:
            return {
                rid: [handle.query for handle, _ in handles.values()]
                for rid, handles in self._handles.items()
                if handles
            }

    def enrich(self, request, candidates):
        rid = request["id"]
        self.discover(request, candidates)
        if not self.requested(rid):
            return candidates
        logs, rows = [], []
        for handle, reason in list(self._handles[rid].values()):
            gap = self._scope_gaps.get(rid) if handle.listing else None
            result = self._pool.result(handle) if gap else self._reviews.result(handle, rid)
            record = result.pop("record", None)
            result.update(reason=reason, operation_id=self._operations[handle.key])
            if gap:
                # Conservar la consulta y sus tiempos. Ni el lector ni la interfaz deben
                # recibir totales o un Excel de alcance distinto, incluso si otro punto
                # de esta preparación sí puede utilizar la misma consulta.
                record = None
                result["listing"] = dict(
                    nit=UDEA_NIT,
                    start=str(handle.listing.start),
                    end=str(handle.listing.end),
                    provisional=handle.listing.provisional,
                    scope="Consulta institucional por NIT",
                )
                result["candidates"] = []
                if result["status"] in {"verified", "not_found"}:
                    result.update(status="ambiguous", message=gap)
                result.pop("incomplete", None)
            if record and not handle.listing and self._ambiguous(rid, handle.query, record):
                result.update(
                    status="ambiguous",
                    candidates=[record],
                    message="Falta un vínculo inequívoco con el contrato solicitado.",
                )
                record = None
            result["candidates"] = [
                {k: row.get(k) for k in ("external_id", "reference", "title", "url")}
                for row in result["candidates"]
            ]
            if record:
                fields = record.get("fields", {})
                asked = _plain_lexical_text(request_text(request))
                if not handle.listing and any(
                    re.search(pattern, asked)
                    and fields.get(name) in ("", None, "No reportado", "No registrada")
                    for name, pattern in _FIELDS.items()
                ):
                    result["incomplete"] = True
                    result["message"] = "La ficha oficial omite un dato solicitado."
                # El guardado del progreso ya posee library.lock al leer las trazas.
                # Mantener ese mismo orden también al preparar una constancia.
                with self.library.lock, self._lock:
                    cid = record["external_id"]
                    if cid not in self._items:
                        self._items[cid] = stage_record(
                            self.library, self.case_id, "secop_ii", record
                        )
                    item = self._items[cid]
                source = item.source
                result.update(
                    source_id=source["id"],
                    url=record["url"],
                    version=source["version"],
                    duplicate=item.duplicate,
                )
                current = [
                    {**row, "retrieval_channel": "secop_ii"}
                    for row in make_chunks(source, item.pages)
                ]
                if handle.listing and current:
                    self._summaries[rid] = current[0]
                rows.extend(current)
            logs.append(result)
        # Conservar la traza de la referencia original aunque se haya precisado con un ID.
        for entry in logs:
            if any(
                other.get("source_id")
                and entry["query"] in self._links[rid].get(other["query"], ())
                for other in logs
            ):
                entry["refined"] = True
        with self._lock:
            self._logs[rid] = logs
        return (rows + [row for row in candidates if not is_constancia(row)])[:24]

    def preview(self, request, finding):
        """Contexto de lectura sin mutar el registro ni publicar constancias."""
        rid = request["id"]
        with self._lock:
            logs = [dict(row) for row in self._logs.get(rid, ())]
            inventory = self._summaries.get(rid)
        supports = list(finding.get("supports", []))
        if inventory and all(s["chunk_id"] != inventory["chunk_id"] for s in supports):
            supports.insert(0, inventory)
        return {**finding, "supports": supports, "secop_lookups": logs}

    def annotate(self, request, finding):
        rid = request["id"]
        logs = self._logs.get(rid)
        if not logs:
            return finding
        with self._lock:
            items = {
                entry["query"]: self._items[entry["query"]]
                for entry in logs if entry["status"] == "verified" and entry["query"] in self._items
                and not entry.get("listing") and not entry.get("incomplete")
            }
            withdrawn = {
                self._items[entry["query"]].source["id"]
                for entry in logs
                if entry["status"] == "ambiguous" and entry["query"] in self._items
            }
        result = _discard_withdrawn(finding, withdrawn) if withdrawn else dict(finding)
        result["secop_lookups"] = logs
        # El recuento del inventario procede del conjunto verificado y conserva la
        # cita exacta incluso si el lector escogió únicamente contratos individuales.
        inventory = self._summaries.get(rid)
        if inventory and result.get("status") != "error":
            supports = list(result.get("supports", []))
            if not any(row["chunk_id"] == inventory["chunk_id"] for row in supports):
                result["supports"] = [
                    {
                        **inventory,
                        "role": "fact",
                        "reason": "Recuento y alcance del inventario de SECOP II.",
                    },
                    *supports,
                ]
                for doc in result.get("candidate_documents", []):
                    if doc.get("source_id") == inventory["source_id"]:
                        doc["selected_as_support"] = True
        cited = {s["source_id"] for s in result.get("supports", [])}
        for entry in logs:
            if entry["status"] == "verified" and entry["source_id"] not in cited:
                entry.update(
                    incomplete=True, message="Falta acreditar el dato con la ficha oficial."
                )
        unresolved = [
            log
            for log in logs
            if (log["status"] != "verified" or log.get("incomplete"))
            and not log.get("refined")
            and not (log.get("listing") and rid in self._scope_gaps and matrix_only(request))
        ]
        messages = list(dict.fromkeys(log["message"] for log in unresolved))
        if rid not in self._inventories and _LIST.search(
            _plain_lexical_text(request_text(request))
        ):
            messages.append("Falta comprobar todos los filtros y páginas del listado de SECOP II.")
        if messages:
            result["secop_pending"] = True
            gap = dict(
                kind="document",
                basis="unavailable_document",
                stage="evidence",
                reason_code="document_search",
                description="Verificación de SECOP II pendiente. " + " ".join(messages),
            )
            result["missing"] = [*result.get("missing", []), gap]
            if result.get("checks"):
                result["checks"] = [*result["checks"], gap]
        return cite_receipt_ids(request, result, items, self._direct[rid])

    def refresh_unchanged(self, request, previous):
        """Reutilizar la lectura únicamente después de cotejar todos los ID en línea."""
        prior = previous.get("secop_lookups", [])
        if not prior or previous.get("secop_pending") or previous.get("status") == "error":
            return None
        if not all(
            entry.get("status") == "verified" and not entry.get("incomplete") for entry in prior
        ):
            return None
        if set(self._direct[request["id"]]) != {entry["query"] for entry in prior}:
            return None
        self.enrich(request, [])
        fresh = self._logs[request["id"]]
        if all(entry.get("duplicate") and not entry.get("incomplete") for entry in fresh) and (
            {(r["query"], r.get("source_id")) for r in fresh}
            == {(r["query"], r["source_id"]) for r in prior}
        ):
            return {**previous, "secop_lookups": fresh}
        return None

    @property
    def staged(self):
        with self._lock:
            used = {r.get("source_id") for logs in self._logs.values() for r in logs}
            return [item for item in self._items.values() if item.source["id"] in used]

    def close(self):
        self._reviews.close()
        self._pool.close()
