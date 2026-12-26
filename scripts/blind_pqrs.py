"""Sella una cohorte privada para live_pqrs sin consultar el corpus ni servicios externos."""

from __future__ import annotations

import argparse
import hashlib
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from pqrs_claro.config import ROOT, Settings
from scripts.live_pqrs import _comparable, document, fingerprint, load_plan, read, write
from scripts.wave5_eval import load_sample

Text = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
Sha = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class PrivateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Point(PrivateInput):
    text: Text
    criterion: Text
    support: Text
    flows: list[Literal["excel", "directed", "turn"]]
    reserved_sha: Sha | None = None


class Case(PrivateInput):
    id: Annotated[str, StringConstraints(pattern=r"^C[0-9]{2}$")]
    radicado: Text
    original_sha: Sha
    date: Text
    question: Text
    deidentified: bool
    points: list[Point] = Field(min_length=1)
    exclude: list[Sha] = Field(default_factory=list)


class Packet(PrivateInput):
    history_complete: bool
    previous_radicados: list[Text] = Field(min_length=1)
    cases: list[Case] = Field(min_length=3, max_length=5)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(packet, baseline, previous):
    """Comprueba identidad, originales y textos. La custodia coteja también las paráfrasis."""
    sample, _ = load_sample(baseline)
    if sum(len(s.requests) for s in sample) != 73:
        raise ValueError("Se necesita el banco sellado de 73 consultas.")
    originals = {s.case["sha256"] for s in sample}
    texts = {_comparable(r["description"]) for s in sample for r in s.requests}
    prior_real = set()
    for path in previous:
        for entry in read(path):
            texts.add(_comparable(entry["question"]))
            if entry["kind"] == "real":
                prior_real.add(entry["original_sha"])
    # Los cinco radicados del piloto y el contraste independiente de la Ola 8.
    if not packet.history_complete or len(prior_real) < 6:
        raise ValueError("Falta completar la revisión histórica de las Olas 5 a 8.")
    originals.update(prior_real)
    radicados = {_comparable(v) for v in packet.previous_radicados}
    # Cinco escritos del banco, cinco del piloto y el contraste adicional.
    # Las variantes de un documento pueden tener más de una huella por radicado.
    if "" in radicados or len(radicados) < 11:
        raise ValueError("Faltan radicados históricos.")
    new = {case.original_sha for case in packet.cases}
    reserved = {p.reserved_sha for c in packet.cases for p in c.points if p.reserved_sha}
    if reserved & (new | originals):
        raise ValueError("Una petición no puede ser su propio respaldo.")
    plan = []
    flows = set()
    for case in packet.cases:
        if not case.deidentified:
            raise ValueError("Se requiere revisar y desidentificar el extracto.")
        number = _comparable(case.radicado)
        if not number or number in radicados or case.original_sha in originals:
            raise ValueError("Radicado u original repetido o inválido.")
        radicados.add(number)
        originals.add(case.original_sha)
        keys = set()
        for point in case.points:
            key = _comparable(point.text)
            if key in keys or point.text not in case.question:
                raise ValueError("Cada punto debe ser un fragmento literal de la petición.")
            keys.add(key)
            flows.update(point.flows)
            if "turn" in point.flows and (len(case.points) < 2 or not point.reserved_sha):
                raise ValueError("El turno requiere respaldo reservado y un punto de control.")
        keys.add(_comparable(case.question))
        if "" in keys or keys & texts:
            raise ValueError("Texto repetido o inválido en la muestra.")
        texts.update(keys)
        document(case.question)
        plan.append(
            dict(
                id=case.id,
                kind="real",
                date=case.date,
                question=case.question,
                text_sha=fingerprint(case.question),
                original_sha=case.original_sha,
                criteria="Cotejo independiente con la rúbrica sellada.",
                deidentified=case.deidentified,
                exclude=sorted(set(case.exclude) | new | reserved),
            )
        )
    if flows != {"excel", "directed", "turn"}:
        raise ValueError("La selección debe prever Excel, búsqueda dirigida y turno.")
    return plan


def freeze(packet, baseline, previous, output, revision, *, check=False, series=None):
    private = Packet.model_validate(read(packet))
    plan = prepare(private, baseline, previous)
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        write(path, plan)
        load_plan(path, baseline)
        seal = {
            "revision": revision,
            "packet": _sha(packet),
            "baseline": _sha(baseline),
            "previous": [_sha(p) for p in previous],
            "plan": _sha(path),
        }
    if check or series:
        if seal != read(output / "freeze.json") or _sha(output / "plan.json") != seal["plan"]:
            raise ValueError("Cambió el código, la cohorte, su rúbrica o el historial.")
        if series:
            manifest = read(series / "manifest.json")
            if (
                manifest["plan"] != seal["plan"]
                or manifest["baseline"] != seal["baseline"]
                or manifest.get("compact_assessment") is not False
                or manifest.get("low_preanalysis") is not False
                or any(manifest.get(k, False) is not False for k in (
                    "low_assessment", "adaptive_assessment", "adaptive_preanalysis",
                    "frozen_assessments"
                ))
                or _sha(series / "plan.json") != seal["plan"]
            ):
                raise ValueError("La ejecución no corresponde a la cohorte sellada.")
        return
    output.mkdir(parents=True, exist_ok=False)
    write(output / "plan.json", plan)
    write(output / "freeze.json", seal)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packet", required=True, type=Path)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--previous", required=True, type=Path, nargs="+")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--series", type=Path)
    args = parser.parse_args()
    settings = Settings.load()
    for root in (ROOT, settings.data_dir, settings.resolved_corpus_dir):
        if any(p.resolve().is_relative_to(root.resolve()) for p in (args.output, args.packet)):
            parser.error("Use un paquete y una carpeta privados fuera del proyecto y los datos.")
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        parser.error("Use una revisión limpia y congelada.")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    try:
        freeze(**vars(args), revision=revision)
    except ValidationError as exc:
        parser.error(f"Revise los campos del paquete privado. Hay {exc.error_count()} errores.")
    print("Verificación correcta." if args.check or args.series else "Cohorte sellada.")


if __name__ == "__main__":
    main()
