"""Repite la redacción parcial con la misma extracción y las constancias verificadas, sin red."""

import argparse
import hashlib
import json
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from pqrs_claro.annexes import plan_annexes
from pqrs_claro.config import Settings
from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_vectors import index_signature, preload_index
from pqrs_claro.directed_search import followup_query
from pqrs_claro.draft_engine import _supports
from pqrs_claro.draft_service import _secop_partial_state
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.pool_drafts import _draft_result, _source_result
from pqrs_claro.source_context import build_source_requests
from pqrs_claro.source_library import SourceLibrary, make_chunks
from pqrs_claro.tabular_answers import FieldPreparation, attach_tables, report_for_attachment
from pqrs_claro.unified_retriever import UnifiedRetriever


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class _FrozenSecop:
    """El hallazgo ya contiene el log y la cita contrastados con la biblioteca copiada."""

    staged = ()

    @staticmethod
    def preview(request, finding):
        if request["id"] != finding["request_id"]:
            raise ValueError("La constancia pertenece a otra petición.")
        return finding


def _elapsed(start):
    return round((time.perf_counter() - start) * 1000, 2)


def _diagnose(candidates, request, omitted):
    if any(
        c.get("collection_id") not in request["allowed_collection_ids"]
        or c.get("sha256") in omitted
        or c.get("case_id") not in (None, request["case_id"])
        or c.get("origin_case_id") not in (None, request["case_id"])
        for c in candidates
    ):
        raise ValueError("La ampliación contiene evidencia fuera del alcance autorizado.")
    return {
        "passages": len(candidates),
        "documents": len({c["sha256"] for c in candidates}),
        "review": sum(bool(c.get("needs_review")) for c in candidates),
        "archive": sum(c["collection_id"] == "archivo-z-general" for c in candidates),
    }


def _field_probe(library, engine, request, raw_finding, control, input_sha, copy_sha, receipt):
    """Usa el mismo control de suficiencia que el recorrido y mide solo los pasos locales."""
    start = time.perf_counter()
    prep = FieldPreparation(library, _FrozenSecop(), receipt, input_sha)
    feedback = prep.preview(request, raw_finding)
    # followup_query proporciona las anclas reales y delega en field_followup.
    query = followup_query(request, raw_finding, feedback=feedback)
    preview_ms = _elapsed(start)
    if not feedback.get("matrix") or not feedback.get("verified_secop") or not query:
        raise ValueError("Falta la matriz conciliada, la consulta dirigida o la constancia.")
    start = time.perf_counter()
    result = engine.retrieve(
        query,
        limit=24,
        case_id=request["case_id"],
        allowed_collection_ids=request["allowed_collection_ids"],
        reference_date=request["reference_date"],
        input_sha=input_sha,
        use_ai_planner=False,
        use_ai_reranker=False,
    )
    retrieval_ms = _elapsed(start)
    if result.diagnostics.get("vector_search", {}).get("status") != "ready":
        raise ValueError("La recuperación dirigida no usó el índice vectorial.")
    candidates = list(result.candidates)
    before = _diagnose(candidates, request, {input_sha, copy_sha})
    start = time.perf_counter()
    admissible = prep.filter_followup(request, feedback, candidates)
    filter_ms = _elapsed(start)
    after = _diagnose(admissible, request, {input_sha, copy_sha})
    if any(c not in candidates for c in admissible):
        raise ValueError("El filtro agregó pasajes ajenos a la recuperación.")
    # Los candidatos no pasan a ser hechos sin la revisión del lector.
    start = time.perf_counter()
    finished = prep.finish(request, raw_finding)
    finish_ms = _elapsed(start)
    if (
        finished.get("field_review") != feedback
        or finished.get("tabular_result") != control["tabular_result"]
        or _source_result(finished) != _source_result({**control, "field_review": feedback})
        or _draft_result(request, finished, _secop_partial_state(request, finished))
        != _draft_result(request, control, _secop_partial_state(request, control))
    ):
        raise ValueError("La revisión alteró los datos de control, las citas o el borrador.")
    return dict(
        point=request["label"],
        fields={
            name: {k: row[k] for k in ("state", "reported_rows", "rows", "columns") if k in row}
            for name, row in feedback["fields"].items()
        },
        matrix=feedback["matrix"],
        verified_secop=feedback["verified_secop"],
        retrieved=before,
        admitted=after,
        preview_ms=preview_ms,
        retrieval_ms=retrieval_ms,
        filter_ms=filter_ms,
        finish_ms=finish_ms,
        local_ms=round(preview_ms + retrieval_ms + filter_ms + finish_ms, 2),
        unchanged=True,
    )


def _field_report(library, case, source, pilot, scope, frozen, review_archive):
    """Solo emite métricas. La búsqueda usa el escrito R01 y descarta también la copia."""
    cutoff = read(pilot / "R01-reference.json")["cutoff"]
    allowed = read(pilot / "scope.json")
    if not source.get("sha256") or not set(scope).issubset(allowed):
        raise ValueError("No coinciden la muestra o las colecciones autorizadas.")
    corp = library.corpus.corpus_dir
    start = time.perf_counter()
    signature = index_signature(corp)
    if signature["status"] != "ready" or preload_index(corp, None) != "ready":
        raise ValueError("Se requiere un índice de recuperación vigente.")
    report = dict(preload_ms=_elapsed(start), network_calls=0, model_calls=0, scenarios={})
    scenarios = {"linked": scope}
    archive = "archivo-z-general"
    if review_archive:
        if archive not in allowed or archive in scope:
            raise ValueError("El piloto no permite esta ampliación de colecciones.")
        scenarios["with_archive"] = [*scope, archive]
    with UnifiedRetriever(corp) as engine:
        for name, collections in scenarios.items():
            if name == "with_archive":
                # Solo en la biblioteca temporal después de verificar los anexos originales.
                library.link_collections(case["id"], [archive], extend=True)
            if set(library.linked_collections(case["id"])) != set(collections):
                raise ValueError("El ámbito de la copia cambió.")
            reqs = build_source_requests(
                case, allowed_collection_ids=collections, reference_date=cutoff
            )
            findings = []
            for req in reqs:
                baseline, control = frozen[req["id"]]
                summary = control["tabular_result"]
                if summary["end"] != cutoff:
                    raise ValueError("La fecha de corte de la matriz y el piloto no coincide.")
                receipt = None if summary.get("provisional") else cutoff
                findings.append(
                    _field_probe(
                        library,
                        engine,
                        req,
                        baseline,
                        control,
                        source["sha256"],
                        case["sha256"],
                        receipt,
                    )
                )
            report["scenarios"][name] = dict(collections=len(collections), points=findings)
    if index_signature(corp) != signature:
        raise ValueError("El índice cambió durante la revisión.")
    return report


def replay(previous, pilot, output, *, review_fields=False, review_archive=False):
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
        frozen = {}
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
            original = finding
            finding = attach_tables(library, req, finding, input_sha=case["sha256"])
            frozen[req["id"]] = (original, finding)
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
        extra = None
        if review_fields or review_archive:
            extra = _field_report(library, case, source, pilot, scope, frozen, review_archive)
        output.mkdir(parents=True)
        if extra:
            (output / "revision-campos.json").write_text(
                json.dumps(extra, indent=2, ensure_ascii=False), encoding="utf-8"
            )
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
    cli.add_argument(
        "--review-fields",
        action="store_true",
        help="Evalúa la consulta local dirigida y verifica invariancia.",
    )
    cli.add_argument(
        "--review-archive",
        action="store_true",
        help="Incluye --review-fields y otra pasada con el archivo autorizado del piloto.",
    )
    args = cli.parse_args()
    replay(
        args.previous,
        args.pilot,
        args.output,
        review_fields=args.review_fields,
        review_archive=args.review_archive,
    )
