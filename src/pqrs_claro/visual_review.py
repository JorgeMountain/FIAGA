"""Cotejo previo a la lectura. La activación visual es independiente de la segunda lectura."""

from contextlib import contextmanager

from .models import DomainError
from .performance_metrics import operation
from .reading_budget import choose
from .source_scope import source_in_scope


@contextmanager
def reader_verifier(service):
    """El dueño del lector cierra su cliente. Los inyectados siguen siendo del llamador."""
    supplied = getattr(service, "ocr_verifier", None)
    settings = service.settings
    if (supplied is not None or not getattr(settings, "ocr_vision_verify", False)
            or not settings.api_key or service.assessor is not None):
        yield supplied
        return
    from .ocr_vision_verifier import OcrVisionVerifier

    verifier = OcrVisionVerifier(
        settings.api_key, settings.resolved_fast_model, settings.data_dir,
        service.library,
        max_pages_per_request=getattr(settings, "ocr_vision_max_pages", 4),
        service_tier=settings.general_service_tier,
        reasoning_effort=settings.auxiliary_reasoning_effort,
    )
    try:
        yield verifier
    finally:
        verifier.close()


def prepare_for_reader(search, request, rows, verifier, check_scope, *,
                       case_id, followup=False, budget=False, public=False,
                       expand_context=None):
    """Las ampliaciones preceden al cotejo. Un dictamen nunca cambia el ámbito."""
    if verifier is None:
        return choose(request, rows, followup=followup) if budget else rows
    check_scope()
    if request.get("case_id") != case_id:
        raise DomainError("El cotejo no corresponde al expediente.")
    if any(not source_in_scope(request, r) for r in rows):
        raise DomainError("Hay un pasaje fuera del ámbito del cotejo.")
    should_expand = bool(public) if expand_context is None else bool(expand_context)
    if should_expand and not followup and getattr(search, "retriever", None) is not None:
        try:
            from .visual_context import prepare_visual_context
        except ModuleNotFoundError:
            prepare_visual_context = None
        if prepare_visual_context is not None:
            with operation("sources.visual_context", request_id=request["id"]):
                rows = prepare_visual_context(search, request, rows)
            check_scope()
            if any(not source_in_scope(request, r) for r in rows):
                raise DomainError("La ampliación contiene fuentes fuera del ámbito autorizado.")
    if budget:
        rows = choose(request, rows, followup=followup)
    # El ensayo de normativa no debe enviar imágenes de expedientes ni de
    # otras colecciones. El lector institucional conserva su política ordinaria.
    targets = list(range(len(rows)))
    if public:
        targets = []
        for i, row in enumerate(rows):
            meta = row.get("retrieval_metadata") or {}
            proof = meta.get("passage_confidence") or {}
            if (meta.get("visual_context") and proof.get("public_norm") is True
                    and not row.get("case_id") and row.get("category") in
                    ("institutional_norm", "national_norm")):
                targets.append(i)
    selected = [rows[i] for i in targets]
    if not any(c.get("needs_review") for c in selected):
        return rows
    check_scope()
    with operation("sources.ocr_vision_verify", request_id=request["id"]):
        verified = verifier.verify_candidates(case_id, selected)
    check_scope()
    result = list(rows)
    fields = ("chunk_id", "source_id", "case_id", "collection_id", "document_id", "version",
              "sha256", "page", "line_start", "line_end", "quote", "extraction_revision")
    for i, row in zip(targets, verified, strict=True):
        if any(row.get(k) != rows[i].get(k) for k in fields):
            raise DomainError("El cotejo devolvió un fragmento distinto del solicitado.")
        result[i] = row
    return result
