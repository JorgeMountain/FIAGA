"""Actos ficticios en archivos locales. Sin conexión al corpus ni al servicio."""

import json
import sqlite3
from contextlib import closing

import pymupdf
import pytest

from scripts.wave7_institutional import build, digest, project

APPOINTMENT = """UNIVERSIDAD DE ANTIOQUIA
RESOLUCIÓN RECTORAL 00421
25 de febrero de 2025
POR LA CUAL SE COMISIONA Y SE NOMBRA UN DOCENTE PARA DESEMPEÑAR UN
CARGO DE LIBRE NOMBRAMIENTO Y REMOCIÓN
Se omiten los considerandos de la Facultad de Ingeniería.
RESUELVE
ARTÍCULO SEGUNDO: Nombrar a la señora Ana Ejemplo Prueba, identificada con
cédula de ciudadanía 12.345.678, profesora universitaria de tiempo completo, adscrita al
Departamento de Ingeniería de Prueba de la Facultad de Ingeniería, para que desempeñe el cargo
de Decana de la misma Facultad, a partir de la fecha de posesión.
COMUNÍQUESE Y CÚMPLASE
Director de Ejemplo
999123456
"""

LOCATOR = """UNIVERSIDAD DE ANTIOQUIA
RESOLUCIÓN DE DECANATO 43 DE 2025
FACULTAD DE INGENIERÍA
15 de julio de 2025
Por medio de la cual se autoriza comisión de servicio a la docente Ana Ejemplo
RESUELVE
Permitir a la docente su desplazamiento.
"""


def test_public_appointment_retains_title_holder_office_and_exact_locations():
    doc, text = project(APPOINTMENT, 2025, 2026)
    assert doc["scope"] == "appointment"
    assert doc["title"].startswith("Resolución Rectoral 00421 del 2025-02-25")
    assert doc["pages"] == [1]
    assert [(r["part"], r["line_start"], r["line_end"]) for r in doc["ranges"]] == [
        ("header", 2, 3),
        ("subject", 4, 5),
        ("appointment", 8, 11),
    ]
    assert "Ana Ejemplo Prueba, […]," in text
    assert "cargo de Decana de la misma Facultad" in text
    assert "fecha de posesión" in text
    for private in ("Director de Ejemplo", "999123456", "cédula", "12.345.678", "considerandos"):
        assert private not in text


def test_locator_does_not_claim_outcomes_or_include_private_names():
    doc, text = project(LOCATOR, 2024, 2025)
    assert doc["scope"] == "locator"
    assert doc["year"] == 2025
    assert "autoriza comisión de servicio […]" in text
    assert "desplazamiento" not in text and "Ana Ejemplo" not in text


@pytest.mark.parametrize(
    "previous,replacement",
    [
        ("25 de febrero", "30 de febrero"),
        ("de 2025", "de 2022"),
        ("UNIVERSIDAD DE ANTIOQUIA", "UNIVERSIDAD DE EJEMPLO"),
        ("RESUELVE", "CONSIDERA"),
        ("UNIVERSIDAD DE ANTIOQUIA", "UNIVERSIDAD DE ANTIOQUIA\nRESPUESTA A LA PQRS"),
        ("RESOLUCIÓN RECTORAL", "Oficio que menciona la RESOLUCIÓN RECTORAL"),
        ("RESUELVE", "BORRADOR\nRESUELVE"),
    ],
)
def test_ambiguous_invalid_or_out_of_period_is_not_projected(previous, replacement):
    assert project(APPOINTMENT.replace(previous, replacement), 2024, 2026) is None


@pytest.mark.parametrize(
    "previous,replacement",
    [
        ("RESUELVE", "RESUELVE\n" + APPOINTMENT.split("RESUELVE")[1]),
        ("12.345.678", "ID sin verificar"),
        ("Decana", "Coordinadora"),
        ("Decana", "Decana y Jefe"),
        ("de tiempo completo", "de tiempo completo, copiar a Tercero Ejemplo"),
        ("de tiempo completo", "de tiempo completo contacto@prueba.invalid"),
    ],
)
def test_unrecognized_article_never_becomes_appointment(previous, replacement):
    doc, text = project(APPOINTMENT.replace(previous, replacement), 2024, 2025)
    assert doc["scope"] == "locator"
    assert "ARTÍCULO" not in text and "Ejemplo" not in text


def test_rebuild_from_inventory_validates_origin_and_excludes_prior_data(tmp_path):
    archive = tmp_path / "archive"
    audit = tmp_path / "audit.sqlite"
    catalog = tmp_path / "master.sqlite"
    dest = tmp_path / "docs"
    with closing(sqlite3.connect(audit)) as inv, closing(sqlite3.connect(catalog)) as master:
        inv.executescript("""
        CREATE TABLE procedencias(sha256, ruta_original, categoria, sensible,
          estado, aprobado, id, prioridad, extension);
        CREATE TABLE binarios(sha256, ruta_destino, bytes, prioridad, presente,
          coincide_tamano, sensible, extension);
        """)
        master.execute("CREATE TABLE documents(sha256)")
        for i, action in enumerate(
            ["valid", "prior", "modified", "sensitive", "reply", "secondary"]
        ):
            with pymupdf.open() as pdf:
                page = pdf.new_page()
                page.insert_text((30, 30), LOCATOR.replace("43 DE", f"{i + 100} DE"), fontsize=9)
                payload = pdf.tobytes()
            sha = digest(payload)
            path = archive / "sin_prioridad" / sha[:2] / (sha + ".pdf")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload if action != "modified" else b"0" + payload[1:])
            inv.execute(
                "insert into binarios values(?,?,?,4,1,1,0,'pdf')", (sha, str(path), len(payload))
            )
            original = (
                "Respuesta a PQRS/RD 000.pdf" if action == "reply" else f"Decanato/RD {i}.pdf"
            )
            inv.execute(
                "insert into procedencias values(?,?,'normativa',?,'copiado',1,?,4,'pdf')",
                (sha, original, int(action == "sensitive"), i),
            )
            if action == "valid":
                expected = sha
            if action == "prior":
                master.execute("insert into documents values(?)", (sha,))
            if action == "secondary":
                inv.execute(
                    """insert into procedencias values(
                ?,'PQRS/adjunto.pdf','pqrs',0,'duplicado',1,9,4,'pdf')""",
                    (sha,),
                )
        master.commit()
        inv.commit()
    stats = build(audit, catalog, archive, dest, 2024, 2025)
    assert stats == dict(candidates=2, changed=1, locator=1)
    manifest = json.loads(dest.with_suffix(".jsonl").read_text(encoding="utf-8"))
    assert manifest["original_sha256"] == expected
    assert digest((dest / manifest["filename"]).read_bytes()) == manifest["sha256"]
    assert len(list(dest.iterdir())) == 1
    with pytest.raises(FileExistsError):
        build(audit, catalog, archive, dest, 2024, 2025)
