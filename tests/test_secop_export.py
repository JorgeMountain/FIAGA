"""Comprobaciones locales del anexo XLSX con fichas ficticias de SECOP II."""

from copy import deepcopy
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from pqrs_claro.corpus_tabular import extract_xlsx_file
from pqrs_claro.secop_export import export_listing

NIT = "890980040"
URL = (
    "https://community.secop.gov.co/Public/Tendering/OpportunityDetail/"
    "Index?noticeUID=CO1.NTC.9876543"
)


def _row(index=1, **changes):
    base = dict(
        id_contrato=f"CO1.PCCNTR.998800{index}",
        referencia_del_contrato=f"PRUEBA-{index}",
        proceso_de_compra="CO1.BDOS.9876543",
        nit_entidad="999000111",
        nombre_entidad="Universidad de Prueba",
        tipodocproveedor="NIT",
        documento_proveedor=NIT,
        proveedor_adjudicado="Universidad de Antioquia",
        fecha_de_firma="2025-02-01T00:00:00.000",
        fecha_de_inicio_del_contrato="2025-02-04",
        fecha_de_fin_del_contrato="2025-12-31",
        ultima_actualizacion="2026-03-30",
        duraci_n_del_contrato="11 Mes(es)",
        dias_adicionados="3",
        valor_del_contrato="1234.56",
        valor_pagado="100",
        valor_pendiente_de_ejecucion="75.15",
        tipo_de_contrato="Otro",
        justificacion_modalidad_de="Contrato interadministrativo",
        modalidad_de_contratacion="Directa",
        estado_contrato="Terminado",
        objeto_del_contrato="Investigación & desarrollo <técnico>.",
        urlproceso={"url": URL},
    )
    return {**base, **changes}


def _export(rows, **options):
    listing = {
        "nit": NIT,
        "start": "2025-02-01",
        "end": "2025-12-31",
        "complete": True,
        "count": len(rows),
        "pages": 2,
        "queried_at": "2026-02-01T14:33:00-05:00",
        "scope": "Fecha de firma o ejecución superpuesta",
        **options,
    }
    raw = export_listing(rows, listing)
    with ZipFile(BytesIO(raw)) as book:
        xml = {name: ET.fromstring(book.read(name)) for name in book.namelist()}
    assert xml["[Content_Types].xml"].tag == (
        "{http://schemas.openxmlformats.org/package/2006/content-types}Types"
    )
    assert all(not member.findall(".//{*}f") for member in xml.values())
    return raw, xml


def _rows(xml, sheet):
    return [
        ["".join(c.itertext()) for c in row]
        for row in xml[f"xl/worksheets/sheet{sheet}.xml"].findall(".//{*}row")[3:]
    ]


def test_public_buyers_keep_distinct_acronyms_without_exposing_contact_details():
    _, xml = _export(
        [
            _row(1, nombre_entidad="ABCD"),
            _row(2, nombre_entidad="MNO"),
            _row(3, nombre_entidad="MNO usuario@ejemplo.test"),
            _row(
                4,
                nit_entidad=NIT,
                documento_proveedor="",
                tipodocproveedor="CC",
                proveedor_adjudicado="Persona Demo",
            ),
        ]
    )
    assert [row[3] for row in _rows(xml, 1)] == [
        "ABCD",
        "MNO",
        "Contraparte reservada",
        "Contraparte reservada",
    ]
    assert len(_rows(xml, 2)) == 4


def test_readable_workbook_leaves_original_rows_untouched(tmp_path):
    rows = [_row()]
    source = deepcopy(rows)
    raw, xml = _export(rows)
    assert rows == source
    file = tmp_path / "fichas.xlsx"
    file.write_bytes(raw)
    extracted = extract_xlsx_file(file, "demo", "hash", file.name, ".xlsx")
    assert extracted.status == "ready"
    assert [s.sheet_name for s in extracted.sheets] == [
        "Inventario",
        "Resumen anual",
        "Alcance y brechas",
    ]
    detail = extracted.sheets[0].rows[0][-1]
    assert "2025-02-01" in detail and "1234.56" in detail
    assert rows[0]["objeto_del_contrato"] in detail
    assert _rows(xml, 1)[0][12:17] == ["11 Mes(es)", "3", "1234.56", "100", "75.15"]
    for i in range(1, 4):
        sheet = xml[f"xl/worksheets/sheet{i}.xml"]
        assert sheet.find(".//{*}pane").get("state") == "frozen"
        assert sheet.find(".//{*}autoFilter").get("ref").startswith("A3:")


def test_signed_in_period_prior_overlap_and_unknown_dates_stay_apart():
    rows = [
        _row(),
        _row(
            2,
            fecha_de_firma="2025-12-31",
            valor_del_contrato="1.23",
            valor_pagado=0,
            dias_adicionados=None,
            valor_pendiente_de_ejecucion=None,
        ),
        _row(
            3,
            fecha_de_firma="2024-01-10",
            fecha_de_inicio_del_contrato="2024-01-11",
            fecha_de_fin_del_contrato="2025-02-01",
        ),
        _row(4, fecha_de_firma=None, valor_del_contrato=None, valor_pagado="NaN"),
        _row(5, fecha_de_firma="2024-12-31", fecha_de_fin_del_contrato=None),
        _row(
            6, nit_entidad=NIT, documento_proveedor="", proveedor_adjudicado="Universidad de Prueba"
        ),
    ]
    _, xml = _export(rows)
    groups = _rows(xml, 2)
    assert len(groups) == 5
    assert sum(int(r[4]) for r in groups) == 6
    signed = next(r for r in groups if r[4] == "2")
    assert signed == [
        "Suscrito en el período",
        "2025",
        "UNIVERSIDAD DE PRUEBA",
        "Proveedora",
        "2",
        "1235.79",
        "0",
        "100",
        "0",
        "75.15",
        "1",
        "1",
        "1",
    ]
    assert any(r[3] == "Contratante" and r[4] == "1" for r in groups)
    assert any(r[0].startswith("Firma anterior") and r[1] == "2024" for r in groups)
    unknown = next(r for r in groups if r[1] == "Sin fecha")
    assert unknown[5:9] == ["", "1", "", "1"]
    assert any(r[0] == "Período por verificar" for r in groups)


def test_excludes_unclassified_and_does_not_claim_universal_completeness():
    _, xml = _export(
        [_row()],
        other_rows=[_row(2, valor_pagado="800000")],
        scanned=2,
        provisional=True,
        complete=False,
    )
    assert len(_rows(xml, 1)) == 1 and _rows(xml, 2)[0][4] == "1"
    assert _rows(xml, 2)[0][7] == "100"
    other = _rows(xml, 4)[0]
    assert len(other) == 7 and other[0] == "CO1.PCCNTR.9988002" and "800000" not in str(other)
    assert "Por clasificar" in ET.tostring(xml["xl/workbook.xml"], encoding="unicode")
    notes = str(_rows(xml, 3))
    for phrase in (
        "Paginación parcial",
        "Corte provisional",
        "universo completo",
        "Efectivo girado",
        "Valor ejecutado",
        "Supervisores y firmantes",
        "prórrogas",
    ):
        assert phrase in notes


@pytest.mark.parametrize(
    "bad_url",
    [
        URL.replace("https:", "http:"),
        URL.replace(".gov.co", ".gov.co.ejemplo.invalid"),
        URL.replace("community.", "credencial@community."),
        "https://community.secop.gov.co/otra?ruta=privada",
        "file:///tmp/ficha",
    ],
)
def test_only_clickable_canonical_official_links(bad_url):
    _, xml = _export([_row(urlproceso=bad_url), _row(2, urlproceso=URL + "&dato=privado")])
    links = xml["xl/worksheets/_rels/sheet1.xml.rels"]
    assert [link.get("Target") for link in links] == [URL]
    assert _rows(xml, 1)[0][5] == "Por verificar"


def test_private_fields_contacts_personal_names_and_formula_injection_are_omitted():
    row = _row(
        nit_entidad=NIT,
        tipodocproveedor="CC",
        proveedor_adjudicado="Juan Ciudadano",
        documento_proveedor="99887766",
        nombre_supervisor="Adriana Apellido",
        nombre_representante_legal="Ramón Persona",
        n_mero_de_cuenta="1002003004",
        nombre_del_banco="Banco Demo",
        n_mero_de_documento_supervisor="22221111",
        objeto_del_contrato="Asesoría de Juan Ciudadano y Adriana Apellido. "
        "Contacto demo@ejemplo.invalid. C.C. 52.123.456. Celular 300 000 1234.",
        referencia_del_contrato="\t=CMD(1)\x00",
        tipo_de_contrato="@comando",
        modalidad_de_contratacion="+comando",
        estado_contrato="-comando",
        justificacion_modalidad_de="Prueba. C.C. 172.314.235, celular 3145551111.",
    )
    _, xml = _export([row], other_rows=[row])
    serialized = " ".join(ET.tostring(x, encoding="unicode") for x in xml.values())
    for value in (
        "Juan Ciudadano",
        "Adriana Apellido",
        "Ramón Persona",
        "99887766",
        "1002003004",
        "Banco Demo",
        "22221111",
        "demo@ejemplo.invalid",
        "52.123.456",
        "300 000 1234",
        "172.314.235",
        "3145551111",
    ):
        assert value not in serialized
    assert "Contraparte reservada" in serialized and "Asesoría" in serialized
    assert _rows(xml, 1)[0][6] == "'=CMD(1)"
    assert all(not c.startswith(("=", "+", "-", "@")) for c in _rows(xml, 1)[0])


def test_empty_partial_listing_and_invalid_period():
    _, xml = _export([], count=1)
    assert not _rows(xml, 1) and not _rows(xml, 2)
    assert "Paginación parcial" in str(_rows(xml, 3))
    with pytest.raises(ValueError):
        _export([], end="2025-01-01")


def test_general_listing_does_not_claim_all_contracts_are_interadministrative():
    stamp = "a" * 64
    _, xml = _export(
        [_row(tipo_de_contrato="Obra", justificacion_modalidad_de="Otra")],
        scope="contractual",
        inventory_sha256=stamp,
        scanned=1,
    )
    title = "".join(xml["xl/worksheets/sheet1.xml"].itertext())
    assert "fichas contractuales" in title
    notes = str(_rows(xml, 3))
    assert "interadministrativa" not in notes
    assert stamp in notes and "Paginación completa del filtro" in notes


def _role_row(**changes):
    return _row(
        **{
            "nombre_supervisor": "Nora Supervisión",
            "nombre_representante_legal": "José O’Campo",
            "nombre_ordenador_del_gasto": "María del Río",
            "nombre_ordenador_de_pago": "Persona de Pago",
            "n_mero_de_cuenta": "876500001",
            "n_mero_de_documento_supervisor": "77771111",
            **changes,
        }
    )


@pytest.mark.parametrize("options", [{}, {"public_roles": False}, {"public_roles": "false"}])
def test_requested_names_require_explicit_flag(options):
    row = _role_row(
        nit_entidad=NIT,
        documento_proveedor="99999999",
        tipodocproveedor="CC",
        proveedor_adjudicado="Luz Martínez",
    )
    _, xml = _export([row], **options)
    assert len(_rows(xml, 1)[0]) == 22
    assert _rows(xml, 1)[0][3] == "Contraparte reservada"
    for part in xml.values():
        data = "".join(part.itertext())
        for hidden in ("Nora Supervisión", "José O’Campo", "María del Río", "Luz Martínez"):
            assert hidden not in data


def test_public_roles_distinguish_purchaser_and_representative_and_restrict_columns():
    seller = _role_row(nombre_entidad="ABC", proveedor_adjudicado="Proveedor simulado")
    buyer = _role_row(
        id_contrato="CO1.PCCNTR.9988005",
        nit_entidad=NIT,
        documento_proveedor="99999999",
        tipodocproveedor="CC",
        proveedor_adjudicado="Luz Martínez",
    )
    _, xml = _export([seller, buyer], public_roles=True, other_rows=[buyer])
    sheet = xml["xl/worksheets/sheet1.xml"]
    labels = ["".join(c.itertext()) for c in sheet.findall(".//{*}row")[2]]
    assert len(labels) == 25
    assert "entidad compradora" in labels[-3] and "entidad compradora" in labels[-1]
    assert "parte por verificar" in labels[-2]
    assert sheet.find(".//{*}autoFilter").get("ref") == "A3:Y5"
    inventory = _rows(xml, 1)
    assert inventory[0][3:5] == ["ABC", "Proveedora"]
    assert inventory[1][3:5] == ["Luz Martínez", "Contratante"]
    assert inventory[0][-3:] == ["Nora Supervisión", "José O’Campo", "María del Río"]
    assert {r[2] for r in _rows(xml, 2)} == {"ABC", "Luz Martínez"}
    assert "no acreditan la firma" in str(_rows(xml, 3))
    assert len(_rows(xml, 4)[0]) == 7
    for sheet_id in (2, 3, 4):
        assert "Nora Supervisión" not in str(_rows(xml, sheet_id))
    serialized = " ".join("".join(part.itertext()) for part in xml.values())
    for hidden in ("77771111", "876500001", "99999999", "Persona de Pago", "Proveedor simulado"):
        assert hidden not in serialized


def test_public_roles_reject_contact_info_account_and_formula_like_names():
    row = _role_row(
        nit_entidad=NIT,
        documento_proveedor="",
        tipodocproveedor="CC",
        proveedor_adjudicado="Luz Martínez CC 77771111",
        nombre_supervisor="=HYPERLINK(1)",
        nombre_representante_legal="privado@ejemplo.invalid",
        nombre_ordenador_del_gasto="Cuenta corriente 876500001",
    )
    _, xml = _export([row], public_roles=True)
    record = _rows(xml, 1)[0]
    assert record[-3:] == ["Por verificar"] * 3
    assert record[3] == "Contraparte reservada"
    assert "Supervisor de la entidad compradora" in record[21]
    serialized = " ".join("".join(part.itertext()) for part in xml.values())
    for hidden in ("77771111", "876500001", "HYPERLINK", "privado@ejemplo.invalid"):
        assert hidden not in serialized


def test_public_roles_ignore_placeholder_names_but_keep_real_prefixes():
    row = _role_row(
        nombre_supervisor="  No   proporcionado",
        nombre_representante_legal="SIN INFORMACIÓN",
        nombre_ordenador_del_gasto="Nora Sinisterra",
    )
    _, xml = _export([row], public_roles=True)
    assert _rows(xml, 1)[0][-3:] == ["Por verificar", "Por verificar", "Nora Sinisterra"]


def _classified(index, code, **changes):
    audit = {
        "decision": code,
        "initial": index <= 405,
        "model_reviewed": code != "pending",
        "reason": "Falta minuta" if code == "pending" else "Se cotejó el procedimiento",
        "quote": "" if code == "pending" else "Interventoría técnica",
        "field": "" if code == "pending" else "nombre_del_procedimiento",
        "missing": "Cotejar el acta" if code == "pending" else "",
        **changes,
    }
    return _row(
        index,
        valor_del_contrato="11.25",
        classification=audit,
        nombre_del_procedimiento="Interventoría técnica del tramo norte",
    )


def _classified_meta(**changes):
    return {
        "included": 0,
        "excluded": 0,
        "pending": 0,
        "reviewed": 0,
        "initial_count": 0,
        "added": 0,
        "removed": 0,
        "model": "modelo-prueba",
        "processes": 0,
        **changes,
    }


def test_classification_audit_507_fixtures_is_complete_and_not_summed_twice():
    included = [_classified(i, "include") for i in [*range(1, 403), 406, 407]]
    rest = [
        _classified(i, "exclude" if i < 500 else "pending")
        for i in [403, 404, 405, *range(408, 508)]
    ]
    meta = _classified_meta(
        included=404,
        excluded=95,
        pending=8,
        reviewed=499,
        initial_count=405,
        added=2,
        removed=3,
        processes=499,
    )
    _, xml = _export(
        included[::-1], other_rows=rest[::-1], scanned=507, scope="Bloque C", classification=meta
    )
    workbook = ET.tostring(xml["xl/workbook.xml"], encoding="unicode")
    assert "Revisión IA" in workbook and "Por clasificar" not in workbook
    assert len(_rows(xml, 1)) == 404
    summary = _rows(xml, 2)
    assert len(summary) == 1 and summary[0][4:6] == ["404", "4545.00"]
    notes = str(_rows(xml, 3))
    for text in (
        "405 con marca explícita",
        "404 incluidas",
        "95 excluidas",
        "8 pendientes",
        "499 procedimientos",
        "modelo-prueba",
        "Bloque C",
        "interventoría",
        "aporte",
    ):
        assert text in notes
    review = _rows(xml, 4)
    assert len(review) == 507
    assert [r[0] for r in review] == sorted(r["id_contrato"] for r in included + rest)
    assert sum(r[6] == "Sí" for r in review) == 405
    assert sum(r[7] == "Sí" for r in review) == 499
    assert sum(r[1] == "Incluida" for r in review) == 404
    assert sum(r[1] == "Excluida" for r in review) == 95
    assert sum(r[1] == "Pendiente" for r in review) == 8
    assert review[0][3:5] == ["Interventoría técnica", "nombre_del_procedimiento"]
    assert review[0][8:12] == [
        "Abrir proceso",
        "UNIVERSIDAD DE PRUEBA",
        "PRUEBA-1",
        "Interventoría técnica del tramo norte",
    ]
    assert review[0][15] == "11.25"
    assert all(r[5] == "Cotejar el acta" for r in review if r[1] == "Pendiente")
    assert len(xml["xl/worksheets/_rels/sheet4.xml.rels"]) == 507
    assert xml["xl/worksheets/sheet4.xml"].find(".//{*}autoFilter").get("ref") == "A3:S510"


def test_empty_included_list_still_explains_decisions_without_leaking_private_quotes():
    rest = [
        _classified(1, "exclude", field="acta_local", quote="Fragmento de archivo privado"),
        _classified(2, "pending", field="objeto_del_contrato", quote="Cita que no consta"),
        _classified(3, "pending", field="nombre_supervisor", quote="Identidad excluida"),
        _classified(4, "pending", reason="\t=CMD(1)", missing="Avisar a privado@ejemplo.invalid"),
    ]
    rest[2]["nombre_supervisor"] = "Identidad excluida"
    stats = _classified_meta(excluded=1, pending=3, reviewed=1, initial_count=4, removed=4)
    _, xml = _export(
        [], other_rows=rest, classification=stats, scope="interadministrativa", scanned=4
    )
    assert not _rows(xml, 1) and not _rows(xml, 2)
    assert "Interadministrativos" in str(_rows(xml, 3)) and "Bloque C" not in str(_rows(xml, 3))
    audit = _rows(xml, 4)
    assert len(audit) == 4 and audit[0][3:5] == ["", ""]
    assert audit[1][3:5] == ["Por verificar", "objeto_del_contrato"]
    assert audit[3][2] == "'=CMD(1)"
    text = " ".join("".join(part.itertext()) for part in xml.values())
    for secret in (
        "Fragmento de archivo privado",
        "Cita que no consta",
        "Identidad excluida",
        "privado@ejemplo.invalid",
    ):
        assert secret not in text
    assert "Sin incluidas. Consultar Revisión IA" in text


def test_classification_rejects_duplicates_and_misplaced_decisions():
    included = _classified(1, "include")
    excluded = _classified(1, "exclude")
    stats = _classified_meta(included=1, excluded=1, reviewed=2)
    with pytest.raises(ValueError, match="ID único"):
        _export([included], other_rows=[excluded], classification=stats)
    with pytest.raises(ValueError, match="grupo de revisión"):
        _export([excluded], classification=stats)


def test_audit_preserves_reference_year_and_safe_prefix_only():
    from pqrs_claro.secop_export import _public_citation

    for ref in (".CONV-001-2024", "CONV-017-2025"):
        row = _row(referencia_del_contrato=ref)
        decision = {"field": "referencia_del_contrato", "quote": ref}
        assert _public_citation(row, decision)[0] == ref
    row = _row(nombre_del_procedimiento="Contrato interadministrativo UDEA PDD2024-2027")
    decision = {"field": "nombre_del_procedimiento", "quote": row["nombre_del_procedimiento"]}
    assert _public_citation(row, decision)[0].startswith("Contrato interadministrativo")
    row = _row(referencia_del_contrato="Contacto 3001234567")
    assert (
        "3001234567"
        not in _public_citation(
            row, {"field": "referencia_del_contrato", "quote": row["referencia_del_contrato"]}
        )[0]
    )
