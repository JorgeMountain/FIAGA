"""Pruebas de período de cobertura de vigencia en biblioteca, evaluación y servicio."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from pqrs_claro.app import create_app
from pqrs_claro.config import Settings
from pqrs_claro.evidence_contract import apply_evidence_contract, request_scope
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.management import ManagementAction, ManagementStore
from pqrs_claro.models import DomainError
from pqrs_claro.request_requirements import SourceRequirementCheck
from pqrs_claro.source_assessment import OpenAISourceAssessor, _SourceSelection
from pqrs_claro.source_context import build_source_requests
from pqrs_claro.source_library import SourceLibrary, digest
from pqrs_claro.source_retrieval import _same_document_copy_compatible
from pqrs_claro.source_service import SourceService
from pqrs_claro.source_validity import validity_check_outcome
from pqrs_claro.source_verifications import SourceVerificationStore, request_fingerprint
from pqrs_claro.storage import CaseStore


def _norm_chunk(**changes):
    base = {
        "chunk_id": "norm-1:1:1:3",
        "source_id": "norm-1",
        "document_id": "doc-norm-1",
        "version": 1,
        "title": "Estatuto General de Contratación (Acuerdo Superior 419 de 2014)",
        "category": "institutional_norm",
        "case_id": None,
        "filename": "estatuto_contratacion.pdf",
        "origin": "Secretaría General · Compilación actualizada al 30 de junio de 2026.",
        "sha256": "a" * 64,
        "review_status": "reviewed",
        "validity": "current",
        "validity_from": "2017-12-13",
        "validity_until": "2026-06-30",
        "page": 1,
        "line_start": 1,
        "line_end": 2,
        "quote": "Artículo 29. Liquidación.\nEl plazo máximo es de seis (6) meses.",
        "method": "native",
        "needs_review": False,
    }
    return {**base, **changes}


def _rule_selection(chunk_id="norm-1:1:1:3", quote="El plazo máximo es de seis (6) meses."):
    return _SourceSelection.model_validate(
        {
            "status": "references_found",
            "summary": "El artículo 29 fija un plazo de seis meses para la liquidación.",
            "missing": [],
            "supports": [
                {
                    "chunk_id": chunk_id,
                    "reason": "Establece el plazo de liquidación consultado.",
                    "role": "rule",
                }
            ],
            "warnings": [],
            "coverage_complete": True,
            "coverage": [
                {
                    "aspect": "Plazo de liquidación contractual",
                    "claim": "El plazo máximo de liquidación es de seis (6) meses.",
                    "use": "rule",
                    "citations": [{"chunk_id": chunk_id, "quote": quote}],
                    "explanation": "El artículo 29 fija expresamente el plazo.",
                    "application": {
                        "status": "supported",
                        "uncertainty_indexes": [],
                        "explanation": "Regla directamente aplicable a lo consultado.",
                    },
                }
            ],
        }
    )


def _request(**changes):
    base = {
        "id": "P1",
        "title": "Plazo de liquidación",
        "description": (
            "Según el Acuerdo Superior 419 de 2014, ¿cuál es el plazo máximo para "
            "liquidar un contrato?"
        ),
        "case_id": "case-1",
    }
    return {**base, **changes}


def _validity_missing(result):
    return [item for item in result["missing"] if item.get("reason_code") == "validity"]


def test_library_review_validates_stores_and_clears_validity_period(tmp_path):
    lib = SourceLibrary(tmp_path / "data", PDFExtractor())
    norm = lib.add(
        "estatuto.txt",
        b"Articulo 1. Regla vigente de prueba.",
        title="Estatuto de prueba",
        category="institutional_norm",
        origin="Secretaria General",
    )
    evidence = lib.add(
        "soporte.txt",
        b"Correo del expediente.",
        title="Soporte del caso",
        category="case_evidence",
        origin="Expediente",
        case_id="case-1",
    )

    reviewed = lib.review(
        norm["id"],
        reviewed_by="Auditoría",
        review_note="Compilación certificada al 30 de junio de 2026.",
        validity="current",
        validity_from="2017-12-13",
        validity_until="2026-06-30",
    )
    assert reviewed["validity"] == "current"
    assert reviewed["validity_from"] == "2017-12-13"
    assert reviewed["validity_until"] == "2026-06-30"

    _, chunks = lib.snapshot("case-1")
    norm_chunks = [c for c in chunks if c["source_id"] == norm["id"]]
    assert norm_chunks and norm_chunks[0]["validity_from"] == "2017-12-13"
    assert norm_chunks[0]["validity_until"] == "2026-06-30"

    # Validation failures
    with pytest.raises(DomainError, match="AAAA-MM-DD"):
        lib.review(
            norm["id"],
            reviewed_by="Auditoría",
            review_note="Fecha inválida",
            validity="current",
            validity_until="30/06/2026",
        )
    with pytest.raises(DomainError, match="AAAA-MM-DD"):
        lib.review(
            norm["id"],
            reviewed_by="Auditoría",
            review_note="Fecha calendario inexistente",
            validity="current",
            validity_until="2026-02-30",
        )
    with pytest.raises(DomainError, match="posterior"):
        lib.review(
            norm["id"],
            reviewed_by="Auditoría",
            review_note="Rango invertido",
            validity="current",
            validity_from="2026-07-01",
            validity_until="2026-06-30",
        )
    with pytest.raises(DomainError, match="vigente"):
        lib.review(
            norm["id"],
            reviewed_by="Auditoría",
            review_note="Estado unknown con fechas",
            validity="unknown",
            validity_until="2026-06-30",
        )
    with pytest.raises(DomainError, match="normas"):
        lib.review(
            evidence["id"],
            case_id="case-1",
            reviewed_by="Auditoría",
            review_note="No es norma",
            validity="current",
            validity_until="2026-06-30",
        )

    # Returning to unknown clears stored period bounds.
    cleared = lib.review(
        norm["id"],
        reviewed_by="Auditoría",
        review_note="Vuelve a verificación pendiente.",
        validity="unknown",
    )
    assert "validity_from" not in cleared
    assert "validity_until" not in cleared


@pytest.mark.parametrize(
    "req_changes",
    [
        {"reference_date": "2026-05-15"},
        {"reference_date": "2026-06-30"},
        {"reference_date": "2017-12-13"},
        {
            "reference_date": "2026-05-15",
            "description": (
                "Según el Acuerdo Superior 419 del 29 de abril de 2014 (AS 419/2014), "
                "¿cuál es el plazo en el período 2026-1?"
            ),
        },
        {"context": {"document_date": "15 de mayo de 2026"}},
    ],
)
def test_bounded_current_norm_clears_validity_pending_inside_period(req_changes):
    norm = _norm_chunk()
    result = OpenAISourceAssessor._materialize(_rule_selection(), _request(**req_changes), [norm])
    assert _validity_missing(result) == []
    assert result["status"] == "references_found"


@pytest.mark.parametrize(
    "req_changes,expected_snippet",
    [
        ({"reference_date": "2026-07-01"}, "2026-06-30"),
        ({"reference_date": "2026-11-30"}, "2026-11-30"),
        ({"context": {"document_date": "7 de septiembre de 2026"}}, "2026-09-07"),
        (
            {
                "reference_date": "2026-05-15",
                "description": "Para un contrato en el período 2026-2, ¿cuál es el plazo?",
            },
            "2026-2",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "Para el segundo semestre de 2026, ¿cuál es el plazo?",
            },
            "2026-2",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "En agosto de 2026, ¿cuál es el plazo máximo de liquidación?",
            },
            "agosto de 2026",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "Para julio 2026, ¿cuál es el plazo máximo de liquidación?",
            },
            "julio de 2026",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "Consulta sobre la vigencia en julio, 2026.",
            },
            "julio de 2026",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "Para 2026-07, ¿cuál es el plazo máximo de liquidación?",
            },
            "2026-07",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "¿Qué plazo aplica en el tercer trimestre de 2026?",
            },
            "T3 2026",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "Para el año 2027, ¿cuál es el plazo de liquidación?",
            },
            "2027",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "¿Qué regla aplicará a partir de 2027?",
            },
            "2027",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "context": {
                    "ancestors": [
                        {
                            "id": "P0",
                            "title": "Consulta 2026-2",
                            "description": "Reglas aplicables para la convocatoria 2026-2.",
                        }
                    ]
                },
            },
            "2026-2",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "¿Qué disponía este reglamento en 2015?",
            },
            "2017-12-13",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "¿Qué reglas rigieron entre 2015 y 2016?",
            },
            "2015-2016",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "¿Qué aplicaba de 2015 a 2016 para liquidaciones?",
            },
            "2015-2016",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "Reglas aplicables en los contratos 2015-2016.",
            },
            "2015-2016",
        ),
        (
            {
                "reference_date": "2026-05-15",
                "description": "En el período 2016-2, ¿cuál era el plazo?",
            },
            "2016-2",
        ),
        ({}, "no precisa una fecha de referencia"),
    ],
)
def test_bounded_current_norm_keeps_validity_pending_outside_period_or_undated(
    req_changes, expected_snippet
):
    norm = _norm_chunk()
    result = OpenAISourceAssessor._materialize(_rule_selection(), _request(**req_changes), [norm])
    checks = _validity_missing(result)
    assert len(checks) == 1
    assert checks[0]["basis"] == "metadata_only"
    assert checks[0]["catalog_check"] == "validity_period"
    assert expected_snippet in checks[0]["description"]
    assert result["status"] == "needs_evidence"


def test_corrupted_stored_validity_bounds_fail_closed():
    inverted = _norm_chunk(validity_from="2026-08-01", validity_until="2026-06-30")
    out = validity_check_outcome(inverted, _request(reference_date="2026-05-15"))
    assert out["required"] is True
    assert out["catalog_check"] == "validity_period"

    malformed = _norm_chunk(validity_until="30/06/2026")
    out2 = validity_check_outcome(malformed, _request(reference_date="2026-05-15"))
    assert out2["required"] is True
    assert out2["catalog_check"] == "validity_period"


def test_legacy_unbounded_current_norm_preserves_backwards_compatibility():
    legacy = _norm_chunk()
    legacy.pop("validity_from")
    legacy.pop("validity_until")
    result = OpenAISourceAssessor._materialize(_rule_selection(), _request(), [legacy])
    assert _validity_missing(result) == []
    assert result["status"] == "references_found"


def test_out_of_period_checks_for_different_dates_get_distinct_check_keys():
    norm = _norm_chunk()
    req_hist = _request(
        id="P1",
        reference_date="2026-05-15",
        description="¿Cuál era el plazo de liquidación en 2015?",
    )
    req_post = _request(
        id="P2",
        reference_date="2026-09-15",
        description="¿Cuál es el plazo de liquidación vigente?",
    )
    f_hist = apply_evidence_contract(
        req_hist, OpenAISourceAssessor._materialize(_rule_selection(), req_hist, [norm])
    )
    f_post = apply_evidence_contract(
        req_post, OpenAISourceAssessor._materialize(_rule_selection(), req_post, [norm])
    )
    c_hist = _validity_missing(f_hist)[0]
    c_post = _validity_missing(f_post)[0]
    assert c_hist["scope_key"] == request_scope(req_hist)
    assert c_post["scope_key"] == request_scope(req_post)
    assert c_hist["check_key"] != c_post["check_key"]


def test_pure_copy_without_legal_application_still_waives_period_metadata_check(tmp_path):
    lib = SourceLibrary(tmp_path / "data", PDFExtractor())
    lib.save_collection({"id": "normas-copia", "title": "Normas"})
    lib.link_collections("case-1", ["normas-copia"])
    saved = lib.add(
        "Resolución 965 de 2022.txt",
        b"RESOLUCI\xc3\x93N 965 DE 2022\nArt\xc3\xadculo 1. Acceso al archivo.",
        title="Resolución 965 de 2022",
        category="institutional_norm",
        origin="Catálogo institucional",
        collection_id="normas-copia",
    )
    lib.review(
        saved["id"],
        reviewed_by="Auditoría",
        review_note="Edición actualizada al 30 de junio de 2026.",
        validity="current",
        validity_from="2022-01-01",
        validity_until="2026-06-30",
    )
    _, chunks = lib.snapshot("case-1")
    norm = next(item for item in chunks if item["source_id"] == saved["id"])
    req = _request(
        reference_date="2026-09-15",
        title="Consulta sobre una copia",
        description="Adjunte copia de Resolución 965 de 2022.",
        allowed_collection_ids=["normas-copia"],
        context={},
    )
    proposed = _SourceSelection.model_validate(
        {
            "status": "references_found",
            "summary": "Se localizó la copia de la Resolución 965 de 2022.",
            "missing": [],
            "supports": [
                {
                    "chunk_id": norm["chunk_id"],
                    "reason": "Corresponde al texto solicitado para copia.",
                    "role": "document",
                }
            ],
            "warnings": [],
            "coverage_complete": True,
            "coverage": [
                {
                    "aspect": "Localización de la copia solicitada",
                    "claim": "El archivo contiene el encabezado de la Resolución 965 de 2022.",
                    "use": "document_delivery",
                    "citations": [{"chunk_id": norm["chunk_id"], "quote": norm["quote"]}],
                    "explanation": "Identifica la copia pedida sin evaluar aplicación jurídica.",
                    "application": {
                        "status": "not_requested",
                        "uncertainty_indexes": [],
                        "explanation": "Solo se solicita copia simple.",
                    },
                }
            ],
        }
    )
    result = OpenAISourceAssessor._materialize(proposed, req, [norm])
    assert _validity_missing(result) == []
    assert any(
        obs["original"]["reason_code"] == "validity"
        for obs in result["gap_decisions"]
    )


def test_copy_dedup_does_not_collapse_different_validity_periods():
    first = _norm_chunk(source_id="s1", validity_from="2017-12-13", validity_until="2026-06-30")
    second = _norm_chunk(source_id="s2", validity_from="2017-12-13", validity_until="2026-12-31")
    same = _norm_chunk(source_id="s3", validity_from="2017-12-13", validity_until="2026-06-30")
    assert _same_document_copy_compatible(first, second) is False
    assert _same_document_copy_compatible(first, same) is True


def test_review_api_and_service_recompute_when_case_received_date_crosses_cutoff(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", api_key="", model="gpt-5-mini")
    cases = CaseStore(settings.data_dir)
    library = SourceLibrary(settings.data_dir, PDFExtractor())

    class DeterministicRuleAssessor:
        reader_cache_key = "deterministic-validity-test"

        def assess(self, request, candidates):
            target = candidates[0]
            reqs = request.get("request_requirements") or []
            proposed = _rule_selection(chunk_id=target["chunk_id"], quote=target["quote"])
            if reqs:
                proposed = proposed.model_copy(
                    update={
                        "requirement_checks": [
                            SourceRequirementCheck(
                                requirement_id=r["id"],
                                status="supported",
                                coverage_indexes=[0],
                                missing_indexes=[],
                                explanation="Cubierto por el artículo 29.",
                            )
                            for r in reqs
                        ]
                    }
                )
            return OpenAISourceAssessor._materialize(proposed, request, candidates)

    service = SourceService(settings, cases, library, assessor=DeterministicRuleAssessor())
    app = create_app(settings)
    app.state.cases = cases
    app.state.library = library
    app.state.source_service = service

    # Test API review endpoint accepts validity_from / validity_until.
    src = library.add(
        "estatuto_419.txt",
        b"ACUERDO SUPERIOR 419 DE 2014\nArticulo 29. Liquidacion: seis (6) meses.",
        title="Estatuto de Contratación (AS 419/2014)",
        category="institutional_norm",
        origin="Secretaría General",
    )
    client = TestClient(app)
    res = client.put(
        f"/api/sources/{src['id']}/review",
        json={
            "reviewed_by": "Auditoría",
            "review_note": "Actualizada por Secretaría General al 30 de junio de 2026.",
            "validity": "current",
            "validity_from": "2017-12-13",
            "validity_until": "2026-06-30",
        },
    )
    assert res.status_code == 200
    assert res.json()["validity_from"] == "2017-12-13"
    assert res.json()["validity_until"] == "2026-06-30"

    bad = client.put(
        f"/api/sources/{src['id']}/review",
        json={
            "reviewed_by": "Auditoría",
            "review_note": "Rango inválido",
            "validity": "current",
            "validity_from": "2026-07-01",
            "validity_until": "2026-06-30",
        },
    )
    assert bad.status_code == 422

    # Create a confirmed case received BEFORE cutoff (2026-05-15).
    created = cases.create(
        "peticion.pdf",
        b"%PDF-1.4\nprueba",
        receipt={"received_date": "2026-05-15"},
    )
    case = cases.update(
        created["id"],
        status="confirmed",
        pages=[
            {"number": 1, "text": "Consulto plazo de liquidacion.", "method": "native",
             "needs_review": False}
        ],
        identification={
            "subject": "Liquidación contractual",
            "document_date": "2026-05-15",
            "warnings": [],
            "requests": [
                {
                    "id": "P1",
                    "label": "1",
                    "title": "Plazo de liquidación",
                    "description": (
                        "Según el Acuerdo Superior 419 de 2014, ¿cuál es el plazo "
                        "para liquidar contratos?"
                    ),
                    "source_refs": [],
                }
            ],
        },
        event="confirmed",
    )

    reqs = build_source_requests(case)
    assert reqs[0]["reference_date"] == "2026-05-15"

    # Run synchronously via service.start + pool drain.
    try:
        service.start(case["id"], case["version"])
        service.pool.shutdown(wait=True)
        before_map = service.get(case["id"])
        assert before_map["status"] == "ready", (before_map["error"], before_map["results"])
        assert before_map["stale"] is False
        assert _validity_missing(before_map["results"][0]) == []

        # Move case receipt & document date AFTER cutoff (2026-09-15).
        case_after = cases.update(
            case["id"],
            receipt={"received_date": "2026-09-15"},
            identification={**case["identification"], "document_date": "2026-09-15"},
            event="updated_date",
        )

        stale_map = service.get(case["id"])
        assert stale_map["stale"] is True

        service.pool = SimpleNamespace(submit=lambda fn, *a, **kw: fn(*a, **kw))
        service.start(case["id"], case_after["version"])
        after_map = service.get(case["id"])
        assert after_map["status"] == "ready"
        checks = _validity_missing(after_map["results"][0])
        assert len(checks) == 1
        assert "2026-06-30" in checks[0]["description"]
        assert "2026-09-15" in checks[0]["description"]
    finally:
        if hasattr(service.pool, "shutdown"):
            service.pool.shutdown(wait=True)


def test_unbounded_sources_keep_fingerprint_stable_across_received_date_change(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", api_key="", model="gpt-5-mini")
    cases = CaseStore(settings.data_dir)
    library = SourceLibrary(settings.data_dir, PDFExtractor())
    service = SourceService(settings, cases, library)
    try:
        src = library.add(
            "norma.txt",
            b"Regla sin limite de corte.",
            title="Norma sin corte",
            category="institutional_norm",
            origin="Catálogo",
        )
        library.review(
            src["id"],
            reviewed_by="Auditoría",
            review_note="Vigencia heredada sin fechas",
            validity="current",
        )
        created = cases.create(
            "peticion.pdf",
            b"%PDF-1.4\nprueba",
            receipt={"received_date": "2026-05-15"},
        )
        case = cases.update(
            created["id"],
            status="confirmed",
            pages=[{"number": 1, "text": "Consulta", "method": "native", "needs_review": False}],
            identification={
                "subject": "Consulta",
                "document_date": None,
                "warnings": [],
                "requests": [{"id": "P1", "label": "1", "title": "P1", "description": "Regla",
                              "source_refs": []}],
            },
            event="confirmed",
        )
        _, _, _, fp_before = service.inputs(case["id"])

        cases.update(
            case["id"],
            receipt={"received_date": "2026-09-15"},
            event="date_changed",
        )
        _, _, _, fp_after = service.inputs(case["id"])
        assert fp_before == fp_after
    finally:
        service.close()


def test_legacy_review_put_omitting_dates_preserves_validity_bounds(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", api_key="", model="gpt-5-mini")
    app = create_app(settings)
    client = TestClient(app)

    src = app.state.library.add(
        "estatuto_419.txt",
        b"ACUERDO SUPERIOR 419 DE 2014\nArticulo 29. Liquidacion: seis (6) meses.",
        title="Estatuto de Contratación",
        category="institutional_norm",
        origin="Secretaría General",
    )
    first = client.put(
        f"/api/sources/{src['id']}/review",
        json={
            "reviewed_by": "Auditoría",
            "review_note": "Corte oficial al 30 de junio de 2026.",
            "validity": "current",
            "validity_from": "2017-12-13",
            "validity_until": "2026-06-30",
        },
    )
    assert first.status_code == 200
    assert first.json()["validity_from"] == "2017-12-13"
    assert first.json()["validity_until"] == "2026-06-30"

    # Legacy payload omits validity_from / validity_until while keeping current: bounds stay!
    note_only = client.put(
        f"/api/sources/{src['id']}/review",
        json={
            "reviewed_by": "Segunda revisión",
            "review_note": "Se aclaró únicamente la nota de revisión.",
            "validity": "current",
        },
    )
    assert note_only.status_code == 200
    assert note_only.json()["validity_from"] == "2017-12-13"
    assert note_only.json()["validity_until"] == "2026-06-30"

    # Updating only validity_from past preserved validity_until must still fail validation.
    invalid_partial = client.put(
        f"/api/sources/{src['id']}/review",
        json={
            "reviewed_by": "Segunda revisión",
            "review_note": "Inicio posterior al corte conservado.",
            "validity": "current",
            "validity_from": "2026-08-01",
        },
    )
    assert invalid_partial.status_code == 422

    # Explicitly sending null clears bounds intentionally.
    cleared = client.put(
        f"/api/sources/{src['id']}/review",
        json={
            "reviewed_by": "Segunda revisión",
            "review_note": "Limpieza explícita de límites.",
            "validity": "current",
            "validity_from": None,
            "validity_until": None,
        },
    )
    assert cleared.status_code == 200
    assert "validity_from" not in cleared.json()
    assert "validity_until" not in cleared.json()


def test_management_received_date_edit_invalidates_and_rechecks_validity(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", api_key="", model="gpt-5-mini")
    cases = CaseStore(settings.data_dir)
    management = ManagementStore(cases)
    manager = management.add_manager("Gestor de prueba")
    library = SourceLibrary(settings.data_dir, PDFExtractor())

    class DeterministicRuleAssessor:
        reader_cache_key = "deterministic-management-date-test"

        def assess(self, request, candidates):
            target = candidates[0]
            reqs = request.get("request_requirements") or []
            proposed = _rule_selection(chunk_id=target["chunk_id"], quote=target["quote"])
            if reqs:
                proposed = proposed.model_copy(
                    update={
                        "requirement_checks": [
                            SourceRequirementCheck(
                                requirement_id=r["id"],
                                status="supported",
                                coverage_indexes=[0],
                                missing_indexes=[],
                                explanation="Cubierto por el artículo 29.",
                            )
                            for r in reqs
                        ]
                    }
                )
            return OpenAISourceAssessor._materialize(proposed, request, candidates)

    service = SourceService(settings, cases, library, assessor=DeterministicRuleAssessor())
    try:
        src = library.add(
            "estatuto_419.txt",
            b"ACUERDO SUPERIOR 419 DE 2014\nArticulo 29. Liquidacion: seis (6) meses.",
            title="Estatuto de Contratación (AS 419/2014)",
            category="institutional_norm",
            origin="Secretaría General",
        )
        library.review(
            src["id"],
            reviewed_by="Auditoría",
            review_note="Actualizada al 30 de junio de 2026.",
            validity="current",
            validity_from="2017-12-13",
            validity_until="2026-06-30",
        )
        created = cases.create(
            "peticion.pdf",
            b"%PDF-1.4\nprueba",
            receipt={"received_date": "2026-05-15"},
        )
        case = cases.update(
            created["id"],
            status="confirmed",
            pages=[
                {"number": 1, "text": "Consulto plazo de liquidacion.", "method": "native",
                 "needs_review": False}
            ],
            identification={
                "subject": "Liquidación contractual",
                "document_date": None,
                "warnings": [],
                "requests": [
                    {
                        "id": "P1",
                        "label": "1",
                        "title": "Plazo de liquidación",
                        "description": (
                            "Según el Acuerdo Superior 419 de 2014, ¿cuál es el plazo "
                            "para liquidar contratos?"
                        ),
                        "source_refs": [],
                    }
                ],
            },
            event="confirmed",
        )

        service.pool = SimpleNamespace(submit=lambda fn, *a, **kw: fn(*a, **kw))
        service.start(case["id"], case["version"])
        before_map = service.get(case["id"])
        assert before_map["status"] == "ready"
        assert before_map["stale"] is False
        assert _validity_missing(before_map["results"][0]) == []

        # Edit received_date from Gestión (case_management) without touching cases.body!
        rec = management.get(case["id"])
        management.change(
            case["id"],
            ManagementAction(
                revision=rec["revision"],
                actor_id=manager["id"],
                action="metadata",
                received_date=date(2026, 9, 15),
                note="Corrección de fecha real de radicación.",
            ),
        )

        # Saved search must immediately turn stale and re-evaluation must flag validity!
        stale_map = service.get(case["id"])
        assert stale_map["stale"] is True
        assert stale_map["status"] == "stale"

        service.start(case["id"], case["version"])
        after_map = service.get(case["id"])
        assert after_map["status"] == "ready"
        assert after_map["stale"] is False
        checks = _validity_missing(after_map["results"][0])
        assert len(checks) == 1
        assert "2026-06-30" in checks[0]["description"]
        assert "2026-09-15" in checks[0]["description"]
    finally:
        if hasattr(service.pool, "shutdown"):
            service.pool.shutdown(wait=True)


def test_saved_human_verifications_stay_compatible_with_master_fingerprint(tmp_path):
    cases = CaseStore(tmp_path / "data")
    library = SourceLibrary(tmp_path / "data", PDFExtractor())
    verifications = SourceVerificationStore(tmp_path / "data", library, cases)

    src = library.add(
        "estatuto.txt",
        b"Articulo 29. Plazo de liquidacion: seis meses.",
        title="Estatuto de prueba",
        category="institutional_norm",
        origin="Catálogo",
    )
    created = cases.create(
        "peticion.pdf",
        b"%PDF-1.4\nprueba",
        receipt={"received_date": "2026-05-15"},
    )
    case = cases.update(
        created["id"],
        status="confirmed",
        pages=[{"number": 1, "text": "Consulta sobre plazo.", "method": "native",
                "needs_review": False}],
        identification={
            "subject": "Liquidación",
            "document_date": "2026-05-15",
            "warnings": [],
            "requests": [
                {
                    "id": "P1",
                    "label": "1",
                    "title": "Plazo",
                    "description": "Consulto el plazo de liquidación.",
                    "source_refs": [],
                }
            ],
        },
        event="confirmed",
    )

    # Reconstruct the legacy request, before scope and receipt metadata were added.
    req = build_source_requests(case)[0]
    assert req["reference_date"] == "2026-05-15"
    assert req["recorded_receipt_date"] == "2026-05-15"
    req_master = {
        k: v for k, v in req.items()
        if k not in {"allowed_collection_ids", "reference_date", "recorded_receipt_date"}
    }
    master_fp = digest({"original": case["sha256"], "request": req_master, "related": []})
    assert request_fingerprint(case, "P1") == master_fp

    # Record and apply a human verification, then confirm it remains active without
    # question_changed.
    saved = verifications.record_human(
        case["id"],
        version=case["version"],
        source_id=src["id"],
        passage={
            "chunk_id": f"{src['id']}:1:1:1",
            "page": 1,
            "line_start": 1,
            "line_end": 1,
            "quote": "Articulo 29. Plazo de liquidacion: seis meses.",
        },
        fact="Se comprobó la vigencia del artículo 29.",
        basis="Cotejo oficial",
        recorded_by="Revisora",
        request_ids=["P1"],
    )
    verifications.apply(
        case["id"],
        saved["id"],
        version=case["version"],
        check_key="check-test-validity",
        check_reason="validity",
        scope_key="document",
        request_ids=["P1"],
        recorded_by="Revisora",
        basis="Aplicada al expediente",
    )
    sources, _ = library.snapshot(case["id"])
    listed = verifications.list(case["id"])["applications"]
    assert len(listed) == 1
    assert listed[0]["active"] is True
    assert listed[0]["inactive_reason"] is None
    assert len(verifications.active_applications(case, sources)) == 1

    # Changing receipt date does NOT mark the saved human verification as question_changed.
    updated_case = cases.update(
        case["id"],
        receipt={"received_date": "2026-09-15"},
        event="updated_receipt",
    )
    assert build_source_requests(updated_case)[0]["recorded_receipt_date"] == "2026-09-15"
    assert request_fingerprint(updated_case, "P1") == master_fp
    listed_after = verifications.list(updated_case["id"])["applications"]
    assert listed_after[0]["active"] is True
    assert listed_after[0]["inactive_reason"] is None
    assert len(verifications.active_applications(updated_case, sources)) == 1
