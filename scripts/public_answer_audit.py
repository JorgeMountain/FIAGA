"""Preparar una lectura ciega de respuestas públicas ya generadas, sin invocar al proveedor.

Solo recibe preguntas públicas anonimizadas, criterios de evaluación y resultados del
diagnóstico. Guardar la clave fuera del directorio que se entrega al revisor.
"""

import argparse
import hashlib
import json
import random
import re
from pathlib import Path


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _text(value):
    _require(isinstance(value, str) and value.strip(), "Texto vacío o inválido.")
    return re.sub(r"\d{7,}", "[identificador]", re.sub(r"[\w.+%-]+@[\w.-]+", "[correo]", value))


def _variant(result):
    _require(result.get("status") == "needs_review", "Se requiere un borrador de diagnóstico.")
    answer = result["answer"]
    _require(answer["estado"] in ("parcial", "completa", "abstencion"), "Estado inválido.")
    evidence, aliases = [], set()
    for item in answer["evidencia"]:
        n = item["n"]
        _require(type(n) is int and n >= 1, "Alias inválido.")
        quote = _text(item["cita"])
        sha = hashlib.sha256(item["cita"].encode()).hexdigest()
        locations = [entry for entry in result["locations"]
                     if entry["n"] == n and entry["quote_sha256"] == sha]
        _require(locations, "Cita sin trazabilidad literal.")
        location = locations[0]
        page, start, end = (location[k] for k in ("page", "line_start", "line_end"))
        _require(all(type(x) is int and x > 0 for x in (page, start, end)) and start <= end,
                 "Página o rango inválido.")
        identity = (location["document_id"], location["version"], location["sha256"])
        aliases.add((n, identity))
        evidence.append(dict(n=n, pagina=page, lineas=[start, end], cita=quote))
    _require(len({n for n, _ in aliases}) == len(aliases), "Alias con versiones ambiguas.")
    return dict(texto=_text(answer["respuesta"]), citas=evidence,
                fuentes_distintas=len({identity for _, identity in aliases}))


def blind_pair(question, criteria, before, after, *, reverse):
    """Excluir diagnósticos, nombres de ramas, borradores internos y ventanas no citadas."""
    _require(type(reverse) is bool, "Se requiere un orden definido.")
    options = [_variant(before), _variant(after)]
    if reverse:
        options.reverse()
    references = [[_text(a["quote"]) for a in c["alternatives"]] for c in criteria]
    _require(all(references), "Criterio sin texto de referencia.")
    return dict(pregunta=_text(question), criterios=references, variantes=options)


def _read(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _write(p, obj):
    with p.open("x", encoding="utf-8") as fp:
        json.dump(obj, fp, ensure_ascii=False, indent=2)


def export(bank, before, after, output, key, selected):
    _require(not output.exists() and not key.exists(), "El destino ya existe.")
    _require(not key.resolve().is_relative_to(output.resolve()), "Separe la clave y la muestra.")
    queries = _read(bank / "queries.json")
    criteria = _read(bank / "criteria.json")
    _require(queries.keys() == criteria.keys(), "Cobertura desigual del banco.")
    ids = selected or list(queries)
    _require(ids and len(set(ids)) == len(ids), "Muestra vacía o repetida.")
    cases, orders = {}, {}
    rng = random.SystemRandom()
    for k in ids:
        _require(k in queries and re.fullmatch(r"[A-Z][0-9]{2,5}", k), "Caso desconocido.")
        reverse = rng.choice([False, True])
        file = k + ".json"
        cases[file] = blind_pair(queries[k], criteria[k], _read(before / file),
                                 _read(after / file), reverse=reverse)
        orders[k] = ["after", "before"] if reverse else ["before", "after"]
    output.mkdir(parents=True)
    _write(key, orders)
    for name, case in cases.items():
        _write(output / name, case)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bank", "before", "after", "output", "key"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--ids", nargs="+")
    args = parser.parse_args()
    export(args.bank, args.before, args.after, args.output, args.key, args.ids)


if __name__ == "__main__":
    main()
