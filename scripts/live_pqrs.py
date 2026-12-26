"""Piloto con la API real de FIAGA en una bandeja nueva. Datos de prueba privados."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import time
import unicodedata
from dataclasses import replace
from datetime import date
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from pqrs_claro.config import ROOT, Settings
from pqrs_claro.corpus_vectors import index_signature
from pqrs_claro.unified_app import create_unified_app
from pqrs_claro.unified_retriever import UNIFIED_RETRIEVER_VERSION
from scripts.assessment_snapshot import capture
from scripts.live_trace import LiveTrace

NOTE = "Simulación de evaluación aislada sobre un extracto. Sin aprobación ni envío de oficio."
ALIAS = re.compile("[A-Z]{1,4}[0-9]{1,3}")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def fingerprint(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _comparable(text):
    folded = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in folded if ch.isalnum())


def load_plan(path, baseline):
    plan = read(path)
    if not isinstance(plan, list) or not plan:
        raise ValueError("Se requiere una lista de casos.")
    sample = read(baseline)["samples"]
    seen = {s["case"]["sha256"] for s in sample}
    questions = {_comparable(r["description"]) for s in sample for r in s["requests"]}
    ids = set()
    for item in plan:
        label = item["id"]
        if not ALIAS.fullmatch(label) or label in ids:
            raise ValueError("Alias repetido o no válido.")
        ids.add(label)
        text = item["question"]
        key = _comparable(text)
        if not key or key in questions or fingerprint(text) != item["text_sha"]:
            raise ValueError("El texto cambió o coincide con una pregunta anterior.")
        questions.add(key)
        if item["kind"] == "real":
            sha = item["original_sha"]
            if not re.fullmatch("[a-f0-9]{64}", sha) or sha in seen:
                raise ValueError("Origen sin verificar o utilizado anteriormente.")
            seen.add(sha)
        elif item["kind"] != "control":
            raise ValueError("Indique si es petición o control.")
        if (
            not isinstance(item.get("criteria"), str)
            or not item["criteria"].strip()
            or item.get("deidentified") is not True
        ):
            raise ValueError("Falta el criterio de evaluación o la revisión del extracto.")
        value = item.get("date")
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError("Se requiere una fecha ISO de radicación.")
        supplied = set()
        for source in item.get("evidence", []):
            if (
                source.get("reviewed") is not True
                or not source.get("title", "").strip()
                or not source.get("origin", "").strip()
                or not source.get("text", "").strip()
                or fingerprint(source["text"]) != source.get("sha256")
                or source["sha256"] in supplied
                or _comparable(source["text"]) == key
            ):
                raise ValueError("Soporte de contraste no revisado, modificado o repetido.")
            supplied.add(source["sha256"])
    return plan


def document(text):
    """El PDF solo incluye la petición desidentificada, sin objetivos de la prueba."""
    text = text.translate(str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"}))
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        spare = page.insert_textbox(
            pymupdf.Rect(54, 62, 541, 780), text, fontsize=11, fontname="helv"
        )
        if spare < 0 or " ".join(page.get_text().split()) != " ".join(text.split()):
            raise ValueError("El extracto no se pudo representar íntegramente en una página.")
        return pdf.tobytes()


def wait_until(done, timeout=900):
    end = time.monotonic() + timeout
    while not done():
        if time.monotonic() >= end:
            raise TimeoutError("La etapa superó el tiempo de espera.")
        time.sleep(0.12)


def decision(initial):
    return {
        "revision": initial["revision"],
        "reviewed_by": "FIAGA QA · simulación",
        "document": {"route": "continue", "reviewed": True, "note": NOTE},
        "requests": [
            {
                "request_id": r["request_id"],
                "petition_type": r["petition_type"],
                "route": "continue",
                "reviewed": True,
                "note": NOTE,
            }
            for r in initial["report"]["requests"]
        ],
    }


def exercise(client, app, item, dest):
    """Solo en la copia desechable. No aprueba respuestas, publica tareas ni genera envíos."""
    data = document(item["question"])
    start = time.monotonic()
    prefix = ""
    steps = {}

    def record(stage, value):
        steps[stage] = round(1000 * (time.monotonic() - start), 2)
        write(dest / f"{stage}.json", value)
        print(item["id"], stage, steps[stage], flush=True)

    def call(path, method="GET", **kw):
        response = client.request(method, prefix + path, **kw)
        if not response.is_success:
            write(
                dest / "http-error.json",
                {"stage": path, "code": response.status_code, "body": response.text[:1000]},
            )
            raise RuntimeError(f"HTTP {response.status_code}")
        return response.json()

    case = call(
        "/api/cases",
        "POST",
        data={"workflow": "fiaga", "received_date": item["date"]},
        files={"file": ("solicitud.pdf", data, "application/pdf")},
    )
    cid = case["id"]
    for n, evidence in enumerate(item.get("evidence", []), 1):
        origin = call(
            "/api/sources",
            "POST",
            data=dict(
                case_id=cid,
                category="case_evidence",
                title=evidence["title"],
                origin=evidence["origin"],
            ),
            files={"file": (f"soporte{n}.txt", evidence["text"].encode(), "text/plain")},
        )
        if origin["sha256"] != evidence["sha256"] or origin.get("case_id") != cid:
            raise ValueError("El soporte guardado no corresponde al expediente de contraste.")
        record(f"evidence-{n}", origin)
    prefix = f"/api/cases/{cid}"
    record("upload", case)
    waiting = time.monotonic()
    call("/preanalysis/check", "POST", json={"actor_id": "admin"})
    wait_until(lambda: cid not in app.state.preanalysis.active)
    pre = call("/preanalysis")
    # Sequential dependency until /start. Includes HTTP and polling, excludes the upload log.
    wait_ms = round(1000 * (time.monotonic() - waiting), 2)
    record("preanalysis", pre)
    write(dest / "latency.json", {"preanalysis_wait_ms": wait_ms})
    if pre["status"] != "ready":
        raise RuntimeError("Lectura incompleta")
    keys = ["requester", "respect", "integrity"]
    call(
        "/preanalysis/start",
        "POST",
        json={
            "actor_id": "admin",
            "revision": pre["revision"],
            "management_revision": call("")["management"]["revision"],
            "confirmed": True,
            "acknowledged": keys,
            "notes": dict.fromkeys(keys, NOTE),
        },
    )
    wait_until(lambda: cid not in app.state.service.active)
    identified = call("")
    record("identified", identified)
    if identified["status"] != "needs_review":
        raise RuntimeError("Identificación incompleta")
    wait_until(lambda: cid not in app.state.initial_review.active)
    initial = call("/initial-review")
    record("intake", initial)
    if initial["status"] != "needs_review":
        raise RuntimeError("Clasificación incompleta")
    approval = call("/initial-review/decision", "PUT", json=decision(initial))
    if not approval["can_prepare"]:
        raise RuntimeError("La revisión impide continuar")
    call("/preparation", "POST", json={"version": call("")["version"]})
    wait_until(lambda: cid not in app.state.preparation.active)
    job = call("/preparation")
    record("job", job)
    record("sources", call("/sources"))
    record("drafts", app.state.drafts.get(cid))
    record("review", call("/review"))
    write(dest / "elapsed.json", steps)
    if job["status"] not in ("ready", "waiting_review"):
        raise RuntimeError("La preparación no terminó correctamente")
    return job["status"]


def run_one(base, item, dest, *, freeze=False):
    dest.mkdir()
    isolated = replace(
        base,
        data_dir=dest / "data",
        corpus_dir=base.resolved_corpus_dir,
        initial_review_enabled=True,
        management_enabled=True,
    )
    shutil.copytree(base.data_dir / "semantic/models", isolated.data_dir / "semantic/models")
    app = create_unified_app(isolated)
    with TestClient(app, headers={"X-Fiaga-Actor": "admin"}) as client:
        wait_until(lambda: app.state.sources._preload_state.get("status") == "ready", 180)
        info = dict(app.state.sources._preload_state)
        write(dest / "preload.json", info)
        if info.get("corpus_vectors") != "ready":
            raise RuntimeError("La vía vectorial no está disponible")
        trace = LiveTrace()
        try:
            with capture(dest, enabled=freeze), trace:
                return exercise(client, app, item, dest)
        finally:
            write(dest / "trace.json", trace.summary())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--freeze-assessments", action="store_true",
                        help="Guardar entradas y resultados privados del lector de referencia.")
    parser.add_argument("--compact-assessment", action="store_true",
                        help="Usar solo el esquema compacto del lector en este piloto.")
    parser.add_argument("--low-assessment", action="store_true",
                        help="Solicitar esfuerzo bajo al lector, con cualquier esquema fijo.")
    parser.add_argument("--low-preanalysis", action="store_true",
                        help="Ensayo independiente de preanálisis con esfuerzo bajo.")
    parser.add_argument("--adaptive-assessment", action="store_true",
                        help="Enrutar por punto y repetir con el lector habitual ante dudas.")
    parser.add_argument("--adaptive-preanalysis", action="store_true",
                        help="Preanálisis adaptativo independiente en la copia aislada.")
    parser.add_argument(
        "--with-evidence",
        action="store_true",
        help="Repetición separada con soportes, excluida de la muestra inicial",
    )
    args = parser.parse_args()
    if (((args.compact_assessment or args.low_assessment) and args.adaptive_assessment)
            or (args.low_preanalysis and args.adaptive_preanalysis)):
        parser.error("Elija un solo perfil por etapa.")
    if args.freeze_assessments and (args.compact_assessment or args.low_assessment
                                    or args.low_preanalysis
                                    or args.adaptive_assessment or args.adaptive_preanalysis):
        parser.error("Solo se congela la referencia convencional.")
    plan = load_plan(args.plan, args.baseline)
    for item in plan:
        if bool(item.get("evidence")) != args.with_evidence:
            parser.error("Separe las repeticiones con soportes mediante --with-evidence.")
        document(item["question"])
    if not args.live:
        print("Plan validado. Use --live para consultar los servicios.")
        return
    base = replace(Settings.load(), compact_assessment=args.compact_assessment,
                   low_assessment=args.low_assessment,
                   low_preanalysis=args.low_preanalysis,
                   adaptive_assessment=args.adaptive_assessment,
                   adaptive_preanalysis=args.adaptive_preanalysis)
    out = args.output.resolve()
    for protected in (ROOT, base.data_dir, base.resolved_corpus_dir):
        if out.is_relative_to(protected.resolve()):
            parser.error("Elija una carpeta privada nueva fuera del repositorio y los datos.")
    if not base.api_key or base.effective_retrieval_mode != "unified_v2":
        parser.error("Se requiere la configuración activa de OpenAI y el corpus unificado.")
    signature = index_signature(base.resolved_corpus_dir, base.data_dir / "semantic")
    if signature["status"] != "ready":
        parser.error("Se requiere una generación vectorial lista.")
    out.mkdir(parents=True)
    write(out / "plan.json", plan)
    write(
        out / "manifest.json",
        {
            "baseline": hashlib.sha256(args.baseline.read_bytes()).hexdigest(),
            "plan": hashlib.sha256(args.plan.read_bytes()).hexdigest(),
            "snapshot": hashlib.sha256((out / "plan.json").read_bytes()).hexdigest(),
            "index": signature,
            "retriever": UNIFIED_RETRIEVER_VERSION,
            "model": base.model,
            "compact_assessment": base.compact_assessment,
            "low_assessment": base.low_assessment,
            "low_preanalysis": base.low_preanalysis,
            "frozen_assessments": args.freeze_assessments,
            "adaptive_assessment": base.adaptive_assessment,
            "adaptive_preanalysis": base.adaptive_preanalysis,
            "source_service_tier": base.source_service_tier,
        },
    )
    status = {}
    incomplete = False
    for item in plan:
        label = item["id"]
        print(label, "inicio", flush=True)
        try:
            status[label] = run_one(base, item, out / label,
                                    **({"freeze": True} if args.freeze_assessments else {}))
            job_path = out / label / "job.json"
            if job_path.exists() and read(job_path).get("analysis_error_ids"):
                print(label, "falló el análisis de al menos un punto", flush=True)
                incomplete = True
        except Exception as exc:
            status[label] = "error"
            print(label, type(exc).__name__, flush=True)
            write(
                out / f"{label}-error.json", {"type": type(exc).__name__, "detail": str(exc)[:300]}
            )
        print(label, status[label], flush=True)
    write(out / "status.json", status)
    if signature != index_signature(base.resolved_corpus_dir, base.data_dir / "semantic"):
        raise RuntimeError("La generación cambió durante la prueba.")
    if incomplete or "error" in status.values():
        raise SystemExit(1)


if __name__ == "__main__":
    main()
