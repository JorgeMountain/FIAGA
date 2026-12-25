"""Cotejo de las dos selecciones contra auditorías terminadas de las olas 4 y 5."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

from pqrs_claro.corpus_vectors import _stamp
from pqrs_claro.wave2_archive import _private_file
from pqrs_claro.wave3_financial import _readonly
from scripts.wave3b_audit import building, catalog, integrate, publish_report
from scripts.wave4_inventory import save
from scripts.wave5_ocr import KEY, PREV, ROOT, load

AVAILABLE = ("original_indexado", "contenido")
INDEXED = (*AVAILABLE, "referencia")


def read_snapshot(home):
    folder = home / "audit_post"
    summary = load(folder / "summary.json")
    with closing(_readonly(folder / "archivo.sqlite")) as db:
        rows = {}
        for sha, reason, kind in db.execute("""
           select b.sha256,b.motivo,c.clase_extracto from binarios b not indexed
           left join catalogo c on b.doc_derivado=c.doc_id
           where b.doc_id is not null"""):
            if reason == "extracto_indexado" and kind not in ("contenido", "referencia"):
                raise ValueError("Extracto sin clasificar")
            rows[sha] = kind if reason == "extracto_indexado" else reason
        errors = db.execute("""
            select count(*) from catalogo c where piloto_financiero and
            (c.extract_status!='excluded_pii' or c.pasajes>0)""").fetchone()[0]
        if errors or len(rows) != sum(r["catalogadas"] for r in summary["por_prioridad"]):
            raise ValueError("Revisar fuentes duplicadas o restricciones de origen")
    return summary, rows


def classify(rows, selected):
    counts = Counter(rows.get(s, "no_catalogado") for s in selected)
    evidence = sum(counts[k] for k in AVAILABLE)
    indexed = sum(counts[k] for k in INDEXED)
    return dict(
        total=len(selected),
        catalogued=len(selected) - counts["no_catalogado"],
        originals=counts[AVAILABLE[0]],
        partial=counts[AVAILABLE[1]],
        evidence=evidence,
        references=counts["referencia"],
        indexed=indexed,
        unindexed=len(selected) - indexed,
        states=dict(sorted(counts.items())),
    )


def compare(before, after, docs, books, ocr, word, names):
    if docs & books or (set(before) & (docs | books)) or not (ocr | word) <= docs or ocr & word:
        raise ValueError("Los lotes no son disjuntos o no corresponden al corte inicial")
    if names & set(after):
        raise ValueError("Hay un localizador nominal ya catalogado")
    added = set(after) - set(before)
    missing = set(before) - set(after)
    return {
        "pre": classify(before, before),
        "post": classify(after, after),
        "documents": classify(after, docs),
        "books": classify(after, books),
        "both": classify(after, docs | books),
        "ocr": classify(after, ocr),
        "word": classify(after, word),
        "other_new": classify(after, added - docs - books),
        "removed": len(missing),
        "lost_content": sum(
            status in AVAILABLE and after.get(s) not in AVAILABLE for s, status in before.items()
        ),
        "recovered_content": sum(
            status not in AVAILABLE and after.get(s) in AVAILABLE for s, status in before.items()
        ),
        "nominal_hints": len(names),
    }


def coverage(home=ROOT, source=PREV):
    prior, before = read_snapshot(source)
    current, after = read_snapshot(home)
    if current["postgres"] != prior["postgres"] or current["fisico"] != prior["fisico"]:
        raise ValueError("Los cortes físicos no coinciden")

    def lot(key):
        group = load(source / "inventory" / "lots" / (key + ".json"))
        if not group or len(group) != len(set(group)) or not all(KEY.fullmatch(s) for s in group):
            raise ValueError("Lote no verificable.")
        return set(group)

    def derived(name):
        return {p.stem for p in (home / name).glob("*.json") if KEY.fullmatch(p.stem)}

    with closing(_readonly(home / "corpus" / "archive_hints.sqlite")) as db:
        if tuple(db.execute("select stamp from meta").fetchone()) != (
            current["version"]["corpus"],
        ):
            raise ValueError("El localizador corresponde a otro corte.")
        names = {
            s for (s,) in db.execute("select distinct sha256 from locators where origin='name'")
        }
    report = compare(
        before,
        after,
        lot("04_documental"),
        lot("05_tablas"),
        derived("ocr"),
        derived("docx"),
        names,
    )
    inspection = load(home / "ocr-summary.json")
    report.update(
        physical=current["fisico"]["huellas"],
        global_pre=prior["corpus_global"],
        global_post=current["corpus_global"],
        pages=inspection["processed"],
        pdf_total=inspection["selected"],
        pdf_checked=inspection["inspected"]["inspected"],
    )
    return report


def markdown(report):
    def n(x):
        return f"{x:,}".replace(",", ".")

    def pct(x):
        return f"{100 * x / report['physical']:.2f}".replace(".", ",") + " %"

    def row(label, group):
        arr = report[group]
        return (
            "| "
            + label
            + " | "
            + " | ".join(
                n(arr[k])
                for k in ("total", "catalogued", "originals", "partial", "references", "unindexed")
            )
            + " |"
        )

    initial, final, added = (report[k] for k in ("pre", "post", "both"))
    pages = report["pages"]
    continuity = (
        "Se conservan las fuentes anteriores y todas las que aportaban contenido "
        "siguen representadas."
        if not report["removed"] and not report["lost_content"]
        else f"Faltan {n(report['removed'])} originales del catálogo previo. "
        f"Dejaron de aportar contenido {n(report['lost_content'])}."
    )
    lines = [
        "# FIAGA · Cobertura documental y tabular de la Ola 5",
        "",
        f"El archivo universitario tiene **{n(report['physical'])} archivos únicos**. "
        f"Con el índice de la Ola 5, **{n(final['evidence'])} aportan contenido revisable**, "
        f"frente a {n(initial['evidence'])} en la Ola 4. La cobertura pasó del "
        f"{pct(initial['evidence'])} al {pct(final['evidence'])}.",
        "",
        "| Cobertura del archivo | Ola 4 | Ola 5 |",
        "|---|---:|---:|",
        f"| Catalogados | {n(initial['catalogued'])} | {n(final['catalogued'])} |",
        f"| Con pasajes directos | {n(initial['originals'])} | {n(final['originals'])} |",
        f"| Con extractos de contenido | {n(initial['partial'])} | {n(final['partial'])} |",
        f"| Solo localización | {n(initial['references'])} | {n(final['references'])} |",
        f"| Presencia en vectores | {n(initial['indexed'])} | {n(final['indexed'])} |",
        "",
        "## Lotes examinados",
        "",
        "| Lote | En selección | En catálogo | Lectura del original | Extracto con datos "
        "| Solo referencia | Sin pasajes |",
        "|---|---:|---:|---:|---:|---:|---:|",
        row("Documentos", "documents"),
        row("Libros", "books"),
        row("Ambos", "both"),
        "",
        f"De los {n(added['total'])} originales seleccionados, {n(added['evidence'])} "
        f"aportan contenido. Los {n(added['references'])} extractos que solo ayudan a "
        "localizar referencias quedan fuera de esa cifra.",
        "",
        "## Estado de las fuentes sin pasajes",
        "",
        "| Motivo | Documentos | Libros |",
        "|---|---:|---:|",
    ]
    labels = {
        "no_catalogado": "Sin catalogar",
        "excluded_pii": "Restringido sin extracto indexado",
        "needs_ocr": "Pendiente de OCR",
        "error": "Error de lectura",
        "pending_conversion": "Pendiente de conversión",
        "extraido_sin_vectores": "Extraído sin vectores",
        "unsupported": "Formato sin soporte",
        "excluded_format": "Formato excluido",
    }
    for reason, value in added["states"].items():
        if reason not in INDEXED and value:
            a, b = (report[k]["states"].get(reason, 0) for k in ("documents", "books"))
            lines.append(f"| {labels.get(reason, reason)} | {n(a)} | {n(b)} |")
    lines.extend(
        [
            "",
            "## Documentos recuperados",
            "",
            "Este detalle forma parte del lote documental. Las filas no se suman de nuevo. "
            f"Para asignar el tiempo disponible de OCR se examinaron "
            f"{n(report['pdf_checked'])} de los {n(report['pdf_total'])} PDF, "
            "con prioridad para instrumentos contractuales y documentos breves.",
            "",
            "| Método | Procesados | En catálogo | Lectura del original | Extracto con datos "
            "| Solo referencia | Sin pasajes |",
            "|---|---:|---:|---:|---:|---:|---:|",
            row("OCR de PDF", "ocr"),
            row("Rescate DOCX", "word"),
            "",
            f"Se transcribieron {n(pages['transcribed'])} de las {n(pages['requested'])} "
            f"páginas elegidas. Se detectaron {n(pages['blank'])} páginas en blanco. "
            f"No se obtuvo texto en {n(pages['failed'])} por fallos de lectura. "
            "El OCR exige revisión. Las páginas con lectura fallida o incompleta "
            "requieren cotejo. En DOCX se verificó la integridad del cuerpo XML recuperado. "
            "Esta comprobación no reconstruye las imágenes, las firmas ni los objetos incrustados.",
            "",
            "## Índice completo de FIAGA",
            "",
            "| Métrica | Ola 4 | Ola 5 |",
            "|---|---:|---:|",
        ]
    )
    for field, label in (
        ("documentos", "Documentos de catálogo"),
        ("vectorizados", "Vectorizados"),
        ("pasajes", "Pasajes vectorizados"),
        ("paginas", "Páginas del índice textual"),
    ):
        lines.append(
            f"| {label} | {n(report['global_pre'][field])} | {n(report['global_post'][field])} |"
        )
    lines.extend(
        [
            "",
            "La cobertura del archivo cuenta cada original una sola vez por huella. El total de "
            "FIAGA incluye otras colecciones y cuenta por separado los documentos derivados.",
            "",
            "## Controles y límites",
            "",
            f"- Se reutilizó el corte físico anterior. {continuity}",
            f"- Se localizaron {n(report['nominal_hints'])} originales por códigos en el nombre "
            "fuera del catálogo. Estas pistas no prueban hechos ni se cuentan como pasajes.",
            "- La verificación incluye las huellas de los archivos vectoriales, el vínculo "
            "del extracto con el original y la disponibilidad en una colección habilitada.",
            "- La precisión de búsqueda y los tiempos de respuesta se evalúan por separado "
            "con las PQRS de prueba.",
        ]
    )
    return "\n".join(lines) + "\n"


def audit_when_ready(home, inventory, timeout):
    """Esperar los índices de la copia. Nunca arrancar PostgreSQL ni reabrir los binarios."""
    folder = home / "corpus"
    out = home / "audit_post"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hints = folder / "archive_hints.sqlite"
        if (home / "vectors-stats.json").is_file() and hints.is_file():
            with closing(_readonly(hints)) as db:
                if tuple(db.execute("select stamp from meta").fetchone()) == (_stamp(folder),):
                    break
        time.sleep(10)
    else:
        raise TimeoutError("No terminaron los índices del lote.")
    print("Verificando documentos y vectores", flush=True)
    with building(out / "catalogo.sqlite") as db:
        catalog(db, folder)
    with building(out / "archivo.sqlite") as db:
        integrate(db, out, reuse=inventory)
    publish_report(out, reused=True)


if __name__ == "__main__":
    cmd = argparse.ArgumentParser(description=__doc__)
    cmd.add_argument("--wait", type=int, help="Esperar los índices y ejecutar la auditoría previa")
    cmd.add_argument("--inventory", type=Path, default=Path("D:/fiaga_ola3b/audit"))
    args = cmd.parse_args()
    if args.wait:
        audit_when_ready(ROOT, args.inventory, args.wait)
    result = coverage()
    save(ROOT / "coverage.json", result)
    report_file = ROOT / "Informe-auditoria.md"
    _private_file(report_file)
    report_file.write_text(markdown(result), encoding="utf8")
    print(json.dumps(result, ensure_ascii=False))
