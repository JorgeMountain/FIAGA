"""Confirmación y preparación automática, persistente y sin aprobar respuestas."""

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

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
        # La revisión consulta el estado con la biblioteca bloqueada. La admisión
        # toma self.lock y después la biblioteca. Publicar sin invertir ese orden.
        self._publication_lock = threading.Lock()
        self._admitting = None
        self.stop = threading.Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="preparation")
        self.active = set()
        self.initial_review = None
        self.external_inputs = None
        self.wake_requested = set()
        self.wake_requests = {}
        with cases.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS preparations (case_id TEXT PRIMARY KEY, body TEXT)"
            )
            install_publication_notices(conn, "preparations")

    @contextmanager
    def _admission(self, case_id):
        # self.lock serializa las admisiones, no las consultas de otros expedientes.
        with self._publication_lock:
            self._admitting = case_id
        try:
            yield
        finally:
            with self._publication_lock:
                self._admitting = None

    def get(self, case_id):
        # No publicar el final intermedio de una corrida que todavía tiene un relevo.
        # Dentro de esta sección solo se lee SQLite y se consulta la cola.
        with self._publication_lock:
            result = self._read(case_id)
            if case_id in self.wake_requests or case_id in self.wake_requested:
                return {**result, "status": "running", "queued_followup": True, "error": None}
            if case_id == self._admitting:
                return {**result, "status": "running", "error": None}
            return result

    def _read(self, case_id):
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
        external_targets=None,
    ):
        with self.lock, self._admission(case_id):
            self.cases.assert_open(case_id)
            case = self.cases.get(case_id)
            if self.initial_review:
                self.initial_review.assert_allowed(case_id)
            if case["version"] != version or case["status"] != "confirmed":
                raise Conflict("El expediente cambió. Revisa las solicitudes antes de continuar.")
            # Al admitir un relevo interesa el último estado persistido. Los lectores
            # externos aún lo ven como en curso hasta que termine la admisión.
            previous = self._read(case_id)
            targets = [rid for rid in dict.fromkeys(target_request_ids or []) if rid]
            if targets:
                valid_ids = {r["id"] for r in case["identification"]["requests"]}
                targets = [rid for rid in targets if rid in valid_ids]
                if not targets:
                    raise Conflict("La petición seleccionada ya no existe.")
            if case_id in self.active:
                # Si llega una actualización dirigida (p. ej. un segundo respaldo SECOP II)
                # mientras otra preparación está activa, encolamos TANTO los destinos activos
                # (por si la biblioteca nueva interrumpe la corrida en curso) como los nuevos.
                if targets or retry_analysis or retry_failed_only:
                    active_targets = list(previous.get("target_request_ids") or [])
                    combined = set(targets) | set(active_targets) if targets else None
                    existing_wake = self.wake_requests.get(case_id)
                    if existing_wake is None:
                        queued = {
                            "targets": combined,
                            "external": set(targets) if targets else None,
                            "force_redraft": bool(
                                (force_redraft_targets and targets)
                                or previous.get("force_redraft_targets")
                            ),
                            "retry_analysis": bool(retry_analysis),
                        }
                        with self._publication_lock:
                            self.wake_requests[case_id] = queued
                    else:
                        if existing_wake["targets"] is not None and combined is not None:
                            existing_wake["targets"].update(combined)
                        else:
                            existing_wake["targets"] = None
                        if existing_wake["external"] is not None and targets:
                            existing_wake["external"].update(targets)
                        else:
                            existing_wake["external"] = None
                        existing_wake["force_redraft"] = bool(
                            existing_wake["force_redraft"]
                            or (force_redraft_targets and targets)
                        )
                        existing_wake["retry_analysis"] = bool(
                            existing_wake["retry_analysis"] or retry_analysis
                        )
                return self.get(case_id)
            initial_revision = (
                self.initial_review.saved(case_id)["revision"]
                if self.initial_review and self.initial_review.required(case)
                else None
            )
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
                and not (self.external_inputs and self.external_inputs.configured(case_id))
            ):
                mapping = self.sources.get(case_id)
                if (mapping["status"] == "ready" and not mapping["stale"]
                        and not self.sources.requires_external(case, mapping)):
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
                external_targets=external_targets,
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
                with self._publication_lock:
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
        started = time.monotonic()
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
            if (self.external_inputs and not job.get("retry_failed_only")
                    and self.external_inputs.configured(case_id)):
                if running:
                    raise Conflict("Espera a que termine la búsqueda antes de leer las entradas.")
                with operation("preparation.external_inputs"):
                    scope = job.get("external_targets")
                    counts = self.external_inputs.sync(
                        case_id, version, (targets or None) if scope is None else scope,
                        lambda: self.check(job),
                    )
                    self.save(job, external_inputs=counts)
                    self.check(job)
            if not running:
                with operation("preparation.start_sources"):
                    self.sources.start(
                        case_id,
                        version,
                        retry_analysis=job.get("retry_analysis", False),
                        retry_failed_only=job.get("retry_failed_only", False),
                        target_request_ids=targets or None,
                        **({"external_targets": job["external_targets"]}
                           if job.get("external_targets") is not None else {}),
                    )
            mapping = self.wait(self.sources, job)
            if mapping.get("stale") or mapping["status"] not in {"ready", "error"}:
                raise ValueError(mapping.get("error") or "Actualiza la búsqueda de fuentes.")
            self.check(job)
            retained_scope = bool(mapping.get("retained_untargeted"))
            draft_scope_targets = list(targets) if (targets and retained_scope) else []
            draft_scope_set = set(draft_scope_targets)
            force_redraft_set = set(targets) if (force_redraft and targets) else set()
            changes = set(mapping.get("secop_changed_request_ids", []))
            review_changed = set()
            if changes or force_redraft_set:
                # Capturar las ediciones antes de sincronizar el mapa. La sincronización
                # puede invalidar una aprobación anterior sin autorizar reescribir el texto.
                saved = {row["request_id"]: row for row in self.reviews.store.list(case_id)}
                force_redraft_set.update(changes.intersection(saved))
                protected = {
                    rid for rid, old in saved.items()
                    if old.get("edited_by") or old.get("status") == "approved"
                }
                review_changed = (changes | force_redraft_set) & protected
                force_redraft_set.difference_update(protected)
                force_redraft = bool(force_redraft_set)
            if draft_scope_targets and hasattr(self.drafts, "rebind_retained"):
                self.drafts.rebind_retained(
                    case_id, version, target_request_ids=draft_scope_targets
                )
            self.save(job, stage="points", first_local_ms=mapping.get("first_local_ms"))
            # start ya proyecta la revisión con permisos y originales verificados.
            # drafts.start vuelve a validar las entradas antes de enviar nada.
            with operation("preparation.points"):
                rows = self.reviews.start(case_id, version, before_draft=True)["requests"]
            attempted = set()
            while True:
                self.check(job)
                findings = {r["request_id"]: r for r in mapping.get("results", [])}
                allow_advisory = getattr(self.settings, "draft_with_advisory_checks", False)
                eligible = [
                    r
                    for r in rows
                    if r["request_id"] in findings
                    and (not draft_scope_set or r["request_id"] in draft_scope_set)
                    and self.drafts._ready_for_draft(
                        r,
                        findings[r["request_id"]],
                        allow_advisory_checks=allow_advisory,
                        force_redraft=bool(force_redraft and r["request_id"] in force_redraft_set),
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
                        target_request_ids=draft_scope_targets or None,
                        force_redraft_targets=(
                            list(force_redraft_set) if force_redraft and force_redraft_set else None
                        ),
                    )
                draft = self.wait(self.drafts, job)
                if "draft_ms" not in job and any(
                    r.get("draft", {}).get("paragraphs") for r in draft.get("results", [])
                    if r.get("draft")
                ):
                    job["draft_ms"] = round((time.monotonic() - started) * 1000)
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
                        replace_request_ids=(
                            list(force_redraft_set) if force_redraft and force_redraft_set else None
                        ),
                    )["requests"]
                force_redraft = False
            draft_run = self.drafts.get(case_id)
            partial_ids = {
                item["request_id"] for item in draft_run.get("results", [])
                if (item.get("draft") or {}).get("evidence_partial") and not draft_run.get("stale")
            }
            waiting = [r["request_id"] for r in rows if not r["paragraphs"]
                       or (r["request_id"] in partial_ids and r.get("status") != "approved")
                       or r["request_id"] in review_changed
                       or findings.get(r["request_id"], {}).get("secop_pending")
                       or findings.get(r["request_id"], {}).get("tabular_result")]
            errors = [
                r["request_id"] for r in mapping.get("results", []) if r.get("status") == "error"
            ]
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
                wake = case_id in self.wake_requested
                queued = self.wake_requests.get(case_id)
                self.active.discard(case_id)
                try:
                    if not self.stop.is_set() and queued is not None:
                        q_targets = (
                            None
                            if wake or queued["targets"] is None
                            else sorted(queued["targets"])
                        )
                        self.start(
                            case_id,
                            self.cases.get(case_id)["version"],
                            retry_analysis=queued["retry_analysis"],
                            target_request_ids=q_targets,
                            external_targets=(
                                sorted(queued["external"]) if queued["external"] else None
                            ),
                            force_redraft_targets=queued["force_redraft"],
                        )
                    elif not self.stop.is_set() and wake:
                        self.start(case_id, self.cases.get(case_id)["version"])
                finally:
                    with self._publication_lock:
                        self.wake_requested.discard(case_id)
                        self.wake_requests.pop(case_id, None)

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
