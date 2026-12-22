"""Comprobar la nueva generación del corpus frente al mismo inventario de la Ola 5."""

import argparse
import json
from contextlib import closing
from pathlib import Path

from pqrs_claro.corpus_vectors import _stamp
from pqrs_claro.financial_recovery import _digest
from pqrs_claro.wave3_financial import _readonly
from scripts.wave5_ocr_audit import AVAILABLE, INDEXED, audit_when_ready, classify, read_snapshot
from scripts.wave6_ocr import census, load


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def norms(work):
    folder = work / "corpus"
    current = _stamp(folder)
    source = folder / "normativa_estructurada.sqlite"
    report = read(work / "norm-stats.json")["norm_v2_report"]["verification"]
    if not report["passed"]:
        raise ValueError("Falló la verificación normativa.")
    with closing(_readonly(source)) as db, closing(_readonly(folder / "corpus_text.sqlite")) as tx:
        total = db.execute("SELECT COUNT(*) FROM norm_units").fetchone()[0]
        if not total or total != report["checks"]["meta"]["total_units"]:
            raise ValueError("Cambió el número de unidades normativas")
        pages = {}
        checked = 0
        for doc, page, a, b, txt in db.execute("""
            SELECT source_id,page,line_start,line_end,literal_text
            FROM norm_unit_segments ORDER BY source_id,page"""):
            key = doc, page
            if key not in pages:
                row = tx.execute(
                    "SELECT literal_text FROM document_pages WHERE doc_id=? AND page_no=?", key
                ).fetchone()
                if not row:
                    raise ValueError("Falta una página normativa")
                pages[key] = row[0].splitlines(True)
            if a < 1 or b < a or b > len(pages[key]) or "".join(pages[key][a - 1 : b]) != txt:
                raise ValueError("El segmento normativo se aparta de la página literal")
            checked += 1
        if checked != report["checks"]["meta"]["total_segments"]:
            raise ValueError("Faltan segmentos normativos.")
    result = dict(
        stamp=current, units=total, segments=checked, verified=True, sha256=_digest(source)
    )
    (work / "norm-verification.json").write_text(json.dumps(result), encoding="utf8")
    return result


def contrast(before, after, selected):
    if set(before) != set(after):
        raise ValueError("El inventario de originales cambió.")
    if (
        not selected
        or not selected <= set(before)
        or any(before[k] != "needs_ocr" for k in selected)
    ):
        raise ValueError("El lote incluye fuentes que no eran pendientes de lectura.")
    lost = {s for s in before if before[s] in AVAILABLE and after[s] not in AVAILABLE}
    disappeared = {s for s in before if before[s] in INDEXED and after[s] not in INDEXED}
    if lost or disappeared:
        raise ValueError("Se perdió contenido anterior.")
    changed = sum(before[s] != after[s] for s in before if s not in selected)
    if changed:
        raise ValueError(f"Cambiaron {changed} fuentes ajenas al lote.")
    return dict(
        pre=classify(before, before),
        post=classify(after, after),
        ocr=classify(after, selected),
        lost_content=len(lost),
        lost_indexed=len(disappeared),
        changed_elsewhere=changed,
    )


def audit(work, inventory):
    folder = work / "corpus"
    prev = Path(read(folder / "origen.json")["source"]).parent
    current = _stamp(folder)
    verify = read(work / "verify-stats.json")
    vectors = read(work / "vectors-stats.json")
    derived = read(work / "derived-6.json")
    large = read(work / "large-5.json")
    if not all(
        x == current for x in (verify["stamp"], derived["stamp"], large["stamp"], vectors["source"])
    ):
        raise ValueError("Los índices proceden de generaciones distintas.")
    if any(
        verify[k]["pii_leaks"] or verify[k]["integrity"] != "ok"
        for k in ("master", "sheets", "text")
    ):
        raise ValueError("Falló la comprobación de integridad o permisos")
    if (
        verify["text"]["blocks_indexed"] != verify["text"]["literal_blocks_verified"]
        or verify["cross"]["invalid"]
        or verify["cross"]["mismatch"]
    ):
        raise ValueError("Faltan cotejos literales o hay derivaciones incorrectas")
    norm = norms(work)
    if (
        vectors["counts"]["normative"] != norm["units"]
        or vectors["counts"]["documental"] != verify["text"]["blocks_indexed"]
    ):
        raise ValueError("El total de vectores no coincide con los índices.")
    if not (work / "audit_post/summary.json").exists():
        audit_when_ready(work, inventory, 60)
    prior, before = read_snapshot(prev)
    summary, after = read_snapshot(work)
    if summary["version"]["corpus"] != current or _stamp(folder) != current:
        raise ValueError("Cambió el corpus o el inventario.")
    if any(summary[k] != prior[k] for k in ("postgres", "fisico")):
        raise ValueError("La auditoría se refiere a otro corte.")
    items = census(work)
    coverage = contrast(before, after, {r["sha"] for r in items})
    expected = {
        "direct": "original_indexado",
        "localizador": "referencia",
        "no_text": "needs_ocr",
        "sin_datos": "excluded_pii",
    }
    for item in items:
        cert = load(work / "receipts" / (item["sha"] + ".json.gz"))
        if expected[cert["kind"]] != after[item["sha"]]:
            raise ValueError("El acceso efectivo no coincide con el resultado de la revisión.")
    if coverage["pre"] != read(prev / "coverage.json")["post"]:
        raise ValueError("Se alteró el punto de partida.")
    result = dict(coverage, stamp=current)
    (work / "coverage.json").write_text(json.dumps(result, indent=2), encoding="utf8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("inventory", type=Path)
    options = parser.parse_args()
    print(json.dumps(audit(options.work.resolve(), options.inventory.resolve())))
