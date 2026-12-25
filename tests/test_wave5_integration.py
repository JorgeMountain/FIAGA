import os
from hashlib import sha256

import pymupdf
import pytest

from pqrs_claro.article_context import complete_articles, continuation, extend
from pqrs_claro.corpus_text import (
    extract_pdf_file,
    extract_plain_file,
    init_corpus_text,
)
from pqrs_claro.unified_retriever import build_deterministic_plan
from scripts.wave5_answers import grounded, public_packet
from scripts.wave5_origins import check_origin, inspect


@pytest.mark.skipif(os.name != "nt", reason="Caché de metadatos de Windows")
def test_same_size_and_timestamp_cannot_hide_checkpoint(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    from pathlib import Path

    from pqrs_claro.unified_retriever import _stable_files

    path = tmp_path / "corpus_text.sqlite"
    wal = Path(str(path) + "-wal")
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE blocks(id INTEGER)")
        db.execute("INSERT INTO blocks VALUES(1)")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        real_stat = Path.stat
        metadata = {file: file.stat() for file in (path, wal)}

        def unchanged(file, *args, **kwargs):
            result = real_stat(file, *args, **kwargs)
            if file in metadata and result.st_size == metadata[file].st_size:
                return metadata[file]
            return result

        monkeypatch.setattr(Path, "stat", unchanged)
        epoch = _stable_files(path)
        for _ in range(4):
            db.execute("UPDATE blocks SET id=id+1")
            db.commit()
            assert _stable_files(path) is None
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            current = _stable_files(path)
            assert current and epoch and current != epoch
            epoch = current


def test_tabular_lookup_checks_same_permissions_before_and_after_location_index():
    import sqlite3
    from contextlib import closing

    from pqrs_claro.unified_vector_candidates import ARCHIVE, _allowed_ids

    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE documents(doc_id,lane,extract_status,sensitivity,is_latest,
                                   catalog_validity,case_id,sha256);
            CREATE TABLE document_locations(doc_id,collection_id,is_active,sensitivity_override);
            CREATE TABLE collections(collection_id,default_sensitivity);
            INSERT INTO documents VALUES
              ('a','tabular','ready','institutional',1,'current',NULL,'1'),
              ('b','tabular','partial','case_private',1,'current','mine','2'),
              ('c','tabular','ready','institutional',1,'current',NULL,'3'),
              ('d','tabular','ready','institutional',0,'current',NULL,'4'),
              ('e','documental','ready','institutional',1,'current',NULL,'5');
        """)
        db.execute("INSERT INTO collections VALUES (?,'institutional')", (ARCHIVE,))
        db.execute(
            "INSERT INTO document_locations SELECT doc_id,?,1,'institutional' FROM documents",
            (ARCHIVE,),
        )
        db.execute(
            "UPDATE document_locations SET sensitivity_override='restricted_pii' WHERE doc_id='c'"
        )

        def visible(case, sha=None):
            return _allowed_ids(db, [ARCHIVE], case, sha, ["tabular"], allow_norms=False)

        for indexed in (False, True):
            if indexed:
                db.execute("CREATE INDEX idx_locations_doc_id ON document_locations(doc_id)")
            assert visible("mine") == {"a", "b"}
            assert visible("else") == {"a"}
            assert visible("mine", "1") == {"b"}
        db.execute("UPDATE document_locations SET is_active=0 WHERE doc_id='b'")
        assert visible("mine") == {"a"}
        db.execute("UPDATE collections SET default_sensitivity='restricted_pii'")
        assert visible("mine") == set()


def test_scope_cache_is_bounded_and_segregated(tmp_path, monkeypatch):
    import sqlite3

    from pqrs_claro import unified_vector_candidates as vector
    from pqrs_claro.unified_retriever import UnifiedRetriever

    path = tmp_path / "corpus_master.sqlite"
    path.touch()
    calls = []

    def allowed(db, *scope, **flags):
        calls.append((scope, flags))
        return {str(len(calls))}

    monkeypatch.setattr(vector, "_allowed_ids", allowed)
    with UnifiedRetriever(tmp_path) as engine:

        def lookup(case="a", sha="hash", lane="tabular", collection="a"):
            return engine._vector_ids(None, [collection], case, sha, [lane], allow_norms=True)

        assert lookup() == lookup() == {"1"}
        assert lookup(case="b") == {"2"}
        assert lookup(sha="other") == {"3"}
        assert lookup(lane="normative") == {"4"}
        assert lookup(collection="b") == {"5"}
        assert len(engine._vector_scopes) == 3
        conn = sqlite3.connect(path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE revocation (v INTEGER)")
            conn.commit()
            assert lookup(collection="b") == {"6"}
            assert lookup(collection="b") == {"7"}
        finally:
            conn.close()
    assert not engine._vector_scopes


def candidate():
    return dict(
        source_id="d",
        sha256="a" * 64,
        chunk_id="d:2:1:2",
        page=2,
        line_start=1,
        line_end=2,
        quote="Artículo 4. Alcance\n1. Docencia.",
        method="native",
        location_kind="page",
        collection_id="normas",
        category="institutional_norm",
        validity="current",
        retrieval_metadata={
            "explicit_article": True,
            "lane": "normative",
            "coverage_priority": True,
        },
    )


def test_academic_routes_also_consider_norms():
    assert (
        "normative"
        in build_deterministic_plan("Copia de los planes de trabajo del profesor de cálculo").lanes
    )
    assert (
        "normative"
        not in build_deterministic_plan(
            "Copia del plan de trabajo de adecuación del ascensor"
        ).lanes
    )


@pytest.mark.parametrize("boundary", ["Artículo 5. Objeto", "CAPÍTULO II", "SECCIÓN IV"])
def test_context_stops_before_a_different_provision(boundary):
    anchor = candidate()
    text = anchor["quote"] + "\n\n2. Extensión.\n" + boundary + "\nOtras funciones."
    result = extend(anchor, text)
    assert result["chunk_id"] == "d:2:1:4" and result["quote"].endswith("2. Extensión.")
    assert extend(anchor, text.replace("Docencia", "Otro")) == anchor
    assert extend(anchor, text, max_chars=len(anchor["quote"]) + 1) == anchor
    assert not continuation(result, text, "3. Nueva función.")


def test_consecutive_numbering_requires_separate_page_and_same_source(tmp_path):
    path = tmp_path / "text.sqlite"
    db = init_corpus_text(path)
    c = candidate()
    a = c["quote"] + "\n2. Investigación."
    b = "3. Selección.\n4. Acreditación.\nArtículo 5. Otra materia."
    assert continuation(extend(c, a), a, b.replace("3.", "7.")) is None
    try:
        db.execute(
            "INSERT INTO document_text_meta "
            "(doc_id,sha256,page_count,char_count,text_origin,ocr_quality_tier,"
            "any_page_needs_review,header_excerpt,extractor_version,extracted_at) "
            "VALUES(?,?,2,100,'native','native',0,'','1','2024')",
            ("d", c["sha256"]),
        )
        for n, body in ((2, a), (3, b)):
            db.execute(
                "INSERT INTO document_pages (doc_id,page_no,method,needs_review,"
                "char_count,line_count,literal_text) VALUES('d',?,'native',0,100,3,?)",
                (n, body),
            )
        db.commit()
        values = complete_articles(path, [c])
        assert [v["chunk_id"] for v in values] == ["d:2:1:3", "d:3:1:2"]
        assert values[1]["retrieval_metadata"]["continuation_of"] == "d:2:1:3"
        assert len(complete_articles(path, [c], max_per_doc=1)) == 1
        for k, v in (
            ("sha256", "b" * 64),
            ("origin_case_id", "other"),
            ("method", "ocr"),
            ("needs_review", True),
        ):
            untouched = dict(c, **{k: v})
            assert complete_articles(path, [untouched]) == [untouched]
    finally:
        db.close()


def test_snapshot_must_match_bytes_and_file_stamp(tmp_path):
    raw = b"Literal text."
    sha = sha256(raw).hexdigest()
    path = tmp_path / (sha + ".txt")
    path.write_bytes(raw)
    record = sha, str(tmp_path), path.name
    proofs = dict([inspect(record)])
    check_origin(proofs, record)
    path.write_bytes(raw + b" Changed.")
    with pytest.raises(ValueError):
        check_origin(proofs, record)
    assert (
        extract_plain_file(path, ".txt", "doc", sha, verify_digest=True).error_code
        == "sha256_mismatch"
    )
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text(
            (60, 100), "A complete example for retrieval of a literal digital document."
        )
        payload = pdf.tobytes()
    assert extract_pdf_file(path, "doc", sha, snapshot=payload).error_code == "sha256_mismatch"
    assert (
        extract_pdf_file(path, "doc", sha256(payload).hexdigest(), snapshot=payload).status
        == "ready"
    )


def test_live_probe_omits_case_context_and_verifies_cited_location():
    req = dict(
        id="P",
        case_id="X",
        description="Consulta",
        label="1",
        title="",
        request_requirements=[],
        reference_date=None,
        allowed_collection_ids=["normas"],
        context={"secret": "other"},
    )
    c = candidate()
    public, rows = public_packet(
        req,
        [
            c,
            dict(c, origin_case_id="Y"),
            dict(c, collection_id="restricted"),
            dict(c, category="matrix"),
        ],
    )
    assert "context" not in public and len(rows) == 1 and "retrieval_metadata" not in rows[0]
    record = {
        "finding": {"supports": rows},
        "draft": {"paragraphs": [{"cited_chunk_ids": [c["chunk_id"]]}]},
    }
    check = dict(accepted_source_ids=["d"], quote="Docencia", editions=[c])
    assert grounded(record, check)
    assert not grounded(record, dict(check, editions=[dict(c, page=4)]))
    assert not grounded({**record, "draft": {}}, check)
