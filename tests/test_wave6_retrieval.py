"""Pruebas fuera de la muestra de PQRS. Solo se utilizan datos sintéticos."""

import json

import pytest

from pqrs_claro.act_evidence import identity, kind
from pqrs_claro.field_routing import flat, route, suggested_rows
from pqrs_claro.financial_access import prioritize_details
from pqrs_claro.norm_topics import rank, topics
from pqrs_claro.retrieval_local import DossierQuery, tabular_identifiers
from pqrs_claro.unified_retriever import documentary_expression
from tests.test_wave5_routing import add_book  # noqa: F401
from tests.test_wave5_routing import store as store


@pytest.mark.parametrize(
    ("query", "literal"),
    [
        (
            "¿Cómo se puede retirar una asignatura del semestre universitario?",
            "Artículo primero. Cancelación del curso o retiro de asignaturas.",
        ),
        (
            "¿Cuáles son las competencias del consejo de facultad?",
            "Funciones generales y atribuciones del consejo de facultad.",
        ),
        (
            "¿Puede un profesor pedir licencia para un doctorado?",
            "Se podrá solicitar comisión de estudios para adelantar un doctorado.",
        ),
        (
            "¿Cómo se distribuyen las horas de los profesores de la Facultad?",
            "La Facultad fijará la programación del plan de trabajo del profesor.",
        ),
    ],
)
def test_expansion_requires_both_intent_and_literal(query, literal):
    topic = topics(query)[0]
    assert rank(query, "Estatuto", literal, topic) > 0
    assert not rank(query, "Estatuto", "El profesor debe conservar la resolución.", topic)
    assert not rank(query, "Estatuto", "Derógase la norma. " + literal, topic)
    assert not topics(query + " Ver artículo 52.")


def test_no_academic_expansion_for_technical_manual():
    assert not topics("Manual de conservación de archivos de seguridad industrial")
    assert not topics("Tutor de jardinería y riego")
    assert not route(
        "Mencione el artículo sobre la aprobación de los informes de supervisión de los contratos"
    ).matrix


def test_act_identification_keeps_conflicts_and_mentions_separate():
    assert kind("Acta de seguimiento\nEl anexo enumera un acta de inicio.") == "seguimiento"
    assert kind("Copia del acta de iniciación") == "inicio"
    key = "project_code"
    code = "ASCON-24-729"
    dossier = DossierQuery({key: {code}}, (), "2025-01-01")
    meta = {"title": "Acta de liquidación", "logical_path": "Contratos/" + code}
    page = f"Acta de liquidación del proyecto {code} y ALF-24-821"
    assert identity(dossier, meta, page, key, code)["contract_match"] == "project_only"
    assert identity(dossier, meta, page + " ASCON-24-888", key, code) is None
    assert identity(dossier, meta, "Acta de liquidación ASCON-24-725", key, code) is None
    assert identity(dossier, dict(meta, doc_date="2025-03-10"), page, key, code) is None
    wrong = dict(meta, logical_path="Contratos/ASCON-24-998")
    result = identity(dossier, wrong, page, key, code)
    assert result["review_only"] and result["identity_conflict"]
    assert result["contract_match"] == "unverified"
    assert tabular_identifiers(dossier) == ["ASCON-24-729", "ASCON24-729"]


def test_execution_can_use_two_sheets_but_never_another_edition(store):
    prompt = "Para los contratos, detalle informes de supervisión y fechas de pago y el aval."
    add_book(
        store,
        "d",
        [{"Contrato": "T-88", "Fecha del informe": "2024-04-02", "Supervisor": "equipo"}],
    )
    store.execute("ALTER TABLE workbook_sheets ADD COLUMN truncated INTEGER DEFAULT 0")
    paid = {"Contrato": "T-88", "Fecha de pago": "2024-04-22", "Comprobante": "E-1"}
    store.execute(
        "INSERT INTO workbook_sheets VALUES('pay','d','Pagos',?,1,2,0)", (json.dumps(list(paid)),)
    )
    store.execute(
        "INSERT INTO sheet_rows VALUES ('pay',7,?,?)", ("Contrato y pago", json.dumps(paid))
    )

    def selected(allowed):
        routes = {}
        suggested_rows(store, store, prompt, allowed, execution=routes)
        return routes

    assert selected({"d"}) == {("d", 1): "report", ("pay", 7): "payment_date"}
    assert not selected(set())
    store.execute("UPDATE workbook_sheets SET truncated=1 WHERE sheet_id='pay'")
    assert selected({"d"}) == {("d", 1): "report"}
    store.execute("UPDATE workbooks SET sha256='otra'")
    assert not selected({"d"})


def test_execution_uses_populated_cells_including_zero(store):
    prompt = "Relacione el valor anual pagado por tipología de los contratos de servicios."
    add_book(
        store,
        "d",
        [
            {"Contrato": "A", "Tipología": "PS", "Valor pagado": v}
            for v in ("", None, "N/A", "pendiente", "0")
        ],
    )
    store.execute("ALTER TABLE workbook_sheets ADD COLUMN truncated INTEGER DEFAULT 0")
    routes = {}
    suggested_rows(store, store, prompt, {"d"}, execution=routes)
    assert routes == {("d", 5): "paid"}
    assert not suggested_rows(store, store, prompt + " Pedido 4500111234", {"d"}, execution={})


def test_affirmative_flag_does_not_prove_unrelated_subject(store):
    prompt = "Detalle los contratos cuyo objeto es la comunicación de eventos y prensa."
    schema = {
        "Contrato": "K",
        "Columna F (Objeto)": "Sí",
        "Objeto del contrato": "Reparación de sillas",
    }
    add_book(store, "d", [schema])
    store.execute("ALTER TABLE workbook_sheets ADD COLUMN truncated INTEGER DEFAULT 0")
    routes = {}
    suggested_rows(store, store, prompt, {"d"}, execution=routes)
    assert not routes
    assert flat("Columna F (Objeto)") == "columna f objeto"


def test_ocr_locator_kept_for_review_only():
    rows = [
        dict(title=title, retrieval_metadata={"doc_family": "financial_extract"})
        for title in ("Localizador OCR · A", "Soporte financiero", "Localizador financiero · B")
    ]
    assert prioritize_details(rows) == [rows[1], rows[0]]
    assert rows[0]["needs_review"] and rows[0]["retrieval_metadata"]["review_only"]
    assert not rows[1]["retrieval_metadata"].get("locator_only")


def test_table_expansion_does_not_change_identity_or_conjunction():
    q = "contratos convenio prorroga informe 4500111234"
    assert documentary_expression(q, "AND", matrix=True) == documentary_expression(
        q, "AND", matrix=False
    )
    assert "4500111234" in documentary_expression(q, "OR", matrix=True)
    assert "contratos" not in documentary_expression(q, "OR", matrix=True)
    assert "contratos" in documentary_expression(q, "OR", matrix=False)


def test_public_sector_is_not_a_publication():
    from pqrs_claro.execution_rows import schemas

    text = "Contratos del sector público en el periodo, con SECOP, fecha y número de documento"
    assert not schemas(flat(text))
    text = "Para cada contrato, indique la fecha en que se publicó en SECOP el documento"
    assert {s.purpose for s in schemas(flat(text))} == {"publication", "publication_date"}


def test_act_heading_has_priority_over_a_citation_in_body(tmp_path):
    import sqlite3
    from contextlib import closing

    from pqrs_claro.act_evidence import qualify

    path = tmp_path / "corpus_text.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
          CREATE TABLE document_pages(doc_id TEXT,page_no INTEGER,literal_text TEXT);
          INSERT INTO document_pages VALUES('a',1,'ACTA DE SEGUIMIENTO');
          INSERT INTO document_pages VALUES('b',1,'ACTA DE INICIO');
        """)
    values = [
        {
            "source_id": d,
            "quote": "Acta de inicio del pedido",
            "retrieval_metadata": {"doc_family": "act"},
        }
        for d in ("a", "b")
    ]
    q = "Adjunte acta de inicio del pedido 4500111122"
    qualify(path, q, DossierQuery.from_query(q), values)
    assert values[0]["retrieval_metadata"]["mention_only"]
    assert values[0]["retrieval_metadata"]["review_only"]
    assert not values[1]["retrieval_metadata"].get("review_only")


def test_reference_versions_are_not_reused_for_another_question():
    from pqrs_claro.act_evidence import qualify

    q = "Objeto del contrato del pedido 4500111122"
    rows = [
        dict(
            source_id="a",
            quote=text,
            retrieval_metadata={"doc_family": "contract_record", "contract_match": "exact"},
        )
        for text in (
            "Pedido 4500111122",
            "Total de la partida",
            "Objeto: Adición al pedido 4500111122",
        )
    ]
    qualify(None, q, DossierQuery.from_query(q), rows)
    assert rows[0]["quote"].startswith("Pedido")
    assert rows[1]["retrieval_metadata"]["object_scope"] == "modificacion"
    assert rows[2]["quote"].startswith("Total")
