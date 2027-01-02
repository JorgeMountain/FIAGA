"""Verificar una reserva externa de normativa pública sin leer respuestas ni abrir el índice.

La firma esperada se proporciona desde el registro previo al ensayo. El manifiesto
local por sí solo no protege frente al reemplazo conjunto de preguntas y referencias.
Se comprueban coincidencias textuales normalizadas e identidades de fuente. La novedad
semántica y la fidelidad de cada cita al documento requieren comprobaciones aparte.
"""

import argparse
import hashlib
import json
import re
import unicodedata
from pathlib import Path

FILES = ("queries.json", "criteria.json", "groups.json")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Clave JSON repetida.")
    return result


def parse(data):
    obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_object)
    require(isinstance(obj, dict), "Se esperaba un objeto JSON.")
    return obj


def signature(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def load_bank(directory):
    files = {name: (directory / name).read_bytes() for name in FILES}
    queries, criteria, groups = map(parse, files.values())
    require(queries.keys() == criteria.keys() == groups.keys(), "Cobertura de IDs inconsistente.")
    bank = {k: [q, criteria[k], groups[k]] for k, q in queries.items()}
    return bank, {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}


def normalized(text):
    require(isinstance(text, str), "Texto inválido.")
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if c.isalnum())


def sources(key, criteria, group, *, historical):
    require(type(group) is int and group in range(4), "Grupo inválido.")
    require(isinstance(criteria, list), "Lista de criterios inválida.")
    if key.startswith("D"):
        require(group == 3 and not criteria, "Control negativo con evidencia o grupo incorrecto.")
        return set()
    require(group != 3 and criteria, "Pregunta documental sin referencias o grupo incorrecto.")
    ids, references, options = set(), set(), []
    for item in criteria:
        require(isinstance(item, dict), "Criterio inválido.")
        identifier = item.get("id")
        require(
            isinstance(identifier, str) and identifier.strip() and identifier not in ids,
            "Criterio vacío o repetido.",
        )
        ids.add(identifier)
        alternatives = item.get("alternatives")
        require(isinstance(alternatives, list) and alternatives, "Criterio sin alternativas.")
        group_sources = set()
        if historical:
            # Una misma cita histórica puede justificar dos criterios diferentes.
            references.clear()
        for alt in alternatives:
            require(isinstance(alt, dict), "Referencia inválida.")
            uid, page = alt.get("source_id"), alt.get("page")
            require(isinstance(uid, str) and uid.strip() == uid and uid, "Fuente inválida.")
            require(type(page) is int and page > 0, "Página inválida.")
            quote = normalized(alt.get("quote"))
            require(quote, "Cita vacía.")
            uid = uid.casefold()
            ref = uid, page, quote
            require(ref not in references, "Referencia repetida.")
            references.add(ref)
            group_sources.add(uid)
        options.append(group_sources)
    if key.startswith("B"):
        # Si una misma fuente satisface todos los criterios, no se exige ningún cruce.
        require(not set.intersection(*options), "Cruce resoluble con una sola fuente.")
    return set.union(*options)


def check_holdout(previous: Path, candidate: Path, expected_signature: str):
    original, _ = load_bank(previous)
    bank, hashes = load_bank(candidate)
    require(original and len(bank) > len(original), "Debe haber historial y reserva.")
    require(list(bank)[: len(original)] == list(original), "Se alteraron los IDs históricos.")
    require(
        signature({k: bank[k] for k in original}) == signature(original),
        "Se alteró el contenido histórico.",
    )
    reserve = {k: v for k, v in bank.items() if k not in original}
    seen, known, fresh = set(), set(), set()
    numbers = {letter: set() for letter in "ABCD"}
    for key, (text, criteria, group) in bank.items():
        require(re.fullmatch(r"[ABCD][0-9]{2,}", key), "ID de pregunta inválido.")
        index = int(key[1:])
        require(key == f"{key[0]}{index:02d}", "ID no canónico.")
        numbers[key[0]].add(index)
        query = normalized(text)
        require(query and query not in seen, "Consulta vacía o repetida.")
        seen.add(query)
        refs = sources(key, criteria, group, historical=key in original)
        if key in original:
            known.update(refs)
        else:
            require(not refs & known, "Fuente compartida con el historial.")
            require(not refs & fresh, "Fuente repetida entre preguntas de reserva.")
            fresh.update(refs)
    for indices in numbers.values():
        require(indices == set(range(1, len(indices) + 1)), "Serie de IDs incompleta.")
    seal = parse((candidate / "holdout_manifest.json").read_bytes())
    digest = signature(bank)
    require(digest == expected_signature, "La huella externa no coincide.")
    summary = {
        "signature": digest,
        "signature_holdout": signature(reserve),
        "historical_count": len(original),
        "holdout_criteria": sum(len(c) for _, c, _ in reserve.values()),
        "new_sources": len(fresh),
        "historical_sources_overlap": 0,
    }
    require(
        all(type(seal.get(k)) is type(v) and seal[k] == v for k, v in summary.items()),
        "Manifiesto inconsistente.",
    )
    checksum = seal.get("sha256")
    require(
        isinstance(checksum, dict) and all(checksum.get(k) == v for k, v in hashes.items()),
        "La huella de un archivo no coincide.",
    )
    return {**summary, "holdout_count": len(reserve)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--expected-signature", required=True)
    args = parser.parse_args()
    try:
        summary = check_holdout(args.previous, args.candidate, args.expected_signature)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
