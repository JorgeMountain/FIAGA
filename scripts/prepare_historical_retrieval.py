"""Extrae siete consultas de cuatro casos históricos revisados, solo para desarrollo.

La huella inmoviliza el inventario privado y sus límites de anonimización. Una
nueva exportación requiere revisión humana antes de seleccionar otros pasajes.
F es el hilo original, I el texto de adjuntos históricos. Los aciertos se definen
con páginas del corpus y nunca con resultados de búsqueda o respuestas de FIAGA.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections import defaultdict
from contextlib import closing
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

PRIVATE = Path("output/qa/rag-vectorial")
INVENTORY_SHA = "ffd20496c03769184b734508e79286a4491dda2399d2077bd388a4af043d456a"
# Ordinal de caso en Contenido; numeral local, inicio y fin en el mensaje citado,
# estatuto y artículo contrastados en la contestación y el original normativo.
SLICES = {
    2: [(1, 62654, 62861, "AS083", 25)],
    3: [(1, 54157, 54446, "AS083", 25)],
    4: [
        (18, 172072, 172286, "AS083", 16),
        (19, 172346, 172489, "AS083", 31),
        (20, 172548, 172787, "AS083", 56),
        (33, 176268, 176380, "AS001", 56),
    ],
    5: [(4, 11564, 11940, "AS001", 50)],
}
# Motivos de exclusión revisados por ordinal, sin radicados ni identificadores del correo.
EXCLUSIONS = {
    "prorroga_sin_solicitud": [6, 7, 8, 9],
    "archivo_por_duplicidad": [10],
    "remision_sin_pregunta_completa": [12, 18],
    "sin_referencia_independiente_verificable": [1, 11, 13, 14, 15, 16, 17, 19, 20, 21],
}
PLAN = "El artículo 25 establece que el plan de trabajo"
REPLIES = {
    2: (PLAN,),
    3: (PLAN,),
    4: (
        "artículos 16, 31 y 56 del Estatuto Profesoral (Acuerdo Superior 083 de 1996)",
        "artículo 56 del Estatuto General",
    ),
    # La contestación alude a las competencias y al Estatuto General en conjunto.
    # El art. 50 b es la localización manual de esa función, no una cita del oficio.
    5: ("En efecto, conforme al Acuerdo Superior 1 de 1994 (Estatuto General)",),
}
DOCUMENTS = {
    "AS083": ["doc_07a9999bb8aac905eb54a819"],
    "AS001": [
        "doc_4ef0bee996ab512845aca1b3",
        "doc_2ed550578346271581c15b71",
        "doc_4efc3b84023db5a955763873",
        "doc_67cf9d84615d4141ce553bbb",
        "doc_6d832fd6925534e7084900f6",
    ],
}
PASSAGES = {
    ("AS083", 16): "Las actividades de los profesores en los campos de la investigación",
    ("AS083", 25): "El plan de trabajo deberá estar enmarcado en los planes y programas",
    ("AS083", 31): "Serán deberes de los profesores",
    ("AS083", 56): "Asumir las funciones de tutor o asesor de estudiantes de pregrado",
    ("AS001", 56): "administración de la Facultad, y actuar como Secretario de la misma",
    ("AS001", 50): "Conservar en condiciones adecuadas y custodiar debidamente los archivos",
}


def _flat(text):
    return " ".join(text.split())


def _inventory(path):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != INVENTORY_SHA:
        raise ValueError("Inventario sin revisar. No se aplicarán los recortes de otra versión.")
    tables = {}
    with ZipFile(BytesIO(raw)) as book:
        strings = []
        if "xl/sharedStrings.xml" in book.namelist():
            strings = [
                "".join(t.text or "" for t in item.findall(".//{*}t"))
                for item in ET.fromstring(book.read("xl/sharedStrings.xml"))
            ]
        tabs = ET.fromstring(book.read("xl/workbook.xml")).findall(".//{*}sheet")
        for index, tab in enumerate(tabs, 1):
            name = tab.get("name")
            if name not in ("Contenido", "Correos", "Documentos"):
                continue
            xml = ET.fromstring(book.read(f"xl/worksheets/sheet{index}.xml"))
            tables[name] = []
            for row in xml.findall(".//{*}row")[3:]:
                fields = {}
                for cell in row.findall("{*}c"):
                    key = re.sub(r"\d", "", cell.get("r"))
                    value = cell.findtext("{*}v") or ""
                    if cell.get("t") == "s":
                        value = strings[int(value)]
                    if cell.get("t") == "inlineStr":
                        value = "".join(t.text or "" for t in cell.findall(".//{*}t"))
                    fields[key] = value
                tables[name].append(fields)
    return tables


def _requests(number, original):
    message = re.split(r"escribi[oó]:", _flat(original), flags=re.I)
    if len(message) < 2:
        raise ValueError("Falta el mensaje citado.")
    points = []
    for label, lo, hi, _, _ in SLICES[number]:
        text = message[-1][lo:hi]
        if number == 2:
            text, sep, _ = text.partition("de la materia ")
            if not sep:
                raise ValueError("No se reconoce el límite de la asignatura.")
            text += sep + "[asignatura]."
        if number == 3:
            text, count = re.subn(
                r"(?<=plan de trabajo del ).+?(?= entre los años)", "[docente]", text
            )
            if count != 1:
                raise ValueError("No se pudo anonimizar la referencia al docente.")
        if not text or re.search(r"@|https?://|\d{6,}", text):
            raise ValueError("Revisar la anonimización del extracto.")
        points.append(
            dict(id=f"P{label}", title="", label=str(label), description=text, source_refs=[])
        )
    return points


def _sample(tables):
    messages = defaultdict(list)
    for row in tables["Contenido"]:
        messages[row["B"], row["L"]].append(row)
    cases = list(dict.fromkeys(case for case, _ in messages))
    mail = {(m["B"], m["K"]) for m in tables["Correos"]}
    answers = {(m["B"], m["P"]) for m in tables["Documentos"] if m["C"] == "Respuesta a PQRS"}
    if len(cases) != 21 or len(messages) != 27 or mail != set(messages):
        raise ValueError("El inventario no coincide con los casos y mensajes revisados.")
    reviewed = list(SLICES) + [k for group in EXCLUSIONS.values() for k in group]
    if sorted(reviewed) != list(range(1, len(cases) + 1)):
        raise ValueError("Falta la evaluación de un caso o hay casos repetidos.")
    selected = {}
    for number in SLICES:
        key = next(k for k in messages if k[0] == cases[number - 1])
        rows = messages[key]
        n = len(rows)
        if [r["D"] for r in rows] != [f"{i} de {n}" for i in range(1, n + 1)]:
            raise ValueError("Mensaje incompleto o desordenado.")
        reply = _flat("".join(r["I"] for r in rows))
        if key not in answers or not all(anchor in reply for anchor in REPLIES[number]):
            raise ValueError("Falta la referencia independiente en el adjunto histórico.")
        points = _requests(number, "".join(r["F"] for r in rows))
        selected[number] = (rows[0]["A"][:10], points)
    audit = dict(
        distinct_case_ids=len(cases),
        messages=len(messages),
        cases_with_pqrs_response_pdf=len({case for case, _ in answers}),
        included=len(selected),
        excluded={reason: len(ids) for reason, ids in EXCLUSIONS.items()},
        limitations=[
            "Los identificadores distintos del inventario no certifican autenticidad externa.",
            "Cuatro expedientes relacionados. No son cuatro temas independientes.",
            "Selección dirigida por disponibilidad de evidencia normativa. Sin reserva.",
            "H02, H03 y H05 solo evalúan fundamento normativo parcial de pedidos documentales.",
        ],
    )
    return selected, audit


def _evidence(master, pages, scope, code, article):
    quote = PASSAGES[code, article]
    sources = []
    for sid in DOCUMENTS[code]:
        metadata = master.execute(
            """SELECT d.sha256, l.collection_id, r.base_path, l.storage_path FROM documents d
               JOIN document_locations l USING(doc_id) JOIN storage_roots r USING(root_id)
               WHERE d.doc_id=? AND d.lane='normative' AND d.is_latest=1
               AND l.is_active=1 AND d.extract_status='ready' AND d.case_id IS NULL
               AND d.sensitivity NOT IN ('restricted_pii','case_private')""",
            (sid,),
        )
        hashes = set()
        for sha, collection, root, relpath in metadata:
            if collection not in scope:
                continue
            path = (Path(root) / relpath).resolve()
            if not path.is_relative_to(Path(root).resolve()) or not path.is_file():
                raise ValueError("No se pudo verificar la ubicación del original normativo.")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                    raise ValueError("El original normativo no coincide con el catálogo.")
            hashes.add(sha)
        matches = []
        for page, text in pages.execute(
            "SELECT page_no,literal_text FROM document_pages WHERE doc_id=?", (sid,)
        ):
            _, found, tail = _flat(text).partition(f"Artículo {article}.")
            if found and quote in tail.partition(f"Artículo {article + 1}.")[0]:
                matches.append(page)
        if len(hashes) != 1 or len(matches) != 1:
            raise ValueError(f"Revisar la edición o el artículo {article} de {code}.")
        sources.append(dict(source_id=sid, sha256=hashes.pop(), page=matches[0]))
    check = dict(accepted_source_ids=DOCUMENTS[code], quote=quote, editions=sources)
    if len(sources) == 1:
        check.update(page=sources[0]["page"], sha256=sources[0]["sha256"])
    return check


def prepare(inventory, corpus_dir, folder):
    folder, corpus_dir = folder.resolve(), corpus_dir.resolve()
    if folder.is_relative_to(corpus_dir):
        raise ValueError("Guarda la muestra fuera del corpus.")
    selected, audit = _sample(_inventory(inventory))

    def connect(name):
        return closing(sqlite3.connect((corpus_dir / name).as_uri() + "?mode=ro", uri=True))

    with connect("corpus_master.sqlite") as master, connect("corpus_text.sqlite") as pages:
        scope = [
            k
            for (k,) in master.execute(
                """SELECT collection_id FROM collections WHERE enabled_by_default=1
                   AND default_sensitivity NOT IN ('restricted_pii','case_private')
                   ORDER BY collection_id"""
            )
            if k not in {"dependencias-apoyo-varios", "restringido-pii", "otrs-pqrs"}
        ]
        passages = {key: _evidence(master, pages, scope, *key) for key in PASSAGES}
    entries = []
    files = {"scope.json": scope, "audit.json": audit}
    for number, (date, points) in selected.items():
        cid = f"H{number:02}"
        checks = [
            dict(
                request_id=f"P{label}",
                requirement_id=f"{cid}-P{label}-{code}-{art}",
                **passages[code, art],
            )
            for label, _, _, code, art in SLICES[number]
        ]
        record = dict(
            id=cid,
            split="development",
            group="norms",
            case=f"{cid}.json",
            scope="scope.json",
            reference=f"{cid}-reference.json",
            project_ids=[],
            contract_ids=[],
        )
        entries.append(record)
        sha = hashlib.sha256(json.dumps(points, sort_keys=True).encode()).hexdigest()
        files[record["case"]] = dict(id=cid, sha256=sha, identification=dict(requests=points))
        files[record["reference"]] = dict(
            cutoff=date,
            checks=checks,
            secop_required={q["id"]: False for q in points},
            insufficient=[] if number == 4 else [q["id"] for q in points],
            accuracy_unit="localización de un pasaje normativo en una edición verificada",
            limitations=audit["limitations"],
        )
    manifest = dict(dataset="historico-normas-v1", corpus_dir=str(corpus_dir), cases=entries)
    files["manifest.json"] = manifest
    folder.mkdir(parents=True, exist_ok=True)
    if any((folder / name).exists() for name in files):
        raise FileExistsError("Ya hay una muestra en la carpeta de destino.")
    for name, data in files.items():
        with (folder / name).open("x", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", default=PRIVATE / "historico")
    parser.add_argument("--inventory", type=Path, default=PRIVATE / "inventario-21.xlsx")
    parser.add_argument("--corpus-dir", type=Path, default=Path("D:/fiaga_corpus"))
    args = parser.parse_args()
    result = prepare(args.inventory, args.corpus_dir, args.folder)
    count = sum(len(points) for points in SLICES.values())
    print(
        f"{len(result['cases'])} casos históricos, {count} consultas, "
        f"{len(PASSAGES)} pasajes normativos."
    )
