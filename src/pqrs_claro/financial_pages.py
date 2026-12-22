"""Recupera solo pasajes financieros literales de los documentos apartados de P4.

El original permanece excluido. Cada campo procede de una sola línea. Un título
localiza el expediente, pero no acredita un pago. Word conserva la numeración
virtual del extractor y el OCR exige cotejo contra el PDF.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

from .corpus_text import extract_document_file
from .ingestion.conversion import converted_path
from .ingestion.financial import _flat, _private, _readonly, _rows
from .ingestion.integration import _transcript_hash
from .ingestion.ocr import iter_outcomes

# Lista positiva. No guardar una oración libre por el solo hecho de incluir «pago».
# Los grupos describen campos completos con su etiqueta, jamás posiciones relativas.
_PAYROLL = re.compile(
    r"\b(?:nomina\w*|remuneraci\w*|salari\w*|desprendible\w*|parafiscales|"
    r"prestaciones sociales|sueldo\w*|pension\w*|invalidez|historia clinica|"
    r"datos del empleado|datos del trabajador|incapacidad\w*|cesantias?|"
    r"prestamos? personales?|libranzas?|salud y pension|seguridad social|"
    r"planilla (?:integrada|de aportes)|autoliquidacion de aportes|cotizante\w*|"
    r"aportes? (?:a |de )?(?:salud|pension)|eps|afp)\b"
)
_SENSITIVE = re.compile(
    r"\b(?:cuentas?|cta|banco\w*|ahorros?|corriente|beneficiari\w*|tarjeta\w*|"
    r"titular|destinatari\w*|identificaci\w*|cc|c c|n i t|nit|nif|pasaporte|"
    r"cedula\w*|d n i|dni|numero de documento|documento de identidad|"
    r"domicilio|correo\w*|email|e mail|movil|cel\w*|telefono\w*|tel|fax|"
    r"contacto|direccion|calle|carrera|residencia|persona natural|historia laboral|"
    r"titular de|responsable de|firma del|representante legal|gastos personales)\b"
)
_DIGITAL = re.compile(
    r"[@﹫＠]|https?[:/]|www\.|\b[\w.]+\.(?:com|org|edu|co|gov)\b|"
    r"(?:\+57|\b0?3\d{2}[ -]?\d{3}[ -]?\d{4}\b)"
)
_ROLE_GUARD = re.compile(
    r"\b(?:se|el|la|es|que|debe|debera|realizo|contrata|por|objeto|"
    r"telefono|celular|correo|e mail|tel|cel|nit|documento|cuenta|banco|"
    r"dir|cc|cedula|identific\w*|representante|firma|nombre|contacto|"
    r"cantidad|pago|valor|fecha|domicilio|residente|domicili\w*|nacido|"
    r"apellidos?|tarjeta|expedida|expedido|matricula|estado civil|nacionalidad)\b"
)

_NUM = r"(?:n(?:[úu]mero|ro|um|o|[º°])?\.?\s*|#\s*)?"
_SEP = r"\s*[:#\-]?\s*"
_INSTRUMENT = r"(?:contrato|convenio|pedido|orden\s+de\s+(?:compra|servicio))"
_ID = (
    r"(?:[A-Z]{1,8}[-./])?\d{1,8}[-./](?:19|20)\d{2}"
    r"|(?:19|20)\d{2}[-./]\d{1,7}"
    r"|(?:45|80)\d{8}|21\d{6}(?:-\d{1,6})?|\d{3,6}"
)
_FINANCIAL = (
    r"(?:giro|factura(?:\s+electr[oó]nica)?|egreso|comprobante(?:\s+de\s+(?:pago|egreso))?"
    r"|CDP|CRP|orden\s+de\s+pago|registro\s+presupuestal)"
)
_CASH = (
    r"(?:\d{1,3}(?:\.\d{3})+(?:,\d{2})?|\d{1,3}(?:,\d{3})+(?:\.\d{2})?"
    r"|\d{1,6}(?:[.,]\d{2})?)"
)
_AMOUNT = (
    r"(?:valor(?:\s+(?:total|del\s+contrato|del\s+convenio|del\s+giro|a\s+girar"
    r"|a\s+pagar|pagado|aprobado|girado|ejecutado|neto|de\s+la\s+factura"
    r"|del\s+pago|de\s+la\s+transferencia|inicial|adicionado))?"
    r"|subtotal|total(?:\s+(?:pagado|girado|ejecutado|a\s+pagar|liquidaci[oó]n))?"
    r"|importe(?:\s+(?:total|pagado|girado))?|monto(?:\s+(?:total|pagado|girado))?)"
)
_DATE = r"(?:[0-3]?\d[/.-][01]?\d[/.-](?:19|20)\d{2}|(?:19|20)\d{2}-[01]\d-[0-3]\d)"
_SAFE_END = r"(?![\w/-]|\.\w|[,.]\s*\d|\s*[-./]?\s*\d)"
_SUBJECT = re.compile(
    r"\b(?:pago\w*|giro\w*|transferencia\w*|egresos?|factura\w*|proyecto\w*|"
    r"convenio\w*|contrat\w*|documento presupuestal|desembols\w*|"
    r"tesoreria|comprobante\w*|orden de compra|pedido\w*|ascon\w*|buppe\w*)\b"
)
_PATTERNS = {
    "official": r"CO1\.(?:PCCNTR|REQ)\.\d{4,14}" + _SAFE_END,
    "project": r"(?:(?:ASCON|BUPPE|ALF)[ -]?\d{1,6}[-_/]\d{1,6}"
    r"|(?:c[oó]digo\s+(?:del\s+)?)?proyecto\s*[:=]\s*[A-Z]{1,8}\s*-?\s*\d{1,4}"
    r"(?:[-_/]\d{1,4}){1,3})" + _SAFE_END,
    "contract": _INSTRUMENT + r"(?:\s+|\s*[:=]\s*)" + _NUM + _SEP + r"(?:" + _ID + ")" + _SAFE_END,
    "document": _FINANCIAL
    + r"(?:\s+|\s*[:=]\s*)"
    + _NUM
    + _SEP
    + r"(?:\d{2,6}|[A-Z]{1,6}[- ]?\d{2,6})"
    + _SAFE_END,
    "date": r"fecha\s+(?:del?\s+)?(?:pago|giro|egreso|transferencia|factura|"
    r"desembolso|suscripci[oó]n|firma|expedici[oó]n|liquidaci[oó]n|operaci[oó]n)"
    + _SEP
    + _DATE
    + _SAFE_END,
    "amount": _AMOUNT
    + r"\s*[:=]?\s*(?:(?:(?:COP|COL)\s*)?\$\s*:?\s*"
    + _CASH
    + r"|COP\s*:?\s*"
    + _CASH
    + r"|"
    + _CASH
    + r"\s+(?:COP|pesos))"
    + _SAFE_END,
    "amount_field": _AMOUNT + r"\s*(?::|=|\s{2,})\s*"
    r"(?:\d{1,3}(?:\.\d{3})+,\d{2}|\d{1,3}(?:,\d{3})+\.\d{2})" + _SAFE_END,
    "status": r"estado\s+(?:del?\s+(?:la\s+)?(?:pago|giro|transacci[oó]n|transferencia|"
    r"operaci[oó]n|desembolso|contrato))\s*[:=]\s*(?:no\s+|sin\s+)?(?:"
    r"exitos[oa]|rechazad[oa]|aprobad[oa]|efectuad[oa]|pendiente|anulad[oa]|"
    r"fallid[oa]|reversad[oa]|realizad[oa]|procesad[oa]|pagad[oa]|ejecutad[oa])\b",
    "entity": r"(?:Universidad\s+de\s+Antioquia|Facultad\s+de\s+Ingenier[ií]a)\b",
}
_FIELDS = {
    name: re.compile(r"(?<![\w@])" + expr, re.IGNORECASE) for name, expr in _PATTERNS.items()
}
_LABEL = re.compile(
    r"(?:(?:nombre\s+del?\s+(?:la\s+)?)?(?:contratista|entidad\s+contratante|"
    r"entidad\s+contratada|proveedor|entidad\s+contraparte|contraparte))"
    r"\s*[:=]\s*(?P<name>[a-záéíóúüñ][a-záéíóúüñ &.'’\-]{2,108})",
    re.I,
)
_TYPE = re.compile(
    r"(?:(?:solicitud|autorizaci[oó]n|anulaci[oó]n|reversi[oó]n|certificado)\s+de\s+)?"
    r"(?:liquidaci[oó]n\s+de\s+giro|giro\s+de\s+recursos|recibo\s+de\s+caja|"
    r"comprobante\s+(?:de\s+)?(?:pago|egreso|transferencia|giro)|"
    r"(?:orden|soporte|informe|relaci[oó]n|acta|certificaci[oó]n)\s+de\s+"
    r"(?:pagos?|giros?|egresos?|liquidaci[oó]n|desembolsos?)|"
    r"factura\s+electr[oó]nica(?:\s+de\s+venta)?|ejecuci[oó]n\s+(?:financiera|presupuestal)|"
    r"solicitud\s+de\s+(?:pagos?|giro|transferencia)|convenio\s+interadministrativo|"
    r"contrato\s+(?:interadministrativo|de\s+prestaci[oó]n\s+de\s+servicios))"
    r"(?:\s+(?:anulad[oa]|pendiente|rechazad[oa]|reversad[oa]))?",
    re.I,
)
_AMBIGUOUS = re.compile(
    r"\b(?:no|sin|rechazad\w*|pendiente\w*|anul\w*|denegad\w*|cancelad\w*|"
    r"fallid\w*|revers\w*|proyecci\w*|solicitud|simulaci\w*|borrador|"
    r"estimad\w*|proyectad\w*|programad\w*|ejemplo|modelo)\b"
)
_FORM_DATE = re.compile(
    r"(?:fecha(?:\s+del?\s+(?:registro|emisi[oó]n|movimiento|transacci[oó]n))?"
    r"|fecha\s+y\s+hora)\s*[:=]?\s*(?:"
    + _DATE
    + r"|\d{1,2}\s+de\s+(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|octubre|noviembre|diciembre)\s+de\s+(?:19|20)\d{2})",
    re.I,
)
_SEPARATE_VALUE = re.compile(
    r"(?:(?:COP|COL)\s*)?\$\s*(?:\d{1,3}(?:\.\d{3})+(?:,\d{2})?"
    r"|\d{1,3}(?:,\d{3})+(?:\.\d{2})?)",
    re.I,
)
_EXPLICIT_CONTEXT = re.compile(
    r"\b(?:liquidacion de giro|orden de pago|comprobante de (?:pago|egreso)|"
    r"transferencia (?:exitosa|realizada)|factura electronica|"
    r"solicitud de (?:giro|pago)|informe financiero|estado de la transaccion)\b"
)


def _fragment_allowed(value):
    norm = _flat(value)
    return not (
        _private(value, norm)
        or _PAYROLL.search(norm)
        or _SENSITIVE.search(norm)
        or _DIGITAL.search(value)
    )


def fields(line, *, financial, payroll):
    """Solo subcadenas originales. No se acercan cifras de otros renglones."""
    if not line or len(line) > 4096:
        return []
    norm = _flat(line)
    if _PAYROLL.search(norm):
        return []
    # Una orden o solicitud con número también puede tener cuantía. Separar No.
    # de la negación, conservando la prudencia en frases con un «no» explícito.
    uncertainty = _AMBIGUOUS.search(_flat(re.sub(r"\bNo\.\s*(?=\d)", "", line, flags=re.I)))
    blocked = not _fragment_allowed(line)
    found = []
    for name, pattern in _FIELDS.items():
        if name not in {"official", "project", "contract"}:
            if payroll or not financial:
                continue
            if blocked and name not in {"date", "status", "amount"}:
                continue
            if name in {"amount", "amount_field"} and uncertainty:
                continue
        for match in pattern.finditer(line):
            literal = match.group()
            # En filas con datos personales, solo claves de formato inequívoco.
            if (
                name == "contract"
                and blocked
                and not re.search(r"\d[-./]\d|(?:45|80)\d{8}\b", literal)
            ):
                continue
            if (
                blocked
                and name == "amount"
                and not re.search(
                    r"(?i)\b(?:girado|pagado|"
                    r"ejecutado|contrato|convenio|giro|transferencia)\b",
                    literal,
                )
            ):
                continue
            if _fragment_allowed(literal):
                found.append((match.start(), "amount" if name == "amount_field" else name, literal))
    if not payroll and financial:
        for cell in re.finditer(r"[^|;\t]+", line):
            text = cell.group().strip()
            if _FORM_DATE.fullmatch(text) and not blocked:
                found.append((cell.start(), "form_date", text))
            if _TYPE.fullmatch(text):
                found.append((cell.start(), "type", text))
            elif _fragment_allowed(text) and (label := _LABEL.fullmatch(text)):
                value = label["name"]
                if (
                    len(value.split()) >= 2
                    and not _ROLE_GUARD.search(_flat(value))
                    and _fragment_allowed(text)
                ):
                    found.append((cell.start(), "party", text))
    return [(k, value) for _, k, value in sorted(found)]


def extract_fragments(pages, *, word=False):
    counts = Counter()
    kept = []
    for page in pages:
        counts["pages"] += 1
        if page.method == "ocr":
            counts["ocr_pages"] += 1
        text = page.literal_text
        plain = _flat(text)
        payroll = bool(_PAYROLL.search(plain))
        financial = bool(_SUBJECT.search(plain))
        explicit = bool(_EXPLICIT_CONTEXT.search(plain))
        if payroll:
            counts["payroll_pages"] += 1
        if not financial and "co1 " not in plain:
            continue
        lines = []
        for n, line in enumerate(text.splitlines(), 1):
            if explicit and not payroll and _SEPARATE_VALUE.fullmatch(line.strip()):
                if _fragment_allowed(line.strip()):
                    lines.append((n, "unassigned_value", line.strip()))
            for kind, literal in fields(line, financial=financial, payroll=payroll):
                if literal not in line or not _fragment_allowed(literal):
                    raise ValueError("Campo no literal o con señales restringidas")
                lines.append((n, kind, literal))
        if not any(k not in {"entity", "form_date", "unassigned_value"} for _, k, _ in lines):
            continue
        counts["kept_pages"] += 1
        heading = f"Página original {page.page_no}"
        if word:
            heading += " (segmento virtual de Word)"
        elif page.method == "ocr":
            heading += " (OCR pendiente de cotejo)"
        kept.append(heading)
        for n, kind, value in lines:
            counts[kind] += 1
            counts["fragments"] += 1
            flag = " (importe sin concepto verificable)" if kind == "unassigned_value" else ""
            kept.append(f"Línea {n}{flag} | {value}")
        kept.append("")
    counts["locator_only"] = int(
        bool(kept)
        and not any(
            counts[k]
            for k in (
                "party",
                "date",
                "amount",
                "status",
                "official",
                "project",
                "contract",
                "document",
            )
        )
    )
    counts["has_reference"] = int(any(counts[k] for k in ("official", "project", "contract")))
    return "\n".join(kept), dict(counts)


def _digest(path):
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _recover_pages(folder, row, tags, transcripts):
    did, sha, ext, _, _, _, base, relative = row
    path = (Path(base) / relative).resolve(strict=True)
    if not path.is_relative_to(Path(base).resolve()) or _digest(path) != sha:
        raise ValueError("Origen fuera del espejo o con huella modificada")
    if (did, "ocr") in tags:
        outcome = transcripts[did]
        if outcome.sha256 != sha or tags[did, "ocr"] != (sha, _transcript_hash(outcome)):
            raise ValueError("La transcripción no corresponde al original")
    else:
        if ext == ".doc":
            path = converted_path(folder / "conversion", sha, ext)
            if path is None or tags.get((did, "conversion")) != (sha, _digest(path)):
                raise ValueError("No se encontró una conversión íntegra")
            sha = _digest(path)
            ext = path.suffix.lower()
        outcome = extract_document_file(doc_id=did, sha256=sha, ext=ext, file_path=path)
    if outcome.status not in {"ready", "partial"} or not outcome.pages:
        raise ValueError("Lectura de origen inesperada")
    return outcome.pages


def recover(folder, output):
    folder = folder.resolve(strict=True)
    if output.exists() or output.resolve().is_relative_to(folder):
        raise ValueError("Se requiere una carpeta de salida nueva fuera del origen")
    with closing(_readonly(folder / "corpus/corpus_master.sqlite")) as m:
        docs = [r for r in _rows(m) if r[5] == "excluded_pii" and r[2] in {".pdf", ".docx", ".doc"}]
        tags = {
            (did, kind): (sha, derived)
            for did, kind, sha, derived in m.execute(
                "SELECT doc_id,kind,source_sha,derived_sha FROM wave2_derivatives"
            )
        }
    if not docs or len({r[1] for r in docs}) != len(docs):
        raise ValueError("Faltan fuentes o hay duplicados")
    transcripts = {row.doc_id: row for row in iter_outcomes(folder / "ocr")}
    manifest = []
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "pages"
        stage.mkdir()
        for i, row in enumerate(docs, 1):
            did, sha, ext = row[:3]
            pages = _recover_pages(folder, row, tags, transcripts)
            body, stats = extract_fragments(pages, word=ext != ".pdf")
            name = digest = ""
            if body:
                name = f"FIAGA-Soporte-{sha[:16]}.txt"
                data = (
                    f"SHA-256 original {sha}\n"
                    "Extractos independientes para cotejo. Verificar con el original.\n\n" + body
                ).encode()
                with (stage / name).open("xb") as f:
                    f.write(data)
                digest = hashlib.sha256(data).hexdigest()
                if _digest(stage / name) != digest:
                    raise ValueError("Huella de extracto inválida")
            manifest.append(
                dict(source_id=did, source_sha=sha, filename=name, sha256=digest, stats=stats)
            )
            if i % 100 == 0:
                print(f"Contrastados {i} de {len(docs)}", flush=True)
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        stage.rename(output)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    manifest = recover(args.folder, args.output)
    totals = Counter()
    for entry in manifest:
        totals.update(entry["stats"])
    print(
        json.dumps(
            dict(
                checked=len(manifest),
                kept=sum(bool(e["filename"]) for e in manifest),
                totals=totals,
            )
        )
    )
