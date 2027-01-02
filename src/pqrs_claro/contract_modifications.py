"""Lectura de filas de modificaciones contractuales en rangos JSON citados."""

from __future__ import annotations

import json
import re
from datetime import date, datetime

from .retrieval_local import _CUTOFF, _EXTENSION, _labelled_date, _secop_ids
from .source_scope import _plain_lexical_text as plain


def _unique(items):
    if len(dict(items)) != len(items):
        raise ValueError("Campos de modificación duplicados.")
    return dict(items)


def _records(passage):
    # En los rangos de líneas puede faltar la llave exterior. No completar
    # campos desde filas contiguas ni combinar citas de distintos pasajes.
    for body in re.split(r"[{}]", passage):
        if '"identificador_modificacion"' not in body:
            continue
        try:
            row = json.loads("{" + body.strip(" \r\n\t,") + "}", object_pairs_hook=_unique)
        except ValueError:
            continue
        if all(isinstance(v, (str, int)) or v is None for v in row.values()):
            yield row


def _by_id(code, documents):
    records = {}
    for cid, passages in documents.items():
        for quote in passages:
            for row in _records(quote):
                if row.get("id_contrato") != code:
                    continue
                key = row.get("identificador_modificacion")
                if not re.fullmatch(r"CO1\.CTRMOD\.\d{5,12}", str(key)):
                    continue
                if key in records and records[key][0] != row:
                    return {}
                records[key] = row, cid
    return records


def _overlap(records, disputed, restricted):
    """Separar dos actos con el mismo plazo sin inferir que uno duplica al otro."""
    matches = {}
    for key, (row, cid) in records.items():
        purpose = row.get("proposito_modificacion")
        end = row.get("fecha_fin_contrato")
        days = re.fullmatch(r"([1-9]\d{0,4})(?:\.0+)?", str(row.get("dias_extendidos")))
        if (cid not in disputed or row.get("estado_modificacion") != "Publicado"
                or not days or not isinstance(purpose, str) or not isinstance(end, str)
                or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?", end)
                or len(purpose) > 400 or restricted.search(plain(purpose))
                or any(c in purpose for c in '«»"\r\n') or _secop_ids(purpose)
                or re.search(r"\b(?:no (?!\d)|sin |cancel\w* |anul\w* )", plain(purpose))):
            continue
        try:
            datetime.fromisoformat(end)
        except ValueError:
            continue
        extension = bool(_EXTENSION.search(plain(purpose)))
        closing = bool(re.search(r"\b(?:terminacion|se termina)\b", plain(purpose)))
        if extension != closing:
            matches.setdefault((days[1], end), []).append((extension, key, cid, purpose))
    pairs = [(d, end, rows) for (d, end), rows in matches.items()
             if len(rows) == 2 and rows[0][0] != rows[1][0]]
    if len(pairs) != 1:
        return None
    days, end, rows = pairs[0]
    return dict(
        text=" ".join(f"En {key} se lee «{purpose.rstrip('.')}»." for _, key, _, purpose in rows)
             + f" Ambos registros indican {days} días y el mismo fin de contrato ({end}). "
               "Queda pendiente cotejar la fecha y determinar si la terminación repite el "
               "plazo de la prórroga. No se suman ambos registros.",
        cited_chunk_ids=list(dict.fromkeys(row[2] for row in rows)),
    )


def extension_paragraphs(code, receipt, documents, disputed, restricted, *, overlap_only=False):
    """Sumar solo días de prórrogas publicadas distintas, sin zanjar fechas en conflicto."""
    records = _by_id(code, documents)
    overlap = _overlap(records, disputed, restricted)
    if overlap_only:
        if not overlap:
            return None
        return [dict(overlap, text=f"Para {code}, los registros publicados indican lo siguiente. "
                    + overlap["text"])]
    receipt_id, fields = receipt
    try:
        finish = date.fromisoformat(fields.get("Fecha de terminación", ""))
    except ValueError:
        return None

    extensions, conflicts, other = [], [], []
    for key, (row, cid) in sorted(records.items()):
        purpose = row.get("proposito_modificacion")
        state = row.get("estado_modificacion")
        days = re.fullmatch(r"(\d{1,5})(?:\.0+)?", str(row.get("dias_extendidos")))
        if not isinstance(purpose, str) or not days or state not in {"Publicado", "Cancelado"}:
            continue
        count = int(days[1])
        if state == "Cancelado" or not count or not _EXTENSION.search(plain(purpose)):
            other.append((key, cid, state, count))
            continue
        if (_secop_ids(purpose) - {code}
                or re.search(r"\b(?:no (?!\d)|sin |cancel\w* |anul\w* )", plain(purpose))):
            continue
        extensions.append((key, cid, count))
        if cid not in disputed:
            continue
        deadline = _labelled_date(_CUTOFF, plain(purpose))
        field = row.get("fecha_fin_contrato")
        if not deadline or not isinstance(field, str):
            continue
        try:
            reported = datetime.fromisoformat(field).date()
        except ValueError:
            continue
        # Los campos UTC y la fecha local pueden diferir un día.
        if abs((reported - date.fromisoformat(deadline)).days) <= 1:
            continue
        if (len(purpose) > 400 or restricted.search(plain(purpose))
                or any(char in purpose for char in '«»"\r\n')):
            return None
        conflicts.append(dict(
            text=f"En {key}, el propósito indica «{purpose.rstrip('.')}». En el mismo registro, "
                 f"el campo de fin del contrato indica {field}. Queda pendiente cotejar "
                 "ambas fechas antes de confirmar el plazo de esa prórroga.",
            cited_chunk_ids=[cid],
        ))
    if overlap:
        conflicts.append(overlap)
    if not conflicts:
        return None
    details = ", ".join(f"{key} ({n} días)" for key, _, n in extensions)
    paragraphs = [dict(
        text=f"Para {code}, los registros citados incluyen {len(extensions)} prórrogas "
             f"publicadas que suman {sum(row[2] for row in extensions)} días de extensión. "
             f"El desglose por modificación es {details}.",
        cited_chunk_ids=list(dict.fromkeys(row[1] for row in extensions)),
    ), dict(
        text=f"En SECOP II, la fecha de terminación registrada para {code} es {finish}.",
        cited_chunk_ids=[receipt_id],
    )]
    if other:
        detail = ", ".join(f"{key} ({state}, {n} días)" for key, _, state, n in other)
        paragraphs.append(dict(
            text=f"Otros registros citados que no se sumaron como prórrogas publicadas "
                 f"son {detail}.",
            cited_chunk_ids=list(dict.fromkeys(row[1] for row in other)),
        ))
    return paragraphs + conflicts
