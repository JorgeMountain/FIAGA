"""Controles del muestreo histórico con entradas de prueba, sin leer el archivo privado."""

import hashlib
import sqlite3
from contextlib import closing

import pytest

from scripts import prepare_historical_retrieval as pilot


def test_refuses_unreviewed_workbook_before_parsing(tmp_path):
    changed = tmp_path / "unknown.xlsx"
    changed.write_bytes(b"unreviewed")
    with pytest.raises(ValueError, match="sin revisar"):
        pilot.prepare(changed, tmp_path / "corpus", tmp_path / "sample")
    assert not (tmp_path / "sample").exists()


@pytest.mark.parametrize(
    ("case", "excerpt", "expected"),
    [
        (2, "Copia de la materia RESTRINGIDA", "Copia de la materia [asignatura]."),
        (
            3,
            "plan de trabajo del PERSONA entre los años",
            "plan de trabajo del [docente] entre los años",
        ),
    ],
)
def test_only_redacted_question_is_emitted(monkeypatch, case, excerpt, expected):
    monkeypatch.setattr(pilot, "SLICES", {case: [(1, 1, len(excerpt) + 1, "AS083", 25)]})
    (point,) = pilot._requests(case, "RESPUESTA escribió: " + excerpt + " FIRMA")
    assert point["description"] == expected
    assert point["source_refs"] == []
    with pytest.raises(ValueError):
        pilot._requests(case, "RESPUESTA escribió: sin límite")
    with pytest.raises(ValueError):
        pilot._requests(case, "RESPUESTA sin pregunta")


def test_question_does_not_count_as_historic_answer():
    rows = [dict(B=str(n % 21), L=str(n), D="1 de 1", F=pilot.PLAN, I="") for n in range(27)]
    tables = {
        "Contenido": rows,
        "Correos": [dict(B=row["B"], K=row["L"]) for row in rows],
        "Documentos": [dict(B="1", P="1", C="Respuesta a PQRS")],
    }
    with pytest.raises(ValueError, match="adjunto histórico"):
        pilot._sample(tables)


def test_evidence_requires_original_scope_and_article(tmp_path):
    (sid,) = pilot.DOCUMENTS["AS083"]
    quote = pilot.PASSAGES["AS083", 25]
    original = tmp_path / "norm.txt"
    original.write_text(quote, encoding="utf-8")
    sha = hashlib.sha256(original.read_bytes()).hexdigest()
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE documents(doc_id,sha256,lane,is_latest,extract_status,case_id,sensitivity);
            CREATE TABLE document_locations(doc_id,collection_id,root_id,storage_path,is_active);
            CREATE TABLE storage_roots(root_id,base_path);
            CREATE TABLE document_pages(doc_id,page_no,literal_text);
        """)
        db.execute("INSERT INTO storage_roots VALUES(1,?)", (str(tmp_path),))
        db.execute(
            "INSERT INTO documents VALUES(?,?,'normative',1,'ready',NULL,'public_norm')",
            (sid, sha),
        )
        db.execute("INSERT INTO document_locations VALUES(?,'norms',1,'norm.txt',1)", (sid,))
        db.execute("INSERT INTO document_pages VALUES(?,8,?)", (sid, f"Artículo 25. {quote}"))
        ref = pilot._evidence(db, db, ["norms"], "AS083", 25)
        assert ref["quote"] == quote and ref["page"] == 8 and ref["sha256"] == sha
        with pytest.raises(ValueError, match="edición"):
            pilot._evidence(db, db, [], "AS083", 25)
        db.execute("UPDATE document_pages SET literal_text=?", (f"Artículo 26. {quote}",))
        with pytest.raises(ValueError, match="edición"):
            pilot._evidence(db, db, ["norms"], "AS083", 25)
        original.write_bytes(b"changed")
        with pytest.raises(ValueError, match="catálogo"):
            pilot._evidence(db, db, ["norms"], "AS083", 25)
