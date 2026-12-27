"""Consulta institucional paginada. La cobertura de la API y la del expediente son distintas."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from .external_connectors import (
    _RE_SECOP_CONTRACT,
    NIT_FILTER,
    SECOP_II_DATASET_WEB_URL,
    UDEA_NIT,
    _strip_contacts,
    is_udea,
)
from .models import DomainError
from .secop_export import _PUBLIC_ROLES, _role_name
from .secop_partial import pesos
from .source_context import _scope_quotes
from .source_scope import _plain_lexical_text
from .source_validity import case_reference_date, extract_date_intervals, parse_date_text

PAGE_SIZE = 150
MAX_PAGES = 80
_MINIMAL = (
    "id_contrato",
    "referencia_del_contrato",
    "proceso_de_compra",
    "tipo_de_contrato",
    "justificacion_modalidad_de",
    "fecha_de_firma",
    "urlproceso",
)
_FIELDS = (
    *_MINIMAL,
    "nombre_entidad",
    "nit_entidad",
    "documento_proveedor",
    "tipodocproveedor",
    "proveedor_adjudicado",
    "modalidad_de_contratacion",
    "fecha_de_inicio_del_contrato",
    "fecha_de_fin_del_contrato",
    "valor_del_contrato",
    "valor_pagado",
    "dias_adicionados",
    "estado_contrato",
    "ultima_actualizacion",
    "objeto_del_contrato",
    "duraci_n_del_contrato",
    "valor_pendiente_de_ejecucion",
)
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_INTER = re.compile(r"\binter[\s-]?administrativ[oa]s?\b")
_ORG = re.compile(r"\b(?:universidad de antioquia|udea)\b")

# El inventario filtra por NIT, periodo y, en su caso, clase contractual.
# Una columna solicitada para la entrega no equivale a un filtro o fuente de origen.
_MATRIX_SOURCE = re.compile(
    r"\b(?:(?:(?:segun|con base en|a partir de|de acuerdo con|conforme a|"
    r"(?:registrad|reportad|consignad)[oa]s? en|tomad[oa]s? de) (?:(?:las?|el|los) )?"
    r"|(?:de|en) (?:las?|el|los) |del )"
    r"(?:matri(?:z|ces)|hojas? de calculo|(?:(?:libros?|archivos?) (?:de )?)?excel)"
    r"|matri(?:z|ces) (?:internas?|institucionales?|de control|de seguimiento)"
    r"|(?:consulte|consultar|revise|revisar) (?:las? )?matri(?:z|ces))\b"
)
_UNIT = re.compile(
    r"\b(?:facultad(?:es)?|escuelas?|seccional(?:es)?|sedes?|dependencias?|vicerrectorias?|"
    r"unidad(?:es)? (?:academicas?|administrativas?|de)|"
    r"(?:centro|instituto|departamento|direccion|grupo|laboratorio) de|"
    r"(?:del|de la|por el|por la) (?:centro|instituto|departamento|direccion|unidad))\b"
)
_PARTY = re.compile(
    r"\b(?:(?:contratos?|convenios?|interadministrativos?|suscritos?|firmados?|"
    r"ejecutados?|celebrados?)(?: en \d{4})? "
    r"(?:por (?:la )?(?:udea|universidad de antioquia) )?con "
    r"(?!(?:(?:el|las?|los|sus?) )?(?:valores|valor|fechas?|estados?|objetos?|numeros?|"
    r"garantias?|firmantes?|nombres?|datos|indicacion|informacion|detalle|identificacion|"
    r"discriminacion|corte|ejecucion|vigencia|firmas?|udea|universidad de antioquia)\b)"
    r"|con (?:la |el )?(?:alcaldia|ministerio|gobernacion|instituto|municipio|empresa|agencia)\b"
    r"|entre (?:la )?(?:udea|universidad de antioquia) y "
    r"|entre [\w ]{1,80} y (?:la )?(?:udea|universidad de antioquia)\b"
    r"|(?:contraparte|contratista|proveedor) (?:sea|es|fuera|fue|igual a) )"
)
_SUBSET = re.compile(
    r"\b(?:vigentes|liquidados|suspendidos|terminados|finalizados|activos|cerrados|"
    r"(?:contratos|convenios|interadministrativos) (?:en ejecucion|de (?:obra|consultoria|"
    r"suministro|prestacion))|(?:cuyo|por) objeto|excepto|excluyendo|"
    r"(?:mas|menos) de \$?\s*\d+|que superen|por encima de|"
    r"(?:superior|inferior|mayor|menor)(?:es)? (?:a|que)|"
    r"(?:valor|monto|cuantia) (?:total )?entre|(?:solo|unicamente|exclusivamente) como "
    r"(?:contratante|proveedora|contratista))\b|[<>]=?\s*\$?\d"
)


def _scope_text(request):
    # Solo el punto y sus antecedentes explícitos, nunca otras preguntas del escrito.
    parts = []
    for point in (request, *((request.get("context") or {}).get("ancestors") or [])):
        parts.extend([point.get("title"), point.get("description")])
        parts.extend(ref.get("quote") for ref in point.get("source_refs") or [])
    return " ".join(_plain_lexical_text(". ".join(filter(None, parts))).split())


def inventory_scope_gap(request, meta=None):
    """Impide atribuir el inventario de toda la Universidad a un subconjunto."""
    text = _scope_text(request)
    if _RE_SECOP_CONTRACT.search(text):
        return "El inventario general de SECOP II no sustituye la ficha del contrato solicitado."
    if _MATRIX_SOURCE.search(text):
        return "El inventario general de SECOP II no sustituye la matriz solicitada."
    if _UNIT.search(text):
        return "El NIT institucional de SECOP II no identifica la dependencia solicitada."
    if _PARTY.search(text):
        return "El inventario general de SECOP II no filtra las contrapartes solicitadas."
    if _SUBSET.search(text):
        return "El inventario general de SECOP II no aplica todos los filtros solicitados."
    if meta:
        # Una constancia anterior puede tener una cita válida pero corresponder a otro
        # periodo o tipo de contrato. El corte por radicación no se inventa al releer.
        plan = listing_query(request, text)
        if plan and not plan.provisional and (
            meta.get("start") != str(plan.start) or meta.get("end") != str(plan.end)
        ):
            return "El periodo del inventario de SECOP II no coincide con el solicitado."
        if plan and not plan.overlap and meta.get("overlap"):
            return "El inventario de SECOP II incluye firmas fuera del periodo solicitado."
        if plan and plan.interadmin and meta.get("scope") == "contractual":
            return "El inventario de SECOP II no distingue los contratos interadministrativos."
    return ""


def matrix_only(request):
    text = _scope_text(request)
    return bool(_MATRIX_SOURCE.search(text) and not re.search(r"\bsecop(?:ii|2)?\b", text))


@dataclass(frozen=True)
class ListingQuery:
    start: date
    end: date
    provisional: bool
    interadmin: bool
    overlap: bool
    public_roles: bool = False

    @property
    def label(self):
        kind = "interadministrativos" if self.interadmin else "contratos"
        period = "firma o ejecución" if self.overlap else "firma"
        return f"UdeA · {UDEA_NIT} · {kind} · {period} · {self.start} a {self.end}"

    def windows(self):
        """Particiones disjuntas por año de firma y contratos anteriores todavía vigentes."""
        start = self.start.isoformat() + "T00:00:00"
        stop = (self.end + timedelta(days=1)).isoformat() + "T00:00:00"
        if self.overlap:
            yield (
                f"((fecha_de_firma < '{start}' OR fecha_de_firma IS NULL) AND "
                f"fecha_de_inicio_del_contrato < '{stop}' AND "
                f"fecha_de_fin_del_contrato >= '{start}')"
            )
        for year in range(self.start.year, self.end.year + 1):
            lo = max(start, f"{year}-01-01T00:00:00")
            hi = min(stop, f"{year + 1}-01-01T00:00:00")
            yield f"(fecha_de_firma >= '{lo}' AND fecha_de_firma < '{hi}')"


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def confirmed_receipt(case, requests):
    """La hora de carga de una copia no equivale a la radicación del escrito."""
    if not requests:
        return None
    received = requests[0].get("reference_date")
    if case_reference_date({**case, "created_at": None}) or (
        case.get("created_at") and received != case_reference_date(case)
    ):
        return received
    return None


def _period(text, request):
    values = extract_date_intervals(text)
    years = [int(y) for y in _YEAR.findall(text)]
    if not years:
        return None
    start = min((v[0] for v in values), default=date(min(years), 1, 1))
    until_receipt = re.search(r"\b(?:radicacion|recepcion|a la fecha|hasta hoy|actualidad)\b", text)
    if until_receipt:
        received = _date(request.get("secop_received_date"))
        document = parse_date_text((request.get("context") or {}).get("document_date") or "")
        end = received or (document[0] if document else None)
        if end and end >= start:
            return start, end, not received
        return None
    if len(set(years)) > 1 and not values:
        end = date(max(years), 12, 31)
    else:
        end = max((v[1] for v in values), default=date(max(years), 12, 31))
    return (start, end, False) if end >= start else None


def listing_query(request, raw):
    """Se usan las fechas de la petición y su alcance, nunca las preguntas de al lado."""
    text = _plain_lexical_text(raw)
    if not re.search(r"\b(?:contratos|convenios|interadministrativos|contratacion)\b", text):
        return None
    if not re.search(
        r"\b(?:listados?|tabla|total(?:es)?|relacion|cuantos|inventario|"
        r"todos|cada|discriminados?|suscritos|ejecucion|registros|numero de)\b",
        text,
    ):
        return None
    context = request.get("context") or {}
    scope = _plain_lexical_text(
        " ".join(
            [context.get("subject") or "", *_scope_quotes(context.get("document_context") or {})]
        )
    )
    scope = " ".join(scope.split())
    inter = bool(_INTER.search(text))
    if not inter and re.search(r"\bbloque\s+\w+\b", text):
        inter = bool(_INTER.search(scope))
    if not inter and not _ORG.search(text + " " + scope):
        return None
    if not inter and re.search(r"\b(?:prestacion de servicios|obras?|suministros?)\b", text):
        return None
    # El encabezado puede reunir el periodo para todos los incisos de un bloque.
    period = _period(text, request)
    if not period:
        match = re.search(
            r"\b(?:periodo|desde)\b.{0,105}?(?:radicacion|recepcion|a la fecha|[.])", scope
        )
        period = _period(match[0], request) if match else None
    if not period:
        return None
    start, end, provisional = period
    if end.year - start.year > 30:
        return None
    overlap = not re.search(
        r"\b(?:solo|unicamente|exclusivamente) (?:los )?(?:suscritos|firmados)\b", text
    )
    if "ejecucion" not in text and re.search(r"\b(?:firmados|suscritos)\b", text):
        overlap = False
    public_roles = bool(
        re.search(
            r"\b(?:nombres?|firmantes?|quien(?:es)? firm(?:o|aron)|supervisor(?:a|es|as)?|"
            r"representantes? legales?|ordenador(?:a|es)? del gasto|contratistas?|"
            r"proveedores?|adjudicatari[oa]s?)\b",
            text,
        )
    )
    return ListingQuery(start, end, provisional, inter, overlap, public_roles)


def _sanitize(row, public_roles):
    clean = {k: row[k] for k in _FIELDS if k in row}
    for key in ("nit_entidad", "documento_proveedor"):
        clean[key] = UDEA_NIT if is_udea(row.get(key)) else ""
    if clean["documento_proveedor"]:
        clean["proveedor_adjudicado"] = "UNIVERSIDAD DE ANTIOQUIA"
    elif str(row.get("tipodocproveedor", "")).upper() != "NIT":
        provider = _role_name(row.get("proveedor_adjudicado")) if public_roles else ""
        if provider:
            clean["proveedor_adjudicado"] = provider
        else:
            clean.pop("proveedor_adjudicado", None)
    if public_roles:
        for field in _PUBLIC_ROLES:
            if name := _role_name(row.get(field)):
                clean[field] = name
    if "objeto_del_contrato" in clean:
        clean["objeto_del_contrato"] = _strip_contacts(str(clean["objeto_del_contrato"]))
    return clean


def _number(row):
    try:
        value = Decimal(str(row.get("valor_del_contrato")))
        if value.is_finite() and value >= 0 and value < 10**24 and value.as_tuple().exponent >= -2:
            return value
    except InvalidOperation:
        pass
    return None


def _total(rows):
    values = [_number(r) for r in rows]
    return None if None in values else str(sum(values, Decimal(0)))


def _eligible(row, query):
    if not _RE_SECOP_CONTRACT.fullmatch(str(row.get("id_contrato", ""))):
        return False
    if not any(is_udea(row.get(k)) for k in ("nit_entidad", "documento_proveedor")):
        return False
    signed = _date(row.get("fecha_de_firma"))
    if signed and query.start <= signed <= query.end:
        return True
    first = _date(row.get("fecha_de_inicio_del_contrato"))
    last = _date(row.get("fecha_de_fin_del_contrato"))
    return bool(
        query.overlap
        and (not signed or signed < query.start)
        and first
        and last
        and first <= last
        and first <= query.end
        and last >= query.start
    )


def _counts(conn, where, budget):
    result = conn._get_json(
        {
            "$where": where,
            "$select": (
                "count(*) as n, count(distinct id_contrato) as ids, "
                "max(ultima_actualizacion) as updated"
            ),
        },
        budget=budget,
    )
    return int(result[0]["n"]), int(result[0]["ids"]), result[0].get("updated")


def collect(conn, query, budget, *, for_review=False):
    """Comprueba recuentos antes y después. Conserva páginas válidas ante un fallo tardío."""
    fields = (*_FIELDS, *_PUBLIC_ROLES) if query.public_roles else _FIELDS
    windows = list(query.windows())
    where = NIT_FILTER + " AND (" + " OR ".join(windows) + ")"
    before = _counts(conn, where, budget)
    found = {}
    conflicts = set()
    pages = 0
    incomplete = False
    try:
        for window in windows:
            offset = 0
            while True:
                if pages >= MAX_PAGES or not budget.remaining():
                    raise TimeoutError
                batch = conn._get_json(
                    {
                        "$select": ",".join(fields),
                        "$where": NIT_FILTER + " AND " + window,
                        "$order": "id_contrato ASC, :id ASC",
                        "$limit": PAGE_SIZE,
                        "$offset": offset,
                    },
                    budget=budget,
                )
                pages += 1
                added = 0
                for raw in batch:
                    if not _eligible(raw, query):
                        incomplete = True
                        continue
                    row = _sanitize(raw, query.public_roles)
                    if for_review:
                        # Solo en memoria hasta cotejar el NIT de la entidad compradora.
                        row["_buyer"] = str(raw.get("nit_entidad") or "")
                    key = row["id_contrato"]
                    if key in found:
                        if found[key] != row:
                            conflicts.add(key)
                        incomplete = True
                    else:
                        found[key] = row
                        added += 1
                if len(batch) < PAGE_SIZE:
                    break
                if not added:
                    incomplete = True
                    break
                offset += len(batch)
        after = _counts(conn, where, budget)
        incomplete |= before != after or len(found) != before[0] or len(found) != before[1]
    except (DomainError, TimeoutError, KeyError, IndexError, TypeError, ValueError):
        if not found:
            raise
        incomplete = True
    for key in conflicts:
        found.pop(key, None)
    rows, others = [], []
    for key in sorted(found):
        row = found[key]
        kind = " ".join(
            str(row.get(k, "")) for k in ("tipo_de_contrato", "justificacion_modalidad_de")
        )
        if query.interadmin and not _INTER.search(_plain_lexical_text(kind)):
            others.append(row if for_review else {k: row[k] for k in _MINIMAL if k in row})
        else:
            rows.append(row)
    if not rows and incomplete and not (for_review and others):
        raise DomainError("No se pudo verificar el listado dentro del plazo.")
    return _record(query, rows, others, pages, not incomplete)


def pack_rows(rows, others):
    return json.dumps(
        {"rows": rows, "other_rows": others},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf8")


def _record(query, rows, others, pages, complete, *, classification=None):
    years = []
    signed_rows, prior = [], []
    for row in rows:
        signed = _date(row.get("fecha_de_firma"))
        if signed and query.start <= signed <= query.end:
            signed_rows.append(row)
        else:
            prior.append(row)
    for year in range(query.start.year, query.end.year + 1):
        part = [r for r in signed_rows if _date(r["fecha_de_firma"]).year == year]
        years.append(dict(year=year, count=len(part), value=_total(part)))
    older = len(prior)
    payload = pack_rows(rows, others)
    meta = dict(
        nit=UDEA_NIT,
        start=str(query.start),
        end=str(query.end),
        provisional=query.provisional,
        scope="interadministrativa" if query.interadmin else "contractual",
        overlap=query.overlap,
        count=len(rows),
        scanned=len(rows) + len(others),
        pages=pages,
        complete=complete,
        years=years,
        prior_count=older,
        value=_total(rows),
        xlsx=bool(rows),
        signed_value=_total(signed_rows),
        prior_value=_total(prior),
        prior_all_signed=all(_date(r.get("fecha_de_firma")) for r in prior),
        inventory_sha256=hashlib.sha256(payload).hexdigest(),
    )
    if classification is not None:
        meta.update(classification=classification, xlsx=bool(rows or others))
        if classification.get("forms"):
            meta["scope"] = "Bloque C"
    if query.public_roles:
        meta.update(
            public_roles=True,
            role_counts={field: sum(bool(r.get(field)) for r in rows) for field in _PUBLIC_ROLES},
            as_provider=sum(
                r.get("documento_proveedor") == UDEA_NIT and r.get("nit_entidad") != UDEA_NIT
                for r in rows
            ),
        )
    kind = "IA" if query.interadmin else "TODOS"
    scope = "EJ" if query.overlap else "FIRMA"
    identity = f"UDEA_{query.start}_{query.end}_{kind}_{scope}"
    if query.public_roles:
        identity += "_ROLES"
    return dict(
        provider_label="SECOP II · Datos Abiertos",
        external_id=identity,
        title=f"SECOP II · Inventario UdeA · {query.start} a {query.end}",
        url=SECOP_II_DATASET_WEB_URL,
        listing=meta,
        evidence_text=summary_text(meta),
        payload=payload.decode("utf8"),
    )


def summary_text(meta):
    review = meta.get("classification")
    lines = [
        "SECOP II · Contratos Electrónicos · jbjy-vk9h",
        f"Universidad de Antioquia, NIT {meta['nit']}, como contratante o proveedora.",
        f"Periodo inclusivo del {meta['start']} al {meta['end']} por firma"
        + (" o cruce de las fechas publicadas de ejecución." if meta["overlap"] else "."),
        "Corte provisional según el escrito, pendiente de confirmar radicación."
        if meta["provisional"]
        else "Corte de la consulta según el periodo solicitado.",
        f"Páginas de datos consultadas: {meta['pages']}. Paginación del filtro: "
        + ("completa." if meta["complete"] else "incompleta."),
        f"Fichas únicas revisadas: {meta['scanned']}. "
        + (
            f"En el inventario ({meta['scope']}): {meta['count']}."
            if review
            else f"Con clasificación {meta['scope']}: {meta['count']}."
        ),
        "Por clasificar: " + str(meta["scanned"] - meta["count"]) + "."
        if not review
        else f"Revisión preliminar con IA de {review['reviewed']} fichas y {review['processes']} "
        f"procesos (p6dx-8zbt). Excluidas: {review['excluded']}. Pendientes: {review['pending']}.",
        f"Valor publicado de las fichas incluidas, una vez por ID: {pesos(meta['value'])}.",
        "Firmas anteriores al periodo o sin fecha, con ejecución coincidente: "
        + str(meta["prior_count"])
        + ".",
    ]
    if review:
        lines.append(
            f"Iniciales: {review['initial_count']}. Altas: {review['added']}. "
            f"Retiros: {review['removed']}. Modelo: {review['model']}. "
            f"Coincidencias locales: {review['local_matches']}. Política: {review['version']}. "
            f"Otras figuras: {', '.join(review['forms']) or 'ninguna'}."
        )
    if "signed_value" in meta:
        lines.append(f"Valor de las firmas del periodo: {pesos(meta['signed_value'])}.")
    if meta["prior_count"] and "prior_value" in meta:
        lines.append(
            f"Valor de ese grupo: {pesos(meta['prior_value'])}. Todas con firma anterior: "
            + ("sí." if meta.get("prior_all_signed") else "no.")
        )
    lines.extend(
        [
            "El Excel agrupa el inventario por año de firma y contraparte.",
            "Estas fichas no certifican el universo institucional ni los giros de cada parte.",
            "Valores y estados publicados al consultar. No se reconstruye el corte histórico.",
            f"SHA-256 del inventario: {meta['inventory_sha256']}",
        ]
    )
    if meta.get("public_roles"):
        counts = meta["role_counts"]
        lines.append(
            f"UdeA proveedora: {meta['as_provider']}. Fichas con nombre de supervisor "
            f"de la compradora: {counts['nombre_supervisor']}. Representante legal publicado: "
            f"{counts['nombre_representante_legal']}. Ordenador del gasto de la compradora: "
            f"{counts['nombre_ordenador_del_gasto']}. Verificar los firmantes en la minuta."
        )
    # Una sola línea de desglose al final mantiene los años y el total en un mismo
    # pasaje verificable incluso para periodos largos (make_chunks corta entre líneas).
    lines.append(
        "Firmas por año. "
        + " · ".join(
            f"{r['year']} ({r['count']} registros, {pesos(r['value'])})" for r in meta["years"]
        )
    )
    if review:
        return "\n".join([*lines[:10], " ".join(lines[10:])])
    return "\n".join(lines)
