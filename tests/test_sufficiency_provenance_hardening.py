"""Pruebas independientes (normas sintéticas) para suficiencia descriptiva y procedencia."""

from __future__ import annotations

import pytest

from pqrs_claro.source_sufficiency import (
    _normative_description_only,
    metadata_check_required,
)
from tests.test_automatic_provenance import CASE, corpus
from tests.test_normative_attribution import normative, proposed
from tests.test_source_sufficiency import materialize, missing, request
from tests.test_validity_provenance_visual_fixes import _build_biblioteca_corpus


@pytest.mark.parametrize(
    "question",
    [
        "¿Cuál era el horario del taller de cerámica en la Circular 48 de 2019?",
        "En las Circulares 48 y 49 de 2019, ¿qué turnos existían para el laboratorio?",
        (
            "¿Cuántos préstamos semanales contemplaba el Acuerdo 730 de 2021, "
            "sin certificación de vigencia?"
        ),
        "¿Qué anexos enumera el artículo 6 de la Resolución 604 de 2020 sobre el invernadero?",
        (
            "Según el Reglamento 730 de 2021, ¿qué ocurre cuando caducan "
            "los cupos no usados al cierre del año?"
        ),
        "En el Decreto 512 de 2018, ¿qué dependencias integraban el comité de hemeroteca?",
        "¿Qué dice la Resolución 604 de 2020 sobre los derechos pecuniarios del laboratorio?",
        "Según el artículo 8 del Acuerdo 730 de 2021, ¿a quién corresponde aprobar el plan?",
        "Según el Acuerdo 730 de 2021, ¿es obligatoria la asistencia presencial al taller?",
        "¿Qué materias regula el artículo 5 del Acuerdo 730 de 2021?",
        "Según el Reglamento 512 de 2018, ¿en qué casos procede la suspensión del préstamo?",
        (
            "Según el artículo 12 del Acuerdo 910 para la vigencia fiscal 2026, "
            "¿con cargo a qué fondos se cubre el mantenimiento?"
        ),
        "Según el Acuerdo 730 de 2021, ¿cómo se evalúa la práctica y cómo se determina el cupo?",
        (
            "En el Acuerdo 730 de 2021, ¿en qué supuestos puede ser revocada una beca "
            "o anulada una inscripción?"
        ),
        "En la reforma del Acuerdo 815 de 2022, ¿qué denominación fue sustituida?",
        "¿Qué dice el Acuerdo 730 de 2021 sobre incompatibilidades entre cargos del taller?",
        "¿Qué incompatibilidades establece el artículo 9 del Estatuto 730 de 2021?",
        "Transcribe la cláusula de vigencia del Acuerdo 730 de 2021.",
        "¿Qué dice textualmente la cláusula de vigencia y derogatorias del Decreto 512 de 2018?",
    ],
)
def test_synthetic_descriptive_norms_including_singular_circular_waive_only_catalog_validity(
    question,
):
    inquiry = request(question)
    assert _normative_description_only(inquiry)
    item = normative()
    result = materialize(inquiry, [item], proposed(item))
    assert result["status"] == "references_found"
    assert result["missing"] == []
    assert result["warnings"]
    assert result["sufficiency"]["normative_description_only"] is True
    # Brechas materiales y aplicación supported/unresolved siguen bloqueando;
    # use="rule" con application="not_requested" en consulta descriptiva solo
    # degrada vigencia de catálogo a advertencia, nunca procedencia ni normas derogadas.
    blocked = materialize(
        inquiry,
        [item],
        proposed(item, missing=[missing("transcription", "unreadable")]),
    )
    assert blocked["status"] == "needs_evidence"
    assert any(m["reason_code"] == "transcription" for m in blocked["missing"])
    descriptive_rule_cov = {
        "source_uses": {item["source_id"]: ["rule"]},
        "source_applications": {item["source_id"]: ["not_requested"]},
        "normative_description_only": True,
        "attribution_only_allowed": True,
    }
    assert not metadata_check_required(item, descriptive_rule_cov, "validity")
    assert metadata_check_required(item, descriptive_rule_cov, "provenance")
    assert metadata_check_required(
        item,
        {
            **descriptive_rule_cov,
            "source_applications": {item["source_id"]: ["supported"]},
        },
        "validity",
    )
    assert metadata_check_required(
        item,
        {
            **descriptive_rule_cov,
            "source_applications": {item["source_id"]: ["unresolved"]},
        },
        "validity",
    )


@pytest.mark.parametrize(
    "question",
    [
        "¿Se puede exigir al usuario el requisito del Acuerdo 730 el próximo semestre?",
        "¿La Resolución 604 de 2020 aún es válida?",
        "¿El Decreto 512 de 2018 perdió su fuerza ejecutoria?",
        "¿Sigue en pie el Acuerdo 730 a la fecha de esta consulta?",
        "¿El Acuerdo 730 fue sustituido por el 945?",
        "¿El Acuerdo 730 ya caducó?",
        "¿La Resolución 604 fue anulada?",
        "¿El Decreto 512 fue revocado o reemplazado?",
        "Según el Acuerdo 730 de 2021, ¿fue derogado el requisito de ingreso al taller?",
        "¿Qué dice el Acuerdo 730 y cuál norma prevalece si contradice el 945?",
        "¿Me cubre el beneficio del Acuerdo 730 para la inscripción de 2028?",
        "¿Se me permite inscribirme en 2027 al amparo del Acuerdo 730?",
        "Según la Circular 48 de 2019, ¿todavía es válida para mi caso?",
        "Describe el texto de la Circular 48 y dime si quedó sin vigencia.",
        "¿La Resolución 604 de 2020 dejó de regir?",
        "¿La Resolución 604 de 2020 fue suspendida provisionalmente?",
        "¿El Acuerdo 730 de 2021 ha sido modificado posteriormente?",
        "¿Qué norma prima sobre el Acuerdo 730 si hay antinomia con el 945?",
        "¿Es obligatorio el trámite del artículo 12 del Estatuto de Laboratorios?",
        "¿Qué norma regula el préstamo de equipos en el observatorio?",
        "¿El Acuerdo 607 de 2003 ha quedado sin validez?",
        "¿Se anuló el Decreto 620 de 2011?",
        "¿Se sustituyó el Acuerdo 607 de 2003 por el 808?",
        "¿Tengo que cumplir el requisito de la Resolución 190 de 2008 este año?",
        "¿Es de obligado cumplimiento el Acuerdo 607 de 2003?",
        "¿Existe incompatibilidad entre el Acuerdo 607 y el Decreto 620?",
        "Transcribe la cláusula de vigencia del Acuerdo 607 y confirma si sigue vigente hoy.",
    ],
)
def test_synthetic_validity_conflict_and_personal_application_always_keep_validity_check(question):
    inquiry = request(question)
    assert not _normative_description_only(inquiry)
    item = normative()
    result = materialize(inquiry, [item], proposed(item))
    assert result["status"] == "needs_evidence"
    assert any(m["reason_code"] == "validity" for m in result["missing"])


def test_provenance_tolerates_cosmetic_title_format_but_keeps_all_security_fields_strict(tmp_path):
    lib, _, row = corpus(tmp_path / "archive", "archive")
    # Diferencia cosmética entre título del catálogo maestro y título normativo estructurado.
    reformatted = {
        **row,
        "title": "Acta del comité de artes (2024-01-01) — versión normalizada de consulta",
    }
    receipt = lib.provenance_receipt(CASE, reformatted)
    assert receipt is not None
    assert receipt["origin"] == "archive"

    # Título vacío o ausente sigue fallando cerrado.
    assert lib.provenance_receipt(CASE, {**row, "title": ""}) is None
    assert lib.provenance_receipt(CASE, {**row, "title": "   "}) is None
    assert lib.provenance_receipt(CASE, {**row, "title": None}) is None

    # Los 13 campos de identidad/ámbito/versión/integridad y el texto literal siguen estrictos.
    for tamper in (
        {"document_id": "otro-doc"},
        {"version": 99},
        {"sha256": "0" * 64},
        {"collection_id": "otra-coleccion"},
        {"category": "national_norm"},
        {"is_latest": False},
        {"validity": "repealed"},
        {"extraction_revision": "999"},
        {"filename": "otro.pdf"},
        {"location_kind": "section"},
        {"extraction_status": "failed"},
        {"case_id": "otro-expediente"},
        {"origin_case_id": "otro-origen"},
        {"quote": row["quote"] + " alterado"},
    ):
        assert lib.provenance_receipt(CASE, {**reformatted, **tamper}) is None


def test_biblioteca_sqlite_provenance_accepts_structured_norm_title_format(tmp_path):
    lib, _, _, row = _build_biblioteca_corpus(tmp_path)
    structured_title_row = {
        **row,
        "title": "Acuerdo Superior 496 de 2025 (2025-12-16) — Presupuesto sintético",
    }
    receipt = lib.provenance_receipt("caso-pruebas-tres-fixes", structured_title_row)
    assert receipt is not None
    assert receipt["origin"] == "library_catalog"
    # Alterar sha256 o filename sigue rechazado aunque el título sea válido.
    assert (
        lib.provenance_receipt(
            "caso-pruebas-tres-fixes", {**structured_title_row, "filename": "falso.pdf"}
        )
        is None
    )
