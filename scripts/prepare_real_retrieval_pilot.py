"""Prepara la prueba parcial de 30 puntos de UN escrito contractual de noviembre de 2026.

Usa únicamente el catálogo, el original y tres matrices institucionales. Nunca lee
resultados del buscador, respuestas de FIAGA ni informes del piloto. No equivale
a la validación de 30 expedientes independientes. Los JSON se guardan fuera de Git.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path

from pqrs_claro.config import Settings

# Puntos y unidades de evidencia fijados antes de consultar cualquiera de los motores.
# La pareja hoja + columna se contrasta contra la matriz poblada, no contra el texto
# de una plantilla vacía ni con los números de hoja de un borrador de respuesta.
# Con varias matrices no basta hallar solo una. Cada fila de referencia exige la
# presencia de la columna con dato en esa hoja y archivo. En los puntos que piden
# casos positivos, exigir la marca SI en vez de aceptar la mera columna cuando aplica.
FIELDS = {
    11: [(1, 2, "¿Estaba incluido en el Plan Anual de Compras? (preg. 11)")],
    15: [(1, 2, "Valor total pedido con adiciones"), (2, 1, "Valor total pedido con adiciones")],
    16: [(1, 2, "Objeto del contrato"), (2, 1, "Objeto del contrato")],
    17: [
        (1, 2, "¿Objeto coincide con actividades de planta? (preg.17): SI"),
        (2, 1, "¿Objeto coincide con activiadades de planta? (preg.17): SI"),
    ],
    27: [(2, 6, "Tipo Tramite")],
    29: [
        (1, 2, "Diligenciar de acuerdo a la columna L (Objeto) Preg.29 Bloque B: SI"),
        (2, 1, "Diligenciar de acuerdo a la columna L (Objeto) Preg.29 Bloque B: SI"),
    ],
    30: [(2, 7, "Valor informado (COP)")],
    31: [
        (
            1,
            2,
            "Indique si el contrato tiene adición que supere el 50% del valor "
            "inicial y adjunte la justificación",
        ),
        (
            2,
            1,
            "Indique si el contrato tiene adición que supere el 50% del valor "
            "inicial y adjunte la justificación",
        ),
    ],
    33: [(3, 1, "Valor total"), (3, 1, "Entidad contraparte")],
    34: [(3, 1, "Número del proceso en SECOP")],
    35: [(3, 2, "Contraparte: Departamento de Antioquia")],
    36: [(3, 2, "Contraparte: Ministerio de Educación Nacional")],
    38: [(1, 3, "Número de oferentes habilitados")],
    40: [(3, 1, "Verificación previa de capacidad técnica, operativa y planta (Pregunta 40)")],
    43: [(3, 1, "Origen de iniciativa (Pregunta 43)")],
    45: [(3, 1, "Prórroga o adición dentro de 30 días previos al vencimiento (Pregunta 45): SI")],
    50: [(3, 1, "ESAL bajo Decreto 092 o art. 355 (Pregunta 50)")],
    51: [(3, 5, "Programa")],
    54: [(3, 1, "Conocer terceros contratados (Pregunta 54) SI/NO")],
    69: [(3, 1, "Saldo de recursos girados no ejecutados a fecha de corte (Pregunta 69)")],
    71: [(1, 2, "¿El contrato cuenta con acta de lquidación? Preg. 71: NO")],
    80: [
        (1, 2, "Fecha publicación SECOP"),
        (2, 1, "Fecha publicación SECOP"),
        (3, 1, "Fecha de publicación"),
    ],
    90: [(2, 2, "N° Contrato")],
    91: [(1, 4, "Valor total pedido con adiciones")],
    92: [(2, 3, "N° Contrato")],
    94: [(2, 1, "Valor promedio mensual Preg. 94")],
    96: [(2, 1, "Tienen título profesional (Preg.96 bloque G) SI/NO")],
    101: [(3, 3, "Entidad contratante")],
    103: [(3, 4, "Modalidad y causal")],
    104: [(3, 4, "Valor ejecutado mediante CPS vinculados al proyecto (104)")],
}
# Etiqueta para el eventual contraste externo. En la medición local no se llama
# a SECOP ni se computan detección o utilidad sin observaciones independientes.
SECOP_CHECKS = {15, 16, 33, 34, 80}
EXCLUDED = {
    "dependencias-apoyo-varios",  # contiene la plantilla de respuesta al mismo escrito
    "restringido-pii",
    "otrs-pqrs",
}
COLLECTION = "matrices-y-controles"
ROOT = "06_matrices_y_controles/"
ORIGINAL = ROOT + "revision_interna/Derecho_de_peticion_27-11-2026.pdf"
MATRICES = [ROOT + f"00_matrices/0{n}_Matriz_{n}_Ingenieria.xlsx" for n in range(1, 4)]
CASE_ID = "R01"


def _read_only(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _source(master, logical_path):
    rows = master.execute(
        """
        SELECT DISTINCT d.doc_id,d.sha256,r.base_path,l.storage_path
        FROM documents d JOIN document_locations l USING(doc_id)
        JOIN storage_roots r USING(root_id)
        WHERE l.logical_path=? AND l.collection_id=? AND l.is_active=1 AND d.is_latest=1
          AND d.extract_status='ready' AND d.needs_review=0
          AND d.case_id IS NULL AND d.lane!='excluded' AND d.sensitivity!='restricted_pii'
        """,
        (logical_path, COLLECTION),
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("No se identificó un único documento de la muestra en el catálogo.")
    sid, sha, root, location = rows[0]
    path = (Path(root) / location).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError("La ubicación del original sale de su raíz.")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
            raise ValueError("El original no coincide con la huella del catálogo.")
    return sid, sha


def _points(pages, keys):
    # La sección preliminar tiene otra numeración, de 1 a 7. Solo se priorizan
    # numerales inequívocos posteriores. El punto siguiente delimita cada texto.
    lines = [
        (page, number, line)
        for page, text in pages
        for number, line in enumerate(text.splitlines(), 1)
    ]
    starts = {}
    for idx, (_, _, line) in enumerate(lines):
        match = re.match(r"^\s*(\d{1,3})\.\s+", line)
        if match:
            starts.setdefault(int(match[1]), []).append(idx)
    results = []
    for key in keys:
        if any(len(starts.get(n, [])) != 1 for n in (key, key + 1)):
            raise ValueError(f"No hay límites inequívocos para el punto {key}.")
        part = lines[starts[key][0] : starts[key + 1][0]]
        text = re.sub(r"^\d+\.\s+", "", " ".join(s.strip() for _, _, s in part).strip())
        text = " ".join(text.split())
        if not text or re.search(r"@|\b(?:BLOQUE|ANEXO) [A-Z]\b", text):
            raise ValueError(f"Revisar los límites del punto {key}.")
        refs = []
        for page in dict.fromkeys(p for p, _, _ in part):
            subset = [(n, line) for p, n, line in part if p == page]
            refs.append(
                dict(
                    page=page,
                    line_start=subset[0][0],
                    line_end=subset[-1][0],
                    quote="\n".join(line for _, line in subset),
                )
            )
        results.append(
            dict(id=f"P{key}", title="", label=str(key), description=text, source_refs=refs)
        )
    return results


def _check(tabular, source, sheet, text):
    sid, sha = source
    row = tabular.execute(
        """SELECT s.sheet_id,s.sheet_name,s.columns_json FROM workbook_sheets s
           JOIN workbooks w USING(doc_id) WHERE s.doc_id=? AND s.sheet_index=? AND w.sha256=?""",
        (sid, sheet, sha),
    ).fetchone()
    if not row:
        raise ValueError(f"No existe la hoja {sheet} en la versión de referencia.")
    sheet_id, name, cols = row
    label, _, value = text.partition(": ")
    matches = [col for col in json.loads(cols) if col.strip() == label]
    if len(matches) != 1:
        raise ValueError(f"No se identifica el campo «{label}» en la hoja {sheet}.")
    quote = f"{matches[0]}: {value}".rstrip()
    # El nombre del campo puede ser sufijo de otra columna, y «SI» el inicio
    # de «SIN INFORMACIÓN». La celda del mismo renglón debe corroborar el texto.
    count = tabular.execute(
        """SELECT count(*) FROM sheet_rows r
           WHERE r.sheet_id=? AND instr(r.row_text,?)>0 AND EXISTS (
               SELECT 1 FROM json_each(r.row_json) cell
               WHERE cell.key=? AND trim(cell.value)!='' AND (?='' OR cell.value=?)
           )""",
        (sheet_id, quote, matches[0], value, value),
    ).fetchone()[0]
    if not count:
        raise ValueError(f"Falta una fila que contenga «{quote}» en la hoja {sheet}.")
    return dict(
        accepted_source_ids=[sid],
        sha256=sha,
        page=sheet,
        quote=quote,
        sheet_name=name,
        eligible_rows=count,
    )


def prepare(corpus_dir, folder):
    corpus_dir, folder = corpus_dir.resolve(), folder.resolve()
    if folder.is_relative_to(corpus_dir):
        raise ValueError("Guarda el piloto en una carpeta independiente del corpus.")
    with ExitStack() as stack:

        def connect(filename):
            return stack.enter_context(closing(_read_only(corpus_dir / filename)))

        master = connect("corpus_master.sqlite")
        text = connect("corpus_text.sqlite")
        tab = connect("tabular_store.sqlite")
        scope = [
            k
            for (k,) in master.execute(
                """SELECT collection_id FROM collections WHERE enabled_by_default=1 AND
                   default_sensitivity NOT IN ('restricted_pii','case_private')
                   ORDER BY collection_id"""
            )
            if k not in EXCLUDED
        ]
        if COLLECTION not in scope:
            raise ValueError("La colección de matrices no está habilitada.")
        original_id, sha = _source(master, ORIGINAL)
        matrices = [_source(master, p) for p in MATRICES]
        pages = text.execute(
            """SELECT page_no,literal_text FROM document_pages WHERE doc_id=?
               AND needs_review=0 AND method='native' ORDER BY page_no""",
            (original_id,),
        ).fetchall()
        if [p for p, _ in pages] != list(range(1, 19)):
            raise ValueError("El original no contiene las 18 páginas nativas previstas.")
        points = _points(pages, FIELDS)
        checks = [
            dict(
                request_id=f"P{key}",
                requirement_id=f"P{key}-M{book}-H{sheet}-{n}",
                **_check(tab, matrices[book - 1], sheet, field),
            )
            for key, targets in FIELDS.items()
            for n, (book, sheet, field) in enumerate(targets, 1)
        ]
    data = dict(id=CASE_ID, sha256=sha, identification=dict(requests=points))
    ref = dict(
        cutoff="2026-11-27",
        checks=checks,
        secop_required={f"P{key}": key in SECOP_CHECKS for key in FIELDS},
        # Un renglón poblado no acredita una respuesta institucional completa.
        insufficient=[item["id"] for item in points],
        accuracy_unit="campo o valor documentado en hoja específica de matriz institucional",
        limitations=[
            "Una sola petición de la Universidad, con 30 puntos contractuales.",
            "Seleccionados por la existencia de campos poblados en las matrices. "
            "No representan una muestra aleatoria de PQRS.",
            "Se comprueba localización parcial, no suficiencia del universo contractual, "
            "vigencia a la fecha de corte ni exactitud jurídica del oficio.",
            "Las matrices son posteriores a la radicación. Es una medición retrospectiva.",
        ],
    )
    case = dict(
        id=CASE_ID,
        split="development",
        group="paraphrase_table",
        case=f"{CASE_ID}.json",
        scope="scope.json",
        reference=f"{CASE_ID}-reference.json",
        project_ids=[],
        contract_ids=[],
    )
    manifest = dict(
        dataset="parcial-1-escrito-30-puntos-v1", corpus_dir=str(corpus_dir), cases=[case]
    )
    folder.mkdir(parents=True, exist_ok=True)
    files = {
        case["case"]: data,
        case["scope"]: scope,
        case["reference"]: ref,
        "manifest.json": manifest,
    }
    if any((folder / name).exists() for name in files):
        raise FileExistsError("Ya hay una muestra en esta carpeta. Elige una nueva.")
    for name, value in files.items():
        with (folder / name).open("x", encoding="utf-8") as fp:
            json.dump(value, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
    print(f"1 escrito, {len(points)} puntos, {len(checks)} comprobaciones independientes de FIAGA.")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--corpus-dir", type=Path)
    args = parser.parse_args()
    prepare(args.corpus_dir or Settings.load().resolved_corpus_dir, args.folder)
