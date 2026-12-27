"""Persistent preanalysis, separate from identification and confirmed by the owner."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext

import pymupdf
from fastapi import APIRouter
from pydantic import Field, StrictBool

from .management import ManagementAction
from .models import Page, StrictModel, validate_pages
from .performance_metrics import operation, submit_context, track_case
from .preanalysis_engine import (
    CHECK_VERSION,
    COMPACT_INSTRUCTIONS,
    CheckKey,
    OpenAIPreanalysisEngine,
    materialize,
)
from .storage import Conflict, now

KEYS = ("requester", "respect", "integrity")


def _current_pages(record) -> list[Page]:
    """Una lectura guardada sin transcripción útil debe volver a leerse del original."""
    if not record.get("pages"):
        return []
    if record.get("check_version") != CHECK_VERSION and not record.get("approval"):
        return []
    try:
        pages = [Page.model_validate(page) for page in record["pages"]]
        validate_pages(pages)
    except ValueError:
        return []
    return pages


class CheckDocument(StrictModel):
    actor_id: str = Field(min_length=1, max_length=40)
    retry: bool = False


class StartAnalysis(StrictModel):
    actor_id: str = Field(min_length=1, max_length=40)
    revision: int = Field(ge=1)
    management_revision: int = Field(ge=0)
    confirmed: StrictBool
    acknowledged: list[CheckKey] = Field(default_factory=list, max_length=3)
    notes: dict[CheckKey, str] = Field(default_factory=dict, max_length=3)


class SaveReview(StrictModel):
    actor_id: str = Field(min_length=1, max_length=40)
    revision: int = Field(ge=1)
    acknowledged: list[CheckKey] = Field(default_factory=list, max_length=3)
    notes: dict[CheckKey, str] = Field(default_factory=dict, max_length=3)


class PreanalysisService:
    def __init__(self, settings, store, management, identification, *, engine=None):
        self.settings, self.store = settings, store
        self.management, self.identification = management, identification
        # Admission, ownership changes and the final start share the same lock.
        self.lock = identification.lock
        self.engine = engine
        self.adaptive = getattr(settings, "adaptive_preanalysis", False)
        self._shared_engine = None
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="preanalysis")
        self.active = set()
        with store.connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS case_preanalysis "
                "(case_id TEXT PRIMARY KEY, body TEXT NOT NULL)"
            )

    def saved(self, case_id):
        case = self.store.get(case_id)
        with self.store.connect() as db:
            row = db.execute(
                "SELECT body FROM case_preanalysis WHERE case_id=?", (case_id,)
            ).fetchone()
        return (
            json.loads(row[0])
            if row
            else dict(
                status="idle",
                revision=0,
                sha256=case["sha256"],
                checks={},
                pages=[],
                page_count=0,
                error=None,
                approval=None,
                events=[],
            )
        )

    def _signature(self, case_id, record):
        if not self.adaptive:
            return None
        reader = type(self.engine) if self.engine is not None else OpenAIPreanalysisEngine
        extractor = type(self.identification.extractor)
        key = [
            "adaptive-preanalysis-v1", case_id, record["sha256"], CHECK_VERSION,
            self.settings.model, COMPACT_INSTRUCTIONS, reader.__module__, reader.__qualname__,
            extractor.__module__, extractor.__qualname__, record["pages"], record["checks"],
        ]
        return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()

    def _pages(self, case_id, record):
        if record.get("_adaptive_signature") != self._signature(case_id, record):
            return []
        return _current_pages(record)

    def _save_reading(self, case_id, previous, **changes):
        # Only this service's own reading may be reused under the experimental policy.
        record = {**previous, **changes}
        record.pop("_adaptive_signature", None)
        if self.adaptive:
            record["_adaptive_signature"] = self._signature(case_id, record)
        return self.save(case_id, record)

    def save(self, case_id, record, **changes):
        record = {**record, **changes, "revision": record["revision"] + 1, "updated_at": now()}
        with self.store.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO case_preanalysis VALUES (?,?)",
                (case_id, json.dumps(record, ensure_ascii=False)),
            )
        return record

    def view(self, case_id):
        record = self.saved(case_id)
        return {k: v for k, v in record.items() if k not in ("pages", "_adaptive_signature")}

    def owner(self, case_id, actor):
        self.store.assert_open(case_id)
        record = self.management.get(case_id)
        if not record["owner_id"] or record["owner_id"] != actor:
            raise Conflict("Solo el gestor responsable puede revisar e iniciar este expediente.")
        if record["state"] == "closed":
            raise Conflict("Reabre la gestión del expediente antes de continuar.")
        return record

    def original_matches(self, case_id, expected):
        if hashlib.sha256(self.store.original(case_id).read_bytes()).hexdigest() != expected:
            raise Conflict("El documento original cambió. Carga nuevamente el PDF para revisarlo.")

    def check(self, case_id, actor, *, retry=False):
        with self.lock:
            self.owner(case_id, actor)
            case = self.store.get(case_id)
            if case.get("identification") or case["status"] not in {"uploaded", "error"}:
                raise Conflict("Este expediente ya inició su identificación. Abre su seguimiento.")
            record = self.saved(case_id)
            self.original_matches(case_id, case["sha256"])
            current = bool(self._pages(case_id, record))
            # Older failures discarded all three findings. Reassess them on the next
            # authorized visit, while keeping ordinary retries explicit afterwards.
            legacy_failure = bool(record.get("error") and "retained_checks" not in record)
            if case_id in self.active or (
                record["status"] == "ready" and not retry
                and current and (record.get("approval") or not legacy_failure)
            ):
                return self.view(case_id)
            if case_id in self.identification.active:
                raise Conflict("Espera a que termine el procesamiento del expediente.")
            record = self.save(
                case_id, record, status="running", error=None, approval=None,
                retained_checks=bool(
                    current and record.get("pages") and (
                        record.get("retained_checks")
                        or (record["status"] == "ready" and not record.get("error"))
                    )
                ),
            )
            self.active.add(case_id)
            try:
                self.pool.submit(self.run, case_id)
            except Exception:
                self.active.discard(case_id)
                raise
            return {k: v for k, v in record.items() if k not in ("pages", "_adaptive_signature")}

    def _read_document(self, case_id):
        with operation("preanalysis.document"):
            record = self.saved(case_id)
            self.original_matches(case_id, record["sha256"])
            cached = self.adaptive and record.get("pages")
            with operation("preanalysis.document.recheck") if cached else nullcontext():
                pages = self._pages(case_id, record)
            if not pages:
                pages = self.identification.extractor.extract(str(self.store.original(case_id)))
                validate_pages(pages)
            return record, pages

    @track_case("preanalysis", "case_id")
    def run(self, case_id):
        pages = []
        owned_engine = None

        def prepare_client():
            nonlocal owned_engine
            owned_engine = OpenAIPreanalysisEngine(self.settings)

        try:
            engine = self.engine
            if engine is None and self.settings.api_key and not self.adaptive:
                # Preparar el transporte local mientras se lee el PDF. La primera
                # llamada al proveedor sigue requiriendo páginas validadas.
                with ThreadPoolExecutor(max_workers=1, thread_name_prefix="pre-client") as pool:
                    client = submit_context(pool, prepare_client)
                    record, pages = self._read_document(case_id)
                    client.result()
                    engine = owned_engine
            else:
                record, pages = self._read_document(case_id)
            if engine is None and not self.settings.api_key:
                raise ValueError(
                    "La revisión automática no está disponible. "
                    "Revisa los tres puntos en el documento y confirma cada verificación."
                )
            if engine is None and self.adaptive:
                # Only the single worker uses this client. Neither messages nor prior
                # model responses are retained or supplied to subsequent documents.
                with operation("preanalysis.client"):
                    if self._shared_engine is None:
                        self._shared_engine = OpenAIPreanalysisEngine(self.settings)
                    engine = self._shared_engine
            assessment = engine.assess(pages)
            with operation("preanalysis.ground"):
                checks = materialize(assessment, pages)
                self.original_matches(case_id, record["sha256"])
            with self.lock:
                previous = self.saved(case_id)
                draft = previous.get("draft")
                if draft:
                    # Keep written notes, but only reuse an acknowledgement of the same finding.
                    draft = {**draft, "acknowledged": [
                        key for key in draft["acknowledged"]
                        if previous["checks"].get(key) == checks[key]
                    ]}
                self._save_reading(
                    case_id,
                    previous,
                    status="ready",
                    check_version=CHECK_VERSION,
                    checks=checks,
                    retained_checks=False,
                    draft=draft,
                    pages=[p.model_dump(mode="json") for p in pages],
                    page_count=len(pages),
                    error=None,
                )
        except Exception as exc:
            # An extraction error is not evidence that sender data are missing.
            error = (
                str(exc)[:600]
                if isinstance(exc, (ValueError, Conflict))
                else "No se pudieron completar las verificaciones. Puedes reintentarlo."
            )
            checks = {
                key: {
                    "state": "unverified",
                    "summary": "Pendiente de comprobar en el documento original.",
                    "refs": [],
                }
                for key in KEYS
            }
            with self.lock:
                previous = self.saved(case_id)
                if pages and previous.get("retained_checks"):
                    try:
                        self.original_matches(case_id, previous["sha256"])
                    except (OSError, ValueError, KeyError):
                        pass
                    else:
                        # The review still describes this exact reading. A failed repeat
                        # does not erase its findings or the administrator's notes.
                        self.save(case_id, previous, status="ready", error=error)
                        return
                self._save_reading(
                    case_id,
                    previous,
                    status="ready" if pages else "error",
                    check_version=CHECK_VERSION,
                    checks=checks,
                    retained_checks=False,
                    draft=(
                        {**previous["draft"], "acknowledged": []} if previous.get("draft") else None
                    ),
                    pages=[p.model_dump(mode="json") for p in pages],
                    page_count=len(pages),
                    error=error,
                )
        finally:
            try:
                if owned_engine:
                    owned_engine.close()
            finally:
                with self.lock:
                    self.active.discard(case_id)

    def require_approved(self, case_id):
        record = self.saved(case_id)
        management = self.management.get(case_id)
        approval = record.get("approval") or {}
        if (
            record["status"] != "ready"
            or not approval
            or approval.get("actor_id") != management["owner_id"]
            or approval.get("management_revision") != management["revision"]
        ):
            raise Conflict("Revisa y confirma el preanálisis antes de iniciar la identificación.")
        self.original_matches(case_id, record["sha256"])
        return record

    def save_review(self, case_id, body):
        with self.lock:
            self.owner(case_id, body.actor_id)
            record = self.saved(case_id)
            if (
                body.revision != record["revision"]
                or record["status"] != "ready"
                or case_id in self.identification.active
                or self.store.get(case_id).get("identification")
            ):
                raise Conflict("El preanálisis cambió. Vuelve a abrir el expediente.")
            if any(len(note) > 1500 for note in body.notes.values()):
                raise ValueError("Cada observación admite hasta 1.500 caracteres.")
            self.save(
                case_id,
                record,
                draft=dict(
                    actor_id=body.actor_id,
                    acknowledged=body.acknowledged,
                    notes={k: v.strip() for k, v in body.notes.items()},
                    at=now(),
                ),
            )
            return self.view(case_id)

    def start(self, case_id, body):
        with self.lock:
            management = self.owner(case_id, body.actor_id)
            case = self.store.get(case_id)
            record = self.saved(case_id)
            if (
                case.get("identification")
                or case_id in self.identification.active
                or case_id in self.active
                or case["status"] not in {"uploaded", "error"}
            ):
                raise Conflict("El expediente ya está procesándose o tiene resultados.")
            if (
                body.revision != record["revision"]
                or body.management_revision != management["revision"]
            ):
                raise Conflict("El expediente cambió. Vuelve a abrir el preanálisis y revísalo.")
            if record["status"] != "ready" or not record["pages"]:
                raise Conflict("Primero completa la lectura y las verificaciones del documento.")
            if not self._pages(case_id, record):
                raise Conflict("Actualiza el preanálisis y revisa las verificaciones vigentes.")
            if not body.confirmed:
                raise ValueError("Confirma que revisaste el documento antes de iniciar.")
            if any(
                record["checks"][key]["state"] != "pass" and key not in body.acknowledged
                for key in KEYS
            ):
                raise ValueError("Marca cada alerta como revisada antes de continuar.")
            if any(len(note) > 1500 for note in body.notes.values()):
                raise ValueError("Cada observación admite hasta 1.500 caracteres.")
            self.original_matches(case_id, record["sha256"])
            if not self.settings.api_key and self.identification.identifier is None:
                raise ValueError(
                    "Falta configurar el motor de identificación. "
                    "El documento permanece en preanálisis."
                )
            if not management["started_at"]:
                management = self.management.change(
                    case_id,
                    ManagementAction(
                        revision=management["revision"], actor_id=body.actor_id, action="start"
                    ),
                )
            approval = dict(
                actor_id=body.actor_id,
                management_revision=management["revision"],
                at=now(),
                acknowledged=body.acknowledged,
                notes={k: v.strip() for k, v in body.notes.items()},
            )
            self.save(
                case_id,
                record,
                approval=approval,
                events=record["events"] + [{"action": "confirm_and_start", **approval}],
            )
            return self.identification.start(case_id)

    def page(self, case_id, number):
        record = self.saved(case_id)
        self.original_matches(case_id, record["sha256"])
        with pymupdf.open(self.store.original(case_id)) as doc:
            if not 1 <= number <= len(doc):
                raise KeyError("Página no encontrada.")
            page = doc[number - 1]
            marks = []
            requester = record["checks"].get("requester", {})
            # Use PDF text geometry; never place highlights by guessed coordinates.
            for text in (requester.get("name"), requester.get("contact")):
                if text:
                    marks.extend(
                        {
                            "key": "requester",
                            "x": r.x0,
                            "y": r.y0,
                            "width": r.width,
                            "height": r.height,
                        }
                        for r in page.search_for(text)
                    )
            for index, ref in enumerate(record["checks"].get("respect", {}).get("refs", [])):
                if ref["page"] == number:
                    marks.extend(
                        {
                            "key": "respect",
                            "ref_index": index,
                            "x": r.x0,
                            "y": r.y0,
                            "width": r.width,
                            "height": r.height,
                        }
                        for r in page.search_for(" ".join(ref["quote"].split()))
                    )
            return dict(
                page=number,
                page_count=len(doc),
                width=page.rect.width,
                height=page.rect.height,
                marks=marks,
            )

    def recover(self):
        with self.store.connect() as db:
            rows = list(db.execute("SELECT case_id,body FROM case_preanalysis"))
            for case_id, raw in rows:
                try:
                    record = json.loads(raw)
                except ValueError:
                    continue
                if record.get("status") == "running":
                    retained = bool(record.get("retained_checks"))
                    if retained:
                        try:
                            self.original_matches(case_id, record["sha256"])
                        except (OSError, ValueError, KeyError):
                            retained = False
                    record.update(
                        status="ready" if retained else "error",
                        retained_checks=retained,
                        revision=record.get("revision", 0) + 1,
                        error="Se interrumpió el preanálisis. Reintenta las verificaciones.",
                    )
                    db.execute(
                        "UPDATE case_preanalysis SET body=? WHERE case_id=?",
                        (json.dumps(record, ensure_ascii=False), case_id),
                    )

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)
        if self._shared_engine is not None:
            self._shared_engine.close()
            self._shared_engine = None


def preanalysis_router(service):
    router = APIRouter()

    @router.get("/api/cases/{case_id}/preanalysis")
    def get(case_id: str):
        return service.view(case_id)

    @router.post("/api/cases/{case_id}/preanalysis/check")
    def check(case_id: str, body: CheckDocument):
        return service.check(case_id, body.actor_id, retry=body.retry)

    @router.post("/api/cases/{case_id}/preanalysis/start")
    def start(case_id: str, body: StartAnalysis):
        return service.start(case_id, body)

    @router.post("/api/cases/{case_id}/preanalysis/draft")
    def save_review(case_id: str, body: SaveReview):
        return service.save_review(case_id, body)

    @router.get("/api/cases/{case_id}/preanalysis/pages/{number}")
    def page(case_id: str, number: int):
        return service.page(case_id, number)

    return router
