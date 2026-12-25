"""Prepara y sella una muestra privada de recuperación, antes de consultar el RAG.

Los 37 puntos del piloto mantienen íntegros sus permisos y su rúbrica. El suplemento
procede de otros numerales inequívocos del mismo R01. Los controles de ingeniería
se anclan a páginas nativas y celdas del catálogo base, sin usar resultados del motor.
Nunca incorporar el JSON al repositorio.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from contextlib import ExitStack, closing
from dataclasses import asdict
from pathlib import Path

from pqrs_claro.source_context import build_source_requests
from scripts.check_retrieval_benchmark import digest
from scripts.prepare_real_retrieval_pilot import _check, _points
from scripts.wave3_eval import Packet, packets

SCHEMA = "fiaga-wave5-sample-v1"

# Son pistas necesarias o útiles para empezar la revisión. Encontrar una fila
# no prueba el agregado, el pago, la causal ni la entrega de anexos.
MORE = {
    19: [(1, 2, "Fecha inicio"), (1, 2, "Fecha fin"), (2, 1, "Fecha inicio"), (2, 1, "Fecha fin")],
    37: [(3, 3, "Entidad contratante"), (3, 3, "Contribución institucional o administración")],
    41: [
        (
            3,
            1,
            "Porcentaje o valor reconocido a contraparte por administración, "
            "gerencia o equivalente",
        )
    ],
    42: [(3, 1, "Entidad ejecutora (si aplica) (pregunta 42)")],
    63: [(2, 8, "Fecha informe"), (2, 19, "Fecha de pago declarada")],
    64: [(2, 12, "Fecha informe"), (2, 12, "Revisión del aval")],
    66: [(3, 1, "Supervisor entidad")],
    70: [(2, 13, "Inicio susp."), (2, 13, "Fin susp.")],
    75: [(1, 2, "Valor pagado")],
    81: [(2, 25, "Documento SECOP"), (2, 25, "Fecha de carga")],
    95: [(2, 5, "N° Contrato")],
    98: [(3, 1, "Entidad contraparte"), (3, 1, "Valor total")],
    102: [(3, 3, "Número")],
    108: [(3, 5, "Programa"), (3, 5, "Beneficiarios contratados")],
}
# Taxonomía de análisis, fijada antes de ejecutar los controles.
TYPES = {
    "planeacion": (11, 15, 16, 17, 19, 29, 30, 31),
    "convenios": (33, 34, 35, 36, 37, 38, 40, 41, 42, 43, 45, 50, 51, 54),
    "ejecucion": (27, 63, 64, 66, 69, 70, 71, 75),
    "publicacion": (80, 81),
    "concentracion": (90, 91, 92, 94, 95, 96, 98),
    "programas": (101, 102, 103, 104, 108),
}
NORM_CONTROLS = (
    (
        "articulos",
        "¿Qué establece el artículo 25 del Acuerdo Superior 083 de 1996 "
        "sobre el plan de trabajo profesoral?",
        ("AS083-25",),
    ),
    (
        "articulos",
        "Indique los artículos 16, 31 y 56 del Acuerdo Superior 083 de 1996 "
        "sobre actividades, deberes y tutorías de los profesores.",
        ("AS083-16", "AS083-31", "AS083-56"),
    ),
    (
        "articulos",
        "Compare el artículo 56 del Acuerdo Superior 083 de 1996 y el artículo "
        "56 del Acuerdo Superior 1 de 1994. ¿Qué funciones atribuye cada uno?",
        ("AS083-56", "AS001-56"),
    ),
    (
        "articulos",
        "Según el Estatuto General de la Universidad de Antioquia, Acuerdo "
        "Superior 1 de 1994, artículos 50 y 56, ¿quién custodia archivos y quién actúa "
        "como secretario en la Facultad?",
        ("AS001-50", "AS001-56"),
    ),
    (
        "parafrasis",
        "Según el Estatuto Profesoral de la Universidad de Antioquia, "
        "¿cómo debe ajustarse la programación de un docente a los planes de la institución?",
        ("AS083-25",),
    ),
    (
        "parafrasis",
        "¿Qué norma universitaria asigna a los profesores funciones de "
        "acompañamiento como tutores de estudiantes del pregrado?",
        ("AS083-56",),
    ),
    (
        "parafrasis",
        "En el Estatuto General, ¿a quién corresponde preservar el archivo "
        "institucional y asegurar su adecuada custodia?",
        ("AS001-50",),
    ),
)
# Cada objetivo es un fragmento literal determinado por una regla previa, nunca
# una etiqueta inferida del nombre de archivo o del propio texto de la consulta.
ANCHORS = {
    "inicio": r"\bACTA\s+DE\s+INICIO\b",
    "liquidacion": r"\bACTA\s+DE\s+LIQUIDACI[OÓ]N\b",
    "terminacion": r"\bACTA\s+DE\s+TERMINACI[OÓ]N\b",
    "asunto": r"\bASUNTO\s*:\s*.{15,45}",
    "fecha": (
        r"\bFECHA(?:\s+DE)?(?:\s+(?:INICIO|TERMINACI[OÓ]N|FINALIZACI[OÓ]N|"
        r"EXPEDICI[OÓ]N))?\s*:?\s*\d{1,4}[./-]\d{1,2}[./-]\d{1,4}\b"
    ),
    "valor": (
        r"\bVALOR(?:\s+(?:TOTAL|INICIAL|BRUTO|NETO|DEL CONTRATO|DEL PEDIDO))?"
        r"\s*:?\s*\$?\s*\d[.,\d]{4,}\b"
    ),
    "objeto": r"\bOBJETO(?:\s+DEL CONTRATO| DEL PEDIDO)?\s*:\s*.{16,50}",
}
ACTAS = "actas-z-p3"
OFICIOS = "oficios-pqrs-z-p2"
ASCON = "dependencias-ascon"
ARCHIVE = "archivo-z-general"
ONBASE = "onbase-ingenieria"
DOCUMENTS = (
    ("actas", ACTAS, "act", ("inicio",), "Adjunte el acta de inicio del pedido {}."),
    (
        "actas",
        ACTAS,
        "act",
        ("liquidacion",),
        "Ubique el acta de liquidación del pedido {} al 27 de noviembre de 2026.",
    ),
    (
        "actas",
        ASCON,
        "act",
        ("terminacion",),
        "¿Dónde está el acta de terminación del proyecto {}?",
    ),
    (
        "actas",
        ASCON,
        "act",
        ("liquidacion", "fecha"),
        "Localice el acta de liquidación del proyecto {} y su fecha.",
    ),
    (
        "oficios",
        OFICIOS,
        "correspondence",
        ("asunto",),
        "Indique el asunto del oficio de la Universidad de Antioquia para el proyecto {}.",
    ),
    (
        "oficios",
        OFICIOS,
        "correspondence",
        ("asunto",),
        "¿Qué tema trata la comunicación escrita asociada con {}? Adjunte el oficio.",
    ),
    (
        "oficios",
        OFICIOS,
        "correspondence",
        ("asunto",),
        "Busque en la correspondencia el oficio sobre {} con corte al 27 de noviembre de 2026.",
    ),
    (
        "contratos",
        OFICIOS,
        "contract_record",
        ("objeto",),
        "Indique el objeto que figura en el expediente contractual del proyecto {}.",
    ),
    (
        "contratos",
        ARCHIVE,
        "contract_record",
        ("objeto",),
        "¿Qué objeto se pactó en el pedido {}? Cite el documento del archivo.",
    ),
    (
        "pedidos",
        ONBASE,
        "contract_record",
        ("valor", "fecha"),
        "¿Qué valor y fecha constan en el registro de OnBase del pedido SAP {}?",
    ),
    (
        "pedidos",
        ARCHIVE,
        "contract_record",
        ("valor", "fecha"),
        "Para el pedido SAP {} ubique la fecha y el valor consignados en el archivo.",
    ),
    (
        "pedidos",
        ONBASE,
        "contract_record",
        ("valor",),
        "A corte del 27 de noviembre de 2026, informe el importe que registra el pedido {}.",
    ),
)
ABSENT = (
    ("4599999998", "Entregue el acta de inicio del pedido 4599999998."),
    ("8099999998", "¿Cuál fue el valor pagado según el comprobante del pedido 8099999998?"),
    (
        "CO1.PCCNTR.999999999999",
        "Ubique el contrato CO1.PCCNTR.999999999999 de SECOP II "
        "y su liquidación en las fuentes locales.",
    ),
)


def _extension(base, master, text, tabs):
    row = master.execute(
        "SELECT doc_id FROM documents WHERE sha256=?", (base.case["sha256"],)
    ).fetchone()
    pages = text.execute(
        "SELECT page_no, literal_text FROM document_pages p JOIN document_text_meta m "
        "USING(doc_id) WHERE p.doc_id=? AND m.sha256=? AND p.needs_review=0 AND "
        "p.method='native' ORDER BY page_no",
        (row[0], base.case["sha256"]),
    ).fetchall()
    if [p for p, _ in pages] != list(range(1, 19)):
        raise ValueError("El original de la ampliación no coincide.")
    points = _points(pages, MORE)
    if {r["id"] for r in points} & {r["id"] for r in base.requests}:
        raise ValueError("Hay puntos duplicados en la ampliación.")
    matrices = {}
    for ref in base.reference["checks"]:
        number = int(re.search(r"-M(\d+)-", ref["requirement_id"])[1])
        source = ref["accepted_source_ids"][0], ref["sha256"]
        if matrices.setdefault(number, source) != source:
            raise ValueError("Dos versiones de la matriz en la referencia base.")
    checks = [
        dict(
            request_id=f"P{n}",
            requirement_id=f"P{n}-M{m}-H{h}-{k}",
            **_check(tabs, matrices[m], h, field),
        )
        for n, targets in MORE.items()
        for k, (m, h, field) in enumerate(targets, 1)
    ]
    return _packet(
        "ampliacion",
        base.case["id"],
        base.case["sha256"],
        base.scope,
        points,
        checks,
        base.reference["cutoff"],
    )


def _packet(group, cid, sha, scope, points, checks, cutoff):
    case = dict(id=cid, sha256=sha, identification=dict(requests=points))
    reqs = build_source_requests(case, allowed_collection_ids=scope, reference_date=cutoff)
    return Packet(group, case, scope, dict(cutoff=cutoff, checks=checks), reqs)


def _candidates(master, text, collection):
    kind = "project_code" if collection in (ASCON, OFICIOS) else "order_no"
    rows = master.execute(
        """SELECT DISTINCT e.entity_value_norm,d.doc_family,d.doc_id,d.sha256
        FROM document_entities e JOIN documents d USING(doc_id)
        JOIN document_locations l USING(doc_id) JOIN collections c USING(collection_id)
        WHERE l.collection_id=? AND e.entity_type=? AND l.is_active=1 AND d.is_latest=1
          AND d.case_id IS NULL AND d.extract_status='ready' AND d.needs_review=0
          AND d.lane='documental' AND d.sensitivity NOT IN ('restricted_pii','case_private')
          AND l.sensitivity_override NOT IN ('restricted_pii','case_private')
          AND c.default_sensitivity NOT IN ('restricted_pii','case_private')
          AND d.catalog_validity!='superseded' AND (d.doc_date IS NULL OR d.doc_date<=?)
        ORDER BY d.doc_id, e.entity_value_norm LIMIT 300""",
        (collection, kind, "2026-11-27"),
    )
    for val, family, did, sha in rows:
        page = text.execute(
            """SELECT p.literal_text FROM document_pages p JOIN document_text_meta m
               USING(doc_id) WHERE p.doc_id=? AND p.page_no=1 AND p.needs_review=0
               AND p.method='native' AND m.sha256=?""",
            (did, sha),
        ).fetchone()
        pattern = re.escape(val).replace(r"\-", r"[ \-_]{0,2}")
        if page and re.search(r"(?<!\w)" + pattern + r"(?!\w)", page[0], re.I):
            yield val, family, did, sha, page[0]


def _docs(scope, master, text):
    inventories = {}
    used = set()
    for category, collection, family, fields, prompt in DOCUMENTS:
        if collection not in scope:
            raise ValueError("El control documental requiere otra colección.")
        if collection not in inventories:
            inventories[collection] = list(_candidates(master, text, collection))
        for val, kind, did, sha, body in inventories[collection]:
            if kind != family or val in used:
                continue
            matches = [re.search(ANCHORS[k], body, re.I) for k in fields]
            if not all(matches):
                continue
            used.add(val)
            yield (
                category,
                prompt.format(val),
                [
                    dict(accepted_source_ids=[did], sha256=sha, page=1, quote=m[0].strip())
                    for m in matches
                ],
            )
            break
        else:
            raise ValueError(f"Falta el control de {collection} y {fields}.")


def _controls(scope, samples, master, text, tabs):
    known = {
        ref["requirement_id"].split("-", 2)[2]: ref
        for sample in samples
        if sample.group == "historico"
        for ref in sample.reference["checks"]
    }
    for category, question, fields in NORM_CONTROLS:
        yield category, question, [known[k] for k in fields]
    yield from _docs(scope, master, text)
    for identifier, prompt in ABSENT:
        token = identifier.split(".")[-1]
        if master.execute(
            "SELECT 1 FROM document_entities WHERE entity_value_norm=? LIMIT 1", (identifier,)
        ).fetchone() or any(
            db.execute(
                f"SELECT 1 FROM {table} WHERE {table} MATCH ? LIMIT 1", (f'"{token}"',)
            ).fetchone()
            for db, table in ((text, "blocks_fts"), (text, "docs_fts"), (tabs, "rows_fts"))
        ):
            raise ValueError("El control de ausencia está presente en el catálogo.")
        yield "sin_soporte", prompt, []


def prepare(corpus, pilot):
    samples = packets(pilot)
    original = next(s for s in samples if s.case["id"] == "R01")
    scope = original.scope
    with ExitStack() as stack:

        def db(name):
            uri = (corpus / f"{name}.sqlite").resolve().as_uri() + "?mode=ro"
            return stack.enter_context(closing(sqlite3.connect(uri, uri=True)))

        master, text, tabs = db("corpus_master"), db("corpus_text"), db("tabular_store")
        extra = _extension(original, master, text, tabs)
        topics = {f"P{i}": name for name, ids in TYPES.items() for i in ids}
        for p in [*samples, extra]:
            p.reference["types"] = {
                r["id"]: "normas" if p.group == "historico" else topics[r["id"]] for r in p.requests
            }
        controls = list(_controls(scope, samples, master, text, tabs))
    points, checks, labels = [], [], {}
    for i, (kind, prompt, refs) in enumerate(controls, 1):
        pid = f"C{i:02}"
        points.append(dict(id=pid, label="", title="", description=prompt, source_refs=[]))
        labels[pid] = kind
        for k, ref in enumerate(refs, 1):
            checks.append(dict(ref, request_id=pid, requirement_id=f"{pid}-{k}"))
    synthetic = _packet("control", "SYN", digest(points), scope, points, checks, "2026-11-27")
    synthetic.reference["types"] = labels
    content = [asdict(p) for p in [*samples, extra, synthetic]]
    return dict(schema=SCHEMA, samples=content, seal=digest(content))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--corpus", required=True, type=Path)
    p.add_argument("--pilot", default=Path("output/qa/rag-vectorial"), type=Path)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    if args.output.resolve().is_relative_to(args.corpus.resolve()) or args.output.exists():
        p.error("Use una ruta privada nueva fuera del corpus.")
    sample = prepare(args.corpus, args.pilot)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(sample, stream, ensure_ascii=False)
    for row in sample["samples"]:
        print(row["group"], len(row["requests"]), len(row["reference"]["checks"]), flush=True)


if __name__ == "__main__":
    main()
