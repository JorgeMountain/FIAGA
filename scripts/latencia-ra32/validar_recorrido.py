"""Revisar la copia ya ejecutada sin proveedor, sin abrir expedientes de trabajo."""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from pqrs_claro.performance_metrics import read_metrics

RAIZ = Path(__file__).resolve().parent / "local" / "qa-alcance-32"


def leer(nombre, tabla, caso):
    ruta = (RAIZ / (nombre + ".sqlite")).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(ruta, uri=True)) as db:
        columna = {
            "cases": "id", "source_run_progress": "json_extract(body,'$.case_id')",
            "draft_runs": "case_id", "review_requests": "case_id",
        }[tabla]
        filas = db.execute(f"SELECT body FROM {tabla} WHERE {columna}=?", (caso,))
        return [json.loads(r[0]) for r in filas]


def intervalo(eventos, operacion):
    tareas = [e for e in eventos if e["operation"] == operacion]
    fin = [datetime.fromisoformat(e["at"]).timestamp() for e in tareas]
    inicio = [t - e["seconds"] for t, e in zip(fin, tareas, strict=True)]
    return round(max(fin) - min(inicio), 3)


def verificar_lineas(fuentes):
    """Convertir el intervalo local del fragmento a líneas del texto de la página."""
    ruta = (RAIZ / "biblioteca.sqlite").as_uri() + "?mode=ro"
    paginas = {}
    total = 0
    with closing(sqlite3.connect(ruta, uri=True)) as db:
        for r in fuentes["results"]:
            ubicaciones = set()
            for loc in r["citation_locations"]:
                if loc["kind"] != "coverage":
                    continue
                i, j = loc["aspect_index"], loc["citation_index"]
                cita = r["sufficiency"]["coverage"][i]["citations"][j]
                assert cita["chunk_id"] == loc["chunk_id"] and (i, j) not in ubicaciones
                ubicaciones.add((i, j))
                sid = loc["source_id"]
                if sid not in paginas:
                    valor, = db.execute("SELECT pages FROM sources WHERE id=?", (sid,)).fetchone()
                    paginas[sid] = {p["number"]: p["text"].splitlines() for p in json.loads(valor)}
                inicio = loc["chunk_line_start"] + loc["passage_line_start"] - 2
                fin = loc["chunk_line_start"] + loc["passage_line_end"] - 1
                lineas = paginas[sid][loc["page"]]
                assert 0 <= inicio < fin <= min(loc["chunk_line_end"], len(lineas))
                assert "\n".join(lineas[inicio:fin]).strip() == cita["quote"].strip()
                total += 1
    return total


def validar():
    caso = (RAIZ / "solicitado.lock").read_text(encoding="utf-8").strip()
    escrito, = leer("expedientes", "cases", caso)
    with (RAIZ / "escrito.pdf").open("rb") as pdf:
        assert hashlib.file_digest(pdf, "sha256").hexdigest() == escrito["sha256"]
    fuentes, = leer("biblioteca", "source_run_progress", caso)
    borradores, = leer("borradores", "draft_runs", caso)
    revisiones = {r["request_id"]: r for r in leer("revisiones", "review_requests", caso)}
    preguntas = {p["id"] for p in escrito["identification"]["requests"]}
    assert fuentes["status"] == borradores["status"] == "ready"
    assert fuentes["analysis_version"] == 32
    assert fuentes["reader_policy"]["reader_version"] == 16
    assert preguntas == revisiones.keys() == {r["request_id"] for r in fuentes["results"]}
    assert len(preguntas) == len(fuentes["results"]) == len(borradores["results"])
    citas, pasajes = 0, set()
    for r in fuentes["results"]:
        ficha = revisiones[r["request_id"]]
        assert ficha["status"] == "editing" and ficha["paragraphs"]
        assert not any(ficha[k] for k in ("stale", "approval", "error", "pending"))
        assert r["sufficiency"]["coverage_complete"] and not r["missing"]
        respaldo = {p["chunk_id"]: p for p in r["supports"]}
        for p in ficha["paragraphs"]:
            assert p["text"].strip() and p["cited_chunk_ids"]
            assert set(p["cited_chunk_ids"]) <= respaldo.keys()
        for punto in r["sufficiency"]["coverage"]:
            assert punto["citations"]
            for c in punto["citations"]:
                assert c["quote"].strip() and c["quote"] in respaldo[c["chunk_id"]]["quote"]
                pasajes.add(c["chunk_id"])
                citas += 1
    assert verificar_lineas(fuentes) == citas
    datos = read_metrics(RAIZ, caso)
    eventos = datos["events"]
    proveedor = [e for e in eventos if e["kind"] == "provider"]
    assert all(e["status"] == "completed" for e in proveedor)
    return {
        "preguntas": len(preguntas),
        "citas": citas,
        "pasajes": len(pasajes),
        "fuentes": fuentes["source_count"],
        "vectores": fuentes["retrieval_progress"]["prepared"],
        "llamadas": len(proveedor),
        "reintentos_observados": datos["observed_http_retries"],
        "entrada": datos["recorded_input_tokens"],
        "entrada_cache": sum(e.get("cached_input_tokens") or 0 for e in proveedor),
        "salida": datos["recorded_output_tokens"],
        "intervalos_s": {
            op: intervalo(eventos, op) for op in (
                "library.ra_prepare", "library.semantic_prepare", "library.retrieve",
                "sources.assess", "sources", "draft",
            )
        },
    }


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Se requieren las comprobaciones de Python activas")
    print(json.dumps(validar(), ensure_ascii=False, indent=2))
