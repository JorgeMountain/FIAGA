"""Carga incremental por huellas en la copia de trabajo. Revisa antes de guardar texto."""

import argparse
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.corpus_text import _save_extraction_outcome, extract_document_file
from pqrs_claro.financial_recovery import _digest
from pqrs_claro.wave2_archive import archive_record
from pqrs_claro.wave2_integrate import _block, _stores
from pqrs_claro.wave3_financial import (
    ROOT,
    _excluded,
    _flat,
    _physical_file,
    _private,
    _readonly,
    _stage,
)

BATCH = "archivo_4"
# Fragmentos a nivel de campo, sin conservar datos libres del encabezado.
_CODE = re.compile(
    r"(?<!\w)(?:CO1[._](?:PCCNTR|REQ)[._]\d{5,12}|"
    r"(?:ASCON|EDNOF|BUPPE|ALF)[ -]?\d{2,4}[-_/]\d{2,7}|"
    r"(?:contrato|convenio|pedido|orden de compra|orden de servicio|pedido SAP)"
    r"\s*(?:n(?:o|ro|[°º])?\.?)?\s*[:#-]?\s*"
    r"(?:(?:45|46|80)\d{8}|\d{2,8}[-/](?:19|20)\d{2}|"
    r"21\d{6}-\d{3,6}-(?:19|20)\d{2}))"
    r"(?!\w|[._/-]\d)",
    re.I,
)
_FACT = re.compile(
    r"\b(?:fecha (?:de (?:inicio|terminaci[oó]n|liquidaci[oó]n|suscripci[oó]n|firma)"
    r"(?: del (?:contrato|convenio))?|del acta de inicio)"
    r"\s*[:=-]?\s*(?:\d{1,2}[/.-]\d{1,2}[/.-](?:19|20)\d{2}|20\d\d-\d\d-\d\d)|"
    r"plazo (?:inicial|del contrato|del convenio|de ejecuci[oó]n)\s*[:=-]?\s*"
    r"\d{1,4} (?:d[ií]as|meses|a[nñ]os)|"
    r"valor (?:inicial|total|ejecutado|del contrato|del convenio|adicionado)"
    r"\s*[:=-]?\s*(?:COP\s*)?\$\s*\d{1,3}(?:\.\d{3})+(?:,\d{2})?)"
    r"(?!\w|[.,/-]\d)",
    re.I,
)
_PROCEDURE = re.compile(
    r"\b(?:acta de (?:inicio|liquidaci[oó]n|terminaci[oó]n|suspensi[oó]n|reinicio)"
    r"|convenio interadministrativo|contrato interadministrativo|informe de supervisi[oó]n"
    r"|acta de recibo final|orden de compra|comprobante de egreso|certificado presupuestal)\b",
    re.I,
)


def prepare(folder, archive, selection, extensions=("pdf", "docx"), *, pilot=BATCH):
    master = _stage(folder)
    requested = json.loads(selection.read_text(encoding="utf-8-sig"))
    if (
        not requested
        or len(requested) != len(set(requested))
        or any(not re.fullmatch("[a-f0-9]{64}", key) for key in requested)
    ):
        raise ValueError("Selección inválida o repetida.")
    grouped = defaultdict(list)
    stats = Counter(selected=len(requested))
    with closing(_readonly(master)) as m, closing(_readonly(archive)) as a:
        root = Path(
            m.execute("SELECT base_path FROM storage_roots WHERE root_id=?", (ROOT,)).fetchone()[0]
        )
        known = {r[0] for r in m.execute("select sha256 from documents")}
        for row in a.execute(
            "SELECT * FROM procedencias WHERE sha256 IN (SELECT value FROM json_each(?)) "
            "ORDER BY sha256,estado,id",
            (json.dumps(list(requested)),),
        ):
            grouped[row["sha256"]].append(row)
    if set(grouped) != set(requested):
        raise ValueError("La selección no corresponde al inventario.")
    records = []
    def validate(pair):
        sha, rows = pair
        if sha in known:
            return "known", []
        if any(_excluded(r) for r in rows):
            return "reserved_alias", []
        if rows[0]["estado"] != "copiado" or rows[0]["extension"] not in extensions:
            return "other", []
        src = _physical_file(root, rows[0], sha)
        checked = []
        for r in rows:
            if Path(r["ruta_destino"]).resolve() != src:
                raise ValueError("Alias incorrecto en el espejo.")
            rec = archive_record(r, root)
            checked.append(
                replace(
                    rec, ext=rows[0]["extension"], source_tags={**rec.source_tags, "pilot": pilot}
                )
            )
        return None, checked

    with ThreadPoolExecutor(max_workers=6) as pool:
        for reason, checked in pool.map(validate, grouped.items()):
            if reason:
                stats[reason] += 1
            records.extend(checked)
            if len(records) // 1000 != (len(records) - len(checked)) // 1000:
                print("Rutas comprobadas", len(records), flush=True)
    if records:
        with CorpusCatalog(master) as catalog:
            run = catalog.start_ingest_run(ROOT)
            result = catalog.upsert_records(
                root_id=ROOT,
                run_id=run,
                records=records,
                deactivate_missing=False,
                commit_every=len(records) + 1,
            )
            if result["errors_count"] or result["locations_deactivated"]:
                catalog.conn.rollback()
                raise ValueError("Revisar lote antes de publicar.")
            catalog.finish_ingest_run(run, ROOT, result)
            stats.update(result)
    return dict(stats)


def fragments(pages):
    data = []
    seen = set()
    has_code = has_fact = False
    for page in pages:
        if page.needs_review or page.method != "native":
            continue
        for n, line in enumerate(page.literal_text.splitlines(), 1):
            if len(line) > 6000:
                continue
            for rx in (_CODE, _FACT, _PROCEDURE):
                for match in rx.finditer(line):
                    value = match[0]
                    if value in seen or _private(value, _flat(value)):
                        continue
                    seen.add(value)
                    has_code |= rx is _CODE
                    has_fact |= rx is _FACT
                    data.append(f"Página {page.page_no}, línea {n} · {value}")
                    if len(data) >= 45:
                        break
                if len(data) >= 45:
                    break
            if len(data) >= 45:
                break
        if len(data) >= 45:
            break
    if not has_code and not has_fact:
        return (), "sin_datos"
    return data, "evidencia" if has_fact else "localizador"


def _extract(task):
    did, sha, ext, title, base, rel, dest = task
    origin = (Path(base) / rel).resolve()
    if not origin.is_relative_to(Path(base).resolve()) or _digest(origin) != sha:
        raise ValueError("No se verificó un original.")
    doc = extract_document_file(doc_id=did, sha256=sha, ext=ext, file_path=origin)
    if not (
        _private(title, _flat(title))
        or any(_private(p.literal_text, _flat(p.literal_text)) for p in doc.pages)
    ):
        return doc, None
    lines, kind = fragments(doc.pages)
    path = None
    if lines:
        path = Path(dest) / f"FIAGA-4-{sha[:20]}.txt"
        payload = f"SHA-256 original {sha}\nCampos independientes para revisión.\n\n"
        path.write_text(payload + "\n".join(lines) + "\n", encoding="utf-8")
    entry = dict(
        source_id=did,
        source_sha=sha,
        filename=path.name if path else None,
        sha256=_digest(path) if path else None,
        tipo=kind,
        campos=len(lines),
    )
    return None, entry


def extract(folder, workers):
    _stage(folder)
    dest = folder.parent / "batch"
    dest.mkdir(exist_ok=True)
    counts = Counter()
    with _stores(folder) as (m, t, _):
        rows = m.execute(
            """SELECT DISTINCT d.doc_id,d.sha256,d.ext,d.title,r.base_path,
           l.storage_path FROM documents d JOIN document_locations l USING(doc_id)
           JOIN storage_roots r USING(root_id)
           WHERE json_extract(l.source_tags_json,'$.pilot')=?
           AND d.lane IN ('documental','normative')
           AND d.sensitivity!='restricted_pii' AND l.is_active=1 AND d.extract_status='pending'
           ORDER BY d.doc_id""",
            (BATCH,),
        ).fetchall()
        if not rows or len(rows) != len({r[0] for r in rows}):
            raise ValueError("Revisar fuentes de carga.")
        print("Extracción", len(rows), flush=True)
        with ProcessPoolExecutor(max_workers=workers) as pool:
            jobs = [(*r, str(dest)) for r in rows]
            for pos in range(0, len(jobs), 200):
                pending = []
                for doc, entry in pool.map(_extract, jobs[pos : pos + 200], chunksize=3):
                    if entry:
                        counts[entry["tipo"]] += 1
                        pending.append(entry)
                        _block(m, entry["source_id"])
                    else:
                        counts[doc.status] += 1
                        counts["blocks"] += _save_extraction_outcome(m, t, doc)
                part = dest / ("slice-" + rows[pos][0] + ".json")
                part.write_text(json.dumps(pending), encoding="utf8")
                t.commit()
                m.commit()
                print("Avance", min(pos + 200, len(jobs)), dict(counts), flush=True)
        manifests = [
            v for f in sorted(dest.glob("slice-*.json")) for v in json.loads(f.read_text())
        ]
        (dest / "manifest.json").write_text(json.dumps(manifests), encoding="utf8")
    return dict(counts)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["prepare", "extract", "both"])
    cli.add_argument("folder", type=Path)
    cli.add_argument("--inventory", type=Path, required=True)
    cli.add_argument("--selection", type=Path)
    cli.add_argument("--workers", type=int, default=6)
    args = cli.parse_args()
    folder = args.folder.resolve()
    for action in ("prepare", "extract"):
        if args.action in {action, "both"}:
            if action == "prepare":
                result = prepare(
                    folder, args.inventory, args.selection or folder.parent / "inventory/batch.json"
                )
            else:
                result = extract(folder, args.workers)
            print(json.dumps(result), flush=True)
            (folder.parent / f"{action}-4.json").write_text(json.dumps(result), encoding="utf8")


if __name__ == "__main__":
    main()
