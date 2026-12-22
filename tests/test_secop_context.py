"""Cotejo de referencias SECOP en un corpus local ficticio."""

import sqlite3
from threading import Event

import pytest

from pqrs_claro import secop_context
from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_connectors import ingest_local_folder
from pqrs_claro.corpus_master import CorpusCatalog
from pqrs_claro.corpus_tabular import extract_corpus_tabular
from pqrs_claro.corpus_text import extract_corpus_text
from pqrs_claro.secop_context import local_evidence
from pqrs_claro.source_library import SourceLibrary

CASE = "case-local"
SCOPE = ["proyectos-locales"]
ID = "CO1.PCCNTR.9000001"
TABLE = "CO1.PCCNTR.9000002"
PRIVATE = "CO1.PCCNTR.9000003"
UNSAFE = "CO1.PCCNTR.9000004"
REPEATED = "CO1.PCCNTR.9000005"


@pytest.fixture()
def library(tmp_path):
    corpus = UnifiedCorpusBridge(tmp_path / "corpus")
    root = tmp_path / "proyectos-locales"
    other = tmp_path / "ajenos"
    root.mkdir()
    other.mkdir()
    (root / "Minuta.txt").write_text(
        "Contrato de cooperación. " * 22 + ID + " Acuerdo de las partes." * 22, encoding="utf8"
    )
    (root / "Anexo.txt").write_text(f"Contrato de operación {PRIVATE}.", encoding="utf8")
    for i in range(4):
        (root / f"Acta{i}.txt").write_text(
            f"Contrato de formación {REPEATED}. Documento {i} de ejecución.",
            encoding="utf8",
        )
    (root / "Matriz.csv").write_text(
        "Contrato,Instrumento,Observación\n"
        f"{TABLE},Mandato,Válido\n"
        f"{UNSAFE},Otro,Se confunde con CO1.PCCNTR.8000101\n"
        "CO1.PCCNTR.90000041,Descartar,Fechas diferentes\n",
        encoding="utf8",
    )
    for name in ("OtroExpediente", "Privado", "Superado", "OCR", "Peticion", "PII"):
        (root / f"{name}.txt").write_text(
            f"Documento {name} del contrato {UNSAFE} con otra contraparte.", encoding="utf8"
        )
    (other / "Minuta no permitida.txt").write_text(
        f"Convenio de mandato {UNSAFE} ajeno a este ámbito.", encoding="utf8"
    )
    with CorpusCatalog(corpus.master_db) as catalog:
        for folder in (root, other):
            ingest_local_folder(
                catalog,
                folder,
                root_id=folder.name,
                label=folder.name,
                collection_id=folder.name,
                sensitivity="contractual_general",
            )
    extract_corpus_text(corpus.master_db, corpus.text_db, workers=1)
    extract_corpus_tabular(corpus.master_db, corpus.tabular_db, workers=1)
    with sqlite3.connect(corpus.master_db) as db:
        db.execute(
            "UPDATE documents SET case_id='other' WHERE title IN ('OtroExpediente','Privado')"
        )
        db.execute("UPDATE documents SET sensitivity='case_private' WHERE title='Privado'")
        db.execute("UPDATE documents SET sensitivity='restricted_pii' WHERE title='PII'")
        db.execute("UPDATE documents SET needs_review=1 WHERE title='OCR'")
        db.execute("UPDATE documents SET catalog_validity='superseded' WHERE title='Superado'")
        db.execute(
            "UPDATE documents SET sensitivity='case_private', case_id=? WHERE title='Anexo'",
            (CASE,),
        )
    db.close()
    local = SourceLibrary(tmp_path / "data", None, corpus=corpus)
    local.link_collections(CASE, SCOPE)
    local.link_collections("another", SCOPE)
    return local


def _rows(*ids):
    return [{"id_contrato": value} for value in ids]


def test_batched_exact_scope_and_recoverable_excerpts(library, monkeypatch):
    original = library.corpus.resolve_selected
    calls = []

    def resolve(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(library.corpus, "resolve_selected", resolve)
    rows = _rows(*(f"CO1.PCCNTR.{9000001 + n}" for n in range(507)))
    result = local_evidence(library, CASE, SCOPE, rows)
    assert set(result) == {ID, TABLE, PRIVATE, REPEATED}
    assert len(result[REPEATED]) == 2
    assert len(calls) == 1 and calls[0]["verify_sha"]
    assert "Mandato" in result[TABLE][0]["quote"] and ":s" in result[TABLE][0]["chunk_id"]
    assert len(result[ID][0]["quote"]) == 500
    for contract, hits in result.items():
        assert 1 <= len(hits) <= 2
        for hit in hits:
            assert set(hit) == {"source_id", "chunk_id", "quote", "title"}
            _, materialized = original(
                [hit["source_id"]], CASE, SCOPE, chunk_ids=[hit["chunk_id"]], verify_sha=True
            )
            assert contract in hit["quote"] and hit["quote"] in materialized[0]["quote"]


def test_deny_ambiguous_unknown_and_cross_case_matches(library):
    assert not local_evidence(library, "another", SCOPE, _rows(PRIVATE))
    assert not local_evidence(library, CASE, SCOPE, _rows(UNSAFE))
    assert not local_evidence(library, CASE, ["ajenos"], _rows(UNSAFE))
    assert not local_evidence(library, CASE, [], _rows(ID))
    assert not local_evidence(library, CASE, SCOPE, [{"referencia_del_contrato": ID}])
    assert not local_evidence(library, CASE, SCOPE, _rows("9000001", ID + " OR *"))


def test_changed_original_or_expired_budget_returns_empty(library, tmp_path, monkeypatch):
    (tmp_path / "proyectos-locales" / "Minuta.txt").write_text("Cambiado", encoding="utf8")
    assert not local_evidence(library, CASE, SCOPE, _rows(ID))
    monkeypatch.setattr(secop_context, "_SECONDS", 0.0)
    assert not local_evidence(library, CASE, SCOPE, _rows(TABLE))


def test_revocation_during_lookup_discards_all_excerpts(library, monkeypatch):
    resolve = library.corpus.resolve_selected

    def revoke(*args, **kwargs):
        original = resolve(*args, **kwargs)
        library.link_collections(CASE, [])
        return original

    monkeypatch.setattr(library.corpus, "resolve_selected", revoke)
    assert not local_evidence(library, CASE, SCOPE, _rows(ID, TABLE))
    assert library.linked_collections(CASE) == []


def test_slow_original_cannot_publish_late_evidence(library, monkeypatch):
    waiting, release, finished = Event(), Event(), Event()

    def slow(*args, **kwargs):
        waiting.set()
        release.wait(5)
        finished.set()
        return [], []

    monkeypatch.setattr(library.corpus, "resolve_selected", slow)
    monkeypatch.setattr(secop_context, "_SECONDS", 0.5)
    try:
        assert not local_evidence(library, CASE, SCOPE, _rows(ID))
        assert waiting.is_set() and not finished.is_set()
    finally:
        release.set()
        assert finished.wait(2)


def test_rejects_mismatched_title_and_private_contact():
    row = dict(
        filename="Minuta.pdf", title=f"Minuta_{TABLE}", quote=f"Acta {ID}", lane="documental"
    )
    assert secop_context._excerpt(row, {ID}) is None
    row.update(title="Minuta", quote=f"Acta {ID}, correo ejemplo@dominio.invalid")
    assert secop_context._excerpt(row, {ID}) is None
