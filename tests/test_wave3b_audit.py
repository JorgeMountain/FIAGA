"""Cortes sintéticos sin PostgreSQL, documentos reales, red ni modelo vectorial."""

import hashlib
import json
import sqlite3
import sys
from contextlib import closing, nullcontext
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from scripts import wave3b_audit as audit


def digest(number):
    return hashlib.sha256(bytes([number])).hexdigest()


def fake_corpus(folder):
    folder.mkdir()
    with audit.building(folder / "corpus_master.sqlite") as db:
        db.executescript("""
        create table documents(doc_id text,sha256,ext,bytes,extract_status,text_origin,
            needs_review,sensitivity,ocr_quality_tier,lane,is_latest,catalog_validity,page_count);
        create table document_locations(doc_id text,root_id,is_active,collection_id,
            sensitivity_override);
        create table collections(collection_id,enabled_by_default,default_sensitivity);
        create table storage_roots(root_id,connector_type);
        create table wave2_derivatives(doc_id,kind,source_sha);
        create table financial_extracts(source_id text,source_sha,doc_id text,extract_sha);
        insert into collections values('prueba',1,'general');
        insert into storage_roots values('z','espejo_z_pg'),('local','local_folder');
        """)
        for n, status in [(1, "ready"), (2, "excluded_pii"), (3, "needs_ocr"), (11, "ready")]:
            db.execute(
                """insert into documents values(?,?,'pdf',1,?,'ocr',1,
                'general','a','documental',1,'current',1)""",
                (n, digest(n), status),
            )
            db.execute(
                "insert into document_locations values(?,?,1,'prueba','general')",
                (n, "z" if n != 11 else "local"),
            )
        db.execute("insert into financial_extracts values(2,?,11,?)", (digest(2), digest(11)))
        db.executescript("""
          alter table documents add column doc_family text;
          alter table documents add column title text;
          update documents set doc_family='financial_extract',title='Localizador financiero demo'
            where doc_id='11';
        """)
    with audit.building(folder / "corpus_text.sqlite") as db:
        db.executescript("""
          create table document_text_meta(doc_id text,sha256,char_count);
          create table document_pages(doc_id text,method,needs_review,char_count);
          create table document_blocks(doc_id text);
          insert into document_pages values(1,'ocr',1,10);
          insert into document_blocks values(1);
        """)
        db.execute("insert into document_text_meta values(1,?,10)", (digest(1),))
    with audit.building(folder / "normativa_estructurada.sqlite") as db:
        db.execute("create table norm_units(doc_id)")
    with audit.building(folder / "tabular_store.sqlite") as db:
        db.execute("create table workbooks(doc_id,sha256,total_rows)")


def groups(_):
    return "prueba", [(1, "documental", digest(1), 0, 1), (11, "documental", digest(11), 1, 2)]


def archive_inventory(out, archive):
    for name in (*audit.FOLDERS, "gestion"):
        (archive / name).mkdir(parents=True)
    (archive / "gestion" / "archivo_interno").write_text("ignorar")
    batch = []
    routes = []
    for n in range(1, 9):
        target = archive / "sin_prioridad" / (digest(n) + ".pdf")
        if n != 6:
            target.write_bytes(bytes([0 if n == 7 else n]))
        batch.append((digest(n), 4, 1, str(target), datetime(2020, 1, 1), n))
        routes.append(
            (
                n,
                digest(n),
                rf"Z:\Secreto\Comprobante {n}.pdf",
                4,
                "pdf",
                1,
                "copiado",
                str(target),
                1,
                1,
                0,
                None,
            )
        )
    routes.append(
        (9, digest(5), r"Z:\Nómina\Anexo.pdf", 4, "pdf", 1, "duplicado", batch[4][3], 2, 1, 0, None)
    )
    routes.append((10, None, None, 4, "pdf", 1, "omitido", None, 3, 0, 5, "alerta_f1"))
    routes[7] = (8, digest(8), r"Z:\Tesorería\Anexo.pdf", *routes[7][3:])
    audit.physical(out / "fisico.sqlite", archive)
    with audit.building(out / "origen.sqlite") as db:
        db.executescript(audit.SCHEMA)
        db.execute("insert into control values('instante_pg','prueba')")
        db.executemany(
            """insert into binarios(sha256,prioridad,bytes,ruta_destino,
                    verificado,origen_inicial,extension,coincide_nombre)
                    values(?,?,?,?,?,?,?,?)""",
            audit.binaries(batch, archive),
        )
        db.executemany(
            "insert into procedencias values(" + ",".join(["?"] * 23) + ")", audit.routes(routes)
        )


def test_coverage_separates_originals_extracts_aliases_and_unread_files(tmp_path, monkeypatch):
    out = tmp_path / "out"
    folder = tmp_path / "corpus"
    archive = tmp_path / "archivo"
    archive_inventory(out, archive)
    fake_corpus(folder)
    with audit.building(out / "catalogo.sqlite") as db:
        audit.catalog(db, folder, groups)
    with audit.building(out / "archivo.sqlite") as db:
        audit.integrate(db, out, archive)
        status = dict(db.execute("select sha256,motivo from binarios"))
        assert [status[digest(n)] for n in range(1, 9)] == [
            "original_indexado",
            "extracto_indexado",
            "needs_ocr",
            "sin_catalogar",
            "sin_catalogar",
            "ausente",
            "huella_no_valida",
            "sin_catalogar",
        ]
        assert db.execute(audit.TREASURY_QUERY).fetchall() == [(digest(4),)]
        assert db.execute("select sum(rutas) from carpetas").fetchone() == (10,)
    audit.publish_report(out)
    raw = (out / "summary.json").read_text(encoding="utf-8")
    assert "Secreto" not in raw and digest(1) not in raw
    summary = json.loads(raw)
    assert summary["omisiones"][0]["posible_reserva"] == 1
    assert summary["omisiones"][0]["respaldo"] == 1
    assert summary["fisico"]["extras_o_incidencias"] == 0
    assert summary["fisico"]["sha_distintas"] == 1
    assert summary["corpus_global"]["paginas_ocr"] == 1
    assert summary["extractos_espejo"] == [
        {"clase": "referencia", "originales": 1, "extractos_unicos": 1}
    ]
    assert summary["por_prioridad"][0]["catalogadas"] == 3

    def forbidden(*args):
        pytest.fail("No volver a leer el archivo original ni PostgreSQL")

    for func in ("sample", "physical", "capture"):
        monkeypatch.setattr(audit, func, forbidden)
    post = tmp_path / "post"
    load = audit.catalog
    monkeypatch.setattr(audit, "catalog", lambda db, folder: load(db, folder, groups))
    monkeypatch.setattr(
        sys, "argv", ["audit", "--reuse", str(out), "--output", str(post), "--corpus", str(folder)]
    )
    audit.main()
    updated = json.loads((post / "summary.json").read_text(encoding="utf-8"))
    assert updated == {**summary, "reutiliza_inventario": True}


def test_wrong_index_digest_aborts_without_publishing(tmp_path):
    folder = tmp_path / "corpus"
    fake_corpus(folder)
    out = tmp_path / "catalog.sqlite"
    with pytest.raises(ValueError, match="otra versión"), audit.building(out) as db:
        audit.catalog(db, folder, lambda _: ("prueba", [(1, "documental", digest(2), 0, 1)]))
    assert not out.exists()


def test_routes_and_do_not_replace_existing_output(tmp_path):
    f = tmp_path / "inventario.sqlite"
    with audit.building(f) as db:
        db.execute("create table a(t)")
    with pytest.raises(FileExistsError), audit.building(f):
        pytest.fail("No reemplazar inventarios")
    with closing(sqlite3.connect(f)) as db:
        assert db.execute("select * from a").fetchall() == []
    flags = audit.signals(r"Z:\Tesorería\contrato 4500000012.pdf", 4, {})
    assert flags[-4:] == (2, 0, 1, 2)
    invalid = (digest(1), 4, 1, str(tmp_path / (digest(1) + ".pdf")), datetime.now(), 1)
    assert next(audit.binaries([invalid], tmp_path))[-1] == 0


def test_pg_snapshot_counts_all_aliases_and_propagates_restrictions(tmp_path, monkeypatch):
    target = str(tmp_path / "sin_prioridad" / (digest(1) + ".pdf"))
    files = [(digest(1), 4, 1, target, datetime(2024, 1, 1), 1)]
    rows = [
        (1, digest(1), r"Z:\Comprobante.pdf", 4, "pdf", 1, "copiado", target, 1, 1, 0, None),
        (2, digest(1), r"Z:\Nómina\otro.pdf", 4, "pdf", 1, "duplicado", target, 2, 1, 0, None),
        (3, None, None, 4, "pdf", 0, "omitido", None, 3, 0, 0, "vacio"),
    ]
    counts = {"rutas_origen": 3, "procedencias": 2, "binarios": 1}

    def execute(sql):
        amount = counts.get(sql.rsplit(" ", 1)[-1], 0)
        if "transaction_timestamp" in sql:
            amount = datetime(2024, 1, 1)
        return SimpleNamespace(fetchone=lambda: (amount,))

    def cursor(*, name, binary):
        obj = MagicMock()
        obj.__iter__.return_value = files if name == "fiaga_binarios" else rows
        return nullcontext(obj)

    pg = SimpleNamespace(DB="archivo_universitario")
    source = SimpleNamespace(execute=execute, cursor=cursor)
    monkeypatch.setattr(audit, "_load_localpg_module", lambda _: pg)
    monkeypatch.setattr(audit, "_snapshot", lambda _: nullcontext(source))
    with audit.building(tmp_path / "ok.sqlite") as db:
        audit.capture(db, archive=tmp_path)
        flags = db.execute("select sensible,candidato from procedencias order by id").fetchall()
        assert flags == [(1, 0), (1, 0), (0, 0)]
    counts["rutas_origen"] += 1
    with (
        pytest.raises(ValueError, match="reconcilia"),
        audit.building(tmp_path / "bad.sqlite") as db,
    ):
        audit.capture(db, archive=tmp_path)
    assert not (tmp_path / "bad.sqlite").exists()
