"""Selección, localizadores y rescates de prueba, sin documentos ni modelos reales."""

import hashlib
import io
import json
import sqlite3
import struct
import zipfile
from contextlib import closing

import pymupdf
import pytest

from scripts import wave4_inventory as inventory


def key(n):
    return hashlib.sha256(str(n).encode()).hexdigest()


def demo(db, n, label, *, state="copiado", sensitive=0, ext="pdf", status="sin_catalogar"):
    sha = key(n)
    if state == "copiado":
        db.execute("insert into binarios values(?,?,100,0,4,1,1,1,null,null,?)", (sha, ext, status))
    db.execute(
        "insert into procedencias values(?,?,4,?,100,?,?,1,0,?)",
        (sha, "Z:\\Prueba\\" + label, ext, state, sensitive, "D:/espejo/" + sha + ".pdf"),
    )


@pytest.fixture
def demo_db():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
        create table binarios(sha256 primary key,extension,bytes,sensible,prioridad,presente,
            coincide_tamano,coincide_nombre,sha_releida,doc_id,motivo);
        create table procedencias(sha256,ruta_original,prioridad,extension,bytes,estado,
            sensible,aprobado,marcas,ruta_destino);
        """)
        yield db


def test_every_alias_is_considered_before_ranking(demo_db, tmp_path):
    d = demo_db
    demo(d, 1, "Registro ASCON-25-001.pdf")
    demo(d, 2, "Contrato pedido 4500001111.pdf")
    demo(d, 3, "Acta inicio.pdf")
    demo(d, 3, "Nómina.pdf", state="duplicado", sensitive=1)
    demo(d, 4, "Reglamento.pdf")
    demo(d, 4, "Test.docx", state="duplicado", ext="docx")
    demo(d, 5, "Informe de ejecución.pdf", status="original_indexado")
    demo(d, 6, "Convenio ASCON-25-001.xlsx", ext="xlsx")
    demo(d, 7, "Contrato.pdf")
    demo(d, 8, "Prórroga.docx", ext="docx")
    t = inventory.targets({"project": ["ASCON-25-001"], "sap": ["4500001111"]})
    items = inventory.scan(d, t)
    assert len(items) == 7 and key(5) not in items
    assert items[key(3)].risk == "reserva" and items[key(3)].aliases == 2
    assert items[key(4)].risk == "origen"
    chosen = inventory.select_batch(d, tmp_path, items, 2)
    assert set(chosen) == {key(1), key(2)}
    assert items[key(8)].family == "modificacion"
    links = inventory.build_locators(d, tmp_path, items, chosen)
    assert links == {key(6)}
    result = inventory.split_lots(tmp_path, items, chosen, links)
    assert result["unique"] == 7 and result["routes"] == 9
    assert result["lots"]["02_proyectos"]["n"] == 1
    assert result["lots"]["03_localizadores"]["n"] == 0
    lots = [
        sha for path in (tmp_path / "lots").glob("*.json") for sha in json.loads(path.read_text())
    ]
    assert len(lots) == len(items) and set(lots) == set(items)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Contrato 123 de 2024.pdf", {("contract_no", "123-2024")}),
        ("Minuta CO1.PCCNTR.1234567.docx", {("secop_id", "CO1.PCCNTR.1234567")}),
        ("Proceso CO1.REQ.1234567.pdf", {("process", "CO1.REQ.1234567")}),
        ("Plan EDNOF25-1234.xlsx", {("project", "EDNOF25-1234")}),
        ("Anexo ASCON24-123.pdf", {("ascon", "ASCON-24-123")}),
        ("Documento SAP 2500000001-2025.pdf", {("sap_doc", "2500000001-2025")}),
        ("Pedido 4500001111.pdf", {("order_no", "4500001111")}),
        ("Cedula pedido 4500001111.pdf", None),
        ("4500001111.pdf", set()),
        ("Pedido 4500001111/Anexo.pdf", set()),
        ("CDP 45000011111.pdf", set()),
    ],
)
def test_identifier_requires_explicit_context(name, expected):
    assert inventory.references(name) == expected


def test_locator_excludes_batch_collisions_and_unbounded_keys(demo_db, tmp_path):
    demo(demo_db, 1, "Pedido 4500001111.pdf")
    demo(demo_db, 1, "Pedido 4500002222.pdf", state="duplicado")
    demo(demo_db, 2, "Pedido 4500003333.pdf")
    demo(demo_db, 3, "Pedido 4500004444.pdf")
    for n in range(4, 105):
        demo(demo_db, n, "Pedido 4500005555.pdf")
    items = inventory.scan(demo_db, inventory.targets({}))
    assert inventory.build_locators(demo_db, tmp_path, items, [key(2)]) == {key(3)}
    with closing(sqlite3.connect(tmp_path / "locators.sqlite")) as db:
        assert db.execute("select * from locators").fetchall() == [
            ("order_no", "4500004444", key(3))
        ]


def package():
    stream = io.BytesIO()
    xml = b"""<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
       <w:body><w:p><w:r><w:t>Acuerdo de prueba</w:t></w:r></w:p></w:body>
       </w:document>"""
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", xml)
    return stream.getvalue().split(b"PK\x01\x02")[0]


def test_verify_ooxml_body_without_relying_on_broken_directory():
    doc = package()
    with pytest.raises(zipfile.BadZipFile):
        zipfile.ZipFile(io.BytesIO(doc))
    pages = inventory.recovered_pages(doc)
    assert len(pages) == 1 and pages[0]["page_no"] == 1
    assert pages[0]["method"] == "recovered" and pages[0]["needs_review"]
    assert pages[0]["literal_text"] == "Acuerdo de prueba"
    for invalid in (doc + doc, doc[:-1], doc[:14] + struct.pack("<I", 0) + doc[18:]):
        with pytest.raises(ValueError):
            inventory.recovered_pages(invalid)


def test_native_pdf_page_not_reprocessed():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((48, 48), "Documento con texto nativo suficiente para consulta")
        px = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 8), 0)
        px.clear_with(120)
        doc.new_page().insert_image(pymupdf.Rect(0, 0, 50, 50), pixmap=px)
        check = inventory.plan_pdf(doc.tobytes())
    assert check == dict(total_pages=2, good_pages=1, required_pages=[2], error=False)
