"""Inventario para revisión contractual a partir del subconjunto filtrado de SECOP II.

Escribe un .xlsx sin automatizar Excel, sin archivos temporales ni nuevas dependencias.
El esquema de la fuente está en https://www.datos.gov.co/api/views/jbjy-vk9h.json.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO
from string import ascii_uppercase
from textwrap import wrap
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZIP_DEFLATED, ZipFile

_UDEA = "890980040"
_DATASET = "https://www.datos.gov.co/d/jbjy-vk9h"
_PENDING = "Por verificar"
_WITHHELD = "Contraparte reservada"
_INSTITUTION = re.compile(
    r"\b(?:universidad|alcald[ií]a|municipio|distrito|gobernaci[oó]n|departamento|"
    r"secretar[ií]a|ministerio|naci[oó]n|agencia|unidad|instituto|instituci[oó]n|"
    r"corporaci[oó]n|empresa[s]?|hospital|superintendencia|comisi[oó]n|fondo|"
    r"fundaci[oó]n|federaci[oó]n|asociaci[oó]n|escuela|centro|contralor[ií]a|"
    r"concejo|consejo|polic[ií]a|ej[eé]rcito|autoridad|sena|upme|epm|inv[ií]as|"
    r"icbf|ani|art|esap|pascual bravo|e\.?s\.?e|e\.?s\.?p)\b",
    re.I,
)
_PERSON = re.compile(
    r"\b(?:se[nñ]or(?:a|es)?|sr[a]?\.|identificad[oa]s? con|representante legal|"
    r"supervisor(?:a|es)?(?:\s+del contrato)?[\s:.,-]+|firmante[s]?|"
    r"ordenador(?:a)? del (?:gasto|pago)|a nombre de|persona natural|"
    r"contratista\s*[:\-]|suscrito con (?:el |la )?(?:doctor|ingenier[ao]))\b",
    re.I,
)
_CONTACT = re.compile(
    r"\S+@\S+|(?:https?://|www\.)\S+|"
    r"\b(?:c[eé]dula|c\.?\s*c\.?|n\.?\s*i\.?\s*t\.?|pasaporte|tel[eé]fono|celular|"
    r"cuenta (?:bancaria|corriente|de ahorros)|correo electr[oó]nico|direcci[oó]n:)"
    r"(?=\s|:|#|\d)|(?<!\d)\+?\d(?:[\s().-]*\d){6,}(?!\d)",
    re.I,
)
_INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


class _Link(NamedTuple):
    label: str
    url: str


def _text(value) -> str:
    return " ".join(_INVALID.sub(" ", str(value or "")).split())


def _display(value, row) -> str:
    # El objeto es texto libre. Omitir la parte que podría identificar personas
    # incluso si el dato personal también aparece en otro campo de la ficha.
    text = _text(value)
    if text.casefold() in ("", "no definido", "no registra", "no disponible", "n/a", "null"):
        return _PENDING
    for field in (
        "nombre_supervisor",
        "nombre_representante_legal",
        "nombre_ordenador_del_gasto",
        "nombre_ordenador_de_pago",
        "n_mero_de_cuenta",
        "n_mero_de_documento_supervisor",
        "identificaci_n_representante_legal",
        "n_mero_de_documento_ordenador_del_gasto",
        "n_mero_de_documento_ordenador_de_pago",
    ):
        sensitive = _text(row.get(field))
        if len(sensitive) >= 4:
            text = re.sub(re.escape(sensitive), "[omitido]", text, flags=re.I)
    supplier = _text(row.get("proveedor_adjudicado"))
    if supplier and not _institution(row, provider=True):
        text = re.sub(re.escape(supplier), "[omitido]", text, flags=re.I)
    for pattern in (_CONTACT, _PERSON):
        match = pattern.search(text)
        if match:
            text = text[: match.start()].rstrip(" ,.;:") + " [fragmento omitido]"
    return text.strip()


def _institution(row, *, provider):
    if provider:
        kind = re.sub(r"[^A-Z]", "", _text(row.get("tipodocproveedor")).upper())
        if kind not in {"", "NIT"}:
            return ""
    name = _text(row.get("proveedor_adjudicado" if provider else "nombre_entidad"))
    if _CONTACT.search(name) or _PERSON.search(name):
        return ""
    if provider and not _INSTITUTION.search(name):
        return ""
    # nombre_entidad corresponde a la entidad estatal compradora. Una sigla
    # también la identifica. El proveedor, en cambio, puede ser una persona.
    if name.casefold() in {"n/a", "no definido", "no registra", "no disponible", "null"}:
        return ""
    return name.upper()


def _role_name(value):
    """Aceptar nombres publicados, sin números, datos de contacto ni otras columnas."""
    name = _text(value)
    if (
        name.casefold() in {"n/a", "null", "no", "sin"}
        or name.casefold().startswith(("no ", "sin "))
        or not re.fullmatch(r"[^\W\d_](?:[^\W\d_]|[ .'\u2019-]){1,179}", name)
        or _CONTACT.search(name)
        or _PERSON.search(name)
    ):
        return ""
    return name


def _party(row, *, public_roles):
    buys = _text(row.get("nit_entidad")) == _UDEA
    supplies = _text(row.get("documento_proveedor")) == _UDEA
    if buys and supplies:
        return "Ambas partes", "UNIVERSIDAD DE ANTIOQUIA"
    if not buys and not supplies:
        return _PENDING, _WITHHELD
    role = "Contratante" if buys else "Proveedora"
    party = _institution(row, provider=buys)
    if public_roles and buys and not party:
        party = _role_name(row.get("proveedor_adjudicado"))
    return role, party or _WITHHELD


def _process_url(value):
    if isinstance(value, dict):
        value = value.get("url")
    try:
        parsed = urlsplit(_text(value))
        if (
            parsed.scheme != "https"
            or parsed.netloc.lower()
            not in {"community.secop.gov.co", "www.secop.gov.co", "secop.gov.co"}
            or parsed.path.lower() != "/public/tendering/opportunitydetail/index"
        ):
            return None
        notices = parse_qs(parsed.query).get("noticeUID", [])
    except ValueError:
        return None
    if len(notices) == 1 and re.fullmatch(r"CO1\.NTC\.\d{1,14}", notices[0]):
        return (
            f"https://{parsed.netloc.lower()}/Public/Tendering/OpportunityDetail/Index"
            f"?noticeUID={notices[0]}"
        )
    return None


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _number(value):
    try:
        n = Decimal(str(value))
        if n.is_finite() and n >= 0 and n.as_tuple().exponent >= -2 and n.adjusted() < 24:
            return n
    except InvalidOperation:
        pass
    return None


def _period(signed, begins, ends, start, end):
    if signed and start <= signed <= end:
        return "Suscrito en el período"
    if begins and ends and begins <= ends and begins <= end and ends >= start:
        if not signed:
            return "Sin firma informada · cruce de fechas"
        if signed < start:
            return "Firma anterior · cruce de fechas"
    return "Período por verificar"


_INVENTORY = (
    ("ID de contrato", 27),
    ("Fecha de firma", 16),
    ("Grupo temporal", 26),
    ("Contraparte institucional", 38),
    ("Rol de la UdeA", 16),
    ("Proceso en SECOP II", 19),
    ("Referencia", 22),
    ("Objeto publicado · versión depurada", 72),
    ("Estado", 18),
    ("Tipo de contrato", 24),
    ("Inicio", 16),
    ("Fin", 16),
    ("Duración publicada", 19),
    ("Días adicionados", 15),
    ("Valor publicado (COP)", 24),
    ("Pagado a la fecha (COP)", 24),
    ("Pendiente de ejecución (COP)", 24),
    ("Proceso de compra", 24),
    ("Modalidad", 25),
    ("Justificación de la modalidad", 37),
    ("Última actualización", 17),
    ("Campos por verificar o no divulgados", 44),
)
_SUMMARY = (
    ("Grupo temporal", 27),
    ("Año de firma", 15),
    ("Contraparte institucional", 43),
    ("Rol de la UdeA", 17),
    ("Fichas", 12),
    ("Valor publicado (COP)", 25),
    ("Sin valor informado", 15),
    ("Pagado a la fecha (COP)", 25),
    ("Sin dato de pago", 15),
    ("Pendiente de ejecución (COP)", 25),
    ("Sin dato de pendiente", 16),
    ("Fichas con días adicionados", 17),
    ("Sin dato de días", 15),
)
_NOTES = (("Tema", 29), ("Resultado o límite", 38), ("Cómo interpretar y verificar", 77))
_PUBLIC_ROLES = {
    "nombre_supervisor": "Supervisor de la entidad compradora",
    "nombre_representante_legal": "Representante legal publicado · parte por verificar",
    "nombre_ordenador_del_gasto": "Ordenador del gasto de la entidad compradora",
}
_DECISIONS = {"include": "Incluida", "exclude": "Excluida", "pending": "Pendiente"}
_REVIEW = (
    ("ID de contrato", 27),
    ("Decisión", 17),
    ("Motivo de la decisión", 54),
    ("Cita textual pública", 58),
    ("Campo de la cita", 33),
    ("Dato faltante o acción", 42),
    ("En selección inicial", 17),
    ("Revisada por IA", 16),
    ("Proceso en SECOP II", 18),
    ("Entidad compradora", 36),
    ("Referencia", 26),
    ("Nombre del procedimiento", 52),
    ("Fecha de firma", 16),
    ("Inicio", 16),
    ("Fin", 16),
    ("Valor de la ficha (COP)", 25),
    ("Proceso de compra", 24),
    ("Tipo de contrato", 24),
    ("Justificación de la modalidad", 38),
)
_PUBLIC_EVIDENCE = {
    "nombre_entidad",
    "id_contrato",
    "referencia_del_contrato",
    "proceso_de_compra",
    "tipo_de_contrato",
    "estado_contrato",
    "modalidad_de_contratacion",
    "justificacion_modalidad_de",
    "objeto_del_contrato",
    "descripcion_del_proceso",
    "nombre_del_procedimiento",
    "proveedor_adjudicado",
}


def _collect(rows, start, end, *, public_roles):
    inventory = []
    groups = defaultdict(list)
    for row in rows:
        signed, begins, ends = (
            _date(row.get(k))
            for k in ("fecha_de_firma", "fecha_de_inicio_del_contrato", "fecha_de_fin_del_contrato")
        )
        period = _period(signed, begins, ends, start, end)
        role, party = _party(row, public_roles=public_roles)
        values = [
            _number(row.get(k))
            for k in ("valor_del_contrato", "valor_pagado", "valor_pendiente_de_ejecucion")
        ]
        days = _number(row.get("dias_adicionados"))
        if days is not None and (days < 0 or days != int(days)):
            days = None
        groups[period, signed.year if signed else 0, party, role].append([*values, days])
        url = _process_url(row.get("urlproceso"))
        cid, pid = _text(row.get("id_contrato")), _text(row.get("proceso_de_compra"))
        record = [
            cid if re.fullmatch(r"CO1\.PCCNTR\.\d{1,14}", cid) else _PENDING,
            signed,
            period,
            party,
            role,
            _Link("Abrir proceso", url) if url else _PENDING,
            _reference(row),
            _display(row.get("objeto_del_contrato"), row),
            _display(row.get("estado_contrato"), row),
            _display(row.get("tipo_de_contrato"), row),
            begins,
            ends,
            _display(row.get("duraci_n_del_contrato"), row),
            int(days) if days is not None else None,
            *values,
            pid if re.fullmatch(r"CO1\.(?:BDOS|NTC|REQ)\.\d{1,14}", pid) else _PENDING,
            _display(row.get("modalidad_de_contratacion"), row),
            _display(row.get("justificacion_modalidad_de"), row),
            _date(row.get("ultima_actualizacion")),
        ]
        missing = [
            label.removesuffix(" (COP)")
            for (label, _), value in zip(_INVENTORY, record)
            if value in (None, _PENDING, _WITHHELD, "Período por verificar")
        ]
        names = []
        if public_roles:
            for key, label in _PUBLIC_ROLES.items():
                name = _role_name(row.get(key))
                if not name:
                    missing.append(label)
                names.append(name or _PENDING)
        inventory.append([*record, ", ".join(missing) or "Sin vacíos en estas columnas", *names])
    summary = []
    for (period, year, party, role), records in sorted(groups.items()):
        line = [period, year or "Sin fecha", party, role, len(records)]
        for i in range(3):
            amounts = [r[i] for r in records if r[i] is not None]
            line.extend([sum(amounts) if amounts else None, len(records) - len(amounts)])
        summary.append(
            [*line, sum((r[3] or 0) > 0 for r in records), sum(r[3] is None for r in records)]
        )
    return inventory, summary


def _unclassified(rows):
    for r in rows:
        cid, pid = _text(r.get("id_contrato")), _text(r.get("proceso_de_compra"))
        url = _process_url(r.get("urlproceso"))
        yield [
            cid if re.fullmatch(r"CO1\.PCCNTR\.\d{1,14}", cid) else _PENDING,
            _reference(r),
            pid if re.fullmatch(r"CO1\.(?:BDOS|NTC|REQ)\.\d{1,14}", pid) else _PENDING,
            _display(r.get("tipo_de_contrato"), r),
            _display(r.get("justificacion_modalidad_de"), r),
            _date(r.get("fecha_de_firma")),
            _Link("Abrir proceso", url) if url else _PENDING,
        ]


def _reference(row):
    # Una referencia institucional con consecutivo corto y vigencia puede
    # parecer un teléfono al retirar los guiones. Solo admitir el código completo.
    value = _text(row.get("referencia_del_contrato"))
    if re.fullmatch(r"\.?[A-Z]{2,12}-\d{1,4}-(?:19|20)\d{2}", value):
        return value
    return _display(value, row)


def _public_citation(row, decision):
    """La IA no puede convertir una cita local o inventada en una cita de SECOP."""
    field = _text(decision.get("field"))
    if field not in _PUBLIC_EVIDENCE or not _text(row.get(field)):
        return "", ""
    if field == "proveedor_adjudicado" and not _institution(row, provider=True):
        return "", ""
    quote = _text(decision.get("quote"))
    if not quote:
        return "", field
    if field == "referencia_del_contrato" and quote == _reference(row) == _text(row[field]):
        return quote, field
    # Comprobar la cita contra el texto de la fuente tras la depuración. No presentar
    # como literal una frase recortada por el filtro de datos personales.
    source = _display(row[field], row)
    if quote not in _text(row[field]):
        return _PENDING, field
    if quote not in source or _display(quote, row) != quote:
        # Un año o número al final puede activar la depuración. Conservar solo
        # el prefijo literal verificable, nunca el dato omitido ni una cita inventada.
        prefix = source.partition("[fragmento omitido]")[0].strip()
        if len(prefix) >= 12 and quote.startswith(prefix) and _display(prefix, row) == prefix:
            return prefix, field
        return _PENDING, field
    return quote, field


def _review(rows, others):
    """Una sola línea por contrato, sin sumar los valores del registro de decisiones."""
    result = []
    seen = set()
    for part, included in ((rows, True), (others, False)):
        for row in part:
            decision = row.get("classification") or {}
            code = decision.get("decision")
            if code not in _DECISIONS or (code == "include") != included:
                raise ValueError("La decisión de una ficha no corresponde a su grupo de revisión.")
            cid = _text(row.get("id_contrato"))
            if not re.fullmatch(r"CO1\.PCCNTR\.\d{1,14}", cid) or cid in seen:
                raise ValueError("El registro de decisiones requiere un ID único por contrato.")
            seen.add(cid)
            quote, field = _public_citation(row, decision)
            missing = _text(decision.get("missing"))
            url = _process_url(row.get("urlproceso"))
            pid = _text(row.get("proceso_de_compra"))
            result.append(
                [
                    cid,
                    _DECISIONS[code],
                    _display(decision.get("reason"), row),
                    quote,
                    field,
                    _display(missing, row) if missing or code == "pending" else "",
                    "Sí" if decision.get("initial") else "No",
                    "Sí" if decision.get("model_reviewed") else "No",
                    _Link("Abrir proceso", url) if url else _PENDING,
                    _institution(row, provider=False) or _PENDING,
                    _reference(row),
                    _display(row.get("nombre_del_procedimiento"), row),
                    _date(row.get("fecha_de_firma")),
                    _date(row.get("fecha_de_inicio_del_contrato")),
                    _date(row.get("fecha_de_fin_del_contrato")),
                    _number(row.get("valor_del_contrato")),
                    pid if re.fullmatch(r"CO1\.(?:BDOS|NTC|REQ)\.\d{1,14}", pid) else _PENDING,
                    _display(row.get("tipo_de_contrato"), row),
                    _display(row.get("justificacion_modalidad_de"), row),
                ]
            )
    return sorted(result, key=lambda r: r[0])


def _classification_notes(stats):
    return [
        [
            "Decisiones de clasificación",
            f"{stats['included']} incluidas",
            f"{stats['excluded']} excluidas y {stats['pending']} pendientes. Solo las incluidas "
            "figuran en el inventario y el resumen anual. Revisar las pendientes en el expediente.",
        ],
        [
            "Selección inicial",
            f"{stats['initial_count']} con marca explícita",
            f"Se añadieron {stats['added']} fichas y se retiraron {stats['removed']}. "
            "La marca inicial procede del tipo o la justificación de la modalidad.",
        ],
        [
            "Revisión IA",
            _text(stats.get("model")) or _PENDING,
            f"El modelo revisó {stats['reviewed']} fichas con {stats['processes']} procedimientos "
            "de SECOP II enlazados. Verificar las decisiones con las minutas antes de responder.",
        ],
        [
            "Respaldo público",
            "Cita y campo de origen",
            "Solo se muestran citas cotejadas con un campo público de la ficha o del proceso. "
            "Se omiten las citas locales. Las celdas vacías indican ausencia de cita pública.",
        ],
        [
            "Importes en Revisión IA",
            "Referencia por contrato",
            "Esta hoja reproduce los valores de todas las fichas para revisión. "
            "Sumarlos con el inventario duplicaría importes.",
        ],
    ]


def _notes(meta, total, other, coverage, *, public=False):
    general = meta.get("scope") == "contractual"
    classified = isinstance(meta.get("classification"), dict)
    if public:
        criterion = {
            "Bloque C": (
                "Convenios y contratos interadministrativos, mandato, extensión, consultoría, "
                "interventoría, operación, formación, encargo, cooperación, asociación o aporte."
            ),
            "interadministrativa": "Convenios y contratos interadministrativos.",
            "contractual": "Contratos publicados en SECOP II en el período indicado.",
        }.get(meta.get("scope"), "Fichas de contratación publicadas en el período indicado.")
        counts = (
            "El alcance depende de los registros y de las fechas publicados en SECOP II. "
            "El inventario puede diferir de los expedientes de las entidades."
        )
    elif classified:
        if meta.get("scope") == "Bloque C":
            criterion = (
                "Bloque C · Convenios y contratos interadministrativos, mandato, extensión, "
                "consultoría, interventoría, operación, formación, encargo, cooperación, "
                "asociación o aporte. La clasificación no acredita el universo institucional."
            )
        else:
            criterion = (
                "Interadministrativos · Fichas incluidas tras revisar los datos "
                "publicados. La clasificación no acredita el universo institucional."
            )
        counts = f"{total} incluidas. La hoja Revisión IA contiene todas las fichas examinadas."
    elif general:
        criterion = (
            "Incluye todas las modalidades del filtro. No acredita el universo institucional."
        )
        counts = f"{total} fichas en el inventario."
    else:
        criterion = (
            "Fichas con indicación explícita de contratación interadministrativa en el tipo "
            "o en la justificación de modalidad. No acredita el universo completo de convenios."
        )
        counts = (
            f"{total} fichas en el inventario y {other} pendientes de clasificación. "
            "Las fichas sin marca explícita no entran en el resumen ni en los importes."
        )
    rows = [
        [
            "Fuente",
            _Link("SECOP II · jbjy-vk9h", _DATASET),
            "Contratos electrónicos de Colombia Compra Eficiente, publicados en datos.gov.co. "
            "Se informa el estado de la ficha al consultar, sin reconstruir cortes históricos.",
        ],
        [
            "Universidad de Antioquia",
            "NIT 890980040",
            "Se contempla a la Universidad como contratante o proveedora. "
            "La contraparte corresponde al otro lado del contrato.",
        ],
        [
            "Fecha de consulta",
            _text(meta.get("queried_at")) or _PENDING,
            "El enlace de cada ficha remite al proceso de compra. Contrastar el ID de contrato "
            "antes de usar documentos de procesos con varias adjudicaciones.",
        ],
        [
            "Período inclusivo",
            f"{meta['start']} a {meta['end']}",
            "Corte provisional según la fecha del escrito. Confirmar la radicación."
            if meta.get("provisional")
            else "Los límites de fecha incluyen ambos días.",
        ],
        [
            "Filtro aplicado",
            _display(meta.get("scope"), {}),
            criterion,
        ],
        [
            "Paginación del filtro",
            coverage,
            f"{meta.get('pages', 0)} páginas. La paginación solo cubre el filtro indicado. "
            "Pueden faltar registros en otras plataformas y expedientes locales.",
        ],
        [
            "Fichas del anexo" if public else "Fichas examinadas",
            total if public else meta.get("scanned", total + other),
            counts,
        ],
        *(_classification_notes(meta["classification"]) if classified and not public else []),
        [
            "Año de firma",
            "Agrupación anual",
            "Cada ficha se cuenta una vez por año de firma, contraparte y rol de la UdeA. "
            "Las firmas anteriores y ausentes se muestran aparte cuando las fechas de inicio "
            "y fin se superponen al período. Ese cruce no prueba ejecución efectiva.",
        ],
        [
            "Importes en pesos",
            "Valores publicados",
            "Se suman solo importes informados. Una celda vacía indica ausencia de dato válido. "
            "Un cero es un valor explícito. No sumar entre sí las columnas de importes.",
        ],
        [
            "Efectivo girado y aportes",
            _PENDING,
            "El valor pagado a la fecha no identifica aportes o giros de cada parte. "
            "Contrastar comprobantes de tesorería, registros contables y anexos financieros.",
        ],
        [
            "Valor ejecutado",
            _PENDING,
            "El pendiente de ejecución es el campo publicado. No se calcula el ejecutado por "
            "diferencia. Cotejar informes de ejecución, actas y liquidación.",
        ],
        [
            "Plazos y prórrogas",
            _PENDING,
            "Se muestran las fechas, la duración y los días adicionados reportados. "
            "Verificar el número de prórrogas, otrosíes, suspensiones y reinicios en las actas.",
        ],
        [
            "Supervisores y firmantes",
            _PENDING,
            "La supervisión y la ordenación del gasto corresponden a la entidad compradora, "
            "que es la contraparte cuando la UdeA es proveedora. Verificar en la minuta "
            "a quién representa el representante legal y quién firmó. Los cargos publicados "
            "no acreditan la firma."
            if meta.get("public_roles") is True
            else "Comprobar designaciones, cambios de supervisión y firmas en las actas y minutas. "
            "Se omiten las identidades individuales y los datos bancarios en esta exportación.",
        ],
        [
            "Contrapartes y objetos",
            "Alcance de la información" if public else "Revisión previa a la entrega",
            "La categoría «Contraparte reservada» puede agrupar varias contrapartes. "
            "El texto del objeto puede contener omisiones para proteger datos personales."
            if public
            else "La categoría «Contraparte reservada» puede agrupar varias contrapartes. "
            "Se depuran datos sensibles reconocidos. Cotejar el objeto antes de circularlo.",
        ],
    ]
    fingerprint = meta.get("inventory_sha256")
    if not public and isinstance(fingerprint, str) and re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        rows.append(
            ["Identificación del inventario", "SHA-256 de los datos de la constancia", fingerprint]
        )
    return rows


# Paquete mínimo de SpreadsheetML. Los valores externos son texto literal (inlineStr),
# fechas o números. Los únicos enlaces proceden de destinos oficiales reconstruidos.
_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"
_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml."
_STYLES = (
    f"""<styleSheet xmlns="{_MAIN}">
<numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd"/></numFmts>
<fonts count="4">
<font><sz val="10"/><color rgb="FF16334A"/><name val="Calibri"/></font>
<font><b/><sz val="15"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>
<font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>
<font><u/><sz val="10"/><color rgb="FF006C91"/><name val="Calibri"/></font>
</fonts>
<fills count="8">
<fill><patternFill patternType="none"/></fill>
<fill><patternFill patternType="gray125"/></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FF103750"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FF006C68"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFEAF4F5"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFDDF3E9"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFE9EDF3"/></patternFill></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FFFFE8B8"/></patternFill></fill>
</fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="11">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
"""
    + "".join(
        f'<xf numFmtId="{num}" fontId="{font}" fillId="{fill}" borderId="0" xfId="0" '
        'applyFill="1" applyFont="1" applyNumberFormat="1" applyAlignment="1">'
        '<alignment vertical="center" wrapText="1" indent="1"/></xf>'
        for num, font, fill in (
            (0, 1, 2),
            (0, 0, 4),
            (0, 2, 3),
            (0, 0, 0),
            (164, 0, 0),
            (4, 0, 0),
            (0, 3, 0),
            (0, 0, 5),
            (0, 0, 6),
            (0, 0, 7),
        )
    )
    + (
        '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/>'
        "</cellStyles></styleSheet>"
    )
)


def _relations(items):
    parts = [f'<Relationships xmlns="{_PACKAGE}">']
    for i, (kind, path) in enumerate(items, 1):
        mode = ' TargetMode="External"' if kind == "hyperlink" else ""
        parts.append(
            f'<Relationship Id="rId{i}" Type="{_REL}/{kind}" Target={quoteattr(path)}{mode}/>'
        )
    return "".join(parts) + "</Relationships>"


def _cell(ref, value, links, style):
    if value is None:
        return f'<c r="{ref}"/>'
    if isinstance(value, _Link):
        links.append((ref, value.url))
        value, style = value.label, 7
    if isinstance(value, date):
        value, style = (value - date(1899, 12, 30)).days, 5
    if isinstance(value, Decimal):
        style = 6
    if isinstance(value, (Decimal, int)):
        return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'
    text = _text(value)
    if text.startswith(("=", "+", "-", "@")):
        text = "'" + text
    text = re.sub(r"_(?=x[0-9a-fA-F]{4}_)", "_x005F_", text)[:32767]
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t>{escape(text)}</t></is></c>'


def _sheet(archive, idx, title, subtitle, columns, rows):
    letters = ascii_uppercase[: len(columns)]
    last = letters[-1]
    links = []
    parts = [
        f'<worksheet xmlns="{_MAIN}" xmlns:r="{_REL}">',
        '<sheetViews><sheetView workbookViewId="0" zoomScale="85">'
        '<pane xSplit="1" ySplit="3" topLeftCell="B4" activePane="bottomRight" state="frozen"/>'
        "</sheetView></sheetViews><cols>",
    ]
    for j, (_, width) in enumerate(columns, 1):
        parts.append(f'<col min="{j}" max="{j}" width="{width}" customWidth="1"/>')
    parts.append("</cols><sheetData>")
    headings = [c[0] for c in columns]
    for i, line in enumerate([[title], [subtitle], headings, *rows], 1):
        if i <= 3:
            height = (33, 29, 46)[i - 1]
        else:
            lines = max(
                len(wrap(value, max(8, int(w * 0.87) - 3)))
                for value, (_, w) in zip(line, columns)
                if isinstance(value, str)
            )
            height = min(405, 14 * max(2, lines) + 8)
        parts.append(f'<row r="{i}" ht="{height}" customHeight="1">')
        for letter, value in zip(letters, line):
            style = min(i, 4)
            if columns is _REVIEW and i > 3 and letter == "B":
                style = {"Incluida": 8, "Excluida": 9, "Pendiente": 10}[value]
            parts.append(_cell(f"{letter}{i}", value, links, style))
        parts.append("</row>")
    parts.append("</sheetData>")
    if rows:
        parts.append(f'<autoFilter ref="A3:{last}{len(rows) + 3}"/>')
    parts.append(
        f'<mergeCells count="2"><mergeCell ref="A1:{last}1"/>'
        f'<mergeCell ref="A2:{last}2"/></mergeCells>'
    )
    if links:
        parts.append("<hyperlinks>")
        for j, (ref, url) in enumerate(links, 1):
            parts.append(f'<hyperlink ref="{ref}" r:id="rId{j}"/>')
        parts.append("</hyperlinks>")
        archive.writestr(
            f"xl/worksheets/_rels/sheet{idx}.xml.rels",
            _relations(("hyperlink", url) for _, url in links),
        )
    parts.append("</worksheet>")
    archive.writestr(f"xl/worksheets/sheet{idx}.xml", "".join(parts))


def export_listing(rows: list[dict], listing: dict, *, public: bool = False) -> bytes:
    """Exporta las fichas ya filtradas sin inferir el universo de contratos de la entidad."""
    start, end = _date(listing["start"]), _date(listing["end"])
    if not start or not end or start > end:
        raise ValueError("Se requiere un período válido para el inventario.")
    if _text(listing.get("nit")) != _UDEA:
        raise ValueError("El inventario corresponde a la Universidad de Antioquia.")
    public_roles = listing.get("public_roles") is True
    inventory, summary = _collect(rows, start, end, public_roles=public_roles)
    columns, aggregates = _INVENTORY, _SUMMARY
    if public_roles:
        columns = (
            *columns[:3],
            ("Contraparte", 38),
            *columns[4:],
            *((label, 38) for label in _PUBLIC_ROLES.values()),
        )
        aggregates = (*aggregates[:2], ("Contraparte", 43), *aggregates[3:])
    other = listing.get("other_rows") or []
    classified = isinstance(listing.get("classification"), dict)
    scanned = len(rows) + len(other)
    complete = (
        listing.get("complete") is True
        and listing.get("count") == len(rows)
        and listing.get("scanned", scanned) == scanned
    )
    coverage = (
        "Paginación completa del filtro" if complete else "Paginación parcial o por verificar"
    )
    cut = "Corte provisional" if listing.get("provisional") else "Período"
    subtitle = f"{cut} del {start} al {end}  ·  {coverage}  ·  Consultar Alcance y brechas"
    subject = "contractuales" if listing.get("scope") == "contractual" else "interadministrativas"
    heading = f"Universidad de Antioquia   ·   {len(rows)} fichas {subject}"
    if public:
        heading = f"Universidad de Antioquia   ·   {len(rows)} fichas de contratación"
    elif classified:
        scope = "Bloque C" if listing.get("scope") == "Bloque C" else "Interadministrativos"
        heading = f"{scope}   ·   {len(rows)} fichas incluidas"
        if not rows:
            subtitle = f"{cut} del {start} al {end}  ·  Sin incluidas. Consultar Revisión IA"
    sheets = {
        "Inventario": (
            f"SECOP II   |   {heading}",
            subtitle,
            columns,
            inventory,
        ),
        "Resumen anual": (
            "SECOP II   |   Año de firma y contraparte",
            subtitle,
            aggregates,
            summary,
        ),
        "Alcance y brechas": (
            "SECOP II   |   Alcance y datos por verificar",
            subtitle,
            _NOTES,
            _notes(listing, len(rows), len(other), coverage, public=public),
        ),
    }
    if public:
        return _workbook(sheets)
    if classified:
        sheets["Revisión IA"] = (
            f"SECOP II   |   {scope}   ·   {scanned} fichas examinadas",
            "Orden por ID. Solo los contratos incluidos se computan en el resumen anual.",
            _REVIEW,
            _review(rows, other),
        )
    elif other:
        sheets["Por clasificar"] = (
            f"SECOP II   |   {len(other)} fichas sin marca interadministrativa explícita",
            "Fuera de los totales. Cotejar la naturaleza contractual con los originales.",
            tuple(_INVENTORY[k] for k in (0, 6, 17, 9, 19, 1, 5)),
            list(_unclassified(other)),
        )
    return _workbook(sheets)


def _workbook(sheets):
    """Construye el ZIP con los datos literales y los enlaces oficiales autorizados."""
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        types = [
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
            'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>',
            f'<Override PartName="/xl/workbook.xml" ContentType="{_MIME}sheet.main+xml"/>',
            f'<Override PartName="/xl/styles.xml" ContentType="{_MIME}styles+xml"/>',
        ]
        book = [
            f'<workbook xmlns="{_MAIN}" xmlns:r="{_REL}">',
            "<bookViews><workbookView/></bookViews><sheets>",
        ]
        relations = []
        for idx, (name, sheet) in enumerate(sheets.items(), 1):
            path = f"worksheets/sheet{idx}.xml"
            types.append(f'<Override PartName="/xl/{path}" ContentType="{_MIME}worksheet+xml"/>')
            book.append(f'<sheet name={quoteattr(name)} sheetId="{idx}" r:id="rId{idx}"/>')
            relations.append(("worksheet", path))
            _sheet(archive, idx, *sheet)
        archive.writestr("[Content_Types].xml", "".join(types) + "</Types>")
        archive.writestr("_rels/.rels", _relations([("officeDocument", "xl/workbook.xml")]))
        archive.writestr("xl/workbook.xml", "".join(book) + "</sheets></workbook>")
        archive.writestr("xl/styles.xml", _STYLES)
        archive.writestr(
            "xl/_rels/workbook.xml.rels", _relations([*relations, ("styles", "styles.xml")])
        )
    return stream.getvalue()
