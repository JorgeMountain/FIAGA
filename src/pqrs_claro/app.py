"""Entrada web local: carga, consulta, corrección y confirmación de solicitudes."""

from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Literal

import pymupdf
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .case_lifecycle import case_busy, lifecycle_router
from .config import ROOT, Settings
from .corpus_bridge import UnifiedCorpusBridge
from .document_view import document_view_router
from .draft_api import draft_router
from .draft_service import DraftService
from .evidence_api import evidence_router
from .external_api import external_router
from .external_connectors import default_connectors
from .external_feeds import ExternalFeeds
from .extraction import PDFExtractor
from .gmail_api import gmail_router
from .gmail_service import GmailService
from .intake_service import IntakeService, intake_router
from .jev_classification import MODEL as JEV_CLASSIFICATION_MODEL
from .jev_classification import get_key as get_jev_classification_key
from .local_ocr import create_local_ocr
from .management import ManagementStore, management_router
from .management_times import management_times_router
from .models import DomainError, Identification
from .office_api import office_router
from .office_service import OfficeService
from .performance_metrics import read_metrics
from .pool_admin_review import PoolAdminReview
from .pool_api import pool_router
from .pool_document import approved_document
from .pool_drafts import PoolDrafts
from .pool_jobs import PoolJobs
from .pool_routing import OpenAIPoolRouting, suggest_responsibles
from .pool_service import PoolService
from .preanalysis import PreanalysisService, preanalysis_router
from .preparation import PreparationService, preparation_router
from .response_proposals import ResponseProposalService, response_proposal_router
from .review_api import review_router
from .review_service import ReviewService
from .saved_progress import saved_offices, saved_stages
from .semantic_preparation import SemanticPreparation
from .service import CaseService
from .source_api import source_router
from .source_library import SourceLibrary
from .source_preparation import SourcePreparation
from .source_service import SourceService
from .source_verification_api import source_verification_router
from .source_verifications import SourceVerificationStore
from .storage import CaseStore, Conflict
from .work_sessions import WorkSessions, work_sessions_router


class SaveIdentification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    identification: Identification


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


def check_pdf(data, settings):
    if not data or len(data) > settings.max_upload_mb * 1024 * 1024:
        raise ValueError("Seleccione un PDF de hasta 20 MB.")
    if not data.startswith(b"%PDF-"):
        raise ValueError("El archivo seleccionado no es un PDF válido.")
    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                raise ValueError("El PDF tiene contraseña. Cargue una copia que pueda leerse.")
            if not 1 <= len(doc) <= settings.max_pages:
                raise ValueError("Esta entrega admite PDF de 1 a 40 páginas.")
    except pymupdf.FileDataError:
        raise ValueError("El PDF está dañado o no puede abrirse.") from None


def create_app(
    settings=None,
    *,
    extractor=None,
    identifier=None,
    source_assessor=None,
    source_extractor=None,
    draft_engine=None,
    review_engine=None,
    office_renderer=None,
    proposal_engine=None,
    gmail_auth=None,
    intake_engine=None,
    preanalysis_engine=None,
    pool_integration_engine=None,
    pool_routing_engine=None,
    external_connectors=None,
    interface="workspace",
):
    if interface not in {"workspace", "recorrido"}:
        raise ValueError("Interfaz no reconocida.")
    settings = settings or Settings.load()
    store = CaseStore(settings.data_dir)
    service = CaseService(settings, store, extractor=extractor, identifier=identifier)
    management = ManagementStore(store)
    store.work_sessions = WorkSessions(store)
    service.management = management if settings.management_enabled else None
    store.management = service.management
    preanalysis = PreanalysisService(settings, store, management, service,
                                    engine=preanalysis_engine)
    service.preanalysis = preanalysis
    source_ocr = None
    if source_extractor is None:
        source_ocr = create_local_ocr("indra")
        source_extractor = PDFExtractor(source_ocr)
    corpus = None
    if settings.effective_retrieval_mode == "unified_v2":
        corpus = UnifiedCorpusBridge(settings.resolved_corpus_dir)
        if settings.retrieval_mode == "unified_v2" and not corpus.is_ready():
            raise DomainError(
                "El modo unified_v2 requiere corpus_master.sqlite y corpus_text.sqlite "
                "en PQRS_CLARO_CORPUS_DIR."
            )
    library = SourceLibrary(settings.data_dir, source_extractor, corpus=corpus)
    library_preparation = SourcePreparation(library)
    semantic_preparation = SemanticPreparation(library)
    verifications = SourceVerificationStore(settings.data_dir, library, store)
    sources_service = SourceService(settings, store, library, assessor=source_assessor,
                                    verifications=verifications)
    if external_connectors is None:
        external_connectors = default_connectors()
    sources_service.secop_connector = external_connectors.get("secop_ii")
    sources_service.semantic_preparation = semantic_preparation
    drafts_service = DraftService(settings, store, library, sources_service, engine=draft_engine)
    reviews_service = ReviewService(
        settings,
        store,
        library,
        sources_service,
        drafts_service,
        engine=review_engine,
    )
    drafts_service.reviews = reviews_service
    offices_service = OfficeService(
        settings, store, library, reviews_service, renderer=office_renderer
    )
    preparation = PreparationService(
        store, service, sources_service, drafts_service, reviews_service
    )
    reviews_service.preparation = preparation

    proposals = ResponseProposalService(settings, reviews_service, engine=proposal_engine)
    gmail = GmailService(settings, store, library, check_pdf, auth=gmail_auth)
    initial_review = IntakeService(settings, store, library, sources_service, engine=intake_engine)
    service.initial_review = initial_review
    initial_review.identification = service
    initial_review.downstream = (
        preparation, drafts_service, reviews_service, offices_service, proposals
    )
    preparation.initial_review = initial_review
    drafts_service.initial_review = initial_review
    reviews_service.initial_review = initial_review
    sources_service.initial_review = initial_review
    pool = PoolService(store, pdf_extractor=source_extractor, library=library)
    admin_review = PoolAdminReview(pool, preanalysis, offices_service)
    pool_jobs = PoolJobs(pool, PoolDrafts(
        settings, store, service, sources_service, drafts_service,
        preanalysis_engine=preanalysis_engine, integration_engine=pool_integration_engine,
    ))
    pool.on_initial = pool_jobs.schedule
    pool.on_integration = pool_jobs.schedule

    def enroll_receipt(case_id):
        library.link_all_collections(case_id)
        pool.enroll(case_id)

    def receive_fiaga_mail(case_id):
        if not pool.exists(case_id):
            pool.enroll(case_id)

    async def protect_review(request: Request):
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return
        path = request.scope["route"].path
        if path.startswith("/api/cases/{case_id}/pool"):
            return  # Each pool action checks its own profile, turn and revision.
        case_id = request.path_params.get("case_id")
        if path in {"/api/evidence", "/api/sources"}:
            case_id = (await request.form()).get("case_id")
        if path == "/api/sources/{source_id}/review":
            try:
                payload = await request.json()
            except ValueError:
                payload = None
            case_id = request.query_params.get("case_id") or (
                payload.get("case_id") if isinstance(payload, dict) else None
            )
        if path == "/api/gmail/messages/{mid}/import":
            try:
                payload = await request.json()
            except ValueError:
                payload = None
            if isinstance(payload, dict) and payload.get("mode") == "link":
                case_id = payload.get("target_case_id")
        if not case_id or not store.uses_fiaga(case_id):
            return
        if path in {
            "/api/cases/{case_id}", "/api/cases/{case_id}/management",
            "/api/cases/{case_id}/permanent", "/api/cases/{case_id}/restore",
            "/api/cases/{case_id}/initial-review/pilot-mode",
        }:
            raise Conflict("Usa el recorrido de revisión administrativa de FIAGA.")
        if request.headers.get("X-Fiaga-Actor") != "admin":
            raise Conflict("Solo el administrador puede verificar las cuatro etapas de FIAGA.")
        with store.connect() as db:
            row = db.execute("SELECT stage FROM case_pool WHERE case_id=?", (case_id,)).fetchone()
        if not row or row[0] != "admin_review":
            raise Conflict("La revisión administrativa de las cuatro etapas no está abierta.")

    @asynccontextmanager
    async def lifespan(app):
        store.recover_interrupted()
        library.recover()
        drafts_service.recover()
        reviews_service.recover()
        offices_service.recover()
        preparation.recover()
        proposals.recover()
        initial_review.recover()
        preanalysis.recover()
        library_preparation.start()
        semantic_preparation.start()
        for case_id in pool.unenrolled_receipts():
            enroll_receipt(case_id)
        pool_jobs.recover()
        sources_service.preload()
        yield
        pool_jobs.close()
        semantic_preparation.close()
        library_preparation.close()
        preanalysis.close()
        service.close()
        initial_review.close()
        gmail.close()
        proposals.close()
        preparation.close()
        sources_service.close()
        drafts_service.close()
        reviews_service.close()
        offices_service.close()
        if source_ocr is not None and hasattr(source_ocr, "close"):
            source_ocr.close()

    app = FastAPI(
        title="PQRS Claro",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(protect_review)],
    )

    @app.get("/api/cases/{case_id}/performance")
    def case_performance(case_id: str):
        store.get(case_id)
        return read_metrics(settings.data_dir, case_id)

    def route_responsibles(detail, tasks):
        if pool_routing_engine is not None:
            return suggest_responsibles(pool_routing_engine, detail, tasks)
        if not settings.api_key:
            raise DomainError(
                "Configura la clave de OpenAI para sugerir responsables con IA."
            )
        engine = OpenAIPoolRouting(
            settings.api_key,
            settings.model,
            service_tier=settings.source_service_tier,
        )
        try:
            return suggest_responsibles(engine, detail, tasks)
        finally:
            engine.client.close()

    app.state.store, app.state.service = store, service
    app.state.management = management
    app.state.pool, app.state.pool_jobs = pool, pool_jobs
    app.include_router(pool_router(pool, admin_review, routing=route_responsibles))

    @app.get("/api/cases/{case_id}/pool/document.docx")
    def pool_document(case_id: str):
        return approved_document(pool.get(case_id), settings.data_dir)

    @app.get("/api/cases/{case_id}/pool/document.pdf")
    def pool_document_pdf(case_id: str):
        return approved_document(pool.get(case_id), settings.data_dir, pdf=True)

    app.state.preanalysis = preanalysis
    app.include_router(preanalysis_router(preanalysis))
    app.state.library, app.state.sources = library, sources_service
    app.state.library_preparation = library_preparation
    app.state.semantic_preparation = semantic_preparation

    @app.get("/api/library/semantic-preparation")
    def semantic_preparation_status():
        return semantic_preparation.status()

    @app.get("/api/library/preparation")
    def library_preparation_status():
        return {**library_preparation.status(), "ra": sources_service.cache_status()}

    @app.post("/api/library/preparation/retry")
    def library_preparation_retry():
        return library_preparation.retry_errors()

    app.state.verifications = verifications
    app.state.drafts = drafts_service
    app.state.reviews = reviews_service
    app.state.offices = offices_service
    app.state.proposals = proposals
    app.include_router(response_proposal_router(proposals))
    app.state.preparation = preparation
    app.state.gmail = gmail
    app.state.initial_review = initial_review
    app.include_router(intake_router(initial_review))
    lifecycle_services = (
        preparation, service, sources_service, drafts_service,
        proposals, offices_service, reviews_service, gmail, library,
        verifications, initial_review, preanalysis, pool_jobs,
    )
    preparation.external_inputs = ExternalFeeds(store, library, lifecycle_services[1:])
    app.include_router(management_router(management, service, lifecycle_services))
    app.include_router(work_sessions_router(store.work_sessions))
    app.include_router(lifecycle_router(store, lifecycle_services))
    app.include_router(management_times_router(store))
    app.include_router(gmail_router(gmail, on_fiaga_receipt=receive_fiaga_mail))
    app.include_router(preparation_router(preparation))
    app.include_router(source_router(library, sources_service, store))
    app.include_router(document_view_router(store))
    app.include_router(evidence_router(library, sources_service, store, preparation))
    app.include_router(
        external_router(
            store,
            library,
            preparation=preparation,
            reviews=reviews_service,
            connectors=external_connectors,
        )
    )
    app.include_router(source_verification_router(verifications, sources_service))
    app.include_router(draft_router(drafts_service))
    app.include_router(review_router(reviews_service))
    app.include_router(office_router(offices_service))
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            expected = f"{request.url.scheme}://{request.headers.get('host')}"
            if (origin and origin != expected) or request.headers.get(
                "sec-fetch-site"
            ) == "cross-site":
                return JSONResponse(
                    {"detail": "Abra la aplicación local para realizar esta acción."}, 403
                )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(Conflict)
    async def conflict_handler(request, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(KeyError)
    async def missing_handler(request, exc):
        return JSONResponse({"detail": "No se encontró el expediente o la fuente solicitada."}, 404)

    @app.exception_handler(ValueError)
    async def value_handler(request, exc):
        message = (
            "Revise los campos de la identificación."
            if isinstance(exc, ValidationError)
            else str(exc)
        )
        return JSONResponse({"detail": message}, 422)

    @app.get("/api/config")
    def config():
        vector_status = {"status": "disabled"}
        if corpus and settings.unified_vectors:
            from .corpus_vectors import index_signature

            signature = index_signature(
                settings.resolved_corpus_dir, settings.data_dir / "semantic"
            )
            vector_status = {
                k: signature[k] for k in ("status", "total", "model") if k in signature
            }
        return dict(
            ready=bool(settings.api_key),
            management_enabled=settings.management_enabled,
            validation_mode=settings.data_dir.resolve().is_relative_to(ROOT / "output" / "qa"),
            model=settings.model,
            source_concurrency=sources_service.request_concurrency,
            draft_concurrency=min(6, max(1, settings.draft_concurrency)),
            max_upload_mb=settings.max_upload_mb,
            max_pages=settings.max_pages,
            initial_review_enabled=settings.initial_review_enabled,
            automatic_initial_review=settings.initial_review_enabled,
            initial_classification_provider=settings.initial_classification_provider,
            initial_classification_model=(JEV_CLASSIFICATION_MODEL
                if settings.initial_classification_provider == "jev" else settings.model),
            initial_classification_ready=(bool(get_jev_classification_key())
                if settings.initial_classification_provider == "jev" else bool(settings.api_key)),
            retrieval_mode=settings.effective_retrieval_mode,
            unified_corpus_ready=bool(corpus and corpus.is_ready()),
            corpus_vectors=vector_status,
            environment_label=settings.environment_label,
        )

    @app.get("/api/cases")
    def list_cases(deleted: bool = False):
        cases = management.inbox(
            deleted=deleted, initial_review_enabled=initial_review.enabled
        )
        stages = saved_stages(
            [case["id"] for case in cases], drafts=drafts_service.store,
            reviews=reviews_service.store, offices=offices_service.store,
        )
        offices = saved_offices(cases, reviews=reviews_service.store, offices=offices_service.store)
        return [{**case, "saved_stage": stages[case["id"]],
                 "office_progress": offices[case["id"]],
                 "processing": case_busy(case["id"], lifecycle_services)} for case in cases]

    def create_case(filename, data, receipt=None):
        case = store.create(filename, data, receipt=receipt)
        library.link_all_collections(case["id"])
        return case

    @app.post("/api/cases", status_code=201)
    async def upload(
        file: UploadFile = File(...), subject: str = Form('', max_length=240),
        reference: str = Form('', max_length=100), received_date: date | None = Form(None),
        due_date: date | None = Form(None),
        workflow: Literal["legacy", "fiaga"] = Form("legacy"),
    ):
        try:
            data = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
            check_pdf(data, settings)
            received = received_date or date.today()
            if due_date and due_date < received:
                raise ValueError('La fecha límite no puede ser anterior a la recepción.')
            filename = Path((file.filename or "peticion.pdf").replace("\\", "/")).name[:180]
            receipt = dict(subject=subject.strip(), reference=reference.strip(),
                           received_date=received.isoformat(),
                           due_date=due_date.isoformat() if due_date else None)
            if workflow == "fiaga":
                case = store.create(filename, data, receipt={**receipt, "workflow": workflow})
                enroll_receipt(case["id"])
                return case
            return create_case(filename, data, receipt)
        finally:
            await file.close()

    @app.get("/api/demo.pdf")
    def demo_pdf():
        return FileResponse(
            ROOT / "examples" / "peticion_ejemplo.pdf", media_type="application/pdf"
        )

    @app.post("/api/cases/demo", status_code=201)
    def demo():
        if service.management:
            raise Conflict("Usa la demostración del recorrido o recibe el PDF desde la bandeja.")
        data = (ROOT / "examples" / "peticion_ejemplo.pdf").read_bytes()
        check_pdf(data, settings)
        case = create_case("Ejemplo ficticio · tres solicitudes.pdf", data)
        return service.start(case["id"])

    @app.get("/api/cases/{case_id}")
    def get_case(case_id: str):
        case = store.get(case_id)
        fiaga = (case.get("receipt") or {}).get("workflow") == "fiaga"
        managed = management.get(case_id) if settings.management_enabled or fiaga else None
        if managed:
            managed["owner_name"] = ("Administrador" if fiaga and managed["owner_id"] == "admin"
                                     else next((m["name"] for m in management.managers()
                                                if m["id"] == managed["owner_id"]), None))
        navigation = store.workflow_summary(
            {case_id: case["version"]}, initial_review_enabled=initial_review.required(case)
        )[case_id]
        stage = saved_stages([case_id], drafts=drafts_service.store,
                             reviews=reviews_service.store, offices=offices_service.store)[case_id]
        return {**case, **navigation, "saved_stage": stage,
                **({"has_saved_response_reading": bool(reviews_service.store.reading(case_id))}
                   if fiaga else {}),
                "office_progress": saved_offices(
                    [case], reviews=reviews_service.store, offices=offices_service.store
                )[case_id],
                "analysis_running": case_id in service.active,
                **({"management": managed} if managed else {})}

    @app.post("/api/cases/{case_id}/analyze", status_code=202)
    def analyze(case_id: str):
        return service.start(case_id)

    @app.put("/api/cases/{case_id}/identification")
    def save(case_id: str, body: SaveIdentification):
        return service.save(case_id, body.version, body.identification.model_dump(mode="json"))

    @app.post("/api/cases/{case_id}/confirm")
    def confirm(case_id: str, body: Confirm):
        return service.confirm(case_id, body.version)

    @app.get("/api/cases/{case_id}/original")
    def original(case_id: str):
        case = store.get(case_id)
        return FileResponse(
            store.original(case_id),
            media_type="application/pdf",
            filename=case["filename"],
            content_disposition_type="inline",
            headers={"Content-Security-Policy": "default-src 'none'; sandbox"},
        )

    @app.get("/api/cases/{case_id}/pages/{number}.png")
    def page_image(case_id: str, number: int):
        with pymupdf.open(store.original(case_id)) as doc:
            if not 1 <= number <= len(doc):
                raise HTTPException(404, "No existe esa página.")
            page = doc[number - 1]
            scale = min(1.5, 1800 / max(page.rect.width, page.rect.height, 1.0))
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            return Response(pix.tobytes("png"), media_type="image/png")

    static = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=static), name="static")

    @app.get("/anterior")
    def previous_interface():
        return FileResponse(static / "index.html")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return Response(status_code=204)

    if interface == "recorrido":
        from .recorrido_ui import mount_recorrido_ui

        mount_recorrido_ui(app)
    else:
        @app.get("/")
        def home():
            return FileResponse(static / "workspace" / "index.html")

    return app


if __name__ == "__main__":
    import uvicorn

    settings = Settings.load()
    uvicorn.run(create_app(settings), host="127.0.0.1", port=settings.port, access_log=False)
