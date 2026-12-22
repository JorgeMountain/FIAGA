"""Pruebas unitarias e integración de extracción a corpus_text y tabular_store (Fase 2)."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pymupdf
from docx import Document as DocxDocument
from lxml import etree
from PIL import Image

from pqrs_claro.corpus_connectors import ingest_local_folder, ingest_otrs_tickets
from pqrs_claro.corpus_master import CorpusCatalog, open_corpus_master
from pqrs_claro.corpus_tabular import (
    extract_corpus_tabular,
    open_tabular_store,
    verify_tabular_store,
)
from pqrs_claro.corpus_text import (
    apply_ai_enrichment,
    extract_corpus_text,
    open_corpus_text,
    run_ai_ocr_queue,
    verify_corpus_text,
)


def _make_text_pdf(path: Path, pages_text: list[str]) -> None:
    doc = pymupdf.open()
    for text in pages_text:
        page = doc.new_page()
        page.insert_text((72, 72), text, fontsize=11)
    doc.save(path)
    doc.close()


def _make_scanned_pdf(path: Path) -> None:
    img = Image.new("RGB", (300, 120), color=(255, 255, 255))
    # Simula tinta escaneada real (no una hoja completamente blanca).
    for x in range(20, 260):
        for y in range(40, 56):
            img.putpixel((x, y), (35, 35, 35))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(pymupdf.Rect(50, 50, 250, 150), stream=buf.getvalue())
    doc.save(path)
    doc.close()


def _make_docx_with_table_and_textbox(path: Path) -> None:
    doc = DocxDocument()
    doc.add_paragraph("CLÁUSULA PRIMERA. Objeto del convenio interadministrativo.")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Rubro"
    tbl.cell(0, 1).text = "Monto"
    tbl.cell(1, 0).text = "Consultoría"
    tbl.cell(1, 1).text = "$45.000.000"
    # Inyecta un cuadro de texto w:txbxContent para verificar que no se descarta.
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    txbx = etree.fromstring(
        f'<w:txbxContent xmlns:w="{w_ns}">'
        "<w:p><w:r><w:t>Nota en cuadro de texto: vigencia prorrogada hasta 2026.</w:t></w:r></w:p>"
        "</w:txbxContent>"
    )
    doc.part.element.body.append(txbx)
    doc.save(path)


def _make_minimal_pptx(path: Path) -> None:
    slide1 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        "<p:cSld><p:spTree><p:sp><p:txBody>"
        "<a:p><a:r><a:t>Presentación Comité de Contratación 2026</a:t></a:r></a:p>"
        "<a:p><a:r><a:t>Resumen presupuestal del proyecto ASCON25-734</a:t></a:r></a:p>"
        "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("ppt/slides/slide1.xml", slide1.encode("utf-8"))


def _make_minimal_xlsx(path: Path, banner: str = "UNIVERSIDAD DE ANTIOQUIA - MATRIZ 1") -> None:
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Contratos_2025" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<cellXfs count="2">'
        '<xf numFmtId="0"/>'
        '<xf numFmtId="14"/>'
        "</cellXfs>"
        "</styleSheet>"
    )
    shared_strings_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'count="9" uniqueCount="9">'
        f"<si><t>{banner}</t></si>"
        "<si><t>Pedido</t></si>"
        "<si><t>Contratista</t></si>"
        "<si><t>Valor</t></si>"
        "<si><t>Fecha</t></si>"
        "<si><t>4500134128</t></si>"
        "<si><t>Consorcio Hidrología SAS</t></si>"
        "<si><t>4500134140</t></si>"
        "<si><t>Ingeniería Verde Ltda</t></si>"
        "</sst>"
    )
    sheet1_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>"
        '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
        '<row r="3">'
        '<c r="A3" t="s"><v>1</v></c>'
        '<c r="B3" t="s"><v>2</v></c>'
        '<c r="C3" t="s"><v>3</v></c>'
        '<c r="D3" t="s"><v>4</v></c>'
        "</row>"
        '<row r="4">'
        '<c r="A4" t="s"><v>5</v></c>'
        '<c r="B4" t="s"><v>6</v></c>'
        '<c r="C4"><v>125000000</v></c>'
        '<c r="D4" s="1"><v>45643</v></c>'
        "</row>"
        '<row r="5">'
        '<c r="A5" t="s"><v>7</v></c>'
        '<c r="B5" t="s"><v>8</v></c>'
        '<c r="C5"><v>84500000</v></c>'
        '<c r="D5" s="1"><v>45658</v></c>'
        "</row>"
        "</sheetData>"
        "</worksheet>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml.encode("utf-8"))
        zf.writestr("xl/styles.xml", styles_xml.encode("utf-8"))
        zf.writestr("xl/sharedStrings.xml", shared_strings_xml.encode("utf-8"))
        zf.writestr("xl/worksheets/sheet1.xml", sheet1_xml.encode("utf-8"))


def test_extract_multiformat_text_and_literal_verification(tmp_path: Path):
    src_dir = tmp_path / "fuentes"
    src_dir.mkdir()
    _make_text_pdf(
        src_dir / "Acuerdo_Superior_10_de_1994.pdf",
        [
            "ACUERDO SUPERIOR 10 DE 1994\n"
            "ARTÍCULO 1. Régimen de contratación académica.\n"
            "Este acuerdo regula la contratación en la Facultad de Ingeniería.\n"
            "Dirección IP: 198.51.100.42",
            "ARTÍCULO 2. Vigencia.\nRige a partir de su expedición oficial.",
        ],
    )
    _make_docx_with_table_and_textbox(src_dir / "Minuta_ASCON25-734.docx")
    _make_minimal_pptx(src_dir / "Presentacion_ASCON25-734.pptx")
    (src_dir / "Circular_2025.rtf").write_bytes(
        br"{\rtf1\ansi{\fonttbl{\f0 Arial;}}Resoluci\'f3n de contrataci\'f3n \par A\'f1o 2025.}"
    )
    # Documento PII que jamás debe entrar a corpus_text.sqlite.
    pii_dir = src_dir / "restringido_pii"
    pii_dir.mkdir()
    _make_text_pdf(pii_dir / "Nomina_Confidencial.pdf", ["Salario secreto 99999999"])

    master_db = tmp_path / "corpus_master.sqlite"
    text_db = tmp_path / "corpus_text.sqlite"
    with CorpusCatalog(master_db) as catalog:
        ingest_local_folder(
            catalog,
            src_dir,
            root_id="test_fuentes",
            label="Fuentes prueba",
            collection_id="dependencias-ascon",
        )
        ingest_otrs_tickets(
            catalog,
            [
                {
                    "TicketID": "77",
                    "TicketNumber": "20261219000077",
                    "Title": "Consulta régimen de contratación",
                    "Queue": "Ingeniería",
                    "Article": [
                        {
                            "ArticleID": "1",
                            "SenderType": "customer",
                            "Subject": "Petición contratación",
                            "Body": "Solicito copia del acuerdo sobre contratación académica.",
                        }
                    ],
                }
            ],
        )

    stats = extract_corpus_text(master_db, text_db, workers=1)
    assert stats["ready"] == 5  # PDF, DOCX, PPTX, RTF, OTRS inline (PII excluido)
    assert stats["error"] == 0

    report = verify_corpus_text(master_db, text_db, sample_literal_checks=0)
    assert report["integrity"] == "ok"
    assert report["pii_leaks"] == 0
    assert report["docs_indexed"] == 5
    assert report["literal_blocks_verified"] >= 5

    with open_corpus_text(text_db, readonly=True) as tconn:
        # Búsqueda FTS5 sin tildes encuentra 'contratación' en PDF, RTF y OTRS.
        hits = tconn.execute(
            "SELECT DISTINCT doc_id FROM blocks_fts WHERE blocks_fts MATCH 'contratacion'"
        ).fetchall()
        assert len(hits) >= 3
        # Cuadro de texto DOCX recuperable por FTS5.
        txbx_hits = tconn.execute(
            "SELECT block_id FROM blocks_fts WHERE blocks_fts MATCH 'prorrogada'"
        ).fetchall()
        assert len(txbx_hits) == 1
        # Dirección IP filtrada de blocks_fts (no indexada para búsqueda).
        ip_hits = tconn.execute(
            "SELECT block_id FROM blocks_fts WHERE clean_text LIKE '%198.51.100.42%'"
        ).fetchall()
        assert len(ip_hits) == 0


def test_pdf_scanned_routes_to_needs_ocr_and_ai_ocr_queue(tmp_path: Path):
    src_dir = tmp_path / "escaneados"
    src_dir.mkdir()
    _make_scanned_pdf(src_dir / "Acuerdo_Escaneado_1998.pdf")

    master_db = tmp_path / "corpus_master.sqlite"
    text_db = tmp_path / "corpus_text.sqlite"
    with CorpusCatalog(master_db) as catalog:
        ingest_local_folder(
            catalog,
            src_dir,
            root_id="scan_root",
            label="Normas escaneadas",
            collection_id="normativa-z-p1",
            sensitivity="public_norm",
            lane_hint="normative",
        )

    s1 = extract_corpus_text(master_db, text_db, workers=1)
    assert s1["needs_ocr"] == 1
    assert s1["ready"] == 0

    def fake_vision_ocr(png_bytes: bytes) -> str:
        assert png_bytes.startswith(b"\x89PNG")
        return "ACUERDO SUPERIOR 55 DE 1998\nArtículo 1. Reglamento escaneado transcrito por IA."

    ocr_stats = run_ai_ocr_queue(master_db, text_db, ocr_fn=fake_vision_ocr, limit=5)
    assert ocr_stats["ready"] == 1
    assert ocr_stats["pages_ocr"] == 1

    report = verify_corpus_text(master_db, text_db, sample_literal_checks=0)
    assert report["docs_indexed"] == 1
    assert report["by_text_origin"]["ocr"] == 1

    with open_corpus_text(text_db, readonly=True) as tconn:
        hits = tconn.execute(
            "SELECT doc_id FROM blocks_fts WHERE blocks_fts MATCH 'transcrito'"
        ).fetchall()
        assert len(hits) == 1


def test_ai_enrichment_updates_docs_fts_without_mutating_literal_pages(tmp_path: Path):
    src_dir = tmp_path / "opacos"
    src_dir.mkdir()
    _make_text_pdf(
        src_dir / "A07022.pdf",
        [
            "UNIVERSIDAD DE ANTIOQUIA · FACULTAD DE INGENIERÍA\n"
            "Documento de modificación bilateral No. 3 del contrato 4500134128.\n"
            "Se acuerda ampliar el término de ejecución por noventa días calendario."
        ],
    )
    master_db = tmp_path / "corpus_master.sqlite"
    text_db = tmp_path / "corpus_text.sqlite"
    with CorpusCatalog(master_db) as catalog:
        ingest_local_folder(
            catalog,
            src_dir,
            root_id="opaco_root",
            label="Opacos",
            collection_id="onbase-ingenieria",
        )
    extract_corpus_text(master_db, text_db, workers=1)

    with open_corpus_text(text_db, readonly=True) as tconn:
        before_page = tconn.execute("SELECT literal_text FROM document_pages").fetchone()[0]
    before_sha = hashlib.sha256(before_page.encode("utf-8")).hexdigest()

    def fake_enrich(title: str, excerpt: str) -> dict:
        assert title == "A07022"
        return {
            "doc_type": "otrosi_prorroga",
            "summary": "Otrosí de prórroga de plazo por noventa días para el pedido 4500134128.",
            "keywords": ["prorroga", "otrosi", "plazo"],
        }

    enrich_stats = apply_ai_enrichment(
        master_db, text_db, enrich_fn=fake_enrich, limit=10, only_opaque_names=True
    )
    assert enrich_stats["enriched"] == 1

    with open_corpus_text(text_db, readonly=True) as tconn:
        after_page = tconn.execute("SELECT literal_text FROM document_pages").fetchone()[0]
        assert hashlib.sha256(after_page.encode("utf-8")).hexdigest() == before_sha
        doc_hits = tconn.execute(
            "SELECT doc_id FROM docs_fts WHERE docs_fts MATCH 'prorroga'"
        ).fetchall()
        assert len(doc_hits) == 1


def test_tabular_xlsx_and_csv_extraction_and_fts(tmp_path: Path):
    src_dir = tmp_path / "tablas"
    src_dir.mkdir()
    _make_minimal_xlsx(src_dir / "01_Matriz_1_Ingenieria.xlsx")
    (src_dir / "indicadores_2025.csv").write_text(
        "Proyecto;Estado;Presupuesto\nASCON-25-734;En ejecución;450000000\n",
        encoding="utf-8",
    )
    (src_dir / "historico_viejo.xls").write_bytes(b"\xd0\xcf\x11\xe0legacy-xls-bytes")
    pii_dir = src_dir / "restringido_pii"
    pii_dir.mkdir()
    _make_minimal_xlsx(pii_dir / "Nomina_2025.xlsx", banner="NOMINA CONFIDENCIAL 2025")

    master_db = tmp_path / "corpus_master.sqlite"
    tab_db = tmp_path / "tabular_store.sqlite"
    with CorpusCatalog(master_db) as catalog:
        ingest_local_folder(
            catalog,
            src_dir,
            root_id="tab_root",
            label="Tablas prueba",
            collection_id="matrices-y-controles",
            sensitivity="control_matrix",
        )

    stats = extract_corpus_tabular(master_db, tab_db, workers=1)
    assert stats["ready"] == 2  # xlsx + csv
    assert stats["pending_conversion"] == 1  # xls legado
    assert stats["sheets_written"] == 2
    assert stats["rows_written"] == 3

    report = verify_tabular_store(master_db, tab_db)
    assert report["integrity"] == "ok"
    assert report["pii_leaks"] == 0
    assert report["workbooks_indexed"] == 2
    assert report["rows_indexed"] == 3

    with open_tabular_store(tab_db, readonly=True) as tconn:
        sheet = tconn.execute(
            "SELECT header_row_num, columns_json FROM workbook_sheets WHERE sheet_name = ?",
            ("Contratos_2025",),
        ).fetchone()
        assert sheet["header_row_num"] == 3
        assert json.loads(sheet["columns_json"]) == ["Pedido", "Contratista", "Valor", "Fecha"]

        row4 = tconn.execute(
            "SELECT excel_row_num, row_json FROM sheet_rows WHERE excel_row_num = 4"
        ).fetchone()
        parsed = json.loads(row4["row_json"])
        assert parsed["Pedido"] == "4500134128"
        assert parsed["Fecha"] == "2024-12-17"  # fecha serial Excel decodificada a ISO

        # Búsqueda FTS5 en filas tabulares (sin tildes).
        hits = tconn.execute(
            "SELECT excel_row_num FROM rows_fts WHERE rows_fts MATCH 'hidrologia'"
        ).fetchall()
        assert [h["excel_row_num"] for h in hits] == [4]

    with open_corpus_master(master_db, readonly=True) as mconn:
        xls_status = mconn.execute(
            "SELECT extract_status FROM documents WHERE ext = '.xls'"
        ).fetchone()[0]
        assert xls_status == "pending_conversion"


def test_docx_irregular_vmerge_table_and_ole_misnamed_docx(tmp_path: Path):
    """Verifica extracción XML directa en tablas con vMerge irregular y .doc renombrado a .docx."""
    from pqrs_claro.corpus_text import extract_docx_file

    docx_path = tmp_path / "VE-FO-020_irregular.docx"
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        "<w:p><w:r><w:t>FORMATO VE-FO-020 DISEÑO ACADÉMICO</w:t></w:r></w:p>"
        "<w:tbl>"
        "<w:tr><w:tc><w:p><w:r><w:t>Campo</w:t></w:r></w:p></w:tc></w:tr>"
        "<w:tr>"
        "<w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p><w:r><w:t>BUPPE-2024</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:tcPr><w:vMerge/></w:tcPr>"
        "<w:p><w:r><w:t>Facultad Ingeniería</w:t></w:r></w:p></w:tc>"
        "</w:tr>"
        "</w:tbl>"
        "</w:body></w:document>"
    )
    with zipfile.ZipFile(docx_path, "w") as zf:
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))

    res = extract_docx_file(docx_path, "doc_vmerge", "a" * 64)
    assert res.status == "ready"
    joined = "\n".join(p.literal_text for p in res.pages)
    assert "VE-FO-020" in joined
    assert "Facultad Ingeniería" in joined

    ole_misnamed = tmp_path / "antiguo.docx"
    ole_misnamed.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1legacy-word")
    res_ole = extract_docx_file(ole_misnamed, "doc_ole", "b" * 64)
    assert res_ole.status == "pending_conversion"


def test_extraction_rejects_file_tampered_between_catalog_and_index(tmp_path: Path):
    """Hallazgo #11: TXT y CSV alterados después de catalogarse deben rechazarse por SHA-256."""
    from pqrs_claro.corpus_tabular import extract_tabular_file
    from pqrs_claro.corpus_text import extract_document_file

    txt_path = tmp_path / "valor.txt"
    txt_orig = b"El valor oficial pactado es de 10 pesos."
    txt_sha = hashlib.sha256(txt_orig).hexdigest()
    txt_path.write_bytes(b"El valor alterado es de 900 pesos.")
    txt_out = extract_document_file(
        doc_id="doc_txt_1", sha256=txt_sha, ext=".txt", file_path=txt_path
    )
    assert txt_out.status == "error"
    assert txt_out.error_code == "sha256_mismatch"

    csv_path = tmp_path / "tabla.csv"
    csv_orig = b"item,valor\nA,10\n"
    csv_sha = hashlib.sha256(csv_orig).hexdigest()
    csv_path.write_bytes(b"item,valor\nA,900\n")
    csv_out = extract_tabular_file(
        doc_id="doc_csv_1",
        sha256=csv_sha,
        filename="tabla.csv",
        ext=".csv",
        file_path=csv_path,
    )
    assert csv_out.status == "error"
    assert csv_out.error_code == "sha256_mismatch"
