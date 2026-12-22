"""Repite la redacción parcial con la misma extracción y las constancias verificadas, sin red."""

import argparse
import hashlib
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from pqrs_claro.annexes import plan_annexes
from pqrs_claro.config import Settings
from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.draft_engine import _supports
from pqrs_claro.draft_service import _secop_partial_state
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.pool_drafts import _draft_result, _source_result
from pqrs_claro.source_context import build_source_requests
from pqrs_claro.source_library import SourceLibrary, make_chunks
from pqrs_claro.tabular_answers import attach_tables, report_for_attachment


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def replay(previous, pilot, output):
    settings = Settings.load()
    if output.exists():
        raise FileExistsError("Utilice un directorio nuevo para la prueba.")
    local = previous / "local"
    raw = read(previous / "result.json")
    ident = read(previous / "identification.json")
    source = read(pilot / "R01.json")
    raw_points = {p["label"]: p for p in source["identification"]["requests"]}
    cid = read(previous / "info.json")["case"]
    with closing(
        sqlite3.connect((local / "expedientes.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        case = json.loads(db.execute("SELECT body FROM cases WHERE id=?", (cid,)).fetchone()[0])
    identified = []
    for point in ident["requests"]:
        original = raw_points[point["label"]]
        if not all(
            " ".join(part["quote"].split())
            in " ".join(" ".join(r["quote"] for r in original["source_refs"]).split())
            for part in point["source_refs"]
        ):
            # La identificación previa puede incluir el encabezado del bloque.
            if not any(
                " ".join(original["description"].split())[:55] in " ".join(r["quote"].split())
                for r in point["source_refs"]
            ):
                raise ValueError("No se acreditó la misma pregunta del piloto.")
        identified.append({**point, "description": point["text"]})
    if [p["label"] for p in identified] != ["33", "34"]:
        raise ValueError("La prueba necesita el mismo par de consultas.")
    case["identification"] = {**ident, "requests": identified}
    with tempfile.TemporaryDirectory() as sandbox:
        folder = Path(sandbox)
        with (
            closing(
                sqlite3.connect(
                    (local / "biblioteca.sqlite").resolve().as_uri() + "?mode=ro", uri=True
                )
            ) as src,
            closing(sqlite3.connect(folder / "biblioteca.sqlite")) as copy,
        ):
            src.backup(copy)
        shutil.copytree(local / "library", folder / "library")
        library = SourceLibrary(
            folder, PDFExtractor(), corpus=UnifiedCorpusBridge(settings.resolved_corpus_dir)
        )
        before = library.linked_collections(cid)
        if set(before) != set(raw["allowed_collection_ids"]):
            raise ValueError("El ámbito de la prueba anterior cambió.")
        library.link_collections(cid, ["matrices-y-controles"], extend=True)
        scope = library.linked_collections(cid)
        reqs = build_source_requests(case, allowed_collection_ids=scope)
        rows = []
        results = []
        for req in reqs:
            previous_row = next(row for row in raw["requests"] if row["id"] == req["id"])
            logs = previous_row["secop_lookups"]
            entry = next(log for log in logs if log["status"] == "verified")
            loaded = library.get(entry["source_id"], cid)
            support = make_chunks(loaded["source"], loaded["pages"])[0]
            if not any(
                s["chunk_id"] == support["chunk_id"] and s["quote"] == support["quote"]
                for s in previous_row["sources"]
            ):
                raise ValueError("Cambió el soporte de SECOP II.")
            finding = dict(
                request_id=req["id"],
                status="needs_evidence",
                secop_pending=True,
                supports=[{**support, "role": "fact"}],
                secop_lookups=logs,
                missing=[dict(description=entry["message"])],
            )
            finding = attach_tables(library, req, finding, input_sha=case["sha256"])
            if not finding.get("tabular_result"):
                raise ValueError(f"Sin análisis verificado para {req['label']}.")
            _supports(req, finding)
            report = report_for_attachment(library, cid, finding["supports"][0])
            state = _secop_partial_state(req, finding)
            result = _draft_result(req, finding, state)
            if not result["answer"] or not result["gaps"]:
                raise ValueError("El borrador debe conservar los faltantes.")
            rows.append({**previous_row, **_source_result(finding), **result})
            refs = [r["excel_row_num"] for r in report["rows"] if not r["reason"]]
            results.append(
                dict(
                    point=req["label"],
                    answer=result["answer"],
                    gaps=result["gaps"],
                    matrix=finding["tabular_result"],
                    included_rows=refs,
                    secop=entry["listing"],
                    groups=len(report["groups"]),
                    origin_sha=report["sha256"],
                )
            )
        plan = plan_annexes(library, cid, rows, flow="pool")
        attachments = {}
        for entry in plan.select(plan.defaults):
            payload = plan.read(entry["source_id"])
            assert hashlib.sha256(payload).hexdigest() == entry["sha256"]
            attachments[entry["filename"]] = payload
        print("Anexos", list(attachments), plan.notices)
        if not any(name.startswith("Matriz-") for name in attachments):
            raise ValueError("No se pudo verificar el anexo de matriz.")
        output.mkdir(parents=True)
        for name, payload in attachments.items():
            (output / Path(name).name).write_bytes(payload)
        audit = dict(
            results=results,
            network_calls=0,
            model_calls=0,
            previous_scope=before,
            scope=scope,
            artifacts={k: hashlib.sha256(v).hexdigest() for k, v in attachments.items()},
        )
        (output / "resultado.json").write_text(
            json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print([(r["point"], r["secop"]["count"], r["matrix"]["totals"]) for r in results])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("previous", type=Path)
    cli.add_argument("pilot", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    replay(args.previous, args.pilot, args.output)
