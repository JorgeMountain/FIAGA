"""Anexos públicos reproducibles a partir de citas autorizadas por el expediente.

La autorización, el vínculo entre párrafo y cita y la vigencia del original se
comprueban al construir las filas. Aquí nunca se inicia otra lectura o redacción.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import PureWindowsPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from .models import DomainError
from .secop_export import _text, _workbook, export_listing

_TITLES = {
    "report": "Informe comparativo",
    "budget": "Desglose de importes documentados",
    "table": "Cuadro de evidencia documental",
}
_PRIVATE = re.compile(
    r"\b(?:chunk_id|source_id|case_id|request_id|doc_[a-f0-9]{8,}|[a-f0-9]{24,}|"
    r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\b|"
    r"(?:revisi[oó]n|nota|instrucci[oó]n|observaci[oó]n) interna|"
    r"\b(?:uso interno|borrador interno|pendiente de revisi[oó]n|revisi[oó]n IA)\b|"
    r"(?:(?<!\w)[a-z]:[\\/]|\\\\|file:/|/api/|/mnt/|/home/|/Users/|localhost|127\.0\.0\.1)|"
    r"\S+@\S+\.\S+|\b(?:c[eé]dula|celular|tel[eé]fono|cuenta bancaria|c\.?\s*c\.?)"
    r"\s*(?:de ciudadan[ií]a|nro\.?|no\.?|n[uú]mero)?[\s:.#°-]*\d",
    re.I,
)
_LABEL = re.compile(
    r"(?:(?:p(?:unto)?|numeral)\s*)?(\d{1,4}(?:\.\d{1,4})*(?:\.?[a-z])?)[.)]?", re.I
)
_PARTS = {
    "Valor y pagos": r"\b(?:valor|precio|aporte[s]?|pagos?|presupuesto|saldo|costo[s]?)\b|[$€]",
    "Fechas y plazos": r"\b(?:plazo|fecha|duraci[oó]n|vigencia|d[ií]as|meses|vencimiento)\b",
    "Modificaciones": r"\b(?:pr[oó]rrogas?|adiciones|adici[oó]n|otros[ií]|suspensi[oó]n)\b",
    "Ejecución": r"\b(?:ejecuci[oó]n|supervisi[oó]n|liquidaci[oó]n|cumplimiento)\b",
    "Requisitos": r"\b(?:requisitos?|documentos?|obligaciones?|deber[aá]n?)\b",
}


@dataclass(frozen=True)
class _Citation:
    source: str
    location: str
    quote: str

    @property
    def topic(self):
        return " · ".join(k for k, v in _PARTS.items() if re.search(v, self.quote, re.I)) or (
            "Contenido documental"
        )


@dataclass(frozen=True)
class _Point:
    label: str
    answer: str
    citations: tuple[_Citation, ...]


def _deterministic(content: bytes) -> bytes:
    """Los sellos de hora de ZIP no deben cambiar el hash del mismo anexo."""
    target = BytesIO()
    with ZipFile(BytesIO(content)) as archived, ZipFile(target, "w") as normalized:
        for name in archived.namelist():
            normalized.writestr(ZipInfo(name), archived.read(name), compress_type=ZIP_DEFLATED)
    return target.getvalue()


def _protected(rows):
    # Excluir incluso identificadores incrustados en títulos o nombres de archivos.
    values = set()
    for row in rows:
        for record in (row, *(row.get("evidence") or [])):
            for field in ("source_id", "chunk_id", "case_id", "document_id"):
                value = _text(record.get(field))
                if value and not value.isdecimal():
                    values.add(value.casefold())
        request = _text(row.get("request"))
        if request:
            values.add(request.casefold())
    return values


def _public(value, protected):
    if not isinstance(value, (int, str)):
        return ""
    text = _text(value)
    if not text or _PRIVATE.search(text):
        return ""
    folded = text.casefold()
    for token in protected:
        if token in folded and (
            len(token) >= 4 or re.search(r"(?<!\w)" + re.escape(token) + r"(?!\w)", folded)
        ):
            return ""
    return text


def _location(item, protected):
    sheet = _public(item.get("sheet_name"), protected)
    page = _public(item.get("page"), protected)
    if sheet:
        details = [f"Hoja {sheet}"]
        number = _text(item.get("excel_row_num") or item.get("row") or page)
        if number.isdecimal():
            details.append(f"fila {number}")
    elif page.isdecimal():
        details = [("Sección " if item.get("location_kind") == "section" else "Pág. ") + page]
    else:
        details = [page] if page else []
    lo, hi = _text(item.get("line_start")), _text(item.get("line_end"))
    if lo.isdecimal() and hi.isdecimal() and int(hi) >= int(lo):
        details.append(f"línea {lo}" if lo == hi else f"líneas {lo}–{hi}")
    return ", ".join(details) or "Sin paginación indicada"


def _points(rows, protected):
    points = []
    for row in rows:
        citations = []
        omitted = False
        for evidence in row.get("evidence") or []:
            quote = _public(evidence.get("quote"), protected)
            source = _public(evidence.get("title"), protected)
            if not source:
                source = _public(PureWindowsPath(_text(evidence.get("filename"))).name, protected)
            if not source or not quote:
                omitted = True
                continue
            citation = _Citation(source, _location(evidence, protected), quote)
            if citation not in citations:
                citations.append(citation)
        if not citations:
            continue
        number = _LABEL.fullmatch(_text(row.get("label")))
        label = f"Punto {number.group(1)}" if number else "Sin numeración"
        # Nunca trasladar una respuesta si ha desaparecido alguna de sus citas.
        answer = _public(row.get("answer"), protected) if not omitted else ""
        points.append(_Point(label, answer, tuple(citations)))
    if not points:
        raise DomainError("El anexo requiere al menos una cita con fuente identificable.")
    return points


# Reconocer una moneda explícita, sin convertir códigos, años o porcentajes en importes.
_AMOUNT = r"\d+(?:[.,]\d+|[ \u00a0]\d{3}(?!\d))*"
_SCALE = r"(?:\s+(?:mil(?:\s+millones)?|mill[oó]n(?:es)?|bill[oó]n(?:es)?)(?:\s+de)?)?"
_UNIT = r"(?:COP|USD|EUR|pesos(?: colombianos)?|euros|d[oó]lares)"
_MONEY = re.compile(
    rf"(?<!\w)(?:(?P<before>US\$|COL\$|COP\s*\$?|USD\s*\$?|EUR|[$€])\s*"
    rf"(?P<a>-?{_AMOUNT})(?P<x>{_SCALE})(?:\s*(?P<unit>{_UNIT}))?"
    rf"|(?P<b>-?{_AMOUNT})(?P<y>{_SCALE})\s*(?P<after>{_UNIT}))(?!\w|[.,]\d)",
    re.I,
)


def _literal_number(text):
    """Solo pasar a número una notación completa con precisión apta para Excel."""
    if len(re.sub(r"\D", "", text)) > 15:
        return None
    if re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?", text):
        text = text.replace(".", "")
    elif re.fullmatch(r"-?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?", text):
        text = text.replace(",", "")
    elif re.fullmatch(r"-?\d{1,3}(?: \d{3})+(?:[.,]\d{1,2})?", text):
        text = text.replace(" ", "")
    if re.fullmatch(r"-?\d+(?:[.,]\d{1,2})?", text):
        return Decimal(text.replace(",", "."))
    return None


def _amounts(citations):
    rows = []
    for ref, cite in enumerate(citations, 1):
        prior = 0
        for match in _MONEY.finditer(cite.quote):
            value = match["a"] or match["b"]
            unit = match["unit"] or match["after"] or match["before"].strip()
            context = cite.quote[prior : match.start()].strip(" ,;.")
            if len(context) > 100:
                context = "…" + context[-100:]
            number = _literal_number(value)
            if match["x"] or match["y"] or context.endswith(("-", "−", "(")):
                number = None
            rows.append([ref, context, match[0], unit, number, cite.source, cite.location])
            prior = match.end()
    if not rows:
        raise DomainError("El desglose financiero requiere citas con importes y moneda explícitos.")
    return rows


def _spreadsheets(kind, title, points, citations):
    refs = {cite: i for i, cite in enumerate(citations, 1)}
    links = {
        cite: ", ".join(dict.fromkeys(p.label for p in points if cite in p.citations))
        for cite in citations
    }
    sheets = {}
    if kind == "budget":
        sheets["Desglose"] = (
            title,
            "Una fila por mención. No sumar importes de conceptos o períodos que se superpongan.",
            (
                ("Cita", 10),
                ("Texto anterior al importe", 42),
                ("Expresión original", 29),
                ("Moneda o signo", 21),
                ("Importe sin escala", 24),
                ("Fuente", 36),
                ("Ubicación", 22),
            ),
            _amounts(citations),
        )
    else:
        sheets["Comparativo"] = (
            title,
            "Los números de cita remiten a los pasajes reproducidos en la hoja Evidencias.",
            (
                ("Punto", 14),
                ("Temas de los pasajes", 28),
                ("Contenido respaldado", 67),
                ("Fuentes", 40),
                ("Citas", 17),
            ),
            [
                [
                    p.label,
                    " · ".join(dict.fromkeys(c.topic for c in p.citations)),
                    p.answer or p.citations[0].quote,
                    " · ".join(dict.fromkeys(c.source for c in p.citations)),
                    ", ".join(str(refs[c]) for c in p.citations),
                ]
                for p in points
            ],
        )
    sheets["Evidencias"] = (
        "Pasajes de respaldo",
        "El campo numérico queda vacío cuando la expresión incluye una escala o requiere contexto."
        if kind == "budget"
        else "Los pasajes se agrupan por fuente, ubicación y texto.",
        (
            ("Cita", 10),
            ("Punto", 17),
            ("Tema", 22),
            ("Fuente", 38),
            ("Ubicación", 22),
            ("Pasaje citado", 80),
        ),
        [[i, links[c], c.topic, c.source, c.location, c.quote] for c, i in refs.items()],
    )
    return _workbook(sheets)


def _office_table(doc, headings, widths, records):
    table = doc.add_table(rows=0, cols=len(headings))
    table.autofit = False
    for column, width in zip(table.columns, widths, strict=True):
        column.width = Cm(width)
    for index, values in enumerate([headings, *records]):
        row = table.add_row()
        props = row._tr.get_or_add_trPr()
        if not index:
            props.append(OxmlElement("w:tblHeader"))
        if max(map(len, values)) < 750:
            props.append(OxmlElement("w:cantSplit"))
        for cell, value, width in zip(row.cells, values, widths, strict=True):
            cell.width = Cm(width)
            color = "103750" if not index else "EAF4F5" if index % 2 else "F4F7FA"
            shade = OxmlElement("w:shd")
            shade.set(qn("w:fill"), color)
            cell._tc.get_or_add_tcPr().append(shade)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(5)
            p.paragraph_format.keep_with_next = not index
            run = p.add_run(value)
            run.bold = not index
            run.font.size = Pt(10)
            run.font.color.rgb = RGBColor.from_string("FFFFFF" if not index else "16334A")


def _report(title, points, citations):
    doc = Document()
    doc.core_properties.title = title[:255]
    doc.core_properties.author = ""
    doc.core_properties.last_modified_by = ""
    doc.core_properties.comments = ""
    for node in list(doc.core_properties._element):
        if node.tag.endswith(("}created", "}modified")):
            doc.core_properties._element.remove(node)
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21.59), Cm(27.94)
    section.left_margin = section.right_margin = Cm(2)
    section.top_margin = section.bottom_margin = Cm(2.2)
    normal = doc.styles["Normal"].font
    normal.name, normal.size = "Calibri", Pt(11)
    normal.color.rgb = RGBColor.from_string("16334A")
    header = section.header.paragraphs[0].add_run("ANEXO DOCUMENTAL     /     INFORME COMPARATIVO")
    header.font.size, header.bold = Pt(9), True
    header.font.color.rgb = RGBColor.from_string("006C68")
    footer = section.footer.paragraphs[0]
    footer.add_run("Página ").font.size = Pt(9)
    page = OxmlElement("w:fldSimple")
    page.set(qn("w:instr"), "PAGE")
    footer._p.append(page)
    doc.add_heading(title, 0)
    doc.add_paragraph(
        "El cuadro reúne los puntos respaldados por los documentos citados. "
        "La última columna remite a los pasajes reproducidos a continuación."
    )
    refs = {cite: i for i, cite in enumerate(citations, 1)}
    summaries = [
        (p.label, p.answer or p.citations[0].quote, ", ".join(str(refs[c]) for c in p.citations))
        for p in points
    ]
    _office_table(doc, ("Punto", "Contenido respaldado", "Citas"), (2.7, 12.5, 2.3), summaries)
    doc.add_heading("Pasajes de respaldo", 1)
    details = [(str(i), f"{cite.source}\n{cite.location}", cite.quote) for cite, i in refs.items()]
    _office_table(doc, ("Cita", "Fuente y ubicación", "Pasaje citado"), (1.4, 5.1, 11), details)
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def generated_file(kind: str, title: str, rows: list[dict]) -> bytes:
    """Arma el informe o cuadro solo con las filas respaldadas y ya autorizadas."""
    if kind not in _TITLES:
        raise DomainError("No se reconoce el tipo de anexo solicitado.")
    protected = _protected(rows)
    name = _public(title, protected) or _TITLES[kind]
    points = _points(rows, protected)
    citations = list(dict.fromkeys(cite for p in points for cite in p.citations))
    if kind == "report":
        return _deterministic(_report(name, points, citations))
    return _deterministic(_spreadsheets(kind, name, points, citations))


def public_secop_file(rows: list[dict], listing: dict) -> bytes:
    """El anexo solo incorpora fichas incluidas. El libro de trabajo se conserva aparte."""
    ids = set()
    for row in rows:
        cid = _text(row.get("id_contrato"))
        if not re.fullmatch(r"CO1\.PCCNTR\.\d{1,14}", cid) or cid in ids:
            raise DomainError("El anexo necesita una ficha por ID oficial de contrato.")
        if (row.get("classification") or {}).get("decision", "include") != "include":
            raise DomainError("Solo pueden anexarse fichas incluidas en el inventario.")
        ids.add(cid)
    if not ids or listing.get("count") != len(ids):
        raise DomainError("El inventario para anexar está vacío o difiere del recuento.")
    try:
        start = date.fromisoformat(str(listing["start"])).isoformat()
        end = date.fromisoformat(str(listing["end"])).isoformat()
    except (KeyError, ValueError) as exc:
        raise DomainError("El inventario no tiene fechas de consulta válidas.") from exc
    scope = listing.get("scope")
    if scope not in ("Bloque C", "interadministrativa", "contractual"):
        scope = "Contratación publicada"
    when = _text(listing.get("queried_at"))
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?"
        r"(?:Z|[+-]\d\d:\d\d| \(America/Bogota\))?)?",
        when,
    ):
        when = ""
    # Usar una lista explícita. El detalle de decisiones, los registros excluidos y
    # la huella del conjunto interno nunca forman parte de la versión de entrega.
    meta = dict(
        nit=listing.get("nit"),
        start=start,
        end=end,
        scope=scope,
        queried_at=when,
        public_roles=listing.get("public_roles") is True,
        provisional=listing.get("provisional") is True,
        count=len(rows),
        pages=listing.get("pages") if type(listing.get("pages")) is int else 0,
        complete=listing.get("complete") is True,
    )
    try:
        return _deterministic(export_listing(rows, meta, public=True))
    except ValueError as exc:
        raise DomainError("Los datos del inventario de SECOP II no son válidos.") from exc
