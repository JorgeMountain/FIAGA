"""Segunda lectura del archivo institucional por indicios de expedientes completos."""

import argparse
import json
import re
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.wave2_archive import archive_record
from pqrs_claro.wave3_financial import ROOT, _excluded, _flat, _physical_file, _readonly, _stage

BATCH = "expedientes_3b"
_YEAR = re.compile(r"(?:202[4-6]|(?:ascon|ednof|buppe)[ _-]?2[4-6][_-])", re.I)
_PRE = re.compile(
    r"conven|interadmin|contrat|pr[oó]rroga|minuta|modific|otros[ií]|p[oó]liza|liquid|"
    r"alf[0-9 _-]|inicio|suspens|reinicio|ejecuci|supervis|PCCNTR|adici[oó]n|garant|"
    r"desembolso|compromiso|4600\d{6}|2134000\d[_-]\d{4}[_-]202",
    re.I,
)
_PERSONAL = re.compile(
    r"\b(?:vida|rut|certificado bancario|antecedentes|seguridad social|pension|medica|"
    r"contraloria general|factura|sarlaft|n[oó]mina|pasaporte|estudiante|datos personales|"
    r"salud|cedula|cotizante|certificaci[oó]n bancaria|certibanc|eps|planilla|"
    r"disciplinarios|incapacidad|pqrs|derecho de peticion)\b"
)
_TYPE = re.compile(
    r"\b(?:acta (?:de )?(?:inicio|reinicio|suspension|liquidacion|cierre|compromiso)|"
    r"liquidacion financiera|prorroga|adicion|otrosi|modificacion (?:al|de|del)|"
    r"informe (?:de )?(?:supervision|ejecucion)|minuta|convenio|contrato interadmin\w*|"
    r"interadministrativ\w*)\b"
)
_KEY = re.compile(
    r"CO1[_. -]PCCNTR[_. -]\d{5,12}|(?:^|[^0-9])(?:4600[0-9]{6}|"
    r"2134000[0-9][ _-]\d{4}[ _-]202[4-6])(?!\d)",
    re.I,
)
_NOISE = re.compile(
    r"\b(?:poliza de salud|cps|contratista|laboral|contrato ps|contratos ps|"
    r"prestacion de servicios|hoja de vida|estampillas|registro presupuestal|"
    r"contrato de servicios|contrato de prestacion)\b"
)


def signal(path):
    stem = path.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    if not _PRE.search(stem):
        return ""
    name = _flat(stem)
    if _PERSONAL.search(name) or _NOISE.search(name):
        return ""
    if _KEY.search(stem):
        return "id"
    if not _YEAR.search(path):
        return ""
    if re.search(r"\balf *(?:\d{2,5})\b", name):
        return "liquidacion"
    if _TYPE.search(name):
        return "instrumento"
    if re.search(r"\b(?:contrato|poliza|garantia|contratos|garantias)\b", name) and (
        re.search(r"interadmin|convenio|ascon|ednof|buppe|secop|[ ._]dnp[ ._]|pccntr", path, re.I)
        and not re.search(r"contrataci[oó]n ps|contratacion_ps", path, re.I)
    ):
        return "complemento"
    return ""


def select(folder, archive):
    with closing(_readonly(_stage(folder))) as m, closing(_readonly(archive)) as db:
        known = {r[0] for r in m.execute("select sha256 from documents")}
        scores = {}
        for sha, path in db.execute("""select sha256,ruta_original from procedencias
            where prioridad=4 and sensible=0 and extension in ('pdf','docx','doc','xlsx')
            and bytes>0"""):
            if kind := signal(path):
                scores.setdefault(sha, kind)
        stats = Counter(candidates=len(scores), known=len(set(scores) & known))
        grouped = defaultdict(list)
        for row in db.execute(
            """select * from procedencias where sha256 in (select value from json_each(?))
                              order by sha256,estado,id""",
            (json.dumps(sorted(scores.keys() - known)),),
        ):
            grouped[row["sha256"]].append(row)
        ids = {}
        for sha, rows in grouped.items():
            if (
                any(
                    _excluded(r) or _PERSONAL.search(_flat(r["ruta_original"].split("\\")[-1]))
                    for r in rows
                )
                or rows[0]["estado"] != "copiado"
            ):
                stats["reserved"] += 1
                continue
            if rows[0]["extension"] not in ("pdf", "docx", "doc", "xlsx"):
                stats["format"] += 1
                continue
            ids[sha] = scores[sha]
            stats[scores[sha]] += 1
            stats[rows[0]["extension"]] += 1
            stats["bytes"] += rows[0]["bytes"]
        stats["selected"] = len(ids)
        (folder.parent / "selected.json").write_text(
            json.dumps(ids, sort_keys=True), encoding="utf8"
        )
        return stats


def prepare(folder, archive, *, treasury=False):
    master = _stage(folder)
    ids = json.loads((folder.parent / "selected.json").read_text(encoding="utf8"))
    with closing(_readonly(master)) as m, closing(_readonly(archive)) as db:
        root = Path(
            m.execute("SELECT base_path FROM storage_roots WHERE root_id=?", (ROOT,)).fetchone()[0]
        )
        known = {r[0] for r in m.execute("select sha256 from documents")}
        if treasury:
            source = json.loads(
                (folder.parent / "audit/treasury_candidates.json").read_text(encoding="utf8")
            )
            ids = {sha: "tesoreria" for sha in source if sha not in known}
        if set(ids) & known:
            raise ValueError("La selección contiene documentos ya catalogados.")
        grouped = defaultdict(list)
        for row in db.execute(
            "select * from procedencias where sha256 in (select value from json_each(?)) "
            "order by sha256,estado,id",
            (json.dumps(list(ids)),),
        ):
            grouped[row["sha256"]].append(row)
        if set(grouped) != set(ids):
            raise ValueError("Selección incoherente.")
        records = []
        for sha, rows in grouped.items():
            if (
                any(_excluded(r) for r in rows)
                or rows[0]["estado"] != "copiado"
                or (not treasury and not any(signal(r["ruta_original"]) for r in rows))
            ):
                raise ValueError("El inventario cambió.")
            path = _physical_file(root, rows[0], sha)
            for row in rows:
                if Path(row["ruta_destino"]).resolve() != path:
                    raise ValueError("Alias no verificado.")
                rec = archive_record(row, root)
                records.append(
                    replace(
                        rec,
                        ext=rows[0]["extension"],
                        doc_family_hint=("financial_candidate" if treasury else "contract_record")
                        if rows[0]["extension"] not in ("xlsx", "xls")
                        else None,
                        source_tags={**rec.source_tags, "pilot": BATCH, "signal": ids[sha]},
                    )
                )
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
            raise ValueError("Lote incompleto.")
        catalog.finish_ingest_run(run, ROOT, result)
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["select", "prepare", "treasury"])
    p.add_argument("folder", type=Path)
    p.add_argument("archive", type=Path)
    args = p.parse_args()
    result = (
        select(args.folder.resolve(), args.archive)
        if args.action == "select"
        else prepare(args.folder.resolve(), args.archive, treasury=args.action == "treasury")
    )
    print(json.dumps(result))
    (args.folder.parent / (args.action + "-3b.json")).write_text(
        json.dumps(result), encoding="utf8"
    )


if __name__ == "__main__":
    main()
