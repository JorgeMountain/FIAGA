"""Confirmación y preparación automática, persistente y sin aprobar respuestas."""

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter
from pydantic import BaseModel, Field, StrictBool

from .performance_metrics import operation, track_case
from .redaction_notice import install_publication_notices
from .service import user_error
from .storage import Conflict, now

logger = logging.getLogger(__name__)


class PreparationVersion(BaseModel):
    version: int = Field(ge=1)
    retry_analysis: StrictBool = False
    retry_failed_only: StrictBool = False


class PreparationService:
    def __init__(self, cases, identification, sources, drafts, reviews):
        self.cases, self.identification = cases, identification
        self.sources, self.drafts, self.reviews = sources, drafts, reviews
        self.settings = sources.settings
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="preparation")
        self.active = set()
        self.initial_review = None
        self.wake_requested = set()
        with cases.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS preparations (case_id TEXT PRIMARY KEY, body TEXT)"
            )
            install_publication_notices(conn, "preparations")

    def get(self, case_id):
        case = self.cases.get(case_id)
        with self.cases.connect() as conn:
            row = conn.execute(
                "SELECT body FROM preparations WHERE case_id=?", (case_id,)
            ).fetchone()
        result = json.loads(row[0]) if row else dict(case_id=case_id, status="idle", stage=None)
        return {**result, "stale": bool(row and result["version"] != case["version"])}

    def save(self, job, **changes):
        job.update(changes, updated_at=now())
        with self.cases.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO preparations VALUES (?,?)",
                (job["case_id"], json.dumps(job)),
            )
        return dict(job)

    def confirm(self, case_id, version):
        with self.lock:
            self.cases.assert_open(case_id)
            previous = self.get(case_id)
            case = self.cases.get(case_id)
            if (
                case["status"] == "confirmed"
                and not previous["stale"]
                and previous.get("confirmed_from") == version
            ):
                return {"case": case, "preparation": previous}
            case = self.identification.confirm(case_id, version)
            if self.initial_review and self.initial_review.required(case):
                job = self.save(
                    dict(
                        case_id=case_id,
                        version=case["version"],
                        confirmed_from=version,
                        status="waiting_initial_review",
                        stage="initial_review",
                        error=None,
                    )
                )
                return {"case": case, "preparation": self.get(case_id)}
            job = self.start(case_id, case["version"], confirmed_from=version)
            return {"case": case, "preparation": job}

    def start(
        self,
        case_id,
        version,
        confirmed_from=None,
        *,
        retry_analysis=False,
        retry_failed_only=False,
        target_request_ids=None,
        force_redraft_targets=False,
    ):
        with self.lock:
            self.cases.assert_open(case_id)
            case = self.cases.get(case_id)
            if self.initial_review:
                self.initial_review.assert_allowed(case_id)
            if case["version"] != version or case["status"] != "confirmed":
                raise Conflict("El expediente cambió. Revisa las solicitudes antes de continuar.")
            previous = self.get(case_id)
            if case_id in self.active:
                return previous
            initial_revision = (
                self.initial_review.saved(case_id)["revision"]
                if self.initial_review and self.initial_review.required(case)
                else None
            )
            targets = [rid for rid in dict.fromkeys(target_request_ids or []) if rid]
            if targets:
                valid_ids = {r["id"] for r in case["identification"]["requests"]}
                targets = [rid for rid in targets if rid in valid_ids]
            if retry_failed_only:
                if retry_analysis:
                    raise Conflict("Elige reintentar los errores o actualizar todo el análisis.")
                self.sources.validate_failed_retry(case_id, version)
            if (
                previous["status"] == "ready"
                and not previous["stale"]
                and previous.get("initial_review_revision") == initial_revision
                and not retry_analysis
                and not retry_failed_only
                and not targets
                and not previous.get("draft_error_ids")
            ):
                mapping = self.sources.get(case_id)
                if mapping["status"] == "ready" and not mapping["stale"]:
                    return previous
            job = dict(
                case_id=case_id,
                version=version,
                status="running",
                stage="sources",
                confirmed_from=confirmed_from or previous.get("confirmed_from"),
                error=None,
                retry_analysis=retry_analysis,
                retry_failed_only=retry_failed_only,
                target_request_ids=targets,
                force_redraft_targets=bool(force_redraft_targets and targets),
                initial_review_revision=initial_revision,
            )
            self.save(job)
            self.active.add(case_id)
            try:
                self.pool.submit(self.run, job)
            except Exception:
                self.active.discard(case_id)
                logger.exception("No se pudo encolar la preparación")
                return self.save(
                    job, status="error", stage="queue",
                    error="No se pudo iniciar la preparación de respuestas. Puedes reintentar.",
                )
            return dict(job)

    def check(self, job):
        if self.stop.is_set():
            raise InterruptedError()
        if self.initial_review:
            self.initial_review.assert_allowed(job["case_id"])
        case = self.cases.get(job["case_id"])
        if case["version"] != job["version"] or case["status"] != "confirmed":
            raise Conflict("Las solicitudes cambiaron. Revisa el expediente antes de continuar.")

    def decision_saved(self, case_id):
        with self.lock:
            if case_id in self.active:
                self.wake_requested.add(case_id)
                return
            return self.start(case_id, self.cases.get(case_id)["version"])

    def wait(self, service, job):
        read = getattr(service, "progress", service.get)
        while True:
            if self.stop.is_set():
                raise InterruptedError()
            result = read(job["case_id"])
            if result["status"] != "running":
                # La espera no inicia acciones. Validamos la revisión y versión
                # al salir, antes de que el siguiente paso pueda ejecutarse.
                self.check(job)
                return result
            self.stop.wait(0.3)

    @track_case("preparation", "job")
    def run(self, job):
        case_id, version = job["case_id"], job["version"]
        # ThreadPoolExecutor can queue the callback before failing to start a thread.
        # Wait for submit's outcome so a rejected attempt cannot overwrite a later retry.
        with self.lock:
            if job["status"] != "running":
                return
        try:
            self.check(job)
            running = self.sources.is_running(case_id)
            if running and job.get("retry_failed_only"):
                raise Conflict("Ya hay otra búsqueda en curso. Espera a que termine.")
            targets = list(job.get("target_request_ids") or [])
            force_redraft = bool(job.get("force_redraft_targets") and targets)
            if not running:
                with operation("preparation.start_sources"):
                    self.sources.start(
                        case_id,
                        version,
                        retry_analysis=job.get("retry_analysis", False),
                        retry_failed_only=job.get("retry_failed_only", False),
                        target_request_ids=targets or None,
                    )
            mapping = self.wait(self.sources, job)
            if mapping.get("stale") or mapping["status"] not in {"ready", "error"}:
                raise ValueError(mapping.get("error") or "Actualiza la búsqueda de fuentes.")
            self.check(job)
            effective_targets = (
                list(mapping.get("target_request_ids") or [])
                if targets
                else []
            )
            target_set = set(effective_targets)
            if effective_targets and hasattr(self.drafts, "rebind_retained"):
                self.drafts.rebind_retained(
                    case_id, version, target_request_ids=effective_targets
                )
            self.save(job, stage="points")
            # start ya proyecta la revisión con permisos y originales verificados.
            # drafts.start vuelve a validar las entradas antes de enviar nada.
            with operation("preparation.points"):
                rows = self.reviews.start(case_id, version, before_draft=True)["requests"]
            attempted = set()
            while True:
                self.check(job)
                findings = {r["request_id"]: r for r in mapping.get("results", [])}
                eligible = [
                    r
                    for r in rows
                    if r["request_id"] in findings
                    and (not target_set or r["request_id"] in target_set)
                    and self.drafts._ready_for_draft(
                        r,
                        findings[r["request_id"]],
                        force_redraft=bool(force_redraft and r["request_id"] in target_set),
                    )
                ]
                fresh = [
                    r
                    for r in eligible
                    if (r["request_id"], self.drafts._review_input(r)) not in attempted
                ]
                if not fresh:
                    break
                attempted.update((r["request_id"], self.drafts._review_input(r)) for r in eligible)
                self.save(job, stage="drafts")
                with operation("preparation.start_drafts"):
                    self.drafts.start(
                        case_id,
                        version,
                        ready_only=True,
                        target_request_ids=effective_targets or None,
                        force_redraft_targets=force_redraft,
                    )
                draft = self.wait(self.drafts, job)
                if draft.get("stale"):
                    raise ValueError(
                        draft.get("error") or "La preparación cambió durante la redacción."
                    )
                self.save(job, stage="review")
                with operation("preparation.review"):
                    rows = self.reviews.start(
                        case_id,
                        version,
                        before_draft=True,
                        replace_request_ids=effective_targets if force_redraft else None,
                    )["requests"]
                force_redraft = False
            waiting = [r["request_id"] for r in rows if not r["paragraphs"]]
            errors = [
                r["request_id"] for r in mapping.get("results", []) if r.get("status") == "error"
            ]
            draft_run = self.drafts.get(case_id)
            draft_errors = (
                [
                    r["request_id"]
                    for r in draft_run.get("results", [])
                    if r.get("status") == "error"
                ]
                if not draft_run.get("stale")
                else []
            )
            draft_failed = bool(
                not draft_run.get("stale") and draft_run.get("status") == "failed"
            )
            has_pending = bool(waiting or errors or draft_errors or draft_failed)
            self.save(
                job,
                status="waiting_review" if has_pending else "ready",
                stage="points" if has_pending else "review",
                error=None,
                waiting_request_ids=waiting,
                analysis_error_ids=errors,
                draft_error_ids=draft_errors,
            )
        except InterruptedError:
            self.save(
                job,
                status="interrupted",
                error="El servicio se reinició. Puedes continuar el proceso guardado.",
            )
        except Exception as exc:
            self.save(job, status="error", error=user_error(exc))
        finally:
            with self.lock:
                self.active.discard(case_id)
                wake = case_id in self.wake_requested
                self.wake_requested.discard(case_id)
                if wake and not self.stop.is_set():
                    self.start(case_id, self.cases.get(case_id)["version"])

    def recover(self):
        with self.cases.connect() as conn:
            rows = conn.execute("SELECT body FROM preparations").fetchall()
        for row in rows:
            job = json.loads(row[0])
            if job["status"] == "running":
                self.save(
                    job,
                    status="interrupted",
                    error="El servicio se reinició. Puedes continuar el proceso guardado.",
                )

    def close(self):
        self.stop.set()
        self.pool.shutdown(wait=True)


def preparation_router(service):
    router = APIRouter()

    @router.post("/api/cases/{case_id}/confirm-and-prepare", status_code=202)
    def confirm(case_id: str, body: PreparationVersion):
        return service.confirm(case_id, body.version)

    @router.get("/api/cases/{case_id}/preparation")
    def get(case_id: str):
        return service.get(case_id)

    @router.post("/api/cases/{case_id}/preparation", status_code=202)
    def resume(case_id: str, body: PreparationVersion):
        return service.start(
            case_id,
            body.version,
            retry_analysis=body.retry_analysis,
            retry_failed_only=body.retry_failed_only,
        )

    return router
