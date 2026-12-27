"""Comprobación de la selección documental sin red ni redacción externa."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from test_pool_annexes import review as review  # noqa: F401
from test_secop_listing_access import INCLUDED, UNCLASSIFIED
from test_secop_listing_access import inventory as inventory  # noqa: F401

from pqrs_claro.annex_intent import annex_intent
from pqrs_claro.annexes import MAX_BYTES, AnnexPlan, plan_annexes
from pqrs_claro.extraction import PDFExtractor
from pqrs_claro.source_library import SourceLibrary, make_chunks
from pqrs_claro.storage import Conflict


@pytest.mark.parametrize(
    "text",
    [
        "Según la tabla 1, ¿quién firmó el acta?",
        "Confirme si existe una matriz de riesgos.",
        "Explique la relación de los hechos.",
        "No quiero tabla, informe solo el monto.",
        "El contratista aportó un informe comparativo. ¿En qué fecha?",
        "Solicito que informe el valor del contrato 102.",
        "Indique cómo obtener una copia del contrato 102.",
        "Sin adjuntar Excel, indique el valor total.",
    ],
)
def test_mentions_are_not_instructions(text):
    result = annex_intent({"description": text})
    assert not result.formats and not result.original


@pytest.mark.parametrize("text,expected", [
    ("Relacionar los contratos celebrados en el año, con el objeto y valor.", True),
    ("2. Enumerar convenios por municipio.", True),
    ("Listar los instrumentos con sus fechas de inicio.", True),
    ("Sin anexo, relacionar los contratos.", False),
    ("Explicar cómo relacionar los contratos con los pagos.", False),
    ("Relacionar el contrato con su proceso.", False),
])
def test_inventory_request_in_infinitive(text, expected):
    assert annex_intent({"description": text}).inventory is expected


@pytest.mark.parametrize(
    ("text", "original", "formats"),
    [
        ("Adjunte la resolución 42 de 2025.", True, ()),
        ("Entregue el presupuesto desglosado por vigencias.", False, ("budget",)),
        ("Elabore una comparación de los contratos.", False, ("report",)),
        ("Elabore un informe comparativo y un cuadro.", False, ("report", "table")),
        ("Remita copia de la matriz presupuestal.", True, ()),
        ("Remita el listado de contratos junto con el acta de liquidación.", True, ("table",)),
        (
            "Entregue el listado completo en una tabla con estas columnas: número del convenio, "
            "fecha del acta de inicio y estado.",
            False,
            ("table",),
        ),
        ("Remita copia del contrato 21 y elabore una tabla de plazos.", True, ("table",)),
    ],
)
def test_distinguish_originals_and_products(text, original, formats):
    result = annex_intent({"description": text})
    assert result.original is original and result.formats == formats


def _resolution(library, case="a", text="Se asignan $50.000 para viajes."):
    source = library.add(
        "Resolución 42 de 2025.txt",
        ("RESOLUCIÓN 42 DE 2025\n" + text).encode(),
        case_id=case,
        title="Resolución 42 de 2025",
        category="case_evidence",
        origin="Oficina",
    )
    return _chunk(library, case, source["id"])


def _chunk(library, case, sid):
    record = library.get(sid, case)
    return make_chunks(record["source"], record["pages"])[0]


def _row(text, chunk=None):
    return dict(
        id="P1",
        label="33",
        text=text,
        sources=[chunk] if chunk else [],
        paragraphs=[
            dict(
                text="El valor pendiente de ejecución es $50.000.",
                cited_chunk_ids=[chunk["chunk_id"]],
            )
        ]
        if chunk
        else [],
    )


def test_exact_copy_search_in_own_case_and_ambiguity(tmp_path):
    lib = SourceLibrary(tmp_path, PDFExtractor())
    row = _row("Solicito copia de la Resolución 42 de 2025.")
    _resolution(lib, "b")
    assert not plan_annexes(lib, "a", [row]).options
    exact = _resolution(lib)
    plan = plan_annexes(lib, "a", [row, dict(row, id="P2", label="34")])
    assert plan.defaults == [exact["source_id"]]
    assert plan.options[0]["labels"] == ["33", "34"]
    assert plan.options[0]["request_ids"] == ["P1", "P2"]
    assert plan.read(plan.defaults[0]).decode().startswith("RESOLUCIÓN")
    certified = _row("Anexe copia certificada de la Resolución 42 de 2025.", exact)
    blocked = plan_annexes(lib, "a", [certified])
    assert not blocked.defaults and "autenticidad" in blocked.notices[0]["message"]
    _resolution(lib, text="Se asignan $10.000 para comisiones.")
    ambiguous = plan_annexes(lib, "a", [row])
    assert len(ambiguous.options) == 2 and not ambiguous.defaults
    assert "varias" in ambiguous.notices[0]["message"]


def test_budget_report_and_checked_quotes(tmp_path):
    lib = SourceLibrary(tmp_path, PDFExtractor())
    source = _resolution(lib)
    row = _row("Elabore un informe comparativo y un cuadro presupuestal.", source)
    plan = plan_annexes(lib, "a", [row])
    assert {o["kind"] for o in plan.select(plan.defaults)} == {"report", "budget"}
    for key in plan.defaults:
        with ZipFile(BytesIO(plan.read(key))) as doc:
            assert doc.testzip() is None
    for chunk in (
        dict(source, quote="Se gastaron $90.000."),
        dict(source, needs_review=True),
        dict(source, chunk_id="otro"),
        dict(source, sha256="0" * 64),
    ):
        invalid = plan_annexes(lib, "a", [_row(row["text"], chunk)])
        assert not invalid.defaults and invalid.notices
    assert not plan_annexes(lib, "b", [row]).options
    lib.original(source["source_id"], "a").write_bytes(b"cambio")
    for key in plan.defaults:
        with pytest.raises(Conflict):
            plan.read(key)


def test_no_estimate_with_incomplete_evidence(tmp_path):
    lib = SourceLibrary(tmp_path, PDFExtractor())
    source = _resolution(lib, text="El valor se determinará en el próximo período.")
    plan = plan_annexes(lib, "a", [_row("Prepare un desglose presupuestal.", source)])
    assert not plan.defaults and plan.notices


def test_caps_and_invalid_selections():
    plan = AnnexPlan("caso", "office")
    for n in range(21):
        plan.add(
            str(n), "1", "P1", "original", "f.txt", "Título", 1, "0" * 64, lambda: b"x", "", True
        )
    assert len(plan.defaults) == 20 and plan.notices
    for ids in ([str(i) for i in range(21)], ["0", "0"], ["inventado"]):
        with pytest.raises(ValueError):
            plan.select(ids)
    plan.options[0]["size"] = MAX_BYTES
    with pytest.raises(ValueError):
        plan.select(["0", "1"])


def test_secop_attachment_is_derived_from_verified_rows_only(inventory):  # noqa: F811
    client, path, owner, other, companion = inventory
    library = client.app.state.library
    sid = path.split("/")[3]
    source = _chunk(library, owner, sid)
    row = _row("Entregue un listado de contratos en Excel.", source)
    for limited in (
        "Listado de contratos de la Facultad de Artes en Excel.",
        "Listado de contratos interadministrativos suscritos en 2024.",
        f"Informe sobre el contrato {INCLUDED}.",
    ):
        subset = dict(row, request_snapshot={"description": limited})
        excluded = plan_annexes(library, owner, [subset], flow="pool")
        assert excluded.notices and not excluded.options
    plan = plan_annexes(library, owner, [row], flow="pool")
    assert len(plan.options) == 1 and plan.options[0]["kind"] == "secop"
    assert not plan.notices
    [identifier] = plan.defaults
    with ZipFile(BytesIO(plan.read(identifier))) as doc:
        assert "xl/worksheets/sheet4.xml" not in doc.namelist()
        text = " ".join(doc.read(n).decode() for n in doc.namelist() if n.endswith(".xml"))
        assert INCLUDED in text and UNCLASSIFIED not in text and "Revisión IA" not in text
    assert not plan_annexes(library, other, [row]).options
    assert not plan_annexes(
        library, owner, [dict(row, text="Sin anexar Excel, indique el valor total.")]
    ).defaults
    companion.write_bytes(b"{}")
    with pytest.raises(Conflict):
        plan.read(identifier)
    assert not plan_annexes(library, owner, [row]).options


def test_edit_removes_unsupported_file_and_requires_confirmation(review):  # noqa: F811
    client, pool, cid, path = review
    initial = pool.get(cid)
    assert "Ver anexo 1." in initial["draft"]
    revised = pool.review_request(
        cid, "P1", "admin", initial["revision"], "Se precisó el procedimiento.", [], "Aclaración."
    )
    assert "Ver anexo 1." not in revised["draft"] and "Anexos" not in revised["draft"]
    assert client.get(path + "/annexes").json()["needs_confirmation"]
    final = pool.publish(cid, "admin", revised["revision"], [])
    with pytest.raises(Conflict, match="anexo"):
        pool.approve(cid, "admin", final["revision"])
    changed = pool.select_annexes(cid, "admin", final["revision"], [])
    approved = pool.approve(cid, "admin", changed["revision"])
    assert not approved["document_zip_url"]
    assert client.get(path + "/document.zip").status_code == 409


def test_package_revalidates_the_original_after_approval(review):  # noqa: F811
    client, pool, cid, path = review
    sid = pool.annexes(cid)["attachment_options"][0]["source_id"]
    final = pool.publish(cid, "admin", pool.get(cid)["revision"], [])
    approved = pool.approve(cid, "admin", final["revision"])
    assert client.get(path + "/annexes/" + sid).status_code == 404
    pool.library.original(sid, cid).write_bytes(b"manipulado")
    assert client.get(approved["document_zip_url"]).status_code == 409


def test_verified_corpus_row_outside_preview_and_foreign_origin(tmp_path, monkeypatch):
    from types import SimpleNamespace

    library = SourceLibrary(tmp_path, PDFExtractor())
    support = _resolution(library)
    support.update(
        source_id="doc_sheet",
        id="doc_sheet",
        chunk_id="doc_sheet:s1:r904",
        quote="Hoja: Rubros (fila Excel 904)\nViajes $50.000",
        page=1,
        line_start=904,
        line_end=904,
        category="historical_attachment",
        lane="tabular",
        case_id=None,
        origin_case_id=None,
        is_latest=True,
    )
    path = tmp_path / "test.xlsx"
    path.write_bytes(b"archivo del corpus de prueba")

    def selected(ids, case, collections, *, chunk_ids, verify_sha):
        assert ids == ["doc_sheet"] and case == "a" and chunk_ids == {"doc_sheet:s1:r904"}
        return [support], [support]

    library.corpus = SimpleNamespace(resolve_selected=selected)
    monkeypatch.setattr(library, "get", lambda *args: {"source": support, "pages": []})
    monkeypatch.setattr(library, "original", lambda *args: path)
    row = _row("Elabore un cuadro presupuestal.", support)
    plan = plan_annexes(library, "a", [row])
    assert len(plan.defaults) == 1
    with ZipFile(BytesIO(plan.read(plan.defaults[0]))) as book:
        assert "fila 904" in book.read("xl/worksheets/sheet1.xml").decode()
    support["origin_case_id"] = "extranjero"
    assert not plan_annexes(library, "a", [row]).options


def test_explicit_removal_after_admin_import_does_not_reappear(review):  # noqa: F811
    client, pool, cid, path = review
    current = pool.get(cid)
    empty = pool.select_annexes(cid, "admin", current["revision"], [])
    revised = pool.review_request(
        cid,
        "P1",
        "admin",
        empty["revision"],
        current["requests"][0]["answer"],
        ["Corroborar la fecha."],
        "Revisar alcance.",
    )
    listed = client.get(path + "/annexes").json()
    assert any(item["suggested"] for item in listed["attachment_options"])
    assert not listed["attachment_source_ids"] and not listed["needs_confirmation"]
    assert "Ver anexo" not in revised["draft"]


def test_secop_pool_prepares_public_copy_and_refuses_modified_inventory(inventory):  # noqa: F811
    client, path, owner, _, companion = inventory
    pool = client.app.state.pool
    chunk = _chunk(client.app.state.library, owner, path.split("/")[3])
    row = _row("Entregue una tabla de contratos.", chunk)
    row.update(answer=row["paragraphs"][0]["text"], gaps=[], gap="")
    pool.enroll(owner)
    initial = pool.import_admin_review(
        owner, "admin", 1, dict(text=row["answer"], requests=[row], allowed_collection_ids=[])
    )
    assert "SECOP-II-Punto-33.xlsx" in initial["draft"]
    assert "Ver anexo 1." in initial["draft"]
    final = pool.publish(owner, "admin", initial["revision"], [])
    companion.write_bytes(b"{}")
    with pytest.raises(Conflict, match="anexo"):
        pool.approve(owner, "admin", final["revision"])
    assert pool.get(owner)["stage"] == "final_review"
