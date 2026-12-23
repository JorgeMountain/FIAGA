"""Proyectar actos administrativos de P4. No modifica el archivo ni el corpus.

La cabecera permite localizar el acto, sin acreditar pagos, vigencia ni ejecución.
Solo se conserva un artículo de nombramiento al reconocer un cargo directivo.
El manifiesto privado registra las huellas y líneas del PDF para su cotejo.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date
from pathlib import Path

import pymupdf

from pqrs_claro.corpus_entities import fold_ascii

_FILENAME = re.compile(r"^(?:r[rdacv]|res(?:ol\w*)?)(?:\d|\b)|\b(?:resoluci[oó]n|r[rdacv])\b", re.I)
_REJECT = re.compile(
    r"\b(?:pqrs\w*|derechos? de peticion|peticiones|respuesta\w*|solicitudes?|"
    r"reclamaciones|quejas|proyectos? de resolucion|borrador\w*|historia clinica|"
    r"procesos? disciplinarios?|tutelas?|propuesta\w*|oficios?)\b"
)
_HEADER = re.compile(
    r"\bresolucion\s+(rectoral|de decanato)\s+"
    r"(?:n(?:o|ro|umero)?[º°.]?\s*)?(\d{1,5})\b"
    r"(?:\s+de\s+(\d{4}))?(?:\s+facultad de ingenieria)?\s+"
    r"(\d{1,2}) de ([a-z]+) de (\d{4})\b"
)
_MONTHS = (
    "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre"
).split()
_SUBJECTS = [
    (
        "Nombramiento",
        r"comisiona y se nombra un docente para desempenar un cargo "
        r"de libre nombramiento y remocion"
        r"|termina una vinculacion temporal y se hace un nombramiento"
        r"|hace un nombramiento en temporalidad",
    ),
    ("Comision administrativa", r"prorroga una comision administrativa"),
    ("Comision de servicios", r"(?:autoriza|concede) (?:una )?comision de servicios?"),
    (
        "Devolucion",
        r"(?:hace una|autoriza la) devolucion de "
        r"(?:recursos(?: no ejecutados)?|rendimientos financieros)",
    ),
    ("Reintegro", r"hace un reintegro de (?:recursos(?: no ejecutados)?|rendimientos financieros)"),
    ("Incremento", r"autoriza un incremento adicional"),
    ("Estampilla", r"asignan los recursos provenientes de la estampilla"),
    ("Medida ministerial", r"da cumplimiento a una medida adoptada por el ministerio de educacion"),
    ("Cancelacion", r"cancela la resolucion de decanato"),
]
_POSITION = re.compile(r"\bcargo de (vicedecan[oa]|decan[oa]|vicerrector[a]?|rector[a]?)\b")
_ARTICLE = re.compile(
    r"\barticulo (?:primer[oa]?|segund[oa]|tercer[oa]?|\d{1,2}[º°]?)\s*[:.-]\s*"
    r"nombrar (?:al senor|a la senora) [a-z]+(?: [a-z]+){1,5}, "
    r"identificad[ao] con cedula de ciudadania [\d.]+, "
    r"(?:profesor[a]? universitari[oa] de tiempo completo, adscrit[oa] al "
    r"departamento de [a-z ]{1,80} de la )?facultad de ingenieria, "
    r"para que desempene el cargo de [a-z]+ de la misma facultad, "
    r"(?:con la remuneracion que le corresponda, )?a partir de la fecha de posesion\."
)
_PERSONAL = re.compile(
    r"\b(?:cedula|identificad[oa]|telefono|correo|nit|firma|cuenta bancaria|c\.?c\.?)\b|\d{5,}|@|https?://"
)
_GENERATION = re.compile(r"\b(?:pqrs\w*|respuesta a|derecho de peticion|tutela|borrador)\b")


def plain(value):
    return fold_ascii(value).lower()


def key(value):
    return re.sub(r"[^a-z0-9]+", " ", plain(value)).strip()


def digest(payload):
    return hashlib.sha256(payload).hexdigest()


def candidates(audit, catalog):
    known = {row[0] for row in catalog.execute("SELECT sha256 FROM documents")}
    rows = audit.execute("""
        SELECT p.sha256,p.ruta_original,p.categoria,p.sensible,p.estado,p.aprobado,p.id
        FROM procedencias p
        WHERE p.prioridad=4 AND p.extension='pdf'
        AND p.estado IN ('copiado','duplicado') AND p.sha256 IS NOT NULL
    """)
    eligible, rejected = {}, set()
    for sha, path, category, sensitive, _, approved, source in rows:
        if not path or sha in known:
            continue
        if sensitive or category in {"pqrs", "oficios", "sensible"}:
            rejected.add(sha)
            continue
        if not approved or category not in {"otros", "normativa", "soporte", "contractual"}:
            continue
        label = key(Path(path).stem)
        if not _FILENAME.search(label):
            continue
        if _REJECT.search(key(path)):
            rejected.add(sha)
            continue
        eligible.setdefault(sha, source)
    for sha in sorted(eligible.keys() - rejected):
        if not re.fullmatch("[0-9a-f]{64}", sha):
            continue
        row = audit.execute(
            """SELECT ruta_destino,bytes FROM binarios WHERE sha256=?
        AND prioridad=4 AND presente=1 AND coincide_tamano=1 AND sensible=0
        AND extension='pdf'""",
            (sha,),
        ).fetchone()
        if row:
            yield sha, Path(row[0]), row[1], eligible[sha]


def _article(flat):
    start = re.search(r"\bresuelve\b", flat)
    if not start:
        return None
    matches = list(_ARTICLE.finditer(flat, start.end()))
    if len(matches) != 1:
        return None
    m = matches[0]
    position = _POSITION.search(m[0])
    if not position:
        return None
    return m, position[1].capitalize()


def project(first_page, since, until):
    lines, spans = [], []
    offset = 0
    for line_no, raw in enumerate(first_page.splitlines(), 1):
        line = " ".join(raw.split())
        if line:
            lines.append(line)
            spans.append((offset, offset + len(line), line_no))
            offset += len(line) + 1
    text = " ".join(lines)
    flat = plain(text)
    header = _HEADER.search(flat[:700])
    if len(flat) != len(text) or not header or _GENERATION.search(flat):
        return None
    if not any(begin == header.start() for begin, _, _ in spans):
        return None
    if (
        "facultad de ingenieria" not in flat
        or "resuelve" not in flat
        or (
            "universidad de antioquia" not in flat
            and "udea.edu.co" not in flat
            and "udea" not in flat
        )
    ):
        return None
    if header[3] and header[3] != header[6]:
        return None
    try:
        day = date(int(header[6]), _MONTHS.index(header[5]) + 1, int(header[4]))
    except ValueError:
        return None
    if not since <= day.year <= until:
        return None
    kind = "Resolución Rectoral" if header[1] == "rectoral" else "Resolución de Decanato"
    name = f"{kind} {header[2]} del {day.isoformat()}"
    topic = None
    for topic, formula in _SUBJECTS:
        match = re.compile(r" por (?:medio de )?la cual se (?:" + formula + r")\b").match(
            flat, header.end()
        )
        if match:
            break
    if not match:
        return None
    ranges = []

    def quote(start, end, part):
        numbers = [n for a, b, n in spans if a < end and b > start]
        ranges.append(dict(page=1, line_start=numbers[0], line_end=numbers[-1], part=part))
        return text[start:end]

    heading = quote(header.start(), header.end(), "header")
    body = quote(header.end() + 1, match.end(), "subject")
    output = ["[Extracto de la página 1. Encabezado y objeto parcial.]", heading, body + " […]"]
    scope = "locator"
    if topic == "Nombramiento" and (result := _article(flat)):
        article, position = result
        raw = quote(article.start(), article.end(), "appointment")
        redacted = re.sub(
            r", identificad[oa] con cédula de ciudadanía [\d.]+,", ", […],", raw, flags=re.I
        )
        if redacted == raw or _PERSONAL.search(plain(redacted)):
            return None
        output.extend(["", redacted, "[…]"])
        scope = "appointment"
        topic = position + " - Facultad de Ingeniería"
    return dict(
        title=name + " - " + topic,
        kind=kind,
        doc_date=day.isoformat(),
        year=day.year,
        topic=topic,
        scope=scope,
        pages=[1],
        ranges=ranges,
    ), "\n".join(output) + "\n"


def _open(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def build(audit, catalog, archive, dest, since, until):
    if since > until:
        raise ValueError("Intervalo invertido")
    manifest = dest.with_suffix(".jsonl")
    if manifest.exists() or dest.exists():
        raise FileExistsError("Use una carpeta nueva.")
    archive = archive.resolve()
    dest.mkdir(parents=True)
    stats = Counter()
    with (
        closing(_open(audit)) as inventory,
        closing(_open(catalog)) as master,
        manifest.open("x", encoding="utf-8") as log,
    ):
        for sha, path, size, source in candidates(inventory, master):
            stats["candidates"] += 1
            original = archive / "sin_prioridad" / sha[:2] / (sha + ".pdf")
            if (
                not original.resolve().is_relative_to(archive)
                or path.resolve() != original.resolve()
                or size > 32 * 1024 * 1024
            ):
                stats["outside_scope"] += 1
                continue
            try:
                raw = original.read_bytes()
                if len(raw) != size or digest(raw) != sha:
                    stats["changed"] += 1
                    continue
                with pymupdf.open(stream=raw, filetype="pdf") as pdf:
                    if pdf.needs_pass or not len(pdf):
                        stats["unreadable"] += 1
                        continue
                    candidate = project(pdf[0].get_text(), since, until)
            except (ValueError, OSError, RuntimeError):
                stats["unreadable"] += 1
                continue
            if not candidate:
                stats["not_selected"] += 1
                continue
            meta, text = candidate
            data = text.encode("utf-8")
            filename = f"{meta['title']} - {sha[:12]}.txt"
            with (dest / filename).open("xb") as f:
                f.write(data)
            stats[meta["scope"]] += 1
            record = dict(
                **meta,
                filename=filename,
                sha256=digest(data),
                original_sha256=sha,
                original_path=str(original),
                original_bytes=size,
                source_row=source,
            )
            print(json.dumps(record, ensure_ascii=False), file=log)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("audit", "catalog", "archive", "dest"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--since", type=int, required=True)
    parser.add_argument("--until", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(build(**vars(args))))
