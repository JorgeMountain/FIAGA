"""Párrafos de revisión a partir de datos comprobados de una constancia SECOP II."""

import re
from decimal import Decimal

from .source_scope import _plain_lexical_text


def pesos(raw):
    if raw is None:
        return "valor por verificar"
    number = Decimal(raw)
    text = f"{number:,.2f}" if number != number.to_integral_value() else f"{number:,.0f}"
    return "$" + text.translate(str.maketrans(",.", ".,")) + " COP"


def _date_label(iso):
    months = (
        "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre"
    ).split()
    year, month, day = map(int, iso.split("-"))
    return f"{day} de {months[month - 1]} de {year}"


def _inventory(text, meta, *, with_matrix=False):
    review = meta.get("classification")
    if not meta["count"]:
        if not review:
            return []
        return [
            f"En el inventario preliminar de SECOP II se revisaron {meta['scanned']} fichas. "
            f"Quedan {review['pending']} pendientes y {review['excluded']} fuera del alcance. "
            "No hay inclusiones acreditadas para consolidar un importe. "
            "Falta el cotejo institucional."
        ]
    start, end = meta["start"], meta["end"]
    label = "En las páginas recuperadas de SECOP II" if not meta["complete"] else "En SECOP II"
    signed_count = meta["count"] - meta["prior_count"]
    scope = (
        "correspondientes al Bloque C"
        if meta["scope"] == "Bloque C"
        else f"con clasificación {meta['scope']}"
    )
    intro = (
        f"{label} se identificaron preliminarmente {meta['count']} registros de la "
        f"Universidad de Antioquia {scope} para el periodo comprendido entre "
        f"el {_date_label(start)} y el {_date_label(end)}."
    )
    if meta["scope"] == "Bloque C" and review and review.get("forms"):
        intro += (
            " El listado abarca también las modalidades de convenio y colaboración "
            "previstas en ese bloque."
        )
    if meta.get("provisional"):
        intro += (
            " Se tomó la fecha del escrito como corte provisional hasta confirmar la radicación."
        )
    if meta["prior_count"]:
        earlier = (
            "con firma anterior"
            if meta.get("prior_all_signed")
            else ("con firma anterior o sin fecha de firma")
        )
        intro += (
            f" De ellos, {signed_count} se firmaron en el periodo. Se incluyeron otros "
            f"{meta['prior_count']} {earlier} porque sus fechas de inicio y fin se cruzan "
            "con el periodo solicitado. Este cruce requiere confirmar la ejecución efectiva."
        )
    is_table = bool(re.search(r"\b(?:listado|tabla|columnas|relacion detallada|excel)\b", text))
    paragraphs = [intro.strip()]
    if not is_table or re.search(r"\b(?:total de convenios|por ano|por vigencia)\b", text):
        parts = [
            f"{r['year']} ({r['count']} registros, {pesos(r['value'])})"
            for r in meta["years"]
            if r["count"]
        ]
        if parts:
            subtotal = ""
            if meta["prior_count"] and meta.get("signed_value") is not None:
                subtotal = (
                    f"Las {signed_count} firmas del periodo suman {pesos(meta['signed_value'])}. "
                )
            amounts = subtotal + "El desglose por año de firma es " + ", ".join(parts) + "."
            if meta["prior_count"] and meta.get("prior_value") is not None:
                amounts += (
                    f" Los otros {meta['prior_count']} registros suman "
                    f"{pesos(meta['prior_value'])}."
                )
            paragraphs.append(amounts)
        if meta.get("value") is not None:
            paragraphs.append(
                f"El valor contractual publicado para los {meta['count']} registros suma "
                f"{pesos(meta['value'])}. Esta suma incluye cada contrato una sola vez. "
                "Los valores corresponden a la publicación al momento de la consulta."
            )
            if not with_matrix:
                paragraphs[-1] += (
                    " Para determinar los aportes efectivamente girados por la Universidad "
                    "se requieren los comprobantes de tesorería."
                )
        else:
            paragraphs.append("Faltan valores contractuales para consolidar una suma verificable.")
    if meta.get("xlsx"):
        paragraphs.append(
            "El inventario consultado contiene el detalle por contrato y el resumen "
            "por año de firma y contraparte."
        )
        if is_table:
            paragraphs.append(
                "La tabla recoge el identificador, el proceso de compra, la contraparte, "
                "el objeto, las fechas, el estado y los valores publicados cuando constan "
                "en la ficha. Los pagos reportados en SECOP II requieren cotejo con "
                "tesorería para determinar los giros de la Universidad."
            )
            if meta.get("public_roles"):
                counts = meta["role_counts"]
                buyer = "de la entidad compradora"
                if meta["as_provider"] == meta["count"]:
                    buyer = "de la contraparte compradora"
                paragraphs.append(
                    f"El inventario incluye el nombre del supervisor {buyer} en "
                    f"{counts['nombre_supervisor']} fichas, el del ordenador del gasto "
                    f"de esa entidad en {counts['nombre_ordenador_del_gasto']} "
                    f"y el del representante legal publicado en "
                    f"{counts['nombre_representante_legal']}. Para identificar a quienes "
                    "firmaron por cada parte se requiere revisar los documentos suscritos."
                )
            if re.search(r"\b(?:garantias|firmantes?|supervisores?|aportes?)\b", text):
                paragraphs.append(
                    "Falta verificar en las minutas, actas e informes los números internos "
                    "de ambas partes, firmantes y cargos, garantías, actas de inicio, plazos, "
                    "aportes en dinero y especie, gastos de administración, supervisores faltantes "
                    "y ejecución financiera al corte."
                )
    if review:
        paragraphs.append(
            f"De las {meta['scanned']} fichas consultadas se dejaron fuera del recuento "
            f"{review['excluded']} por su objeto o modalidad y {review['pending']} por "
            "requerir verificación adicional."
        )
    elif meta["scanned"] > meta["count"]:
        paragraphs.append(
            f"Se dejaron fuera del recuento {meta['scanned'] - meta['count']} fichas adicionales "
            "para comprobar si también corresponden al alcance solicitado."
        )
    if with_matrix and meta["complete"]:
        return paragraphs
    paragraphs.append(
        "La respuesta es parcial. Falta contrastar el inventario con el registro "
        "institucional"
        + (" y finalizar la paginación de SECOP II" if not meta["complete"] else "")
        + "."
    )
    return paragraphs


def _single(text, query, quote):
    if not re.fullmatch(r"CO1\.PCCNTR\.\d{5,12}", query):
        return []
    lines = dict(line.split(": ", 1) for line in quote.splitlines() if ": " in line)
    if lines.get("ID del contrato SECOP II") != query:
        return []
    facts = []
    for pattern, label, display in (
        (r"\bestado\b", "Estado del contrato", "estado"),
        (r"\b(?:valor|monto|cuantia)\b", "Valor del contrato", "valor publicado"),
        (r"\b(?:suscripcion|firma)\b", "Fecha de firma", "fecha de firma"),
        (r"\b(?:inicio)\b", "Fecha de inicio", "fecha de inicio"),
        (r"\b(?:fin|terminacion)\b", "Fecha de terminación", "fecha de terminación"),
        (r"\bproceso\b", "Proceso de compra", "proceso de compra"),
    ):
        value = lines.get(label, "").strip()
        if (
            re.search(pattern, text)
            and value
            and not value.lower().startswith("no registr")
            and value.lower() not in ("no reportado", "no reportada")
        ):
            facts.append(f"{display} «{value}»")
    if not facts:
        return []
    return [
        f"Para el contrato {query}, SECOP II registra "
        + ", ".join(facts)
        + ". Los demás datos solicitados quedan pendientes de verificación."
    ]


def partial_answer(request, finding, *, with_matrix=False):
    """No utiliza los candidatos, ni da por resueltos los requisitos aún abiertos."""
    if finding.get("status") == "error" or not finding.get("secop_pending"):
        return None
    text = _plain_lexical_text(
        " ".join(str(request.get(k) or "") for k in ("title", "description"))
    )
    paragraphs = []
    for entry in finding.get("secop_lookups", []):
        if entry.get("status") != "verified" or not entry.get("source_id"):
            continue
        source = next(
            (
                s
                for s in finding.get("supports", [])
                if s.get("source_id") == entry["source_id"]
                and s.get("chunk_id")
                and not s.get("needs_review")
            ),
            None,
        )
        if not source:
            continue
        meta = entry.get("listing")
        quote = source.get("quote", "")
        if meta:
            from .secop_listing import inventory_scope_gap, summary_text

            if inventory_scope_gap(request, meta) or summary_text(meta).split() != quote.split():
                continue
            lines = _inventory(text, meta, with_matrix=with_matrix)
        else:
            lines = _single(text, entry.get("query", ""), quote)
        paragraphs.extend({"text": line, "cited_chunk_ids": [source["chunk_id"]]} for line in lines)
    if not paragraphs:
        return None
    return {
        "paragraphs": paragraphs,
        "pending": list(finding.get("missing", [])),
        "status": "needs_evidence",
    }
