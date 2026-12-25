import json
import sqlite3
from hashlib import sha256

import pytest

from pqrs_claro.archive_hints import NAME, dossier_keys, lookup
from pqrs_claro.corpus_master import doc_id_from_sha256
from pqrs_claro.corpus_text import ExtractedPage
from pqrs_claro.corpus_vectors import _stamp
from pqrs_claro.matrix_fields import additional_breakdown
from pqrs_claro.retrieval_local import DossierQuery
from scripts.wave4_batch import fragments
from scripts.wave4_install import load_items


def test_literal_fields_without_contact_or_fictitious_disbursement():
    page = ExtractedPage(
        3,
        "native",
        False,
        "Pedido SAP 4500123456\nFecha de inicio 7/10/2024\nCorreo privado@example.org\n"
        "Solicitud de pago $1.290.023\nValor inicial $2.000.000\n",
    )
    fields, kind = fragments([page])
    assert kind == "evidencia"
    assert any("Pedido SAP 4500123456" in t and "línea 1" in t for t in fields)
    assert any("inicio 7/10/2024" in t for t in fields)
    assert any("$2.000.000" in t for t in fields)
    assert not any("@" in t or "1.290.023" in t for t in fields)
    assert fragments([ExtractedPage(3, "ocr", True, page.literal_text)]) == ((), "sin_datos")
    assert fragments([ExtractedPage(3, "native", False, "CO1.PCCNTR.8732456")])[1] == "localizador"


def test_source_hash_location_and_completeness(tmp_path):
    folder = tmp_path / "stage"
    base = tmp_path / "recovery"
    base.mkdir()
    src = tmp_path / "original"
    src.write_bytes(b"abc")
    digest = sha256(src.read_bytes()).hexdigest()
    did = doc_id_from_sha256(digest)
    ref = base / "ref.txt"
    ref.write_text(f"Referencia para cotejo {digest}", encoding="utf8")
    manifest = base / "manifest.json"
    row = dict(
        source_id=did,
        source_sha=digest,
        tipo="localizador",
        filename=ref.name,
        sha256=sha256(ref.read_bytes()).hexdigest(),
    )
    manifest.write_text(json.dumps([row]))
    expected = {did: (digest, tmp_path, src.name)}
    items, markers, stats = load_items(folder, "recovery", dict(expected))
    assert stats == {"localizador": 1} and items[0][2] in markers
    for rows in ([], [row, row], [dict(row, filename="../original")], [dict(row, sha256="a" * 64)]):
        manifest.write_text(json.dumps(rows))
        with pytest.raises(ValueError):
            load_items(folder, "recovery", dict(expected))
    manifest.write_text(json.dumps([row]))
    src.write_bytes(b"xyz")
    with pytest.raises(ValueError):
        load_items(folder, "recovery", dict(expected))


def test_locator_does_not_authorize_a_payment_or_leak_a_case(tmp_path):
    scope = ["archivo-z-general"]
    keys = [("order_no", "4500123456")]
    assert not lookup(tmp_path, scope, None, keys)
    with sqlite3.connect(tmp_path / NAME) as db:
        db.execute("create table meta(stamp)")
        db.execute("insert into meta values(?)", (_stamp(tmp_path),))
        db.execute("create table locators(kind,value,sha256,derivative,origin)")
        db.executemany(
            "insert into locators values(?,?,?,?,?)",
            [(*keys[0], "a" * 64, "", "name"), (*keys[0], "b" * 64, "c" * 64, "partial")],
        )
    assert lookup(tmp_path, scope, None, keys) == dict(
        name=1, name_keys=1, partial=1, partial_keys=1
    )
    assert lookup(tmp_path, scope, "a" * 64, keys) == dict(partial=1, partial_keys=1)
    assert lookup(tmp_path, scope, "c" * 64, keys) == dict(name=1, name_keys=1)
    assert not lookup(tmp_path, ["otra"], None, keys)
    assert not lookup(tmp_path, scope, None, [("order_no", "45001234")])
    assert not lookup(tmp_path, scope, None, [("nombre", "4500123456")])
    dossier = DossierQuery({"project_code": {"ASCON-24-022"}}, (), None)
    assert list(dossier_keys(dossier)) == [("ascon", "ASCON-24-022")]
    (tmp_path / "corpus_master.sqlite").write_bytes(b"different")
    assert not lookup(tmp_path, scope, None, keys)


def test_breakdown_only_uses_verified_aggregates():
    trace = dict(
        purpose="summary",
        summary=dict(
            totals=dict(count=5, paid_count=1),
            years=[
                dict(count=2, paid_count=1, year="2024"),
                dict(count=3, paid_count=0, year="2025"),
            ],
        ),
    )
    text = additional_breakdown(trace)
    assert "1 de 2 en 2024 y 0 de 3 en 2025" in text
    assert "4 filas" in text
    trace["summary"]["years"][0]["count"] = 3
    assert not additional_breakdown(trace)
    trace["summary"]["years"][0].update(count=2, year="2025")
    assert not additional_breakdown(trace)
    trace.update(purpose="detail", coverage_3b=dict(period_rows=5, contribution_all=6))
    assert not additional_breakdown(trace)


def test_project_codes_from_training_and_advisory_offices():
    from pqrs_claro.wave3_dossiers import _labelled_ids

    text = "Código del proyecto pagador | EDNOF25-1064"
    keys = _labelled_ids(text)
    assert ("project_code", "EDNOF25-1064") in keys
    dossier = DossierQuery.from_query(text)
    assert ("project", "EDNOF25-1064") in set(dossier_keys(dossier))
    assert not _labelled_ids("Otro XEDNOF25-1064 y EDNOF25-1064-1")


def test_joint_coverage_is_computed_within_a_row():
    counts = {
        "period_rows": 5,
        "cash_entity": 3,
        "cash_counterparty": 3,
        "kind_entity": 3,
        "kind_counterparty": 3,
        "contribution_all": 1,
        "duration_initial": 4,
        "duration_final": 4,
        "duration_both": 3,
        "status": 5,
    }
    trace = dict(purpose="detail", summary={"totals": {"count": 5}}, coverage_3b=counts)
    assert "en 1 se consignan" in additional_breakdown(trace)
    counts["duration_both"] = 0
    assert not additional_breakdown(trace)


def test_references_index_excludes_existing_and_reports_requests(tmp_path, monkeypatch):
    from scripts import wave4_hints

    folder = tmp_path / "corpus"
    folder.mkdir()
    mpath = folder / "corpus_master.sqlite"
    inventory = tmp_path / "inventory.sqlite"
    monkeypatch.setattr(wave4_hints, "_stage", lambda x: mpath)
    a, b, c = "a" * 64, "b" * 64, "c" * 64
    with sqlite3.connect(mpath) as m:
        m.executescript("""
            CREATE TABLE documents(doc_id PRIMARY KEY,sha256,needs_review,sensitivity,case_id,
              is_latest,catalog_validity,doc_family,title);
            CREATE TABLE document_locations(doc_id,is_active,collection_id,source_tags_json);
            CREATE TABLE financial_extracts(source_id,source_sha,doc_id,extract_sha);
            CREATE TABLE wave3_links(doc_id,sha256,kind,ref);
        """)
        m.execute(
            "INSERT INTO documents VALUES ('o',?,1,'restricted_pii',NULL,"
            "1,'current','original','base')",
            (a,),
        )
        m.execute(
            "INSERT INTO documents VALUES ('d',?,1,'contractual_general',"
            "NULL,1,'current','financial_extract','datos')",
            (b,),
        )
        m.execute("INSERT INTO financial_extracts VALUES('o',?,'d',?)", (a, b))
        m.execute("INSERT INTO wave3_links VALUES('d',?,'project_code','EDNOF25-1064')", (b,))
        m.executemany(
            "INSERT INTO document_locations VALUES(?,1,'archivo-z-general',?)",
            [(s, json.dumps({"pilot": "archivo_4"})) for s in ("o", "d")],
        )
    with sqlite3.connect(inventory) as db:
        db.execute("CREATE TABLE locators(kind,value,sha256)")
        db.executemany("INSERT INTO locators VALUES('project','EDNOF25-1064',?)", [(a,), (c,)])
    pilot = tmp_path / "pilot_extra"
    pilot.mkdir()
    (pilot / "manifest.json").write_text(
        json.dumps([dict(transfer_request=True, tipo="evidencia", source_sha=a, sha256=b)])
    )
    wave4_hints.build(folder, inventory)
    result = lookup(folder, ["archivo-z-general"], None, [("project", "EDNOF25-1064")])
    assert result == dict(request=1, request_keys=1, name=1, name_keys=1)
    # Una tercera generación no tiene acceso directo al manifiesto de la primera.
    import shutil

    previous = folder
    for name in ("segunda", "tercera"):
        stage = tmp_path / name / "corpus"
        stage.mkdir(parents=True)
        shutil.copyfile(mpath, stage / mpath.name)
        origin = dict(source=str(previous), stamp=wave4_hints._stamp(previous))
        (stage / "origen.json").write_text(json.dumps(origin), encoding="utf8")
        wave4_hints.build(stage, inventory)
        assert lookup(stage, ["archivo-z-general"], None, [("project", "EDNOF25-1064")]) == result
        previous = stage
