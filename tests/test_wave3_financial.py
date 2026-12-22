"""Piloto de archivo financiero con fuentes y persistencia sintéticas."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from pqrs_claro import wave2_archive as archive
from pqrs_claro import wave3_financial as pilot
from pqrs_claro.corpus_master import CorpusCatalog, SourceRecord, verify_corpus_master
from pqrs_claro.corpus_tabular import verify_tabular_store
from pqrs_claro.corpus_text import verify_corpus_text


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (r"Z:\unidad\COMPROBANTE_DE_GIRO 01.pdf", "comprobante de giro"),
        ("Z:/pagos/Egresos.XLSX", "egresos"),
        ("Z:/comprobantes de pago/listado.pdf", None),
        ("Z:/anexos/GIROS-2025.doc", "giros"),
        ("Z:/listas/factura.pdf", None),
        ("Giroscopio.pdf", None),
    ],
)
def test_signal_only_matches_direct_filename(name, expected):
    assert pilot.signal(name) == expected


@pytest.mark.parametrize(
    ("title", "parts", "tabular", "expected"),
    [
        ("Comprobante de pago", ["Presupuesto para compras."], False, "tramite"),
        ("Orden de giro", ["Se recibió un comprobante de pago"], False, "tramite"),
        ("Anexo", ["Comprobante de pago", "Transacción rechazada."], False, "tramite"),
        ("Egresos", ["Cuenta mayor 12345678. Valor de pago"], True, "registro_financiero"),
        ("Egreso", ["Pago a cuenta de destino 44678331958."], False, "reservado"),
        ("Egreso", ["Transferencia realizada. Celular 3121234567."], False, "reservado"),
        ("Egreso", ["Transferencia realizada. test@example.org."], False, "reservado"),
        (
            "Giro",
            ["Reporte cuenta No. datos dispersos en otras columnas 987654321"],
            False,
            "reservado",
        ),
        ("Giro", ["Titular contacto @ ejemplo . org"], False, "reservado"),
        ("Hoja", ["Comprobante de egreso"], True, "registro_financiero"),
        (
            "Reporte",
            ["Comprobante de egreso", "Transferencia realizada."],
            False,
            "posible_comprobante",
        ),
        ("Comprobante de pago", ["Documento sin términos financieros."], False, "sin_precisar"),
        (
            "Soporte de pago",
            ["Informe", "Sin concepto", "Segunda hoja", "Cuenta de ahorros 8872"],
            True,
            "reservado",
        ),
        ("Libro", ["Pago aprobado", "CC 12.345.678"], False, "reservado"),
        ("Giro", ["Recibo de pago", "Cuenta destino 00354888111"], False, "reservado"),
        (
            "Transferencia",
            ["Titular. Contacto personal prueba@example.net", "Cuenta bancaria"],
            False,
            "reservado",
        ),
    ],
)
def test_treats_signals_as_candidates(title, parts, tabular, expected):
    assert pilot.inspect_financial(title, parts, tabular=tabular) == expected


@pytest.fixture
def corpus(tmp_path):
    folder = tmp_path / "staged"
    folder.mkdir()
    (folder / "origen.json").write_text(
        json.dumps({"source": str(tmp_path / "original")}), encoding="utf-8"
    )
    root = tmp_path / "mirror"
    base = root / "sin_prioridad"
    base.mkdir(parents=True)
    with CorpusCatalog(folder / "corpus_master.sqlite") as cat:
        cat.register_root(
            root_id=pilot.ROOT, label="espejo", connector_type="espejo_z_pg", base_path=str(root)
        )
    rows = []
    with closing(sqlite3.connect(tmp_path / "seleccion_p4.sqlite")) as db:
        db.execute("CREATE TABLE evaluacion (sha256 TEXT PRIMARY KEY,prioridad INTEGER)")
        for i, (name, data, rank, alias) in enumerate(
            [
                (
                    "Egreso 123.txt",
                    b"Comprobante de egreso contrato ASCON25-734 pedido 4500111333",
                    10,
                    "ASCON25-734 4500111333/otro.txt",
                ),
                (
                    "Giro 456.txt",
                    b"Transferencia realizada a cuenta corriente 22223333444",
                    5,
                    None,
                ),
                ("Giro 789.txt", b"Reserva en otra procedencia", 9, "Nomina/copia.txt"),
                ("Factura.txt", b"Documento de control", 2, None),
                ("Soporte de pago.txt", b"Existente en otra generacion", 98, None),
            ],
            1,
        ):
            sha = hashlib.sha256(data).hexdigest()
            file = base / (sha + ".txt")
            file.write_bytes(data)
            db.execute("INSERT INTO evaluacion VALUES(?,?)", (sha, rank))
            rows.append(
                (
                    i,
                    sha,
                    "Z:/" + name,
                    4,
                    "txt",
                    len(data),
                    "unidad",
                    "original",
                    "copiado",
                    str(file),
                )
            )
            if alias:
                rows.append(
                    (
                        i + 10,
                        sha,
                        "Z:/" + alias,
                        4,
                        "txt",
                        len(data),
                        "unidad",
                        "original",
                        "duplicado",
                        str(file),
                    )
                )
        db.commit()
    with closing(sqlite3.connect(tmp_path / "temp.db")) as db:
        archive._capture(db, rows)
    archive.finish(tmp_path / "temp.db", tmp_path / "archivo.sqlite")
    return folder


def test_eligible_only_with_verified_source_and_permissions(corpus):
    counts = pilot.prepare(corpus, corpus.parent)
    assert counts["summary"]["candidates"] == 3
    assert counts["summary"]["restricted_by_path"] == 1
    assert counts["ingest"]["docs_new"] == 2
    assert counts["ingest"]["files_seen"] == 3
    assert pilot.prepare(corpus, corpus.parent)["ingest"]["docs_new"] == 0
    pilot.native(corpus, 1)
    audit = pilot.review(corpus)
    assert audit["states"] == {"ready": 1, "excluded_pii": 1}
    assert audit["links"]["project_ascon"] == 1
    with closing(sqlite3.connect(corpus / "corpus_master.sqlite")) as db:
        roles = {r[0] for r in db.execute("select role_in_dossier from document_dossiers")}
        assert roles == {"factura_pago"}
    assert audit["labels"] == {"posible_comprobante": 1, "reservado": 1}
    assert pilot.review(corpus)["states"] == audit["states"]
    m = corpus / "corpus_master.sqlite"
    assert verify_corpus_master(m)["pii_leaks"] == 0
    assert verify_corpus_text(m, corpus / "corpus_text.sqlite")["docs_indexed"] == 1
    assert verify_tabular_store(m, corpus / "tabular_store.sqlite")["pii_leaks"] == 0


def test_rejects_content_change_before_ingest(corpus):
    for file in (corpus.parent / "mirror" / "sin_prioridad").glob("*.txt"):
        file.write_bytes(b"alterado")
    with pytest.raises(ValueError, match="Original modificado"):
        pilot.prepare(corpus, corpus.parent)


def test_rejects_changed_file_before_review(corpus):
    pilot.prepare(corpus, corpus.parent)
    pilot.native(corpus, 1)
    for file in (corpus.parent / "mirror" / "sin_prioridad").glob("*.txt"):
        file.write_bytes(b"alterado")
    with pytest.raises(ValueError, match="original"):
        pilot.review(corpus)


def test_cannot_use_original_as_stage(corpus):
    (corpus / "origen.json").write_text(json.dumps({"source": str(corpus)}))
    with pytest.raises(ValueError, match="copia"):
        pilot.prepare(corpus, corpus.parent)


def test_sensitive_last_row_removes_entire_book(corpus):
    master = corpus / "corpus_master.sqlite"
    text = "Fecha,Concepto,Valor\n" + "2026-03-16,Servicio,400\n" * 50
    books = []
    for idx, extra in enumerate(["2026-03-17,Giro,123\n", "2026-03-17,Salario privado XYZ,456\n"]):
        raw = (text + extra).encode()
        sha = hashlib.sha256(raw).hexdigest()
        name = f"Egresos_{idx}.csv"
        (corpus.parent / "mirror" / name).write_bytes(raw)
        books.append(
            SourceRecord(
                sha256=sha,
                bytes=len(raw),
                ext="csv",
                logical_path="Z:/" + name,
                original_filename=name,
                collection_id=pilot.COLLECTION,
                storage_path=name,
                source_tags={"pilot": pilot.BATCH},
            )
        )
    with CorpusCatalog(master) as cat:
        run = cat.start_ingest_run(pilot.ROOT)
        results = cat.upsert_records(root_id=pilot.ROOT, run_id=run, records=books)
        cat.finish_ingest_run(run, pilot.ROOT, results)
    assert pilot.native(corpus, 1)["sheets"]["ready"] == 2
    audit = pilot.review(corpus)
    assert audit["summary"]["available_workbooks"] == 1
    assert audit["states"] == {"ready": 1, "excluded_pii": 1}
    with closing(pilot._readonly(corpus / "tabular_store.sqlite")) as db:
        assert (
            db.execute("SELECT count(*) FROM rows_fts WHERE rows_fts MATCH 'XYZ'").fetchone()[0]
            == 0
        )
    assert verify_tabular_store(master, corpus / "tabular_store.sqlite")["pii_leaks"] == 0
