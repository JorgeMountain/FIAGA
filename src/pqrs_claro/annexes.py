"""Plan de anexos derivado del expediente. El cliente solo elige identificadores."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from functools import cached_property, lru_cache, partial
from urllib.parse import quote

from .annex_formats import generated_file, public_secop_file
from .annex_intent import annex_intent
from .external_evidence import read_inventory
from .models import DomainError
from .secop_listing import inventory_scope_gap
from .source_documents import available_copy_matches, delivery_document_target
from .source_library import make_chunks
from .storage import Conflict

MAX_FILES = 20
MAX_BYTES = 200 * 1024 * 1024
_FORMATS = {
    "report": ("Informe comparativo", "Informe-comparativo", "docx"),
    "table": ("Cuadro de evidencia documental", "Cuadro", "xlsx"),
    "budget": ("Desglose de importes documentados", "Desglose-presupuestal", "xlsx"),
}
_ERRORS = (KeyError, OSError, ValueError, sqlite3.Error)
_WORKBOOK_COPY = re.compile(
    r"\b(?:copias?|original(?:es)?) (?:de |del )?(?:(?:la|el|las|los) )?"
    r"(?:matri(?:z|ces)|hojas? de calculo|(?:archivo|libro)s? (?:de )?excel|excel)\b"
)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _key(kind, *values):
    return kind + "-" + _digest(json.dumps(values, ensure_ascii=False).encode())


class AnnexPlan:
    def __init__(self, case_id, flow):
        self.case_id = case_id
        self.flow = flow
        self.options = []
        self.notices = []
        self._items = {}
        self._readers = {}

    def notice(self, label, message):
        notice = dict(label=label, message=message)
        if notice not in self.notices:
            self.notices.append(notice)

    def add(
        self,
        identifier,
        label,
        request_id,
        kind,
        filename,
        title,
        size,
        sha,
        reader,
        reason,
        suggest,
    ):
        existing = self._items.get(identifier)
        if existing:
            if existing["sha256"] != sha:
                raise Conflict("Dos puntos identifican versiones diferentes del mismo anexo.")
            if label not in existing["labels"]:
                existing["labels"].append(label)
            if request_id not in existing["request_ids"]:
                existing["request_ids"].append(request_id)
            if kind == "table":
                # Un mismo XLSX puede depender de dos constancias diferentes.
                self._readers[identifier].append(reader)
            if suggest:
                existing.update(suggested=True, reason=reason)
            return
        item = dict(
            source_id=identifier,
            filename=filename,
            title=title,
            size=size,
            sha256=sha,
            kind=kind,
            labels=[label],
            request_ids=[request_id],
            suggested=bool(suggest),
            reason=reason,
            download_url=f"/api/cases/{self.case_id}/{self.flow}/annexes/"
            f"{quote(identifier, safe='')}",
        )
        self.options.append(item)
        self._items[identifier] = item
        self._readers[identifier] = [reader]

    @property
    def defaults(self):
        identifiers = []
        size = 0
        for item in self.options:
            if item["suggested"]:
                if len(identifiers) >= MAX_FILES or size + item["size"] > MAX_BYTES:
                    self.notice(
                        item["labels"][0],
                        "Se supera el límite de 20 anexos o 200 MiB. Revisa la selección.",
                    )
                    continue
                identifiers.append(item["source_id"])
                size += item["size"]
        return identifiers

    def select(self, ids):
        if len(ids) > MAX_FILES or len(set(ids)) != len(ids):
            raise DomainError("Selecciona hasta 20 anexos diferentes.")
        if any(key not in self._items for key in ids):
            raise DomainError(
                "Solo puedes anexar documentos citados o preparados en este expediente."
            )
        result = [self._items[key].copy() for key in ids]
        if sum(item["size"] for item in result) > MAX_BYTES:
            raise DomainError("Los anexos seleccionados superan el límite total de 200 MiB.")
        return result

    def read(self, source_id):
        if source_id not in self._readers:
            raise KeyError("No se encontró ese anexo en este expediente.")
        item = self._items[source_id]
        for reader in self._readers[source_id]:
            try:
                data = reader()
            except _ERRORS as exc:
                raise Conflict("El soporte del anexo cambió o ya no está disponible.") from exc
            if len(data) != item["size"] or _digest(data) != item["sha256"]:
                raise Conflict("El archivo cambió desde la revisión de los anexos.")
        return data


def _original(library, case_id, source_id):
    return library.original(source_id, case_id).read_bytes()


@lru_cache(maxsize=8)
def _secop_book(payload, metadata):
    # La caché solo se consulta DESPUÉS de validar la constancia y su inventario.
    return public_secop_file(json.loads(payload)["rows"], json.loads(metadata))


def _secop(library, case_id, source_id):
    source = library.get(source_id, case_id)["source"]
    payload = read_inventory(library, source, case_id)
    meta = dict(source["secop_inventory"], queried_at=source.get("secop_queried_at"))
    return _secop_book(payload, json.dumps(meta, sort_keys=True))


def _deliver_generated(library, case_id, checks, data):
    for sid, sha in checks:
        source = library.get(sid, case_id)["source"]
        if source["sha256"] != sha or source.get("validity") == "superseded":
            raise Conflict("Cambió el respaldo de la respuesta.")
        library.original(sid, case_id)
    return data


def _request(row):
    request = dict(row.get("request_snapshot") or {})
    request.setdefault("id", row.get("request_id") or row.get("id"))
    request["description"] = (
        request.get("description")
        or row.get("description")
        or row.get("text")
        or row.get("title")
        or ""
    )
    request.setdefault("title", row.get("title") or "")
    request.setdefault("source_refs", row.get("source_refs") or [])
    return request


class _SourceLookup:
    """Materializa cada original una sola vez durante la preparación del plan."""

    def __init__(self, library, case_id, rows):
        self.library = library
        self.case_id = case_id
        self.loaded = {}
        self.wanted = set()
        self.matrices = set()
        for row in rows:
            for support in row.get("available_supports", row.get("sources", [])):
                if support.get("chunk_id"):
                    self.wanted.add(support["chunk_id"])
                if "tabular_query" in support:
                    self.matrices.add(support.get("source_id"))

    @cached_property
    def originals(self):
        return self.library.case_originals(self.case_id) if self.library else []

    def get(self, sid):
        if sid not in self.loaded:
            self.loaded[sid] = _validated_source(self.library, self.case_id, sid, self.wanted)
        return self.loaded[sid]


def _validated_source(library, case_id, sid, wanted):
    found = library.get(sid, case_id)
    source = found["source"]
    if (
        source.get("case_id") not in (None, case_id)
        or source.get("origin_case_id") not in (None, case_id)
        or source.get("category") in {"historical_response", "previous_response", "archive_only"}
        or source["id"] != sid
    ):
        raise Conflict("El original pertenece a otro expediente.")
    if source.get("doc_family") == "financial_extract":
        raise Conflict("El extracto financiero de consulta no es un anexo autorizado.")
    path = library.original(sid, case_id)
    if sid.startswith("doc_") and library.corpus is not None:
        _, chunks = library.corpus.resolve_selected(
            [sid], case_id, library.linked_collections(case_id), chunk_ids=wanted, verify_sha=False
        )
    else:
        chunks = make_chunks(source, found["pages"])
    return {**source, "source_id": sid, "size": path.stat().st_size}, {
        c["chunk_id"]: c
        for c in chunks
        if c["chunk_id"] in wanted or (c.get("page") == 1 and c.get("line_start") == 1)
    }


def _evidence(support, source, chunks):
    chunk = chunks.get(support["chunk_id"])
    if (
        not chunk
        or support.get("needs_review")
        or chunk.get("needs_review")
        or source.get("needs_review")
        or source.get("is_latest") is not True
        or source.get("validity") == "superseded"
    ):
        return None
    if any(
        support.get(k) is not None and support[k] != chunk.get(k)
        for k in ("page", "line_start", "line_end")
    ):
        return None
    excerpt = (support.get("quote") or "").strip()
    if not excerpt or excerpt not in chunk["quote"]:
        return None
    record = {**chunk, "quote": excerpt}
    if source.get("lane") == "tabular":
        header = re.match(r"Hoja: (.+) \(fila Excel (\d+)\)", chunk["quote"])
        if header:
            record.update(sheet_name=header[1], excel_row_num=int(header[2]))
    return record


def _copy_header(request, source, chunks):
    # Un identificador mencionado en el cuerpo no identifica el original.
    header = next(
        (c for c in chunks.values() if c.get("page") == 1 and c.get("line_start") == 1), None
    )
    if (
        not header
        or source.get("lane") == "tabular"
        or header.get("needs_review")
        or source.get("needs_review")
        or source.get("category") == "historical_attachment"
        and not source.get("case_id")
    ):
        return False
    opening = "\n".join(header["quote"].splitlines()[:8])
    return available_copy_matches(request, {**header, "quote": opening})


def _locate_copy(request, lookup, originals, matches):
    # Una copia puede estar ya en el expediente sin que el redactor cite su texto.
    target = delivery_document_target(request)
    if not target.get("identity"):
        return
    for source in lookup.originals:
        sid = source["id"]
        if (
            sid in originals
            or sid in lookup.matrices
            or source.get("secop_inventory")
            or source["filename"].upper().startswith("SECOP_II_")
        ):
            continue
        try:
            original, chunks = lookup.get(sid)
            if _copy_header(request, original, chunks):
                originals[sid] = original
                matches.add(sid)
        except _ERRORS:
            continue


def _tabular_file(library, case_id, support, *, disputed=()):
    from .tabular_answers import report_for_attachment
    from .tabular_export import export_report

    library.original(support["source_id"], case_id)
    report = report_for_attachment(library, case_id, support)
    return export_report(report, disputed=disputed)


def _disputed_rows(row, support):
    if support["tabular_query"]["plan"].get("mode") != "records":
        return ()
    from .contrast_records import matrix_conflicts

    return tuple(matrix_conflicts({
        "supports": row.get("available_supports", row.get("sources", [])),
        "missing": row.get("pending", []),
        "sufficiency": row.get("sufficiency") or {},
        "citation_locations": row.get("citation_locations", []),
        "tabular_result": support["tabular_query"]["summary"],
    }))


def _point(plan, row, lookup):
    library = lookup.library
    request = _request(row)
    label = str(row.get("label") or request["id"])
    if row.get("scope_reduced") or row.get("stale"):
        plan.notice(label, "Actualiza las fuentes de este punto antes de preparar anexos.")
        return
    intent = annex_intent(request)
    copy, kinds = intent.original, intent.formats
    if copy and intent.certified:
        plan.notice(
            label,
            "Una copia no acredita autenticidad. Revisa la certificación solicitada.",
        )
        copy = False
    paragraphs = row.get("paragraphs") or []
    cited = {cid for p in paragraphs for cid in p.get("cited_chunk_ids", [])}
    if "paragraphs" not in row:
        # La edición manual conserva la procedencia de los originales, pero pierde
        # la relación entre cita y párrafo necesaria para fabricar un nuevo cuadro.
        cited.update(row.get("annex_citations", []))
    originals, matches, inventories, evidence = {}, set(), {}, {}
    tables = {}
    copy_sheet = copy and _WORKBOOK_COPY.search(delivery_document_target(request)["text"])
    rejected = set()
    for support in row.get("available_supports", row.get("sources", [])):
        cid, sid = support.get("chunk_id"), support.get("source_id")
        # La fila contable solo localiza el soporte en Tesorería. No exportar el
        # movimiento ni su libro como anexo del oficio.
        if support.get("sap_citation") or support.get("dossier_citation"):
            continue
        if not library or not sid or not cid or cid not in cited:
            continue
        try:
            source, chunks = lookup.get(sid)
            if any(
                support.get(k) is not None and support[k] != source.get(k)
                for k in ("version", "sha256", "document_id", "title", "filename")
            ):
                raise Conflict("Las versiones de las citas son incompatibles.")
            verified = _evidence(support, source, chunks)
            if source.get("secop_inventory"):
                if not verified:
                    raise Conflict("La cita del inventario ya no es válida.")
                if gap := inventory_scope_gap(request, source["secop_inventory"]):
                    plan.notice(label, gap)
                    continue
                inventories[sid] = source
                continue
            if source["filename"].upper().startswith("SECOP_II_") and source.get("case_id"):
                continue
            if source.get("lane") == "tabular" or sid in lookup.matrices:
                if not verified or source.get("lane") != "tabular":
                    raise Conflict("No se pudo verificar la fila de la matriz.")
                # Una fila no autoriza a entregar el libro completo. Las otras filas
                # de la misma matriz tampoco deben alimentar un cuadro sin depurar.
                if sid in lookup.matrices:
                    if "tabular_query" in support:
                        trace = support["tabular_query"]
                        if not isinstance(trace, dict) or not isinstance(trace.get("plan"), dict):
                            raise Conflict("Falta la consulta de la matriz.")
                        tables[sid] = support
                        if copy_sheet:
                            _tabular_file(library, plan.case_id, support)
                            originals[sid] = source
                else:
                    if kinds:
                        evidence[cid] = verified
                    if copy_sheet:
                        originals[sid] = source
                continue
            originals[sid] = source
            if kinds and verified:
                evidence[cid] = verified
            if copy and verified and _copy_header(request, source, chunks):
                matches.add(sid)
        except _ERRORS:
            rejected.add(sid)
            plan.notice(
                label, "No se pudo verificar una fuente citada. Revisa su versión y acceso."
            )
    if copy:
        try:
            _locate_copy(request, lookup, originals, matches)
        except _ERRORS:
            plan.notice(label, "No se pudo consultar el catálogo de originales.")
    offered_sheet = False
    for sid, source in originals.items():
        if source.get("lane") == "tabular" and sid in rejected:
            continue
        offered_sheet |= source.get("lane") == "tabular"
        exact = len(matches) == 1 and sid in matches
        plan.add(
            sid,
            label,
            request["id"],
            "original",
            source["filename"],
            source["title"],
            source["size"],
            source["sha256"],
            partial(_original, library, plan.case_id, sid),
            "Original verificado que coincide con el documento pedido."
            if exact
            else "Original citado. Comprueba su pertinencia antes de incluirlo.",
            exact,
        )
    if offered_sheet:
        plan.notice(
            label,
            "El libro original incluye otras filas. Revisa su alcance y los datos personales "
            "antes de seleccionarlo.",
        )
    elif copy and len(matches) != 1:
        plan.notice(
            label,
            "Hay varias copias posibles. Selecciona el original que corresponde."
            if matches
            else "Falta identificar el original solicitado en las fuentes disponibles.",
        )
    suffix = re.sub(r"[^a-zA-Z0-9.-]+", "-", label)[:32].strip(".-") or "solicitud"
    exported = False
    for sid, source in inventories.items():
        reader = partial(_secop, library, plan.case_id, sid)
        try:
            data = reader()
        except _ERRORS:
            plan.notice(
                label,
                "El inventario SECOP II está vacío o no se pudo verificar. Revisa la consulta.",
            )
            continue
        sha = _digest(data)
        key = _key("secop", sid, sha)
        count = source["secop_inventory"]["count"]
        plan.add(
            key,
            label,
            request["id"],
            "secop",
            f"SECOP-II-Punto-{suffix}.xlsx",
            "Inventario de SECOP II",
            len(data),
            sha,
            reader,
            f"{count} contratos incluidos. Se omite la revisión interna.",
            intent.inventory,
        )
        exported = True
    for sid, support in tables.items():
        if not intent.inventory:
            continue
        try:
            disputed = _disputed_rows(row, support)
            reader = partial(_tabular_file, library, plan.case_id, support, disputed=disputed)
            data = reader()
        except _ERRORS:
            plan.notice(label, "No se pudo volver a verificar la matriz del desglose.")
            continue
        sha = _digest(data)
        plan.add(
            _key("table", sid, sha), label, request["id"], "table",
            f"Matriz-contratos-{suffix}.xlsx", "Desglose de la matriz contractual",
            len(data), sha, reader,
            ("Contiene registros por fecha de inicio. Verifica las discrepancias señaladas."
             if disputed else "Registros por fecha de inicio y contraparte. Verifica la ejecución."
             if support["tabular_query"]["plan"].get("mode") == "records" else
             "Incluye subtotales por año y contraparte y filas por verificar."), True,
        )
        exported = True
    for kind in kinds:
        if exported and not evidence and kind == "table":
            continue
        title, filename, extension = _FORMATS[kind]
        rows, checks = [], {}
        for p in paragraphs:
            ids = p.get("cited_chunk_ids") or []
            text = p.get("text", "").strip()
            if (
                not text
                or not ids
                or p.get("cited_fact_ids")
                or any(k not in evidence for k in ids)
                or re.search(
                    r"(?i)(?:^\[?(?:pendiente|faltantes?)\b|revisi[oó]n IA|"
                    r"^ver anexos? \d+|pendiente de respaldo)",
                    text,
                )
            ):
                continue
            citations = [evidence[k] for k in ids]
            rows.append(
                dict(label=label, request=request["description"], answer=text, evidence=citations)
            )
            for citation in citations:
                sid = citation["source_id"]
                checks[sid] = lookup.get(sid)[0]["sha256"]
        if rows and len(rows) < len(paragraphs):
            plan.notice(label, "El anexo solo incluye los párrafos con citas verificadas.")
        try:
            data = generated_file(kind, title, rows)
        except DomainError as exc:
            plan.notice(label, f"{title}. {exc}")
            continue
        sha = _digest(data)
        key = _key(kind, request["id"], sha, sorted(checks.items()))
        plan.add(
            key,
            label,
            request["id"],
            kind,
            f"{filename}-Punto-{suffix}.{extension}",
            title,
            len(data),
            sha,
            partial(_deliver_generated, library, plan.case_id, tuple(checks.items()), data),
            "Preparado con las citas de este punto. Revisa el alcance y los datos.",
            True,
        )


def plan_annexes(library, case_id, rows, *, flow="office", contributions=()):
    plan = AnnexPlan(case_id, flow)
    rows = list(rows)
    lookup = _SourceLookup(library, case_id, rows)
    for row in rows:
        _point(plan, row, lookup)
    for file in contributions:
        label = str(file["label"])
        try:
            data = file["read"]()
        except _ERRORS:
            plan.notice(label, "Ya no está disponible un archivo aportado por el gestor.")
            continue
        sha = _digest(data)
        plan.add(
            _key("contribution", file["id"], sha),
            label,
            file["request_id"],
            "contribution",
            file["filename"],
            "Soporte aportado por el gestor",
            len(data),
            sha,
            file["read"],
            "Aporte del gestor. Revisa el archivo antes de incluirlo.",
            False,
        )
    return plan
