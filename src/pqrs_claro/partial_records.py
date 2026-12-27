"""Extractos contractuales de las líneas ya seleccionadas para un inciso."""

from __future__ import annotations

import re

from .corpus_entities import detect_role_in_dossier
from .retrieval_local import _DATE, _identifiers, _roles, _secop_ids
from .source_scope import _plain_lexical_text as plain
from .source_scope import tokenize
from .source_validity import parse_date_text

_DATE_LINE = re.compile(r"fecha\s*:\s*(" + _DATE + ")")
_AMOUNT = re.compile(r"\$\d{1,3}(?:\.\d{3})*(?:,\d{2})? COP")
_ACT_ID = re.compile(r"(?:contrato|convenio)\s*(?:n[oº°.]*\s*)?:?\s*(CO1\.PCCNTR\.\d{5,12})", re.I)


def record_excerpt(query, source, passage, *, supported, restricted):
    """El archivo orienta la búsqueda. Solo el rango citado aporta texto o identificadores."""
    family = source.get("doc_family") or (source.get("retrieval_metadata") or {}).get("doc_family")
    if family not in {"act", "contract_record"} or source.get("role") != "historical_evidence":
        return None
    title = source.get("title") or source.get("filename") or ""
    requested = _identifiers(query)
    catalog = _identifiers(title + " " + (source.get("filename") or ""))
    project = requested.get("project_code", set())
    ids = requested.get("secop_id", set())
    if len(project) > 1 or len(ids) > 1 or not (ids or project):
        return None
    if project and project != catalog.get("project_code"):
        return None
    if ids and catalog.get("secop_id") and ids != catalog["secop_id"]:
        return None
    # Una fecha de encabezado o radicación no prueba la firma ni los efectos.
    lines = [" ".join(line.split()) for line in passage.splitlines() if line.strip()]
    if supported and family == "act" and source["page"] == 1 and len(lines) >= 3:
        date = _DATE_LINE.fullmatch(plain(lines[-3]))
        code = _ACT_ID.fullmatch(lines[-1])
        role = detect_role_in_dossier("", lines[-2])
        if (date and parse_date_text(date[1]) and code
                and plain(lines[-2]).startswith("acta ") and len(lines[-2]) <= 70
                and not restricted.search(plain(lines[-2]))
                and role in _roles(plain(query))
                and set(tokenize(lines[-2])) <= set(tokenize(query))
                and _secop_ids(source["quote"]) == {code[1].upper()}
                and {code[1].upper()} == (ids or catalog.get("secop_id"))):
            return (
                f"En el encabezado se lee «{' '.join(lines[-3:])}». "
                "La fecha del encabezado no confirma por sí sola la fecha de firma "
                "ni la de inicio efectivo."
            )
    if not project or ids or not source.get("provenance_receipt") or catalog.get("secop_id"):
        return None
    # Una mención aislada a un proyecto no vincula una adición a un contrato.
    # Para describir lo indicado por el documento exigimos el código en el texto,
    # el papel del documento y el inciso completo, sin inferir fechas de otro acto.
    text = " ".join(passage.split())
    number = next(iter(project)).partition("-")[2]
    label = "proyecto " + number
    if (len(text) > 600 or not text.endswith(".") or not text[0].isdigit()
            or re.findall(r"\bproyecto\s+(\d+-\d+)\b", plain(text)) != [number]
            or _secop_ids(source["quote"])
            or restricted.search(plain(text).replace(label, "proyecto"))
            or detect_role_in_dossier("", title) != "prorroga"
            or detect_role_in_dossier("", text) != "prorroga"
            or not any(t.startswith("prorrog") for t in tokenize(query))):
        return None
    return (f"El documento indica «{text[:-1]}». "
            "Queda pendiente verificar los demás aspectos de la solicitud.")


def receipt_identity(source, log):
    """Identificador literal y único de la ficha que coincide con la consulta verificada."""
    code = log.get("query") or ""
    if (log.get("status") != "verified" or log.get("listing") or log.get("incomplete")
            or log.get("source_id") != source["source_id"]
            or log.get("version", source.get("version")) != source.get("version")
            or not re.fullmatch(r"CO1\.PCCNTR\.\d{5,12}", code)
            or source.get("category") != "case_evidence" or source.get("role") != "fact"
            or not (source.get("origin") or "").startswith("SECOP II (datos.gov.co)")
            or _secop_ids(source["quote"]) != {code}):
        return None
    lines = source["quote"].splitlines()
    identifier = f"ID del contrato SECOP II: {code}"
    if (lines.count(identifier) != 1
            or sum(line.startswith("ID del contrato SECOP II:") for line in lines) != 1):
        return None
    return identifier


def receipt_fields(source, passages, log):
    """Los campos y el identificador deben proceder de la misma ficha y estar citados."""
    identifier = receipt_identity(source, log)
    if not identifier:
        return None
    cited = {line for passage in passages for line in passage.splitlines()}
    if identifier not in cited:
        return None
    lines = source["quote"].splitlines()
    fields = {}
    for label in ("Estado del contrato", "Valor del contrato", "Fecha de terminación",
                  "Objeto del contrato"):
        prefix = label + ":"
        matches = [line for line in lines if line.startswith(prefix)]
        if len(matches) != 1 or matches[0] not in cited:
            continue
        field = matches[0]
        if label == "Objeto del contrato":
            # El objeto cierra la constancia. No unir dos citas ni cortar una condición.
            field = "\n".join(lines[lines.index(field):])
            if not any(field in p.replace("\r\n", "\n") for p in passages):
                continue
        fields[label] = " ".join(field.removeprefix(prefix).split())
    return fields


def receipt_excerpt(query, source, passages, log, *, restricted):
    """Un único ID oficial citado y solo campos íntegros de la constancia verificada."""
    code = log.get("query") or ""
    fields = receipt_fields(source, passages, log)
    if _secop_ids(query) != {code} or not fields:
        return None
    words = set(tokenize(query))
    details = []
    for terms, label in (
        ({"estado"}, "Estado del contrato"),
        ({"valor", "monto", "cuantia"}, "Valor del contrato"),
        ({"objeto"}, "Objeto del contrato"),
    ):
        value = fields.get(label)
        if not words.intersection(terms):
            continue
        if not value or len(value) > 600 or plain(value).startswith(("no registr", "no report")):
            continue
        if label == "Valor del contrato":
            if not _AMOUNT.fullmatch(value):
                continue
        elif restricted.search(plain(value)) or any(c in value for c in "«»"):
            continue
        details.append(f"«{label}: {value}»")
    if not details:
        return None
    return (f"Para {code}, la consulta de SECOP II registra " + ", ".join(details)
            + ". Queda pendiente verificar los demás datos solicitados.")
