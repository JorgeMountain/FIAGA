"""Crea una muestra de ingeniería reproducible, sin leer datos de expedientes."""

import argparse
import hashlib
import json
from pathlib import Path

import pymupdf

from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog, doc_id_from_sha256
from pqrs_claro.corpus_norm_bridge import build_normative_index_from_corpus
from pqrs_claro.corpus_tabular import extract_corpus_tabular
from pqrs_claro.corpus_text import extract_corpus_text

SCOPE = ["normativa-z-p1", "dependencias-ascon", "matrices-y-controles"]
GROUPS = ("exact", "ambiguous", "norms", "paraphrase_table", "insufficient_local")


def _save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _sources(root):
    norms, contracts, tables = [root / name for name in SCOPE]
    project = contracts / "ASCON25-734"
    for folder in (norms, project, tables):
        folder.mkdir(parents=True)

    def pdf(folder, name, text):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((50, 60), text, fontsize=10)
            (folder / (name + ".pdf")).write_bytes(doc.tobytes(no_new_id=True))

    pdf(
        norms,
        "Acuerdo Superior 10 de 1994",
        (
            "ACUERDO SUPERIOR 10 DE 1994\n"
            "Por el cual se expide el Estatuto de Contratación Académica.\n"
            "EL CONSEJO SUPERIOR\nACUERDA:\nTÍTULO I\nDISPOSICIONES GENERALES\n"
            "Artículo 1. El estatuto regula la contratación académica.\n"
            "Artículo 2. Las prórrogas deben constar por escrito antes del vencimiento.\n"
            "Artículo 3. La supervisión exige informes trimestrales.\n"
            "Artículo 4. La liquidación deberá constar en acta.\n"
            "Artículo 5. La secretaría conserva los anexos.\n"
            "Artículo 6. El consejo designará dos delegados."
        ),
    )
    pdf(
        norms,
        "Ley 30 de 1992",
        (
            "LEY 30 DE 1992\nPor la cual se organiza la educación superior.\n"
            "EL CONGRESO DE COLOMBIA\nDECRETA:\n"
            "Artículo 1. En esta simulación se reconoce la autonomía universitaria.\n"
            "Artículo 2. La educación superior es un servicio público."
        ),
    )
    pdf(
        project,
        "Minuta 4500134128",
        (
            "MINUTA DEL PEDIDO 4500134128. Proyecto ASCON25-734.\n"
            "Contratista: Laboratorio Boreal. Valor inicial pactado: 125.000.000 COP.\n"
            "La red hidrogeológica protege acuíferos y cuencas. Plazo inicial de siete meses."
        ),
    )
    pdf(
        project,
        "Minuta 4500134199",
        (
            "MINUTA DEL PEDIDO 4500134199. Proyecto ASCON25-734.\n"
            "Contratista: Taller Austral. Valor inicial pactado: 45.000.000 COP.\n"
            "El levantamiento topográfico cubre los distritos costeros y las cuencas altas."
        ),
    )
    pdf(
        project,
        "Prórroga 4500134128",
        (
            "OTROSÍ Y PRÓRROGA DEL PEDIDO 4500134128. Proyecto ASCON25-734.\n"
            "Se amplía el plazo de ejecución del proyecto hasta el 30 de junio de 2026.\n"
            "Suscrito el 17 de marzo de 2026. Nueva fecha contractual del pedido principal."
        ),
    )
    for n in range(1, 6):
        pdf(
            project,
            f"Informe {n} 4500134128",
            (
                f"INFORME {n} DE SUPERVISIÓN DEL PEDIDO 4500134128. Proyecto ASCON25-734.\n"
                "La interventoría registra el avance en el monitoreo de la red hidrogeológica."
            ),
        )
    (tables / "Matriz de pedidos.csv").write_text(
        "Pedido,Proyecto,Proveedor,Valor\n"
        "4500134128,ASCON25-734,Laboratorio Boreal,125000000\n"
        "4500134199,ASCON25-734,Taller Austral,45000000\n",
        encoding="utf-8",
    )
    return {
        f.stem: doc_id_from_sha256(hashlib.sha256(f.read_bytes()).hexdigest())
        for f in root.rglob("*")
        if f.is_file()
    }


def _samples():
    norm = "Acuerdo Superior 10 de 1994"
    first, second = "Minuta 4500134128", "Minuta 4500134199"
    extra = ("Prórroga 4500134128", "30 de junio de 2026")
    value = (first, "125.000.000 COP")
    other = (second, "Taller Austral")
    articles = [
        (norm, q)
        for q in (
            "regula la contratación académica",
            "por escrito antes del vencimiento",
            "informes trimestrales",
            "deberá constar en acta",
        )
    ]
    law = ("Ley 30 de 1992", "autonomía universitaria")
    return [
        ("¿Cuál es el valor inicial del pedido 4500134128?", [value]),
        ("¿Quién es el contratista del pedido 4500134199?", [other]),
        (
            "Indique el plazo tras la prórroga y el valor inicial del pedido 4500134128.",
            [extra, value],
        ),
        ("¿Quién contrató el levantamiento topográfico en ASCON25-734?", [other]),
        ("¿Qué contratista de ASCON25-734 protege los acuíferos?", [(first, "Laboratorio Boreal")]),
        (
            "¿Cuáles son los dos proveedores de ASCON25-734 según las minutas?",
            [(first, "Laboratorio Boreal"), other],
        ),
        (
            f"Indique los artículos 1, 2, 3 y 4 del {norm} y el artículo 1 de la Ley 30 de 1992.",
            [*articles, law],
        ),
        (f"¿Qué dicen los artículos 2, 3 y 4 del {norm}?", articles[1:]),
        (f"¿Con qué antelación exige el {norm} formalizar una extensión?", [articles[1]]),
        ("¿Cuál fue la nueva fecha de entrega después de extender el contrato?", [extra]),
        (
            "Consulte en la matriz de pedidos el valor de 4500134199.",
            [("Matriz de pedidos", "45000000")],
        ),
        (
            "¿Cuál es la cuantía del pedido 4500134128 en la hoja Matriz de pedidos?",
            [("Matriz de pedidos", "125000000")],
        ),
        ("Solicito acta de liquidación del pedido 4500134199.", []),
        ("¿Cuál es el calendario de admisiones de medicina para 2040?", []),
        (
            "¿Quién conserva los anexos según el Acuerdo Superior 10 de 1994?",
            [(norm, "secretaría conserva los anexos")],
        ),
    ]


def make_fixture(root):
    root.mkdir(parents=True, exist_ok=False)
    ids = _sources(root / "originals")
    corpus = root / "corpus"
    master, text = corpus / "corpus_master.sqlite", corpus / "corpus_text.sqlite"
    with CorpusCatalog(master) as catalog:
        sensitivities = ("public_norm", "contractual_general", "control_matrix")
        for group, sensitivity in zip(SCOPE, sensitivities):
            ingest_local_folder(
                catalog,
                root / "originals" / group,
                root_id=group,
                label=group,
                collection_id=group,
                sensitivity=sensitivity,
                lane_hint="normative" if group == SCOPE[0] else None,
            )
    extract_corpus_text(master, text, workers=1)
    extract_corpus_tabular(master, corpus / "tabular_store.sqlite", workers=1)
    build_normative_index_from_corpus(master, text, corpus / "normativa_estructurada.sqlite")
    _save(root / "scope.json", SCOPE)
    cases = []
    for i, (text, evidence) in enumerate(_samples()):
        cid = f"S{i + 1:02}"
        req = dict(id="P1", title="", label="1", description=text, source_refs=[])
        _save(root / f"{cid}.json", dict(id=cid, identification=dict(requests=[req])))
        group = GROUPS[i // 3]
        checks = [
            {
                "request_id": "P1",
                "requirement_id": f"R{j}",
                "quote": quote,
                "accepted_source_ids": [ids[name]],
            }
            for j, (name, quote) in enumerate(evidence, 1)
        ]
        _save(
            root / f"{cid}-reference.json",
            {
                "checks": checks,
                "cutoff": "2026-06-30",
                "secop_required": {"P1": i < 6 or i == 12},
                "insufficient": [] if evidence else ["P1"],
                "distractors": {"P1": [ids["Minuta 4500134199"]]} if i in (0, 2) else {},
            },
        )
        cases.append(
            {
                "id": cid,
                "case": f"{cid}.json",
                "scope": "scope.json",
                "reference": f"{cid}-reference.json",
                "group": group,
                "split": "development",
                "project_ids": ["ASCON25-734"] if i < 6 or 9 <= i <= 12 else [],
                "contract_ids": [],
            }
        )
    _save(
        root / "manifest.json",
        {
            "dataset": "synthetic",
            "corpus_dir": "corpus",
            "cases": cases,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    make_fixture(parser.parse_args().folder)
