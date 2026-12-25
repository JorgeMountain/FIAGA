"""Manifiesto sobre procedencias de prueba. No se abre un PostgreSQL real."""

import json
import os
import sqlite3
from contextlib import closing, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from pqrs_claro import wave2_archive as archive


def _row(rid, priority, label, sha_digit, state="copiado"):
    sha = sha_digit * 64
    source = "Z:/Ejemplo/" + label
    return (
        rid,
        sha,
        source,
        priority,
        "pdf",
        123,
        "Ejemplo",
        "Z:/Ejemplo",
        state,
        f"D:/fiaga_archivo/P2/{sha[:2]}/{sha}.pdf",
    )


@pytest.fixture
def manifest(tmp_path):
    path = tmp_path / "ejemplo.sqlite"
    staged = tmp_path / "ejemplo.building"
    archive._private_file(staged)
    rows = [
        _row(1, 2, "Oficios 2024/Petición 2025.pdf", "a"),
        _row(2, 3, "Actas/contrato.pdf", "b"),
        _row(3, 4, "Nóminas/otro.pdf", "b", "duplicado"),
        _row(4, 4, "Proyectos/Resolución.pdf", "c"),
        _row(5, 4, "Proyectos/recorte.pdf", "d"),
        _row(6, 3, "Oficios 2024/Copia.pdf", "a", "duplicado"),
    ]
    with closing(sqlite3.connect(staged)) as db:
        assert archive._capture(db, rows) == 6
    archive.finish(staged, path)
    return path


def test_eligibility_by_path_and_sha(manifest):
    a, b, c = list(archive.iter_archive_records(manifest))
    assert a.external_id == "z_pg:1" and a.year == 2025
    assert a.collection_id == "oficios-pqrs-z-p2" and c.collection_id == "actas-z-p3"
    assert a.sha256 == c.sha256 and a.logical_path != c.logical_path
    assert a.source_tags["motivos"] == ["nombre:pqrs", "carpeta:oficios"]
    assert b.sensitivity == "restricted_pii" and b.lane_hint == "excluded"
    assert b.source_tags["motivos"][-1] == "duplicado:sensible"
    assert [
        r.external_id for r in archive.iter_archive_records(manifest, (4,), candidates_only=True)
    ] == ["z_pg:4"]
    with closing(sqlite3.connect(manifest.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("select id from candidatos").fetchall() == [(4,)]
    with pytest.raises(ValueError):
        list(archive.iter_archive_records(manifest, (1,)))


def test_only_new_manifest_is_protected(manifest):
    assert manifest.is_file()
    if os.name == "nt":
        import win32security as sec

        descriptor = sec.GetNamedSecurityInfo(
            str(manifest), sec.SE_FILE_OBJECT, sec.DACL_SECURITY_INFORMATION
        )
        assert descriptor.GetSecurityDescriptorDacl().GetAceCount() == 3
        assert descriptor.GetSecurityDescriptorControl()[0] & sec.SE_DACL_PROTECTED
    else:
        assert manifest.stat().st_mode & 0o077 == 0
    before = manifest.read_bytes()
    with pytest.raises(FileExistsError):
        archive.capture(manifest)
    assert before == manifest.read_bytes()


@pytest.mark.parametrize(
    "destination",
    [
        "D:/otra/ab/archivo.pdf",
        "D:/fiaga_archivo/P2/../" + "a" * 64 + ".pdf",
        "D:/fiaga_archivo/P2/aa/" + "b" * 64 + ".pdf",
    ],
)
def test_inconsistent_destination_rejected(manifest, destination):
    with closing(sqlite3.connect(manifest)) as db:
        db.execute("update procedencias set ruta_destino=? where id=1", (destination,))
        db.commit()
    with pytest.raises(ValueError):
        list(archive.iter_archive_records(manifest))


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Petición de información.pdf", "pqrs"),
        ("Contratos/Anexo.pdf", "contractual"),
        ("Histórias_clínicas/Acta.pdf", "sensible"),
        ("Compras/ORDEN DE SERVICIO.pdf", "contractual"),
        ("Contratos/Hoja de Vida.pdf", "sensible"),
        ("Administración/Actas/03.pdf", "actas"),
        ("Administración/otro.pdf", "otros"),
    ],
)
def test_classification(name, expected):
    category, sensitive, candidate, reasons = archive.classify(name, 4)
    assert category == expected
    assert bool(sensitive) == (expected == "sensible")
    assert bool(candidate) == (expected not in {"sensible", "otros"})
    assert isinstance(json.loads(reasons), list)


@pytest.mark.parametrize(
    ("running", "busy", "commands"),
    [
        (True, False, []),
        (False, True, ["start"]),
        (False, False, ["start", "stop"]),
    ],
)
def test_snapshot_only_stops_owned_idle_cluster(tmp_path, running, busy, commands):
    (tmp_path / "PG_VERSION").touch()
    if running:
        (tmp_path / "postmaster.pid").touch()
    calls = []
    statements = []

    def execute(sql):
        statements.append(sql)
        row = ("db", "on")
        if "data_directory" in sql:
            row = (str(tmp_path), "127.0.0.1", 100, 0)
        if "pg_stat_activity" in sql:
            row = (int(busy),)
        return Mock(fetchone=lambda: row)

    conn = SimpleNamespace(execute=execute)
    pg = SimpleNamespace(
        destino=lambda: None,
        DATA=tmp_path,
        G=tmp_path,
        DB="db",
        PORT=100,
        pgcmd=lambda exe, args: calls.append(args[-1]),
        connect=lambda *args: nullcontext(conn),
    )
    with pytest.raises(RuntimeError, match="interrupción"), archive._snapshot(pg):
        assert any("READ ONLY" in sql for sql in statements)
        raise RuntimeError("interrupción")
    assert calls == commands
