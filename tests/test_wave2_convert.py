"""Pruebas sin Office ni datos del archivo real."""

import hashlib
import sqlite3
import zipfile
from xml.etree import ElementTree

import pytest

from pqrs_claro import wave2_convert as conversion


class Session:
    def __init__(self, program, directory, timeout):
        self.work = directory / "session"
        self.work.mkdir(exist_ok=True)
        self.calls = []

    def request(self, value):
        self.calls.append(value)
        suffix, document, *_ = conversion._FORMATS[value]
        with zipfile.ZipFile(self.work / f"result.{suffix}", "w") as package:
            package.writestr("[Content_Types].xml", "<Types />")
            package.writestr(document, "<document />")
        return "ok"

    def close(self):
        pass


def job(tmp_path, ext="doc", data=conversion._OLE + b"test"):
    source = tmp_path / f"source.{ext}"
    source.write_bytes(data)
    return conversion.Job(hashlib.sha256(data).hexdigest(), ext, "P2", source, tmp_path)


def test_inventory_restrictions_propagate_to_all_copies(tmp_path):
    master, archive = tmp_path / "master.sqlite", tmp_path / "archive.sqlite"
    db = sqlite3.connect(master)
    db.executescript("""
        CREATE TABLE documents(doc_id,sha256,ext,sensitivity,extract_status,
                               is_latest,catalog_validity);
        CREATE TABLE document_locations(loc_id,doc_id,collection_id,root_id,storage_path,
                                        sensitivity_override,is_active);
        CREATE TABLE collections(collection_id,default_sensitivity);
        CREATE TABLE storage_roots(root_id,base_path);
        INSERT INTO collections VALUES(1,'public'), (2,'restricted_pii');
        INSERT INTO storage_roots VALUES(1,'archive');
    """)
    for i in range(1, 5):
        db.execute(
            "INSERT INTO documents VALUES(?,? ,'.doc','public','pending_conversion',1,'valid')",
            (i, str(i) * 64),
        )
        db.execute("INSERT INTO document_locations VALUES(?,?,1,1,'file.doc',NULL,1)", (i, i))
    db.execute("INSERT INTO document_locations VALUES(5,1,2,1,'other.doc',NULL,0)")
    db.commit()
    db.close()
    db = sqlite3.connect(archive)
    db.execute("""CREATE TABLE procedencias(sha256, extension, prioridad, ruta_destino,
                  estado, candidato, sensible)""")
    db.executemany(
        "INSERT INTO procedencias VALUES(?,'doc',?,'opaque.doc','copiado',?,?)",
        [
            ("1" * 64, 2, 1, 0),
            ("2" * 64, 3, 1, 0),
            ("2" * 64, 4, 0, 1),
            ("3" * 64, 2, 1, 0),
            ("5" * 64, 3, 0, 1),
        ],
    )
    db.commit()
    db.close()
    jobs = conversion.inventory(master, archive, tmp_path)
    assert [(j.sha256[0], j.excluded, j.batch) for j in jobs] == [
        ("1", True, "P2"),
        ("3", False, "P2"),
        ("4", False, "catalog"),
        ("2", True, "P3"),
        ("5", True, "P3"),
    ]
    assert all(j.source is None for j in jobs if j.excluded)


@pytest.mark.parametrize("ext", ["doc", "ppt", "xls"])
def test_publishes_only_intact_derivative_and_resumes(tmp_path, monkeypatch, ext):
    sample = job(tmp_path, ext)
    monkeypatch.setattr(conversion, "_Session", Session)
    manifest = tmp_path / "manifest.sqlite"
    assert conversion.converted_path(tmp_path, sample.sha256, ext) is None
    assert not manifest.exists()
    conversion.run(tmp_path, tmp_path, [sample], workers=1)
    derived = tmp_path / sample.filename
    assert conversion.converted_path(tmp_path, sample.sha256, "." + ext.upper()) == derived
    assert conversion.converted_path(tmp_path, sample.sha256, "docx") is None
    assert conversion.converted_path(tmp_path, "../" + sample.sha256, ext) is None
    db = sqlite3.connect(manifest)
    try:
        conversion.run(tmp_path, tmp_path, [sample], workers=1)
        assert db.execute("SELECT attempts FROM conversions").fetchone() == (1,)
        derived.write_bytes(b"corrupt")
        assert conversion.converted_path(tmp_path, sample.sha256, ext) is None
        conversion.run(tmp_path, tmp_path, [sample], workers=1)
        assert db.execute("SELECT attempts FROM conversions").fetchone() == (2,)
        assert conversion.converted_path(tmp_path, sample.sha256, ext) == derived
        excluded = conversion.Job(sample.sha256, ext, "P2", None, None, True)
        conversion.run(tmp_path, tmp_path, [excluded], workers=1)
        assert db.execute("SELECT status,attempts FROM conversions").fetchone() == ("excluded", 2)
        assert conversion.converted_path(tmp_path, sample.sha256, ext) is None
    finally:
        db.close()


def test_no_unexpected_source_or_macro_content(tmp_path):
    sample = job(tmp_path)
    worker = Session(None, tmp_path, 10)
    sample.source.write_bytes(b"mismatch")
    assert conversion._convert(sample, worker, tmp_path) == ("source_hash", "")
    sample = job(tmp_path, data=b"<html>links</html>")
    assert conversion._convert(sample, worker, tmp_path) == ("unsupported_format", "")
    outside = conversion.Job(sample.sha256, "doc", "P2", sample.source, worker.work)
    assert conversion._convert(outside, worker, tmp_path) == ("invalid_path", "")
    assert not worker.calls
    worker.request("doc")
    result = worker.work / "result.docx"
    with zipfile.ZipFile(result, "a") as package:
        package.writestr("word/vbaProject.bin", b"macro")
    assert not conversion._validate(result, "doc")


def test_timeout_isolated_retry_and_logs_without_source(tmp_path, monkeypatch, capsys):
    class Timeout(Session):
        def request(self, value):
            raise TimeoutError("PRIVATE-DATA")

    sample = job(tmp_path)
    monkeypatch.setattr(conversion, "_Session", Timeout)
    conversion.run(tmp_path, tmp_path, [sample], workers=1)
    monkeypatch.setattr(conversion, "_Session", Session)
    conversion.run(tmp_path, tmp_path, [sample], workers=1)
    assert conversion.converted_path(tmp_path, sample.sha256, sample.ext) is None
    conversion.run(tmp_path, tmp_path, [sample], workers=1, retry=True)
    assert conversion.converted_path(tmp_path, sample.sha256, sample.ext) is not None
    log = capsys.readouterr().out
    assert "TimeoutError" in log
    assert "PRIVATE-DATA" not in log and str(sample.source) not in log and sample.sha256 not in log


def test_retry_only_preserves_unrelated_queue(tmp_path, monkeypatch):
    one, two = job(tmp_path), job(tmp_path, "xls", conversion._OLE + b"two")
    db = sqlite3.connect(tmp_path / "manifest.sqlite")
    try:
        conversion._plan(db, tmp_path, [one, two], False)
        with db:
            db.execute("UPDATE conversions SET status='failed' WHERE sha256=?", (one.sha256,))
        monkeypatch.setattr(conversion, "_Session", Session)
        conversion.run(tmp_path, tmp_path, [one, two], workers=1, only_failed=True)
        assert db.execute(
            "SELECT ext,status,attempts FROM conversions ORDER BY ext"
        ).fetchall() == [
            ("doc", "ready", 1),
            ("xls", "pending", 0),
        ]
    finally:
        db.close()


def test_office_closed_after_export_still_requires_valid_package(tmp_path, monkeypatch):
    closed = []

    class RetiredSession(Session):
        def request(self, value):
            self.retire = True
            result = super().request(value)
            if value == "xls":
                (self.work / "result.xlsx").write_bytes(b"truncated")
            return result

        def close(self):
            closed.append(self.calls)

    monkeypatch.setattr(conversion, "_Session", RetiredSession)
    one, two = job(tmp_path), job(tmp_path, "xls", conversion._OLE + b"two")
    conversion.run(tmp_path, tmp_path, [one, two], workers=1)
    assert closed == [["doc"], ["xls"]]
    assert conversion.converted_path(tmp_path, one.sha256, one.ext) == tmp_path / one.filename
    assert conversion.converted_path(tmp_path, two.sha256, two.ext) is None


def test_private_profile_disables_macros_active_content_and_external_links(tmp_path):
    path = conversion._profile(tmp_path) / "user/registrymodifications.xcu"
    profile = ElementTree.parse(path)
    names = "{http://openoffice.org/2001/registry}name"
    settings = {prop.attrib[names]: prop.findtext("value") for prop in profile.findall("item/prop")}
    assert settings["DisableMacrosExecution"] == "true"
    assert settings["DisableActiveContent"] == "true"
    assert settings["BlockUntrustedRefererLinks"] == "true"
    assert settings["ooInetProxyType"] == "2"
    assert settings["ooInetHTTPProxyName"] == settings["ooInetHTTPSProxyName"] == "127.0.0.1"
