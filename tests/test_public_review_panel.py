import json
from copy import deepcopy

import pytest

from scripts.public_review_panel import adjudicate, prepare


def _batch(tmp_path):
    d, k = tmp_path / "cards", tmp_path / "map"
    a = dict(answer=dict(respuesta="Falta el registro de acceso.", estado="abstencion",
                         evidencia=[]), status="needs_review")
    batch = [("D11", 1, "¿Se registró?", [], a, a)]
    prepare(batch, d, k)
    def load(p):
        return json.loads(p.read_text(encoding="utf8"))

    return load(d / "fichas.json"), load(k), load(d / "planilla.json"), batch


def test_order_and_disagreement(tmp_path):
    cards, key, first, _ = _batch(tmp_path)
    assert all(json.dumps(secret) not in json.dumps([cards, first])
               for secret in ("D11", "antes", "despues", "ronda"))
    with pytest.raises(ValueError):
        adjudicate(cards, key, first, first)
    for mark in first["dictamenes"]["F0001"]:
        mark.update(respaldo=True, contraste=True, riesgo=False, prudente=True,
                    motivo="Reserva el dato.")
    second = deepcopy(first)
    second["dictamenes"]["F0001"][0]["prudente"] = False
    rows = adjudicate(cards, key, first, second)
    assert rows[0]["consenso"] is None and rows[0]["diferencias"] == ["prudente"]
    assert rows[1]["consenso"] is True
    assert [r["version"] for r in rows] == key["clave"]["F0001"]["orden"]
    second["dictamenes"]["F0001"][1]["cumple"] = [1]
    with pytest.raises(ValueError, match="Criterios"):
        adjudicate(cards, key, first, second)
    cards["F0001"]["pregunta"] = "Pregunta diferente"
    with pytest.raises(ValueError, match="cambiaron"):
        adjudicate(cards, key, first, second)


def test_no_duplicate_or_exposed_key(tmp_path):
    _, _, _, batch = _batch(tmp_path)
    with pytest.raises(ValueError, match="repetidos"):
        prepare(batch * 2, tmp_path / "dup", tmp_path / "key")
    with pytest.raises(ValueError, match="Separe"):
        prepare(batch, tmp_path / "batch", tmp_path / "batch/key")
