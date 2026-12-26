"""Casos artificiales y archivos temporales. Sin consultas externas."""

import json
from pathlib import Path

import pytest

from scripts.blind_pqrs import Packet, freeze, prepare
from scripts.check_retrieval_benchmark import digest
from scripts.live_pqrs import fingerprint, load_plan, read, write
from scripts.wave5_eval_sample import SCHEMA

TEMPLATE = Path(__file__).parents[1] / "docs/evaluaciones/muestra-ciega.json"


@pytest.fixture
def inputs(tmp_path):
    packet = read(TEMPLATE)
    packet["history_complete"] = True
    packet["previous_radicados"] = [f"hist-{i}" for i in range(11)]
    for i, case in enumerate(packet["cases"]):
        case.update(
            radicado=f"privado-{i}",
            original_sha=fingerprint(str(i)),
            date="2026-12-01",
            deidentified=True,
        )
        for j, point in enumerate(case["points"]):
            point.update(text=f"Solicitud {i} numeral {j}", criterion="criterio", support="fuente")
            if "turn" in point["flows"]:
                point["reserved_sha"] = fingerprint("reserva")
        case["question"] = "\n".join(p["text"] for p in case["points"])
    previous = tmp_path / "anterior.json"
    write(
        previous,
        [
            dict(kind="real", question=f"Texto anterior {i}", original_sha=fingerprint(f"prev{i}"))
            for i in range(6)
        ],
    )
    sample = [
        dict(
            group="piloto",
            case={"id": "A", "sha256": fingerprint("archivo")},
            scope=[],
            reference={"cutoff": "2026-01-01"},
            requests=[
                dict(
                    id=f"P{i}",
                    case_id="A",
                    description=f"Consulta antigua {i}",
                    allowed_collection_ids=[],
                    reference_date="2026-01-01",
                )
                for i in range(73)
            ],
        )
    ]
    baseline = tmp_path / "muestra.json"
    write(baseline, dict(schema=SCHEMA, samples=sample, seal=digest(sample)))
    return packet, baseline, [previous]


def test_frozen_plan_keeps_key_separate_and_checks_series(inputs, tmp_path):
    packet, baseline, previous = inputs
    private = tmp_path / "privado.json"
    write(private, packet)
    out = tmp_path / "sello"
    args = private, baseline, previous, out, "revision"
    freeze(*args)
    plan = load_plan(out / "plan.json", baseline)
    assert len(plan) == 3
    assert packet["cases"][2]["question"] == plan[2]["question"]
    assert fingerprint("reserva") in plan[0]["exclude"]
    for private_field in ("privado-", "criterio", "fuente", "flows", "evidence", "radicado"):
        assert private_field not in json.dumps(plan)
    freeze(*args, check=True)
    with pytest.raises(FileExistsError):
        freeze(*args)
    series = tmp_path / "serie"
    series.mkdir()
    write(series / "plan.json", plan)
    manifest = dict(read(out / "freeze.json"), compact_assessment=False, low_preanalysis=False)
    write(series / "manifest.json", manifest)
    freeze(*args, series=series)
    for key in ("compact_assessment", "low_assessment", "low_preanalysis", "adaptive_assessment",
                "adaptive_preanalysis", "frozen_assessments"):
        (series / "manifest.json").write_text(json.dumps({**manifest, key: True}))
        with pytest.raises(ValueError, match="ejecución"):
            freeze(*args, series=series)
    (series / "manifest.json").write_text(json.dumps(manifest))
    (series / "plan.json").write_text("[]")
    with pytest.raises(ValueError, match="ejecución"):
        freeze(*args, series=series)
    packet["cases"][0]["points"][0]["criterion"] = "otro"
    private.write_text(json.dumps(packet))
    with pytest.raises(ValueError, match="Cambió"):
        freeze(*args, check=True)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("radicado", "HISt 2"),
        ("radicado", "PRIvado 1"),
        ("original_sha", fingerprint("archivo")),
        ("original_sha", fingerprint("prev1")),
        ("original_sha", fingerprint("1")),
        ("question", "Consulta antigua 4."),
        ("question", "Téxto ANTERIOR-0"),
        ("deidentified", False),
        ("evidence", []),
        ("date", "2026-02-30"),
    ],
)
def test_rejects_reused_or_invalid_cases(inputs, tmp_path, field, value):
    packet, baseline, previous = inputs
    first = packet["cases"][0]
    first[field] = value
    if field == "question":
        first["points"][0]["text"] = value
        first["question"] += " Otra parte nueva."
    path = tmp_path / "privado.json"
    write(path, packet)
    out = tmp_path / "sello"
    with pytest.raises(ValueError):
        freeze(path, baseline, previous, out, "revision")
    assert not out.exists()


@pytest.mark.parametrize("count", [2, 6])
def test_requires_three_to_five_real_cases(inputs, count):
    packet, _, _ = inputs
    packet["cases"] = (packet["cases"] * 2)[:count]
    with pytest.raises(ValueError):
        Packet.model_validate(packet)


def test_requires_history_and_planned_flows(inputs):
    raw, baseline, previous = inputs
    packet = Packet.model_validate(raw)
    with pytest.raises(ValueError, match="histórica"):
        prepare(packet, baseline, [])
    packet.cases[1].points[0].flows.clear()
    with pytest.raises(ValueError, match="Excel"):
        prepare(packet, baseline, previous)
    packet.cases[1].points[0].flows.append("directed")
    packet.cases[2].points.pop()
    with pytest.raises(ValueError, match="control"):
        prepare(packet, baseline, previous)
