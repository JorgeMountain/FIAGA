"""Descompone la copia qa-alcance-32 sin importar FIAGA ni leer textos de los casos."""

import itertools
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from heapq import heapreplace
from pathlib import Path

BASE = Path(__file__).resolve().parent / "local" / "qa-alcance-32"
# Sondeo externo de VALIDACION_RA32.md, desde analizar hasta revisión disponible.
TOTAL = 149.36
ETAPAS = ("identification", "sources", "draft")
TAREAS = ("sources.request", "draft.request")
LLAMADAS = (
    "identification",
    "sources.assess",
    "draft.planselection",
    "draft.draftselection",
    "draft.checks",
    "draft.citationrepair",
)


def exigir(valor):
    if not valor:
        raise ValueError("La copia o sus métricas ya no corresponden al ensayo de referencia")


def consultar(ruta, sql, args=()):
    exigir(ruta.is_relative_to(BASE) and ruta.resolve() == ruta and ruta.is_file())
    wal = ruta.with_name(ruta.name + "-wal")
    exigir(not wal.exists() or wal.stat().st_size == 0)
    with closing(sqlite3.connect(ruta.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        return [x for (x,) in db.execute(sql, args)]


def cargar():
    archivo = BASE / "solicitado.lock"
    exigir(archivo.resolve() == archivo)
    caso = archivo.read_text(encoding="utf8").strip()
    exigir(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", caso))
    ids = consultar(
        BASE / "expedientes.sqlite",
        """SELECT json_extract(p.value,'$.id') FROM cases c,
        json_each(c.body,'$.identification.requests') p WHERE c.id=? ORDER BY p.key""",
        (caso,),
    )
    exigir(len(ids) == len(set(ids)) == 10)
    filas = consultar(
        BASE / "files" / caso / "performance.sqlite", "SELECT body FROM events ORDER BY id"
    )
    eventos = []
    for fila in filas:
        e = json.loads(fila)
        fin = datetime.fromisoformat(e["at"]).timestamp()
        inicio = fin - e["seconds"]
        exigir(e["stage"] in ETAPAS and e["kind"] in {"provider", "local"} and inicio <= fin)
        if e["kind"] == "provider":
            exigir(e["status"] == "completed" and e["operation"] in LLAMADAS)
        eventos.append((inicio, fin, e))
    return ids, sorted(eventos, key=lambda v: v[0])


def union(filas):
    intervalos = []
    for a, b, *_ in sorted(filas, key=lambda v: v[0]):
        if intervalos and a <= intervalos[-1][1]:
            intervalos[-1][1] = max(b, intervalos[-1][1])
        else:
            intervalos.append([a, b])
    return intervalos


def segundos(filas):
    return sum(b - a for a, b in union(filas))


def pico(filas):
    ocupados = maximo = 0
    for _, cambio in sorted((t, x) for a, b, _ in filas for t, x in ((a, 1), (b, -1))):
        ocupados += cambio
        maximo = max(maximo, ocupados)
    return maximo


def consumo(filas):
    return {
        "llamadas": len(filas),
        "union_s": round(segundos(filas), 3),
        "ventana_s": round(max(b for _, b, _ in filas) - min(a for a, _, _ in filas), 3),
        "concurrencia_maxima": pico(filas),
        **{
            k: sum(e[k] for _, _, e in filas)
            for k in ("input_tokens", "cached_input_tokens", "output_tokens", "http_retries")
        },
    }


def cola(tiempos, plazas):
    libres = [0.0] * plazas
    for t in tiempos:
        heapreplace(libres, libres[0] + t)
    return max(libres)


def etapas_solapadas(fuentes, borradores):
    """Solo se libera un punto al cerrar sus propias fuentes. Primero se encolan las diez."""
    libres = [0.0] * 5
    disponibles = []
    for i, tiempo in enumerate(fuentes):
        fin = libres[0] + tiempo
        disponibles.append((fin, i))
        heapreplace(libres, fin)
    serie = max(libres) + cola(borradores, 5)
    resultado = {"etapas_sucesivas_s": round(serie, 3)}
    for nombre, puestos in (("cinco_compartidos", libres.copy()), ("cinco_por_etapa", [0.0] * 5)):
        for inicio, i in sorted(disponibles):
            heapreplace(puestos, max(inicio, puestos[0]) + borradores[i])
        resultado[nombre] = {
            "duracion_s": round(max(puestos), 3),
            "diferencia_s": round(serie - max(puestos), 3),
        }
    return resultado


def simulacion(lista):
    # Las etapas son consecutivas. Dentro de cada una se ocupa una plaza con
    # toda la tarea, incluidas esperas internas, reparación y comprobaciones.
    duracion = {n: [cola(ts, n) for ts in lista] for n in range(1, len(lista[0]) + 1)}
    base = duracion[5]
    return [
        {
            "plazas_por_etapa": n,
            "ocupacion_modelada_s": [round(x, 3) for x in v],
            "ahorro_fuentes_s": round(base[0] - v[0], 3),
            "ahorro_borrador_s": round(base[1] - v[1], 3),
            "total_teorico_s": round(TOTAL + sum(v) - sum(base), 3),
        }
        for n, v in duracion.items()
    ]


def analizar():
    ids, eventos = cargar()
    llamadas = [r for r in eventos if r[2]["kind"] == "provider"]
    exigir(len(llamadas) == 43)
    operaciones = defaultdict(list)
    for r in eventos:
        if r[2]["kind"] == "local":
            operaciones[r[2]["operation"]].append(r)
    etapas = [operaciones[k][0] for k in ETAPAS]
    exigir(all(len(operaciones[k]) == 1 for k in ETAPAS))
    exigir(all(b <= c for (_, b, _), (c, _, _) in itertools.pairwise(etapas)))
    ventanas = {}
    for nombre, (inicio, fin, _) in zip(ETAPAS, etapas, strict=True):
        llamadas_etapa = [r for r in llamadas if r[2]["stage"] == nombre]
        exigir(all(inicio <= a <= b <= fin for a, b, _ in llamadas_etapa))
        ventanas[nombre] = {
            "duracion_s": round(fin - inicio, 3),
            "sin_proveedor_s": round(fin - inicio - segundos(llamadas_etapa), 3),
            "proveedor": consumo(llamadas_etapa),
        }
    medir = segundos(etapas)
    exterior = TOTAL - medir
    tramo = etapas[-1][1] - etapas[0][0]
    exigir(tramo <= TOTAL)
    bloques = {
        "proveedor_activo_s": round(segundos(llamadas), 3),
        "etapas_sin_proveedor_s": round(medir - segundos(llamadas), 3),
        "fuera_de_etapas_s": round(exterior, 3),
    }
    grupos = {op: consumo([r for r in llamadas if r[2]["operation"] == op]) for op in LLAMADAS}
    tareas = {}
    for nombre in TAREAS:
        filas = operaciones[nombre]
        exigir(len(filas) == len(ids) and pico(filas) == 5)
        duraciones = {e["request_id"]: fin - inicio for inicio, fin, e in filas}
        exigir(set(duraciones) == set(ids))
        tareas[nombre] = [duraciones[k] for k in ids]
    por_pregunta = {}
    for i, key in enumerate(ids):
        filas = [r for r in llamadas if r[2]["request_id"] == key]
        por_pregunta[f"P{i + 1}"] = {
            "fuentes_s": round(tareas[TAREAS[0]][i], 3),
            "borrador_s": round(tareas[TAREAS[1]][i], 3),
            "ia_s": round(segundos(filas), 3),
            "comprobaciones": sum(e["operation"] == "draft.checks" for _, _, e in filas),
            "reparaciones": sum(e["operation"] == "draft.citationrepair" for _, _, e in filas),
        }
    solo_ia = [
        [sum(e["seconds"] for _, _, e in llamadas
             if e["request_id"] == key and e["stage"] == etapa) for key in ids]
        for etapa in ("sources", "draft")
    ]
    return {
        "tiempo_externo_s": TOTAL,
        "particion_sin_solapamiento": bloques,
        "detalle_tiempo_fuera_s": {
            "identificacion_a_fuentes": round(etapas[1][0] - etapas[0][1], 3),
            "fuentes_a_borrador": round(etapas[2][0] - etapas[1][1], 3),
            "extremos_sin_atribuir": round(TOTAL - tramo, 3),
        },
        "etapas": ventanas,
        "operaciones_locales_con_posible_solapamiento_s": {
            op: round(segundos(operaciones[op]), 3)
            for op in (
                "library.ra_prepare",
                "library.semantic_prepare",
                "library.ra_context",
                "library.retrieve",
                *TAREAS,
            )
        },
        "proveedor": consumo(llamadas),
        "grupos_con_posible_solapamiento": grupos,
        "por_pregunta": por_pregunta,
        "supuestos": [
            "Inicio según fin de telemetría menos duración. Sondeo externo cada 0,45 s.",
            "Solo la partición global es aditiva. Sin proveedor activo puede haber E/S y esperas.",
            "Sin tarifas en la copia. La entrada incluye los tokens en caché.",
            "Simulación FIFO P1 a P10, una plaza por pregunta. Misma concurrencia en ambas etapas.",
            "Duraciones y dependencias fijas. Sin modelar cuotas, saturación ni reintentos.",
            "Se simulan fuentes y luego borradores. Al total observado se aplica solo "
            "la diferencia frente a cinco plazas.",
            "La alternativa solapada inicia borradores en orden de cierre de cada lectura. "
            "Solo simula los dos conjuntos de tareas, sin la sincronización del expediente.",
        ],
        "simulacion": simulacion([tareas[k] for k in TAREAS]),
        "solapamiento": {
            "tareas_con_trabajo_local": etapas_solapadas(*(tareas[k] for k in TAREAS)),
            "solo_esperas_ia": etapas_solapadas(*solo_ia),
        },
    }


if __name__ == "__main__":
    print(json.dumps(analizar(), ensure_ascii=False, indent=2))
