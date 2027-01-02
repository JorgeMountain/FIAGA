"""La validación de la reserva no necesita archivos reales ni un proveedor de IA."""

import hashlib
import json
from copy import deepcopy

import pytest

from scripts.check_public_holdout import check_holdout


def clause(uid):
    return {"id": uid, "alternatives": [{"source_id": uid, "page": 1, "quote": "dato ficticio"}]}


HISTORY = {"A01": ["¿Qué estación?", [clause("a")], 0]}


def sample():
    return {
        **deepcopy(HISTORY),
        "A02": ["Fecha de inicio", [clause("b")], 1],
        "B01": ["Dos oficinas", [clause("c"), clause("d")], 2],
        "C01": ["Contraste de datos", [clause("e")], 0],
        "D01": ["Caso inventado", [], 3],
    }


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def write(directory, data):
    directory.mkdir(exist_ok=True)
    hashes = {}
    for idx, filename in enumerate(("queries.json", "criteria.json", "groups.json")):
        path = directory / filename
        path.write_text(json.dumps({k: v[idx] for k, v in data.items()}), encoding="utf8")
        hashes[filename] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def fixture(tmp_path, bank):
    base, new = tmp_path / "base", tmp_path / "reserve"
    write(base, HISTORY)
    seal = dict(
        signature=digest(bank),
        signature_holdout=digest({k: v for k, v in bank.items() if k not in HISTORY}),
        historical_count=1,
        holdout_criteria=4,
        new_sources=4,
        historical_sources_overlap=0,
        sha256=write(new, bank),
    )
    (new / "holdout_manifest.json").write_text(json.dumps(seal), encoding="utf8")
    return base, new, seal["signature"]


def test_summary_contains_no_questions(tmp_path):
    result = check_holdout(*fixture(tmp_path, sample()))
    assert result["holdout_count"] == 4
    assert result["new_sources"] == 4
    assert "oficinas" not in json.dumps(result)


@pytest.mark.parametrize(
    "edit,reason",
    [
        (lambda x: x["A01"].__setitem__(0, "Otro texto"), "contenido histórico"),
        (lambda x: x["A02"].__setitem__(0, "Que   ESTACIÓN !"), "repetida"),
        (lambda x: x["A02"].__setitem__(0, " ? "), "vacía"),
        (lambda x: x["A02"].__setitem__(1, [clause("A")]), "historial"),
        (lambda x: x["C01"].__setitem__(1, [clause("b")]), "Fuente repetida"),
        (
            lambda x: x["B01"][1][0]["alternatives"].append(
                {"source_id": "d", "page": 2, "quote": "otro dato"}
            ),
            "una sola fuente",
        ),
        (lambda x: x["B01"][1].pop(), "una sola fuente"),
        (lambda x: x["A02"][1].append(clause("b")), "Criterio vacío o repetido"),
        (
            lambda x: x["A02"][1][0]["alternatives"].extend(clause("b")["alternatives"]),
            "Referencia repetida",
        ),
        (lambda x: x["C01"][1][0]["alternatives"].clear(), "sin alternativas"),
        (lambda x: x["C01"][1][0]["alternatives"][0].update(page=True), "Página"),
        (lambda x: x["D01"][1].append(clause("f")), "Control negativo"),
        (lambda x: x["D01"].__setitem__(2, 0), "Control negativo"),
        (lambda x: x["B01"].__setitem__(2, 3), "documental"),
        (lambda x: x.update(A03=x.pop("A02")), "incompleta"),
    ],
)
def test_reject_even_if_resigned(tmp_path, edit, reason):
    bank = sample()
    edit(bank)
    with pytest.raises(ValueError, match=reason):
        check_holdout(*fixture(tmp_path, bank))


def test_external_signature_blocks_replaced_manifest(tmp_path):
    bank = sample()
    original = digest(bank)
    bank["A02"][0] = "Cambio y nuevo sello"
    base, new, _ = fixture(tmp_path, bank)
    with pytest.raises(ValueError, match="externa"):
        check_holdout(base, new, original)


@pytest.mark.parametrize(
    "name,text,reason",
    [
        ("groups.json", "{}", "Cobertura"),
        ("queries.json", '{"A01":"x","A01":"y"}', "repetida"),
        ("holdout_manifest.json", "{}", "Manifiesto"),
        ("criteria.json", None, "huella de un archivo"),
    ],
)
def test_file_integrity(tmp_path, name, text, reason):
    base, new, expected = fixture(tmp_path, sample())
    path = new / name
    path.write_text(text or path.read_text(encoding="utf8") + " ", encoding="utf8")
    with pytest.raises(ValueError, match=reason):
        check_holdout(base, new, expected)
