"""Exportaciones sintéticas, publicación atómica y aislamiento entre expedientes."""

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pymupdf
import pytest

from pqrs_claro import external_delta as delta
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.models import DomainError
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.storage import Conflict


@pytest.fixture
def library(tmp_path):
    return SourceLibrary(tmp_path / "datos", PDFExtractor())


@pytest.fixture
def export(tmp_path):
    root = tmp_path / "lote"
    root.mkdir()
    return root


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def put(root, *rows, system="otrs"):
    path = root / ("articulos.jsonl" if system == "otrs" else "documentos.jsonl")
    data = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows).encode()
    path.write_bytes(data)
    return sha(data)


def article(body="Mensaje institucional de prueba.\nTexto del trámite.", **kwargs):
    return {**dict(ticket_id="123", article_id=8, body=body, sha256=sha(body.encode())), **kwargs}


def attach(root, filename="uno.txt", text=b"Respuesta original de prueba.", **kwargs):
    (root / filename).write_bytes(text)
    return {**dict(attachment_id=1, path=filename, sha256=sha(text)), **kwargs}


def run(library, export, seal=None, **kwargs):
    options = dict(case_id="caso-A", system="otrs", instance="mesa", reference="123",
                   apply=seal is not None, expected_manifest=seal)
    return delta.sync_delta(library, export=export, **{**options, **kwargs})


def pdf(text):
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 90), text)
        return doc.tobytes()


def test_otrs_roundtrip_review_citations_and_replay(library, export, monkeypatch):
    a = article(attachments=[attach(export)])
    # No intentar leer el adjunto ajeno, ni importar el ticket con otro número.
    other = article(ticket_id="0123", attachments=[dict(path="ausente.txt")])
    seal = put(export, other, a, a)
    initial = library.catalog_revision()
    plan = run(library, export)
    assert plan == dict(records=2, ignored=1, unique=2, new=2, unchanged=0, stale=0, updated=0,
                        published=0, manifest_sha256=seal, source_ids=[], dry_run=True)
    assert library.catalog_revision() == initial and not library.list("caso-A")
    result = run(library, export, seal)
    assert result["published"] == 2 and not result["dry_run"]
    sources, chunks = library.snapshot("caso-A")
    assert {s["id"] for s in sources} == set(result["source_ids"])
    assert len(chunks) == 2 and any(c["quote"] == a["body"] for c in chunks)
    for s in sources:
        assert s["case_id"] == "caso-A" and s["category"] == "case_evidence"
        assert s["version"] == 1 and s["review_status"] == "pending"
        meta = s["external_delta"]
        assert meta["manifest_sha256"] == seal and meta["system"] == "otrs"
        assert meta["instance"] == "mesa" and meta["reference"] == "123"
        assert meta["identity"]["article_id"] == "8"
        assert s["sha256"] == sha(library.original(s["id"], "caso-A").read_bytes())
        for wrong in ("caso-B", None):
            with pytest.raises(KeyError):
                library.original(s["id"], wrong)
            assert not library.list(wrong)
    revision = library.catalog_revision()
    monkeypatch.setattr(library, "add", lambda *args, **kw: pytest.fail("No reextraer"))
    repeated = run(library, export, seal)
    assert repeated["unchanged"] == 2 and repeated["published"] == 0
    assert library.catalog_revision() == revision


def test_onbase_legacy_manifest_finds_original_and_distinguishes_folios(library, export):
    request = "1234567890"
    sub = export / "institucional" / request
    sub.mkdir(parents=True)
    rows = []
    for n in range(3):
        data = pdf(f"Acta de prueba de la mesa institucional. Entrega {n}.")
        (sub / f"otro nombre {n}.pdf").write_bytes(data)
        rows.append(dict(pedido=request, codigo="001-2", formato="PDF/A", sha256=sha(data),
                         documento="Acta de prueba" if n < 2 else "Informe",
                         folio="1" if n != 1 else "2", sugerido="../no_usar.pdf"))
    seal = put(export, *rows, dict(rows[0], pedido="1234567891"), system="onbase")
    args = dict(system="onbase", reference=request)
    result = run(library, export, seal, **args)
    assert result["published"] == 3 and result["ignored"] == 1
    assert len({s["document_id"] for s in library.eligible("caso-A")}) == 3
    assert all(s["filename"].endswith(".pdf") for s in library.eligible("caso-A"))
    assert run(library, export, seal, **args)["unchanged"] == 3
    assert not (export.parent / "no_usar.pdf").exists()
    with pytest.raises(DomainError, match="diez"):
        run(library, export, seal, system="onbase", reference=request[:-1])


@pytest.mark.parametrize("explicit", [True, False])
def test_onbase_never_reads_another_order_directory(library, export, explicit):
    folder = export / "0000000001"
    folder.mkdir()
    data = pdf("Acta de otro pedido.")
    (folder / "acta.pdf").write_bytes(data)
    row = dict(pedido="0000000002", codigo="001", formato="PDF", sha256=sha(data))
    if explicit:
        row["path"] = "0000000001/acta.pdf"
    seal = put(export, row, system="onbase")
    with pytest.raises(DomainError, match="PDF"):
        run(library, export, seal, system="onbase", reference=row["pedido"])
    assert not library.list("caso-A")


def test_rejects_changed_export_and_corrupt_library_original(library, export):
    attached = attach(export)
    seal = put(export, article(body="Texto\u2028original.", attachments=[attached]))
    assert run(library, export)["new"] == 2
    attach(export, text=b"Un cambio al adjunto.")
    with pytest.raises(DomainError, match="huella"):
        run(library, export, seal)
    assert not library.list("caso-A")
    attach(export)
    first = run(library, export, seal)["source_ids"][0]
    library.original(first, "caso-A").write_bytes(b"Se altero la copia local.")
    with pytest.raises(DomainError, match="original"):
        run(library, export, seal)


def test_external_versions_do_not_overwrite_manual_or_newer_evidence(library, export):
    first = article()
    seal = put(export, first)
    original = run(library, export, seal)["source_ids"][0]
    changed = article(body="Corrección del mensaje.", version=3)
    seal = put(export, changed)
    update = run(library, export, seal)
    assert update["updated"] == 1 and update["published"] == 1
    latest, = library.eligible("caso-A")
    assert latest["version"] == 2 and latest["external_delta"]["version"] == 3
    assert not library.get(original, "caso-A")["source"]["is_latest"]
    assert library.original(original, "caso-A").read_text("utf-8") == first["body"]
    seal = put(export, article("Dato obsoleto.", version=2,
                               attachments=[attach(export, attachment_id=100)]))
    stale = run(library, export, seal)
    assert stale["stale"] == 2 and stale["published"] == 0
    seal = put(export, article("Conflicto de revisión.", version=3))
    with pytest.raises(DomainError, match="misma versión"):
        run(library, export, seal)
    library.add("manual.txt", b"Nuevo aporte manual.", category="case_evidence",
                title="Manual", origin="Carga", document_id=latest["document_id"], case_id="caso-A")
    seal = put(export, article("Actualización externa.", version=4))
    with pytest.raises(DomainError, match="alcance"):
        run(library, export, seal)


def test_attachment_revision_and_removal_guard(library, export):
    entry = article(attachments=[attach(export)])
    run(library, export, put(export, entry))
    new = article(version=2, attachments=[attach(export, text=b"Contenido corregido.")])
    update = run(library, export, put(export, new))
    assert update["updated"] == 2
    assert all(s["version"] == 2 for s in library.eligible("caso-A"))
    removed = put(export, article(version=3))
    with pytest.raises(DomainError, match="omite adjuntos"):
        run(library, export, removed)


def test_own_identity_for_case_instance_and_ticket(library, export):
    seal = put(export, article(), article(ticket_id="0123"))
    for changes in ({}, {"instance": "otra"}, {"reference": "0123"}, {"case_id": "caso-B"}):
        assert run(library, export, seal, **changes)["published"] == 1
    a, b = library.list("caso-A"), library.list("caso-B")
    assert len(a) == 3 and len(b) == 1 and len({s["document_id"] for s in a + b}) == 4


@pytest.mark.parametrize("options", [
    dict(case_id=""), dict(instance=""), dict(system="mail"), dict(reference="9999"),
    dict(apply=1), dict(reference=123), dict(case_id="../otro"), dict(instance="otra:mesa"),
])
def test_scope_required(library, export, options):
    seal = put(export, article())
    with pytest.raises(DomainError):
        run(library, export, seal, **options)
    assert not library.list("caso-A")


@pytest.mark.parametrize("changes", [
    dict(instance="otra"), dict(case_id="caso-B"), dict(version=False),
    dict(version=0), dict(article_id="a/b"), dict(sha256="x"*64), dict(sha256="0"*64),
    dict(system="onbase"), dict(path="mensaje.txt"), dict(attachments=None),
])
def test_invalid_article_rejects_entire_batch(library, export, changes):
    seal = put(export, article(article_id=1), article(**changes))
    with pytest.raises(DomainError):
        run(library, export, seal)
    assert not library.list("caso-A")


@pytest.mark.parametrize("change", [
    dict(path="../otro.txt"), dict(path=r"..\otro.txt"), dict(path="C:/otro.txt"),
    dict(path="//share/f.txt"), dict(path="f.txt:datos"), dict(path="f.xls"),
    dict(path="CON.txt"), dict(article_id=7), dict(ticket_id="0123"), dict(case_id="otra"),
    dict(version=2), dict(sha256="0"*64),
])
def test_attachment_validation(library, export, change):
    item = {**attach(export), **change}
    seal = put(export, article(attachments=[item]))
    with pytest.raises(DomainError):
        run(library, export, seal)
    assert not library.list("caso-A")


def test_rejects_hard_link_and_unstable_data(library, export):
    source = export.parent / "other.txt"
    source.write_bytes(b"Respaldo ajeno.")
    (export / "original.txt").hardlink_to(source)
    row = dict(article_id="01", ticket_id="123", path="original.txt",
               sha256=sha(source.read_bytes()))
    seal = put(export, row)
    with pytest.raises(DomainError):
        run(library, export, seal)
    (export / "texto.txt").write_bytes(source.read_bytes())
    new = put(export, dict(row, path="texto.txt"))
    with pytest.raises(Conflict):
        run(library, export, seal)
    assert run(library, export, new)["published"] == 1


def test_malformed_duplicate_unsafe_files_and_caps(library, export, monkeypatch):
    seal = put(export, article(), article("Mensaje alterado."))
    with pytest.raises(DomainError, match="dos valores"):
        run(library, export, seal)
    original = attach(export)
    seal = put(export, article(attachments=[original, original]))
    with pytest.raises(DomainError, match="duplicado"):
        run(library, export, seal)
    seal = put(export, article(attachments=[original]))
    monkeypatch.setattr(delta, "_MAX_BYTES", len(article()["body"].encode()))
    with pytest.raises(DomainError, match="64 MiB"):
        run(library, export, seal)
    monkeypatch.setattr(delta, "_MAX_MANIFEST", 10)
    with pytest.raises(DomainError, match="tamaño"):
        run(library, export, seal)


def test_recheck_guard_and_manifest_before_commit(library, export):
    seal = put(export, article())

    def stop():
        raise Conflict("Actividad en curso")

    with pytest.raises(Conflict, match="Actividad"):
        run(library, export, seal, guard=stop)
    with pytest.raises(Conflict, match="manifiesto"):
        run(library, export, seal, guard=lambda: put(export, article("Cambio.")))
    assert not library.list("caso-A")


def test_validation_and_publication_failures_do_not_expose_partial_results(library, export):
    seal = put(export, article(attachments=[attach(export, text=b"\x00")]))
    with pytest.raises(DomainError):
        run(library, export, seal)
    assert not library.list("caso-A")
    seal = put(export, article(attachments=[attach(export)]))
    with library.connect() as conn:
        conn.execute("""
          CREATE TRIGGER abort_second BEFORE INSERT ON sources
          WHEN (SELECT count(*) FROM sources) > 0
          BEGIN SELECT RAISE(ABORT,'test'); END
        """)
    with pytest.raises(Conflict):
        run(library, export, seal)
    assert not library.list("caso-A") and not list(library.root.iterdir())


def test_concurrent_replay_writes_one_copy(library, export, monkeypatch):
    seal = put(export, article())
    barrier = threading.Barrier(2)
    add = library.add

    def stage(*args, **kwargs):
        item = add(*args, **kwargs)
        barrier.wait(timeout=15)
        return item

    monkeypatch.setattr(library, "add", stage)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: run(library, export, seal), range(2)))
    assert sorted(r["published"] for r in results) == [0, 1]
    assert len(library.list("caso-A")) == 1
