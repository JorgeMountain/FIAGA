import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import MemorySaver
from test_source_uncertainties import fixture as conflicting_regulations

from pqrs_claro import config
from pqrs_claro.draft_engine import _candidate_inventory
from pqrs_claro.draft_service import DraftService
from pqrs_claro.evidence_contract import apply_evidence_contract
from pqrs_claro.independent_support import assess_with_independent_support
from pqrs_claro.models import DomainError
from pqrs_claro.review_service import ReviewService
from pqrs_claro.source_assessment import (
    OpenAISourceAssessor,
    _IndependentLocatedSourceSelection,
    _LocatedSourceSelection,
    _SourceSelection,
)
from pqrs_claro.source_graph import build_source_graph


def example():
    text = "¿Qué fechas indicaba el calendario de admisión 2027-1 para presentar el examen?"
    request = {
        "id": "P2",
        "description": text,
        "case_id": "test",
        "allowed_collection_ids": ["historical"],
        "request_requirements": [{"id": "R1", "text": text}],
    }
    quote = "El examen de admisión se efectuará el 26 y el 27 de octubre de 2026."
    native = {
        "source_id": "guia",
        "document_id": "guia",
        "chunk_id": "guia:44:5:6",
        "quote": quote,
        "title": "Guía 2027-1",
        "filename": "guia.pdf",
        "page": 44,
        "line_start": 5,
        "line_end": 6,
        "version": 1,
        "sha256": "a" * 64,
        "extraction_revision": 1,
        "category": "institutional_norm",
        "method": "native",
        "review_status": "reviewed",
        "validity": "current",
        "is_latest": True,
        "needs_review": False,
        "extraction_status": "partial",
        "location_kind": "page",
    }
    ocr = {
        **native,
        "chunk_id": "cal:1:2:3",
        "source_id": "cal",
        "document_id": "cal",
        "title": "Calendario aprobado",
        "filename": "cal.pdf",
        "page": 1,
        "category": "historical_attachment",
        "collection_id": "historical",
        "sha256": "b" * 64,
        "needs_review": True,
        "method": "ocr",
        "validity": "not_applicable",
    }
    return request, [ocr, native]


def assessed(request, candidates, claim="El examen se realizaría el 26 y 27 de octubre de 2026.",
             *, selected=None):
    chosen = candidates if selected is None else selected
    selection = _SourceSelection.model_validate(
        {
            "status": "references_found",
            "summary": claim,
            "warnings": [],
            "missing": [],
            "supports": [
                {
                    "chunk_id": c["chunk_id"],
                    "reason": claim,
                    "role": ("fact" if c["category"] == "case_evidence" else "rule")
                    if c["method"] == "native" else "historical_evidence",
                }
                for c in chosen
            ],
            "coverage_complete": True,
            "coverage": [
                {
                    "aspect": request["description"],
                    "claim": claim,
                    "use": "attributed_content",
                    "explanation": "La información consta en el pasaje.",
                    "citations": [
                        {"chunk_id": c["chunk_id"], "quote": c["quote"]} for c in chosen
                    ],
                    "application": {
                        "status": "not_requested",
                        "uncertainty_indexes": [],
                        "explanation": "Se pregunta por el contenido del calendario.",
                    },
                }
            ],
            "requirement_checks": [
                {
                    "requirement_id": "R1",
                    "status": "supported",
                    "coverage_indexes": [0],
                    "missing_indexes": [],
                    "explanation": "El pasaje contiene la información solicitada.",
                }
            ],
        }
    )
    return OpenAISourceAssessor._materialize(selection, request, candidates)


def test_separate_native_reading_keeps_open_ocr_outside_the_draft():
    req, candidates = example()
    calls, scope_checks = [], []

    def read(request, rows):
        calls.append([r["source_id"] for r in rows])
        return assessed(request, rows)

    result = assess_with_independent_support(
        req, candidates, read, check_scope=lambda: scope_checks.append(1)
    )
    assert calls == [["cal", "guia"], ["guia"]] and len(scope_checks) == 2
    result = apply_evidence_contract(req, result)
    assert result["status"] == "references_found" and result["missing"] == []
    assert [s["source_id"] for s in result["supports"]] == ["guia"]
    assert result["sufficiency"]["coverage"][0]["citations"] == [
        {"chunk_id": candidates[1]["chunk_id"], "quote": candidates[1]["quote"]}
    ]
    [check] = result["secondary_source_checks"]
    assert check["linked_source_ids"] == ["cal"] and check["resolution"]["status"] == "open"
    assert not check["blocks_approval"]
    chunks = {r["chunk_id"]: r for r in candidates}
    choices = ReviewService._supports(req, result, chunks)
    assert [c["source_id"] for c in choices] == ["guia"]
    old_groups = [{"chunks": doc["chunks"]} for doc in result["candidate_documents"]]
    old_finding = {**result, "candidate_documents": old_groups}
    assert ReviewService._supports(req, old_finding, chunks) == choices
    assert [d["source_id"] for d in _candidate_inventory(result)] == ["guia"]
    assert not any("transcripción" in warning for warning in result["warnings"])
    row = {"pending": ReviewService._pending([], result, request=req)}
    assert DraftService._ready_for_draft(row, result)
    assert "approval" not in row


def test_graph_checks_case_scope_before_a_second_read():
    req, candidates = example()
    reads = []

    def read(request, rows):
        reads.append(len(rows))
        return assessed(request, rows)

    def check_scope():
        if reads:
            raise DomainError("Vínculo retirado")

    graph = build_source_graph(
        lambda request, chunks: chunks, SimpleNamespace(assess=read),
        MemorySaver(), check_scope=check_scope,
    )
    with pytest.raises(DomainError, match="Vínculo retirado"):
        graph.invoke({"request": req, "chunks": candidates},
                     {"configurable": {"thread_id": "test-revocation"}})
    assert reads == [2]


def test_disabling_conditional_read_restores_one_selection(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.delenv("PQRS_CLARO_INDEPENDENT_OCR_READ", raising=False)
    assert config.Settings.load().independent_ocr_read
    monkeypatch.setenv("PQRS_CLARO_INDEPENDENT_OCR_READ", "0")
    settings = config.Settings.load()
    req, candidates = example()
    calls = []

    def read(request, rows):
        calls.append(len(rows))
        return assessed(request, rows)

    graph = build_source_graph(lambda request, chunks: chunks, SimpleNamespace(assess=read),
                               MemorySaver(), independent_ocr_read=settings.independent_ocr_read)
    state = graph.invoke({"request": req, "chunks": candidates},
                         {"configurable": {"thread_id": "classic-ocr"}})
    assert calls == [2] and state["finding"]["status"] == "needs_evidence"
    assert not state["finding"].get("secondary_source_checks")
    monkeypatch.setenv("PQRS_CLARO_INDEPENDENT_OCR_READ", "typo")
    with pytest.raises(ValueError, match="PQRS_CLARO_INDEPENDENT_OCR_READ"):
        config.Settings.load()


@pytest.mark.parametrize(
    "reason",
    [
        "contradiction",
        "different_date",
        "event",
        "actor",
        "rescheduled",
        "negation",
        "provider_error",
        "incomplete",
        "revoked",
        "duplicate_original",
        "invented_quote",
        "wrong_page",
        "named_authority",
        "unreviewed",
        "certification",
        "error_on_primary",
    ],
)
def test_incomplete_or_conflicting_evidence_preserves_ocr_gate(reason):
    req, candidates = example()
    primary = assessed(req, candidates)
    alternate = assessed(req, candidates[1:])
    if reason == "contradiction":
        primary["missing"][0]["basis"] = "contradiction"
    elif reason == "different_date":
        alternate["sufficiency"]["coverage"][0]["claim"] = "26 y 27 de noviembre de 2026."
    elif reason in {"event", "actor", "rescheduled", "negation"}:
        wording = {
            "event": "La inscripción se realizaría",
            "actor": "El examen de otra sede se realizaría",
            "rescheduled": "El examen se reprogramó para",
            "negation": "El examen no se realizaría",
        }
        alternate["sufficiency"]["coverage"][0]["claim"] = (
            wording[reason] + " el 26 y 27 de octubre de 2026."
        )
    elif reason == "incomplete":
        alternate["sufficiency"]["requirement_checks"] = []
    elif reason == "revoked":
        candidates[1]["collection_id"] = "restricted"
    elif reason == "duplicate_original":
        candidates[1]["sha256"] = candidates[0]["sha256"]
    elif reason == "invented_quote":
        alternate["sufficiency"]["coverage"][0]["citations"][0]["quote"] = "La sede era otra."
    elif reason == "wrong_page":
        alternate["supports"][0]["page"] += 1
    elif reason == "named_authority":
        req["description"] = "¿Qué fecha figuraba en la Resolución 15?"
    elif reason == "unreviewed":
        candidates[1]["review_status"] = "pending"
    elif reason == "certification":
        req["description"] = "Solicito certificación de la fecha del examen."
    elif reason == "error_on_primary":
        primary["status"] = "error"

    calls = []

    def read(request, rows):
        calls.append(len(rows))
        if len(calls) == 1:
            return deepcopy(primary)
        if reason == "provider_error":
            raise DomainError("Proveedor temporalmente indisponible.")
        return alternate

    result = assess_with_independent_support(req, candidates, read)
    assert calls == (
        [2, 1]
        if reason
        in {
            "different_date",
            "event",
            "actor",
            "rescheduled",
            "negation",
            "incomplete",
            "provider_error",
            "invented_quote",
            "wrong_page",
        }
        else [2]
    )
    assert result["missing"] == primary["missing"]
    assert not result.get("secondary_source_checks")
    row = {"pending": ReviewService._pending([], result, request=req)}
    assert not DraftService._ready_for_draft(row, result)


@pytest.mark.parametrize(("field", "original"), [
    ("source_refs", "Por favor expida una certificación de las fechas del examen."),
    ("source_refs", "Indique los días del examen y que emita una certificación."),
    ("request_requirements", "Expida una certificación con las fechas del examen."),
    ("source_refs", "Según el Calendário aprobado que adjunto, ¿qué días indica para el examen?"),
    ("description", "Indique qué fechas consignaba el archivo CAL.PDF para el examen."),
])
def test_original_mandate_or_named_transcription_preserves_control(field, original):
    req, candidates = example()
    if field == "source_refs":
        req[field] = [{"quote": original}]
    elif field == "request_requirements":
        req[field][0]["text"] = original
    else:
        req[field] = original
    calls = []

    def read(request, rows):
        calls.append(len(rows))
        return assessed(request, rows)

    result = assess_with_independent_support(req, candidates, read)
    assert calls == [2] and result["status"] == "needs_evidence"
    assert not result.get("secondary_source_checks") and result["missing"][0]["blocks_approval"]


@pytest.mark.parametrize(("reference", "expected_calls"), [
    ("De acuerdo con el calendario de admisión 2027-1", [2, 1]),
    ("De acuerdo con el Acuerdo 446", [2]),
    ("De acuerdo con el Acuerdo Superior", [2]),
])
def test_de_acuerdo_con_only_preserves_gate_for_a_named_authority(reference, expected_calls):
    req, candidates = example()
    req["description"] = f"{reference}, ¿qué fechas se indicaban para presentar el examen?"
    calls = []

    def read(request, rows):
        calls.append(len(rows))
        return assessed(request, rows)

    result = assess_with_independent_support(req, candidates, read)
    assert calls == expected_calls
    assert result["status"] == ("needs_evidence" if len(calls) == 1 else "references_found")


@pytest.mark.parametrize(("question", "claim", "category"), [
    ("¿Cuántos libros permite retirar el préstamo externo?",
     "El reglamento permite retirar tres libros simultáneamente.", "institutional_norm"),
    ("¿Por qué canal se reciben solicitudes de tutoría?",
     "Las solicitudes de tutoría se reciben mediante el portal de la facultad.", "case_evidence"),
])
def test_native_candidate_not_chosen_on_first_read_can_support_answer(question, claim, category):
    request, candidates = example()
    request["id"] = "consulta"
    request["description"] = request["request_requirements"][0]["text"] = question
    ocr, native = candidates
    ocr.update(title="Anexo escaneado", filename="anexo.pdf", quote=claim)
    native.update(
        title="Condiciones del servicio", filename="servicio.pdf", quote=claim,
        category=category,
        case_id=request["case_id"] if category == "case_evidence" else None,
    )
    distractor = {**native, "source_id": "otro", "document_id": "otro", "sha256": "f"*64,
                  "chunk_id": "otro:2:1:5", "quote": "Requisitos para ingreso a posgrados."}
    calls = []

    def read(current, rows):
        calls.append([r["chunk_id"] for r in rows])
        if len(calls) == 1:
            # The OCR-only finding is valid, but carries a mandatory transcription check.
            return assessed(current, rows, claim, selected=[ocr])
        assert current["_claims_to_verify"] == [
            {"requirement_id": "R1", "claims": [{"claim": claim, "use": "attributed_content"}]}
        ]
        assert "_claims_to_verify" not in request
        assert {r["chunk_id"] for r in rows} == {native["chunk_id"], distractor["chunk_id"]}
        return assessed(current, rows, claim, selected=[native])

    result = assess_with_independent_support(request, [ocr, distractor, native], read)
    assert len(calls) == 2
    assert result["status"] == "references_found" and not result["missing"]
    assert [s["source_id"] for s in result["supports"]] == [native["source_id"]]
    assert result["secondary_source_checks"][0]["linked_source_ids"] == [ocr["source_id"]]
    assert result["sufficiency"]["coverage"][0]["citations"] == [
        {"chunk_id": native["chunk_id"], "quote": claim}
    ]


def test_native_candidate_conflicting_with_ocr_amount_does_not_clear_control():
    request, (scan, native) = example()
    request["description"] = request["request_requirements"][0]["text"] = "¿Cuál es la tarifa?"
    scan["quote"] = "La tarifa por persona es de 120,50 pesos."
    native["quote"] = "La tarifa por persona es de 120,05 pesos."
    def read(current, rows):
        source = native if "_claims_to_verify" in current else scan
        return assessed(current, [source], source["quote"])
    result = assess_with_independent_support(request, [scan, native], read)
    assert result["independent_read_status"] == "insufficient"
    assert result["missing"][0]["blocks_approval"]


def test_partial_independent_coverage_keeps_ocr_for_compound_question():
    request, (scan, native) = example()
    question = "¿Cuál es el plazo y cuál es el canal para pedir una tutoría?"
    request["description"] = question
    request["request_requirements"][0]["text"] = "Indicar el plazo."
    missing_unit = {"id": "R2", "text": "Indicar el canal."}
    scan["quote"] = "La solicitud se presenta en el portal, con dos días de anticipación."
    native["quote"] = "Las solicitudes deben presentarse con dos días de anticipación."
    claim = "El plazo es de dos días de anticipación."
    primary = assessed(request, [scan, native], claim, selected=[scan])
    secondary = assessed(request, [native], claim)
    request["request_requirements"] = [*request["request_requirements"], missing_unit]
    proof = primary["sufficiency"]
    proof["request_requirements"] = request["request_requirements"]
    proof["coverage"].append(
        {**deepcopy(proof["coverage"][0]), "claim": "Se solicita en el portal."}
    )
    proof["requirement_checks"].append({**deepcopy(proof["requirement_checks"][0]),
                                        "requirement_id": "R2", "coverage_indexes": [1]})
    reads = []

    def read(current, rows):
        reads.append(len(rows))
        if len(reads) == 1:
            return primary
        assert len(current["_claims_to_verify"]) == 2
        return secondary

    result = assess_with_independent_support(request, [scan, native], read)
    assert reads == [2, 1]
    assert result["independent_read_status"] == "insufficient"
    assert result["missing"] == primary["missing"]


def test_source_reader_receives_hypotheses_separate_from_citable_passages():
    request, (_, native) = example()
    hypotheses = [{"requirement_id": "R1", "claims": [
        {"claim": "Enunciado provisional para comprobar.", "use": "attributed_content"}
    ]}]
    calls = []

    def parse(**args):
        calls.append(args)
        return SimpleNamespace(status="incomplete", output_parsed=None)

    reader = OpenAISourceAssessor("test-not-real", "test-model")
    reader.client.close()
    reader.client = SimpleNamespace(responses=SimpleNamespace(parse=parse))
    for current in [request, {**request, "_claims_to_verify": hypotheses}]:
        with pytest.raises(DomainError, match="no terminó"):
            reader.assess(current, [native])
    initial, alternate = [json.loads(call["input"]) for call in calls]
    assert "hypotheses_to_verify" not in initial
    assert alternate["hypotheses_to_verify"] == hypotheses
    assert alternate["request"] == initial["request"]
    assert "_claims_to_verify" not in alternate["request"]
    assert alternate["candidates"] == initial["candidates"]
    assert "confirmar o refutar" in calls[1]["instructions"]
    assert "fórmula genérica" in calls[1]["instructions"]
    assert calls[0]["text_format"] is _LocatedSourceSelection
    assert calls[1]["text_format"] is _IndependentLocatedSourceSelection


@pytest.mark.parametrize(
    "alternate_claim",
    [
        "Según la Guía técnica para aspirantes nuevos 2027-1 - V4, el examen de admisión "
        "se efectuará el 26 y el 27 de octubre de 2026.",
        "La Guía técnica para aspirantes nuevos 2027-1 - V4 señala que el examen de admisión "
        "se efectuará el 26 y el 27 de octubre de 2026.",
        "La Guía técnica para aspirantes nuevos 2027-1 establece que el examen de admisión "
        "se efectuaría el 26 y 27 de octubre de 2026.",
        "El calendario de admisión para el período 2027-1 consignaba el examen de admisión "
        "para el 26 y 27 de octubre de 2026.",
        "Para la convocatoria 2027-1, el examen de admisión se efectuará el 26 y el 27 "
        "de octubre de 2026.",
        "El examen de admisión de la convocatoria 2027-1 se presentará en los días 26 y 27 "
        "de octubre de 2026.",
        "El examen de admisión para el periodo 2027-1 estaba programado para los días "
        "26 y 27 de octubre de 2026.",
    ],
)
def test_harmless_attribution_and_period_paraphrases_pass_independent_read(alternate_claim):
    request, (scan, native) = example()
    native["title"] = "Guía técnica para aspirantes nuevos 2027-1 - V4"
    primary_claim = (
        "El calendario de admisión para 2027-1 establecía el examen "
        "para los días 26 y 27 de octubre de 2026."
    )
    primary = assessed(request, [scan, native], primary_claim)
    secondary = assessed(request, [native], alternate_claim)

    def read(current, rows):
        return secondary if "_claims_to_verify" in current else primary

    result = assess_with_independent_support(request, [scan, native], read)
    assert result["independent_read_status"] == "supported"
    assert result["status"] == "references_found" and not result["missing"]
    assert [s["source_id"] for s in result["supports"]] == [native["source_id"]]
    assert result["secondary_source_checks"][0]["blocks_approval"] is False


@pytest.mark.parametrize(
    ("alternate_title", "alternate_claim"),
    [
        (
            "Guía técnica para aspirantes nuevos 2026-2 - V4",
            "Según la Guía técnica para aspirantes nuevos 2026-2 - V4, el examen de admisión "
            "se efectuará el 26 y el 27 de octubre de 2026.",
        ),
        (
            "Guía técnica para aspirantes nuevos 2027-1 - V4",
            "Para la convocatoria 2026-2, el examen de admisión se efectuará el 26 y el 27 "
            "de octubre de 2026.",
        ),
        (
            "Guía técnica para aspirantes nuevos 2027-1 - V4",
            "El examen de admisión se efectuará el 26 y el 27 de octubre de 2026.",
        ),
        (
            "Guía técnica para aspirantes nuevos 2027-1 - V4",
            "Para la convocatoria 2027-1, el examen de admisión se realizó el 26 y el 27 "
            "de octubre de 2026.",
        ),
        (
            "Guía técnica para aspirantes nuevos 2027-1 - V4",
            "El Consejo Académico dispuso que para 2027-1 el examen de admisión se efectuará "
            "el 26 y el 27 de octubre de 2026.",
        ),
        (
            "Guía técnica para aspirantes nuevos 2027-1 - V4",
            "Para la convocatoria 2027-1, el examen de admisión virtual se efectuará el 26 y "
            "el 27 de octubre de 2026.",
        ),
    ],
)
def test_period_authority_tense_or_condition_changes_still_keep_ocr_gate(
    alternate_title, alternate_claim
):
    request, (scan, native) = example()
    native["title"] = alternate_title
    primary_claim = (
        "El calendario de admisión para 2027-1 establecía el examen "
        "para los días 26 y 27 de octubre de 2026."
    )
    primary = assessed(request, [scan, native], primary_claim)
    secondary = assessed(request, [native], alternate_claim)

    def read(current, rows):
        return secondary if "_claims_to_verify" in current else primary

    result = assess_with_independent_support(request, [scan, native], read)
    assert result["independent_read_status"] == "insufficient"
    assert result["missing"] == primary["missing"]
    assert not result.get("secondary_source_checks")


def test_swapped_multi_period_claims_do_not_match():
    request, (scan, native) = example()
    primary = assessed(
        request,
        [scan, native],
        "Los admitidos de 2026-2 pueden reservar cupo para 2027-1.",
    )
    secondary = assessed(
        request,
        [native],
        "Los admitidos de 2027-1 pueden reservar cupo para 2026-2.",
    )

    def read(current, rows):
        return secondary if "_claims_to_verify" in current else primary

    result = assess_with_independent_support(request, [scan, native], read)
    assert result["independent_read_status"] == "insufficient"
    assert result["missing"] == primary["missing"]


def test_conflicting_native_sources_remain_auditable_with_separate_ocr_control():
    request, (scan, _) = example()
    _, native, selection = conflicting_regulations()
    for source in native:
        source["method"] = "native"
    question = "¿Cuántas horas dura la reserva de la sala?"
    request["description"] = request["request_requirements"][0]["text"] = question
    scan["quote"] = native[0]["quote"]
    claim = "La reserva caduca a las seis horas."
    primary = assessed(request, [scan, *native], claim, selected=[scan])
    secondary = OpenAISourceAssessor._materialize(
        _SourceSelection.model_validate(selection), request, native)

    def read(current, rows):
        if "_claims_to_verify" in current:
            assert rows == native
            return secondary
        return primary

    result = assess_with_independent_support(request, [scan, *native], read)
    assert result["missing"] == primary["missing"] and result["checks"] == primary["checks"]
    assert result["supports"] == primary["supports"]
    assert "secondary_source_checks" not in result
    conflict, = result["independent_read_conflicts"]
    assert conflict["requirement_ids"] == ["R1"] and conflict["reason"]
    assert [(c["source_id"], c["quote"]) for c in conflict["citations"]] == [
        (s["source_id"], s["quote"]) for s in native
    ]
    assert result["independent_read_reason"] == "alternate_missing"


def _confirmed(finding, *, indexes=(0,), requirement_id="R1", hypothesis_index=0):
    return {
        **finding,
        "independent_verifications": [
            {
                "requirement_id": requirement_id,
                "hypothesis_index": hypothesis_index,
                "status": "confirmed",
                "coverage_indexes": list(indexes),
                "explanation": "Los pasajes nativos acreditan el mismo contenido.",
            }
        ],
    }


def test_independent_read_passes_all_authorized_native_candidates_even_when_one_was_cited():
    req, (ocr, native_p44) = example()
    native_p3 = {
        **native_p44,
        "chunk_id": "guia:3:1:10",
        "page": 3,
        "quote": "Calendario de admisión 2027-1: Examen de admisión 26 y 27 de octubre de 2026.",
    }
    calls = []

    def read(current, rows):
        calls.append([r["chunk_id"] for r in rows])
        if "_claims_to_verify" not in current:
            return assessed(current, rows, selected=[ocr, native_p44])
        return _confirmed(assessed(current, rows, selected=[native_p3, native_p44]))

    result = assess_with_independent_support(req, [ocr, native_p3, native_p44], read)
    assert calls == [
        [ocr["chunk_id"], native_p3["chunk_id"], native_p44["chunk_id"]],
        [native_p3["chunk_id"], native_p44["chunk_id"]],
    ]
    assert result["independent_read_status"] == "supported"
    assert not result["missing"]


@pytest.mark.parametrize(
    ("ocr_title", "native_title", "question", "primary_claim", "alternate_claim"),
    [
        (
            "Resolución Académica 00031 · 2026/08/14 · código 35233367",
            "Guía técnica para aspirantes nuevos 2027-1 - V4",
            "Indicar qué fechas establecía el calendario de la convocatoria 2027-1 para "
            "presentar el examen de admisión.",
            "El calendario de admisión 2027-1 señala el 26 y el 27 de octubre de 2026 "
            "para el examen.",
            "La Guía técnica para aspirantes nuevos 2027-1 - V4 señala que el examen de "
            "admisión se efectuará el 26 y el 27 de octubre de 2026.",
        ),
        (
            "Resolución 012 · 2025/02/10 · código 551",
            "Manual de Matrículas",
            "¿De cuánto es el descuento en la matrícula por certificado electoral?",
            "La Resolución 012 establece un descuento del 10% en el valor de la matrícula "
            "por presentar certificado electoral.",
            "El Manual de Matrículas indica que el descuento en la matrícula por certificado "
            "electoral corresponde al 10%.",
        ),
        (
            "Acuerdo 088 · 2024/05/01 · código 120",
            "Reglamento Estudiantil",
            "¿Cuál es el plazo para solicitar revisión de calificaciones?",
            "El Acuerdo 088 fija un plazo de cinco días hábiles para solicitar revisión "
            "de calificaciones.",
            "Según el Reglamento Estudiantil, la solicitud de revisión de calificaciones "
            "debe presentarse en 5 días hábiles.",
        ),
        (
            "Circular 09 · 2023/08/11 · código 400",
            "Reglamento de Bibliotecas",
            "¿Cuántos libros se pueden retirar en préstamo externo?",
            "La Circular 09 permite retirar hasta 3 libros en préstamo externo.",
            "En préstamo externo se pueden retirar hasta tres libros.",
        ),
        (
            "Cronograma de mantenimiento",
            "Plan de inspecciones",
            "¿Qué días se programó la inspección de ascensores?",
            "El cronograma de mantenimiento consignó la inspección de ascensores "
            "para el 4 y el 5 de marzo de 2027.",
            "La inspección de ascensores estaba prevista para los días 4 y 5 de marzo de 2027.",
        ),
    ],
)
def test_structured_independent_verification_works_across_domains(
    ocr_title, native_title, question, primary_claim, alternate_claim
):
    req, (ocr, native) = example()
    req["description"] = req["request_requirements"][0]["text"] = question
    ocr.update(title=ocr_title, quote=primary_claim)
    native.update(title=native_title, quote=alternate_claim)
    primary = assessed(req, [ocr, native], primary_claim)
    secondary = _confirmed(assessed(req, [native], alternate_claim))

    def read(current, rows):
        return secondary if "_claims_to_verify" in current else primary

    result = assess_with_independent_support(req, [ocr, native], read)
    assert result["independent_read_status"] == "supported"
    assert result["status"] == "references_found" and not result["missing"]
    assert [s["source_id"] for s in result["supports"]] == [native["source_id"]]
    assert result["secondary_source_checks"][0]["blocks_approval"] is False


_EXAM_SCHEDULE_CLAIM = (
    "El calendario de admisión para el semestre 2027-1 consignó el examen de admisión "
    "para el 26 y el 27 de octubre de 2026."
)
_SHORT_EXAM_CLAIM = (
    "La guía de aspirantes nuevos 2027-1 fijaba el examen "
    "para el 26 y el 27 de octubre de 2026."
)
_TWO_INSPECTION_DATES = (
    "La inspección de ascensores se efectuará el 4 de marzo de 2027 y el 5 de abril de 2027."
)


@pytest.mark.parametrize(("native_claim", "native_quote", "supported"), [
    (_SHORT_EXAM_CLAIM, "El examen de admisión se efectuará el 26 y el 27 de octubre de 2026.",
     True),
    (_SHORT_EXAM_CLAIM, "La actividad se efectuará el 26 y el 27 de octubre de 2026.", False),
    (_SHORT_EXAM_CLAIM, "La inscripción se efectuará el 26 y el 27 de octubre de 2026.", False),
    (_SHORT_EXAM_CLAIM, "El examen de admisión se efectuará el 26 de octubre de 2026.", False),
    (_SHORT_EXAM_CLAIM, "El examen de admisión se efectuará el 26 y el 27 de octubre "
     "de 2026, el cual fue aplazado posteriormente.", False),
    pytest.param(_EXAM_SCHEDULE_CLAIM, "El examen de admisión se realizará el 26 y el 27 "
                 "de octubre de 2026 en las sedes de la Universidad.", True, id="lugar-tras-fecha"),
    pytest.param(_EXAM_SCHEDULE_CLAIM, "Las fechas para presentar el examen de admisión son "
                 "el 26 y el 27 de octubre de 2026.", True, id="fechas-para-presentar"),
    pytest.param(_EXAM_SCHEDULE_CLAIM, "El 26 y el 27 de octubre de 2026 se realizará "
                 "el examen de admisión.", True, id="fecha-antes-del-evento"),
    pytest.param(_EXAM_SCHEDULE_CLAIM, "El examen de admisión se efectuará los días lunes 26 "
                 "y martes 27 de octubre de 2026.", True, id="dias-de-la-semana"),
    (_EXAM_SCHEDULE_CLAIM, "El examen de admisión se efectuará el 25 y el 27 de octubre de 2026.",
     False),
    (_EXAM_SCHEDULE_CLAIM, "La inscripción al examen de admisión se efectuará "
     "el 26 y el 27 de octubre de 2026.", False),
])
def test_independent_schedule_claim_requires_matching_native_quote(
    native_claim, native_quote, supported
):
    req, (ocr, native) = example()
    ocr.update(title="Resolución Académica 00031 · 2026/08/14 · código 35233367",
               quote=_EXAM_SCHEDULE_CLAIM)
    native.update(title="Guía técnica para aspirantes nuevos 2027-1 - V4", quote=native_quote)

    def read(current, rows):
        if "_claims_to_verify" in current:
            return _confirmed(assessed(current, rows, native_claim))
        return assessed(current, rows, _EXAM_SCHEDULE_CLAIM)

    result = assess_with_independent_support(req, [ocr, native], read)
    contracted = apply_evidence_contract(req, result)
    if supported:
        assert result["independent_read_status"] == "supported"
        assert contracted["status"] == "references_found"
        assert not contracted["missing"]
        assert contracted["sufficiency"]["coverage"][0]["citations"] == [
            {"chunk_id": native["chunk_id"], "quote": native_quote}
        ]
        assert not contracted["secondary_source_checks"][0]["blocks_approval"]
    else:
        assert result["independent_read_status"] == "insufficient"
        assert contracted["status"] == "needs_evidence"
        assert any(m["reason_code"] == "transcription" and m["blocks_approval"]
                   for m in contracted["missing"])


@pytest.mark.parametrize(("primary_claim", "alternate_claim", "supported"), [
    (_EXAM_SCHEDULE_CLAIM, "El examen de admisión para el semestre 2027-1 se efectuará "
     "el 26 y el 27 de octubre de 2026.", True),
    (_EXAM_SCHEDULE_CLAIM, "El calendario de la convocatoria 2027-1 señalaba el 26 y el 27 "
     "de octubre de 2026 para el examen de admisión.", True),
    (_EXAM_SCHEDULE_CLAIM, "La inscripción al examen de admisión para el semestre 2027-1 "
     "se efectuará el 26 y el 27 de octubre de 2026.", False),
    (_EXAM_SCHEDULE_CLAIM, "La publicación de resultados del examen de admisión para el "
     "semestre 2027-1 se efectuará el 26 y el 27 de octubre de 2026.", False),
    (_EXAM_SCHEDULE_CLAIM, "El examen de admisión para el semestre 2027-2 se efectuará "
     "el 26 y el 27 de octubre de 2026.", False),
    (_EXAM_SCHEDULE_CLAIM, "El examen de admisión para el semestre 2027-1 se efectuará "
     "el 25 y el 27 de octubre de 2026.", False),
    (_EXAM_SCHEDULE_CLAIM, "El examen de admisión para el semestre 2027-1 estaba previsto "
     "para los días 26 y 27 de octubre de 2026.", True),
    (_EXAM_SCHEDULE_CLAIM, "El examen de admisión para el semestre 2027-1 se efectuará "
     "el 26 de octubre de 2026.", False),
    (_TWO_INSPECTION_DATES, "La inspección de ascensores se efectuará el 5 de marzo de 2027 "
     "y el 4 de abril de 2027.", False),
    (_TWO_INSPECTION_DATES, "La inspección de ascensores se efectuará el 5 de abril de 2027 "
     "y el 4 de marzo de 2027.", True),
    (
        "El cronograma de mantenimiento consignó la inspección de ascensores "
        "para el 4 y el 5 de marzo de 2027.",
        "El cronograma de mantenimiento consignó la inspección de calderas "
        "para el 4 y el 5 de marzo de 2027.", False,
    ),
    (
        "El cronograma de mantenimiento consignó la inspección de ascensores averiados "
        "para el 4 y el 5 de marzo de 2027.",
        "El cronograma de mantenimiento consignó la inspección de ascensores "
        "para el 4 y el 5 de marzo de 2027.", False,
    ),
    (
        "El cronograma indicó la visita técnica para el 15 de mayo de 2025.",
        "La visita técnica se realizará el 15 de mayo de 2025.", True,
    ),
    (
        "El cronograma indicó la visita técnica para el 15 de mayo de 2025.",
        "La visita técnica se realizó el 15 de mayo de 2025.", False,
    ),
])
def test_reported_event_requires_independent_evidence_for_the_same_fact(
    primary_claim, alternate_claim, supported
):
    req, (ocr, native) = example()
    req["description"] = req["request_requirements"][0]["text"] = "¿Qué se programó y cuándo?"
    ocr["quote"] = primary_claim
    native["quote"] = alternate_claim
    primary = assessed(req, [ocr, native], primary_claim)
    alternate = _confirmed(assessed(req, [native], alternate_claim))

    def read(current, rows):
        return alternate if "_claims_to_verify" in current else primary

    result = assess_with_independent_support(req, [ocr, native], read)
    if supported:
        assert result["independent_read_status"] == "supported"
        assert result["sufficiency"]["coverage"][0]["citations"] == [
            {"chunk_id": native["chunk_id"], "quote": native["quote"]}
        ]
        assert not result["missing"]
        assert result["secondary_source_checks"][0]["blocks_approval"] is False
    else:
        assert result["independent_read_status"] == "insufficient"
        assert result["missing"] == primary["missing"]


@pytest.mark.parametrize(
    ("primary_claim", "alternate_claim", "expected_invariant"),
    [
        (
            "El calendario de admisión 2027-1 señala el 26 y el 27 de octubre de 2026 "
            "para el examen.",
            "El examen de admisión 2027-1 se efectuará el 26 y el 27 de noviembre de 2026.",
            "numbers_dates",
        ),
        (
            "La tarifa de matrícula tiene un descuento del 10% por certificado electoral.",
            "La tarifa de matrícula tiene un descuento del 15% por certificado electoral.",
            "numbers_dates",
        ),
        (
            "La tarifa de matrícula tiene un descuento del 10% por certificado electoral.",
            "La tarifa de matrícula tiene un recargo del 10% por certificado electoral.",
            "qualifiers",
        ),
        (
            "El plazo para solicitar revisión de calificaciones es de 5 días hábiles.",
            "El plazo para solicitar revisión de calificaciones es de 5 días calendario.",
            "qualifiers",
        ),
        (
            "El calendario de admisión 2027-1 señala el 26 y el 27 de octubre de 2026 "
            "para el examen.",
            "Para 2027-1, el examen de admisión virtual se efectuará el 26 y el 27 de "
            "octubre de 2026.",
            "qualifiers",
        ),
        (
            "El reglamento permite retirar hasta 3 libros en préstamo externo.",
            "El reglamento no permite retirar hasta 3 libros en préstamo externo.",
            "negations",
        ),
        (
            "Para la convocatoria 2027-1, el examen de admisión se efectuará el 26 y 27 "
            "de octubre de 2026.",
            "Para la convocatoria 2027-1, el examen de admisión se realizó el 26 y 27 "
            "de octubre de 2026.",
            "modality",
        ),
        (
            "Para la convocatoria 2027-1, el examen de admisión se efectuará el 26 y 27 "
            "de octubre de 2026.",
            "Para la convocatoria 2027-1, el examen de admisión se reprogramó para el 26 "
            "y 27 de octubre de 2026.",
            "modality",
        ),
        (
            "Para la convocatoria 2027-1, el examen de admisión se efectuará el 26 y 27 "
            "de octubre de 2026.",
            "El examen de admisión se efectuará el 26 y 27 de octubre de 2026.",
            "periods",
        ),
        (
            "Los admitidos de 2026-2 pueden reservar cupo para 2027-1.",
            "Los admitidos de 2027-1 pueden reservar cupo para 2026-2.",
            "periods",
        ),
        (
            "Para la convocatoria 2027-1, el examen de admisión se efectuará el 26 y 27 "
            "de octubre de 2026.",
            "El Consejo Académico dispuso que para 2027-1 el examen de admisión se "
            "efectuará el 26 y 27 de octubre de 2026.",
            "authorities",
        ),
        (
            "El examen se realizaría el 26 y 27 de octubre de 2026.",
            "La inscripción se realizaría el 26 y 27 de octubre de 2026.",
            "topic_mismatch",
        ),
    ],
)
def test_deterministic_invariants_reject_false_confirmations_and_record_reason(
    primary_claim, alternate_claim, expected_invariant
):
    req, (ocr, native) = example()
    req["description"] = req["request_requirements"][0]["text"] = "Consulta institucional."
    ocr["quote"] = primary_claim
    native["quote"] = alternate_claim
    primary = assessed(req, [ocr, native], primary_claim)
    secondary = _confirmed(assessed(req, [native], alternate_claim))

    def read(current, rows):
        return secondary if "_claims_to_verify" in current else primary

    result = assess_with_independent_support(req, [ocr, native], read)
    assert result["independent_read_status"] == "insufficient"
    assert result["independent_read_reason"] == "invariant_mismatch"
    assert expected_invariant in result["independent_read_detail"]["failed_invariants"]
    assert result["missing"] == primary["missing"]
    assert not result.get("secondary_source_checks")


def test_unconfirmed_hypothesis_and_provider_error_record_explicit_reasons():
    req, (ocr, native) = example()
    primary = assessed(req, [ocr, native])
    unconfirmed = {
        **assessed(req, [native]),
        "independent_verifications": [
            {
                "requirement_id": "R1",
                "hypothesis_index": 0,
                "status": "unsupported",
                "coverage_indexes": [],
                "explanation": "Falta el período exacto en el pasaje.",
            }
        ],
    }

    result = assess_with_independent_support(
        req, [ocr, native], lambda c, r: unconfirmed if "_claims_to_verify" in c else primary
    )
    assert result["independent_read_status"] == "insufficient"
    assert result["independent_read_reason"] == "unconfirmed_hypothesis"
    assert result["independent_read_detail"]["status"] == "unsupported"

    def failing(current, rows):
        if "_claims_to_verify" in current:
            raise DomainError("Tiempo agotado.")
        return primary

    errored = assess_with_independent_support(req, [ocr, native], failing)
    assert errored["independent_read_status"] == "error"
    assert errored["independent_read_reason"] == "provider_error"


def test_openai_assessor_materializes_and_repairs_hypothesis_verifications():
    request, (_, native) = example()
    hypotheses = [
        {
            "requirement_id": "R1",
            "claims": [
                {
                    "claim": "El calendario de admisión 2027-1 señala el 26 y el 27 de octubre "
                    "de 2026 para el examen.",
                    "use": "attributed_content",
                }
            ],
        }
    ]
    base_selection = {
        "status": "references_found",
        "summary": "La guía confirma las fechas.",
        "warnings": [],
        "missing": [],
        "supports": [{"chunk_id": "C1", "reason": "Fechas del examen.", "role": "rule"}],
        "declared_checks": [],
        "coverage_complete": True,
        "coverage": [
            {
                "aspect": "Fechas del examen",
                "claim": "La Guía 2027-1 señala que el examen de admisión se efectuará el 26 "
                "y el 27 de octubre de 2026.",
                "use": "attributed_content",
                "explanation": "Consta en el pasaje nativo.",
                "citations": [{"chunk_id": "C1", "line_start": 1, "line_end": 1}],
                "application": {
                    "status": "not_requested",
                    "uncertainty_indexes": [],
                    "explanation": "Solo se consulta la fecha publicada.",
                },
            }
        ],
        "requirement_checks": [
            {
                "requirement_id": "R1",
                "status": "supported",
                "coverage_indexes": [0],
                "missing_indexes": [],
                "explanation": "Respaldado por la guía.",
            }
        ],
        "uncertainties": [],
    }
    responses = [
        _IndependentLocatedSourceSelection.model_validate(
            {**base_selection, "hypothesis_verifications": []}
        ),
        _IndependentLocatedSourceSelection.model_validate(
            {
                **base_selection,
                "hypothesis_verifications": [
                    {
                        "requirement_id": "R1",
                        "hypothesis_index": 0,
                        "status": "confirmed",
                        "coverage_indexes": [0],
                        "explanation": "Coinciden evento, período y fechas.",
                    }
                ],
            }
        ),
    ]
    calls = []

    def parse(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(status="completed", output_parsed=responses[len(calls) - 1])

    reader = OpenAISourceAssessor("test-not-real", "test-model")
    reader.client.close()
    reader.client = SimpleNamespace(responses=SimpleNamespace(parse=parse))
    result = reader.assess({**request, "_claims_to_verify": hypotheses}, [native])
    assert len(calls) == 2
    assert "citation_repair" in json.loads(calls[1]["input"])
    assert result["independent_verifications"] == [
        {
            "requirement_id": "R1",
            "hypothesis_index": 0,
            "status": "confirmed",
            "coverage_indexes": [0],
            "explanation": "Coinciden evento, período y fechas.",
        }
    ]


def test_independent_read_strips_primary_ocr_title_framing_while_keeping_period_and_invariants():
    req, (ocr, native) = example()
    req["description"] = req["request_requirements"][0]["text"] = (
        "Indicar qué fechas establecía el calendario de la convocatoria 2027-1 "
        "para presentar el examen de admisión."
    )
    ocr.update(
        title="Resolución Académica 00031 · 2026/08/14 · código 35233367",
        quote="ARTICULO 1. Calendario de admisión semestre 2027-1: Examen 26 y 27 de octubre.",
    )
    native.update(
        title="Guía técnica para aspirantes nuevos 2027-1 - V4",
        quote="El examen de admisión se efectuará el 26 y el 27 de octubre de 2026.",
    )
    primary_claim = (
        "La Resolución Académica 00031 presenta el calendario de admisión para el semestre "
        "2027-1 y señala que el examen de admisión tendría lugar el 26 y 27 de octubre de 2026."
    )
    alternate_claim = (
        "Según la Guía técnica para aspirantes nuevos 2027-1 - V4, el examen de admisión "
        "se efectuará el 26 y el 27 de octubre de 2026."
    )
    primary = assessed(req, [ocr, native], primary_claim)
    secondary = _confirmed(assessed(req, [native], alternate_claim))
    seen_hypotheses = []

    def read(current, rows):
        if "_claims_to_verify" in current:
            seen_hypotheses.append(current["_claims_to_verify"])
            return secondary
        return primary

    result = assess_with_independent_support(req, [ocr, native], read)
    assert len(seen_hypotheses) == 1
    sent_claim = seen_hypotheses[0][0]["claims"][0]["claim"]
    assert "Resolución Académica 00031" not in sent_claim
    assert "2027-1" in sent_claim
    assert "26 y 27 de octubre de 2026" in sent_claim
    assert result["independent_read_status"] == "supported"
    assert result["status"] == "references_found" and not result["missing"]
    assert [s["source_id"] for s in result["supports"]] == [native["source_id"]]


def test_independent_read_never_strips_non_support_authority_from_hypothesis():
    req, (ocr, native) = example()
    req["description"] = req["request_requirements"][0]["text"] = "Consulta sobre examen 2027-1."
    ocr.update(title="Anexo escaneado", quote="El Consejo Académico fijó el 26 de octubre.")
    native.update(
        title="Guía técnica 2027-1",
        quote="El examen de admisión para 2027-1 será el 26 de octubre de 2026.",
    )
    primary_claim = (
        "El Consejo Académico señaló que el examen de admisión 2027-1 "
        "será el 26 de octubre de 2026."
    )
    alternate_claim = "El examen de admisión 2027-1 será el 26 de octubre de 2026."
    primary = assessed(req, [ocr, native], primary_claim)
    secondary = _confirmed(assessed(req, [native], alternate_claim))
    seen = []

    def read(current, rows):
        if "_claims_to_verify" in current:
            seen.append(current["_claims_to_verify"][0]["claims"][0]["claim"])
            return secondary
        return primary

    result = assess_with_independent_support(req, [ocr, native], read)
    assert seen == [primary_claim]
    assert result["independent_read_status"] == "insufficient"
    assert result["independent_read_reason"] == "invariant_mismatch"
    assert "authorities" in result["independent_read_detail"]["failed_invariants"]


def test_independent_read_preserves_period_from_stripped_ocr_title_through_full_contract():
    req, (ocr, native) = example()
    req["description"] = req["request_requirements"][0]["text"] = (
        "¿Qué fecha indica la convocatoria 2027-1 para el examen?"
    )
    ocr.update(
        source_id="guia-ocr-2027",
        document_id="guia-ocr-2027",
        chunk_id="guia-ocr-2027:4:1:6",
        page=4,
        title="Guía de admisión 2027-1",
        filename="guia_admision_2027_1.pdf",
        quote="Convocatoria 2027-1: el examen de admisión se realizará el 26 de octubre.",
    )
    native.update(
        source_id="res-nativa-2027",
        document_id="res-nativa-2027",
        chunk_id="res-nativa-2027:2:1:6",
        page=2,
        title="Calendario oficial 2027-1",
        filename="calendario_oficial_2027_1.pdf",
        quote="Para la convocatoria 2027-1, el examen de admisión se efectuará el 26 de octubre.",
    )
    primary_claim = (
        "Conforme a la Guía de admisión 2027-1, el examen se realizará el 26 de octubre."
    )
    primary = assessed(req, [ocr, native], primary_claim, selected=[ocr])
    seen_hypotheses = []

    def read_matching_period(current, rows):
        if "_claims_to_verify" not in current:
            return primary
        hyp = current["_claims_to_verify"][0]["claims"][0]["claim"]
        seen_hypotheses.append(hyp)
        return _confirmed(assessed(current, rows, hyp, selected=[native]))

    verified = assess_with_independent_support(req, [ocr, native], read_matching_period)
    contracted = apply_evidence_contract(req, verified)
    assert len(seen_hypotheses) == 1
    assert "Guía de admisión 2027-1" not in seen_hypotheses[0]
    assert "2027-1" in seen_hypotheses[0]
    assert "examen de admisión" in seen_hypotheses[0]
    assert verified["independent_read_status"] == "supported"
    assert contracted["status"] == "references_found"
    assert [m for m in contracted["missing"] if m.get("blocks_approval")] == []
    assert [(s["source_id"], s["page"], s["method"]) for s in contracted["supports"]] == [
        ("res-nativa-2027", 2, "native")
    ]

    # Negative control: if the native source backs a different convocatoria (2026-1),
    # verification must reject it and keep the OCR transcription gate open.
    wrong_period_native = {
        **native,
        "source_id": "res-nativa-2026",
        "document_id": "res-nativa-2026",
        "chunk_id": "res-nativa-2026:2:1:6",
        "title": "Calendario oficial 2026-1",
        "quote": (
            "Para la convocatoria 2026-1, el examen de admisión se efectuará el 26 de octubre."
        ),
    }

    def read_wrong_period(current, rows):
        if "_claims_to_verify" not in current:
            return primary
        wrong_claim = "Para el período 2026-1, el examen de admisión se realizará el 26 de octubre."
        return _confirmed(assessed(current, rows, wrong_claim, selected=[wrong_period_native]))

    rejected = assess_with_independent_support(req, [ocr, wrong_period_native], read_wrong_period)
    rejected_contract = apply_evidence_contract(req, rejected)
    assert rejected["independent_read_status"] == "insufficient"
    assert "periods" in rejected["independent_read_detail"]["failed_invariants"]
    assert rejected_contract["status"] == "needs_evidence"
    assert [m["reason_code"] for m in rejected_contract["missing"]] == ["transcription"]


@pytest.mark.parametrize(
    ("ocr_title", "native_title", "native_quote", "expected_invariant"),
    [
        (
            "Guía de admisión 2027/1",
            "Calendario oficial 2026-1",
            "Para la convocatoria 2026-1, el examen de admisión se realizará el 26 de octubre.",
            "periods",
        ),
        (
            "Guía de admisión 2027 - 1",
            "Calendario oficial 2026-1",
            "Para la convocatoria 2026-1, el examen de admisión se realizará el 26 de octubre.",
            "periods",
        ),
        (
            "Guía de admisión de posgrado 2027-1",
            "Calendario oficial de pregrado 2027-1",
            "Para la convocatoria 2027-1, el examen de admisión se realizará el 26 de octubre "
            "únicamente para pregrado.",
            "qualifiers",
        ),
    ],
)
def test_independent_read_rejects_period_spelling_and_academic_level_mismatches(
    ocr_title, native_title, native_quote, expected_invariant
):
    req, (ocr, native) = example()
    req["description"] = req["request_requirements"][0]["text"] = (
        "¿En qué fecha se realizará el examen de admisión?"
    )
    ocr.update(
        source_id="guia-ocr",
        document_id="guia-ocr",
        chunk_id="guia-ocr:4:1:6",
        page=4,
        title=ocr_title,
        filename="guia_ocr.pdf",
        quote="El examen se realizará el 26 de octubre.",
    )
    native.update(
        source_id="fuente-nativa",
        document_id="fuente-nativa",
        chunk_id="fuente-nativa:2:1:6",
        page=2,
        title=native_title,
        filename="fuente_nativa.pdf",
        quote=native_quote,
    )
    primary_claim = f"Conforme a la {ocr_title}, el examen se realizará el 26 de octubre."
    primary = assessed(req, [ocr, native], primary_claim, selected=[ocr])
    seen = []

    def literal_reader(current, rows):
        if "_claims_to_verify" not in current:
            return primary
        hyp = current["_claims_to_verify"][0]["claims"][0]["claim"]
        seen.append(hyp)
        return _confirmed(assessed(current, rows, hyp, selected=[native]))

    verified = assess_with_independent_support(req, [ocr, native], literal_reader)
    contracted = apply_evidence_contract(req, verified)
    assert len(seen) == 1
    assert "2027-1" in seen[0]
    if "posgrado" in ocr_title.casefold():
        assert "posgrado" in seen[0].casefold()
    assert verified["independent_read_status"] == "insufficient"
    assert expected_invariant in verified["independent_read_detail"]["failed_invariants"]
    assert contracted["status"] == "needs_evidence"
    assert [s["source_id"] for s in contracted["supports"]] == ["guia-ocr"]
    assert [m["reason_code"] for m in contracted["missing"]] == ["transcription"]


@pytest.mark.parametrize(
    "ocr_title",
    [
        "Guía de admisión de posgrado 2027-1",
        "Guía de admisión de posgrado 2027/1",
        "Guía de admisión de posgrado 2027 - 1",
    ],
)
def test_independent_read_accepts_matching_normalized_period_and_academic_level(ocr_title):
    req, (ocr, native) = example()
    req["description"] = req["request_requirements"][0]["text"] = (
        "¿En qué fecha se realizará el examen de admisión?"
    )
    ocr.update(
        source_id="guia-ocr",
        document_id="guia-ocr",
        chunk_id="guia-ocr:4:1:6",
        page=4,
        title=ocr_title,
        filename="guia_ocr.pdf",
        quote="El examen se realizará el 26 de octubre.",
    )
    native.update(
        source_id="fuente-nativa",
        document_id="fuente-nativa",
        chunk_id="fuente-nativa:2:1:6",
        page=2,
        title="Calendario oficial de posgrado 2027-1",
        filename="calendario_posgrado_2027_1.pdf",
        quote=(
            "Para la convocatoria 2027-1 de posgrado, el examen de admisión se efectuará "
            "el 26 de octubre."
        ),
    )
    primary_claim = f"Conforme a la {ocr_title}, el examen se realizará el 26 de octubre."
    primary = assessed(req, [ocr, native], primary_claim, selected=[ocr])
    seen = []

    def literal_reader(current, rows):
        if "_claims_to_verify" not in current:
            return primary
        hyp = current["_claims_to_verify"][0]["claims"][0]["claim"]
        seen.append(hyp)
        return _confirmed(assessed(current, rows, hyp, selected=[native]))

    verified = assess_with_independent_support(req, [ocr, native], literal_reader)
    contracted = apply_evidence_contract(req, verified)
    assert len(seen) == 1
    assert "2027-1" in seen[0]
    assert "posgrado" in seen[0].casefold()
    assert verified["independent_read_status"] == "supported"
    assert contracted["status"] == "references_found"
    assert [m for m in contracted["missing"] if m.get("blocks_approval")] == []
    assert [(s["source_id"], s["page"], s["method"]) for s in contracted["supports"]] == [
        ("fuente-nativa", 2, "native")
    ]


@pytest.mark.parametrize(
    "primary_claim",
    [
        (
            "Conforme al Calendario académico 2026-2 y 2027-1, para el período 2027-1 "
            "el examen de admisión se realizará el 26 de octubre de 2026."
        ),
        (
            "Para el período 2027-1, el examen de admisión se realizará el 26 de octubre de 2026."
        ),
        (
            "Conforme al Calendario académico 2026-2 y 2027-1, el examen de admisión "
            "se realizará el 26 de octubre de 2026."
        ),
    ],
)
def test_independent_read_accepts_two_semester_ocr_calendar_title_for_matching_period(
    primary_claim,
):
    req, (ocr, native) = example()
    req["description"] = req["request_requirements"][0]["text"] = (
        "¿Cuál es la fecha del examen de admisión para el período 2027-1?"
    )
    ocr.update(
        source_id="cal-ocr-dual",
        document_id="cal-ocr-dual",
        chunk_id="cal-ocr-dual:4:1:6",
        page=4,
        title="Calendario académico 2026-2 y 2027-1",
        filename="calendario_academico_2026_2_y_2027_1.pdf",
        quote="Convocatoria 2027-1: el examen de admisión se realizará el 26 de octubre de 2026.",
    )
    native_2027 = {
        **native,
        "source_id": "guia-nativa-2027",
        "document_id": "guia-nativa-2027",
        "chunk_id": "guia-nativa-2027:2:1:6",
        "page": 2,
        "title": "Guía oficial de admisión 2027-1",
        "filename": "guia_oficial_2027_1.pdf",
        "quote": (
            "Para el período 2027-1, el examen de admisión se efectuará el 26 de octubre de 2026."
        ),
    }
    primary = assessed(req, [ocr, native_2027], primary_claim, selected=[ocr])
    seen = []

    def literal_reader(current, rows):
        if "_claims_to_verify" not in current:
            return primary
        hyp = current["_claims_to_verify"][0]["claims"][0]["claim"]
        seen.append(hyp)
        return _confirmed(assessed(current, rows, hyp, selected=[rows[0]]))

    verified = assess_with_independent_support(req, [ocr, native_2027], literal_reader)
    contracted = apply_evidence_contract(req, verified)
    assert len(seen) == 1
    assert "2027-1" in seen[0]
    assert "2026-2" not in seen[0]
    assert verified["independent_read_status"] == "supported"
    assert contracted["status"] == "references_found"
    assert [m for m in contracted["missing"] if m.get("blocks_approval")] == []
    assert [(s["source_id"], s["page"], s["method"]) for s in contracted["supports"]] == [
        ("guia-nativa-2027", 2, "native")
    ]

    # Negative control: a native source attributing the same date only to 2026-2 stays pending.
    native_2026_2 = {
        **native,
        "source_id": "guia-nativa-2026-2",
        "document_id": "guia-nativa-2026-2",
        "chunk_id": "guia-nativa-2026-2:2:1:6",
        "page": 2,
        "title": "Calendario oficial 2026-2",
        "filename": "calendario_oficial_2026_2.pdf",
        "quote": (
            "Para el período 2026-2, el examen de admisión se efectuará el 26 de octubre de 2026."
        ),
    }
    rejected = assess_with_independent_support(req, [ocr, native_2026_2], literal_reader)
    rejected_contract = apply_evidence_contract(req, rejected)
    assert rejected["independent_read_status"] == "insufficient"
    assert rejected["independent_read_detail"]["failed_invariants"] == ["periods"]
    assert rejected_contract["status"] == "needs_evidence"
    assert [m["reason_code"] for m in rejected_contract["missing"]] == ["transcription"]
    assert [s["source_id"] for s in rejected_contract["supports"]] == ["cal-ocr-dual"]


@pytest.mark.parametrize(
    ("ocr_title", "native_period"),
    [
        ("Guía de admisión 2027\u20132", "2027-2"),
        ("Guía de admisión 2027\u20132", "2027\u20132"),
        ("Guía de admisión 2027/2", "2027-2"),
        ("Guía de admisión 2027 - 2", "2027\u20132"),
    ],
)
def test_independent_read_unifies_en_dash_and_all_period_spellings(ocr_title, native_period):
    req, (ocr, native) = example()
    req["description"] = req["request_requirements"][0]["text"] = (
        "¿En qué fecha se realizará el examen de admisión?"
    )
    ocr.update(
        source_id="ocr-sem2",
        document_id="ocr-sem2",
        chunk_id="ocr-sem2:4:1:6",
        page=4,
        title=ocr_title,
        filename="guia_sem2.pdf",
        quote="El examen se realizará el 18 de octubre.",
    )
    native_sem2 = {
        **native,
        "source_id": "nat-sem2",
        "document_id": "nat-sem2",
        "chunk_id": "nat-sem2:2:1:6",
        "page": 2,
        "title": f"Calendario oficial {native_period}",
        "filename": "calendario_sem2.pdf",
        "quote": (
            f"Para la convocatoria {native_period}, el examen de admisión "
            "se efectuará el 18 de octubre."
        ),
    }
    primary_claim = f"Conforme a la {ocr_title}, el examen se realizará el 18 de octubre."
    primary = assessed(req, [ocr, native_sem2], primary_claim, selected=[ocr])
    seen = []

    def literal_reader(current, rows):
        if "_claims_to_verify" not in current:
            return primary
        hyp = current["_claims_to_verify"][0]["claims"][0]["claim"]
        seen.append(hyp)
        return _confirmed(assessed(current, rows, hyp, selected=[rows[0]]))

    verified = assess_with_independent_support(req, [ocr, native_sem2], literal_reader)
    contracted = apply_evidence_contract(req, verified)
    assert len(seen) == 1
    assert "2027-2" in seen[0]
    assert verified["independent_read_status"] == "supported"
    assert contracted["status"] == "references_found"
    assert [m for m in contracted["missing"] if m.get("blocks_approval")] == []
    assert [(s["source_id"], s["page"], s["method"]) for s in contracted["supports"]] == [
        ("nat-sem2", 2, "native")
    ]

    # Negative control: first semester with en-dash (2027–1) must stay needs_evidence.
    native_sem1 = {
        **native,
        "source_id": "nat-sem1",
        "document_id": "nat-sem1",
        "chunk_id": "nat-sem1:2:1:6",
        "page": 2,
        "title": "Calendario oficial 2027\u20131",
        "filename": "calendario_sem1.pdf",
        "quote": (
            "Para la convocatoria 2027\u20131, el examen de admisión se efectuará el 18 de octubre."
        ),
    }
    rejected = assess_with_independent_support(req, [ocr, native_sem1], literal_reader)
    rejected_contract = apply_evidence_contract(req, rejected)
    assert rejected["independent_read_status"] == "insufficient"
    assert rejected["independent_read_detail"]["failed_invariants"] == ["periods"]
    assert rejected_contract["status"] == "needs_evidence"
    assert [m["reason_code"] for m in rejected_contract["missing"]] == ["transcription"]
