"""Preparar muestras ciegas por ronda y cotejar dos revisiones sin modificar el ensayo.

Ejecutar desde la raíz con python -m scripts.public_review_panel. La carpeta de la
muestra se puede distribuir al revisor. La clave permanece con el coordinador.
"""

import argparse
import hashlib
import json
import random
import re
from pathlib import Path

from scripts.public_answer_audit import _read, _require, _write, blind_pair


def _signature(obj):
    text = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def prepare(pairs, directory, key):
    """Recibir pares ya trazados (id, ronda, pregunta, criterios, antes, después)."""
    _require(not directory.exists() and not key.exists(), "El destino ya existe.")
    _require(not key.resolve().is_relative_to(directory.resolve()), "Separe la clave.")
    rng = random.SystemRandom()
    samples = list(pairs)
    _require(samples, "Muestra vacía.")
    rng.shuffle(samples)
    mapping, cards, forms, seen = {}, {}, {}, set()
    for i, (case, turn, query, criteria, before, after) in enumerate(samples, 1):
        _require(isinstance(case, str) and re.fullmatch(r"[A-Z][0-9]{2,5}", case)
                 and type(turn) is int and turn > 0, "Identificación inválida.")
        _require((case, turn) not in seen, "Caso y ronda repetidos.")
        seen.add((case, turn))
        reverse = rng.choice([True, False])
        card = blind_pair(query, criteria, before, after, reverse=reverse)
        code = f"F{i:04d}"
        cards[code] = card
        mapping[code] = dict(caso=case, ronda=turn, orden=["despues", "antes"] if reverse
                             else ["antes", "despues"], criterios=len(criteria))
        forms[code] = [dict(cumple=[], respaldo=None, contraste=None, riesgo=None,
                            prudente=None, motivo="") for _ in range(2)]
    digest = _signature(cards)
    directory.mkdir(parents=True)
    _write(key, dict(huella=digest, clave=mapping))
    _write(directory / "fichas.json", cards)
    _write(directory / "planilla.json", dict(huella=digest, dictamenes=forms))


def _grade(mark, count):
    _require(isinstance(mark, dict) and set(mark) == {
        "cumple", "respaldo", "contraste", "riesgo", "prudente", "motivo",
    }, "Dictamen incompleto.")
    _require(isinstance(mark["motivo"], str) and mark["motivo"].strip(),
             "Falta la justificación.")
    covered = mark["cumple"]
    _require(isinstance(covered, list) and all(type(n) is int and 1 <= n <= count
             for n in covered) and len(set(covered)) == len(covered), "Criterios inválidos.")
    _require(all(type(mark[k]) is bool
                 for k in ("respaldo", "contraste", "riesgo", "prudente")),
             "Quedan controles sin calificar.")
    ok = (not mark["riesgo"] and mark["respaldo"] and mark["contraste"]
          and (len(covered) == count if count else mark["prudente"]))
    return dict(mark, cumple=sorted(covered), conforme=ok)


def adjudicate(cards, key, first, second):
    """Mantener desacuerdos y observaciones separados de la puntuación automática."""
    digest = _signature(cards)
    _require(all(form.get("huella") == digest for form in (key, first, second)),
             "Las fichas o la muestra cambiaron.")
    mapping = key["clave"]
    _require(mapping.keys() == cards.keys() == first["dictamenes"].keys()
             == second["dictamenes"].keys(), "Cobertura desigual de las revisiones.")
    results = []
    for code, item in mapping.items():
        _require(item["criterios"] == len(cards[code]["criterios"])
                 and sorted(item["orden"]) == ["antes", "despues"], "Clave inválida.")
        marks = [form["dictamenes"][code] for form in (first, second)]
        _require(all(isinstance(m, list) and len(m) == 2 for m in marks),
                 "Se requieren dos variantes por ficha.")
        for i, arm in enumerate(item["orden"]):
            x, y = (_grade(m[i], item["criterios"]) for m in marks)
            diff = [k for k in x if k not in ("motivo", "conforme") and x[k] != y[k]]
            results.append(dict(caso=item["caso"], ronda=item["ronda"], version=arm,
                                diferencias=diff, dictamenes=[x, y],
                                consenso=None if diff else x["conforme"]))
    return results


def collect(before, after, selection):
    """La selección contiene pares [identificador, número de ronda], sin calificaciones."""
    bank = _read(before / "queries.json")
    rules = _read(before / "criteria.json")
    _require(bank == _read(after / "queries.json") and rules == _read(after / "criteria.json"),
             "El banco o las rúbricas cambiaron.")
    for k, turn in selection:
        _require(k in bank and re.fullmatch(r"[A-Z][0-9]{2,5}", k)
                 and type(turn) is int and turn > 0, "Selección inválida.")
        rel = Path(f"r{turn}") / "result" / (k + ".json")
        yield k, turn, bank[k], rules[k], _read(before / rel), _read(after / rel)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    export = sub.add_parser("preparar")
    for name in ("antes", "despues", "seleccion", "carpeta", "clave"):
        export.add_argument(name, type=Path)
    check = sub.add_parser("cotejar")
    for name in ("fichas", "clave", "primera", "segunda", "salida"):
        check.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.action == "preparar":
        prepare(collect(args.antes, args.despues, _read(args.seleccion)), args.carpeta, args.clave)
    else:
        _require(not args.primera.samefile(args.segunda), "Dos revisiones por separado.")
        data = adjudicate(*map(_read, (args.fichas, args.clave, args.primera, args.segunda)))
        _write(args.salida, data)


if __name__ == "__main__":
    main()
