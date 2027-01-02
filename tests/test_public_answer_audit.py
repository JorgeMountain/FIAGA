import hashlib
import json

import pytest

from scripts.public_answer_audit import blind_pair, export


def result(text):
    quote = "El plazo es de diez días."
    loc = dict(n=2, page=3, line_start=6, line_end=7, document_id="interno",
               version=3, sha256="a" * 64, quote_sha256=hashlib.sha256(quote.encode()).hexdigest())
    return dict(answer=dict(respuesta=text, evidencia=[dict(n=2, cita=quote)], estado="completa"),
                status="needs_review", locations=[loc], windows={"no_mostrar": 1},
                issues=["diagnóstico"], actions=["interno"], timings=dict(seconds=2))


def test_anonymous_and_only_lines():
    item = blind_pair("¿Cuánto?", [{"alternatives": [{"quote": "Diez días."}]}],
                      result("Primera [2]"), result("Segunda [2]"), reverse=True)
    assert [v["texto"] for v in item["variantes"]] == ["Segunda [2]", "Primera [2]"]
    assert item["variantes"][0]["citas"][0]["lineas"] == [6, 7]
    assert not any(s in json.dumps(item, ensure_ascii=False)
                   for s in ["interno", "no_mostrar", "diagnóstico", "seconds"])


def test_no_fabricated_trace_or_changed_version():
    a = result("Dato [2].")
    a["locations"][0]["quote_sha256"] = "c" * 64
    with pytest.raises(ValueError):
        blind_pair("Pregunta", [], a, a, reverse=False)
    b = result("Dato [2].")
    b["answer"]["evidencia"].append(dict(n=2, cita="Otro."))
    sha = hashlib.sha256("Otro.".encode()).hexdigest()
    b["locations"].append(dict(b["locations"][0], version=6, quote_sha256=sha))
    with pytest.raises(ValueError):
        blind_pair("Pregunta", [], b, b, reverse=False)


def test_empty_evidence_redaction_and_separate_key(tmp_path):
    q = result("No consta el registro 1234567 de usuario@example.com")
    q["answer"].update(estado="abstencion", evidencia=[])
    for file, obj in [("queries", {"D11": "¿Qué fecha?"}), ("criteria", {"D11": []}), ("D11", q)]:
        (tmp_path / (file + ".json")).write_text(json.dumps(obj), encoding="utf-8")
    output, key = tmp_path / "muestra", tmp_path / "key.json"
    with pytest.raises(ValueError):
        export(tmp_path, tmp_path, tmp_path, output, output / "map.json", None)
    export(tmp_path, tmp_path, tmp_path, output, key, None)
    assert key.is_file() and len(list(output.iterdir())) == 1
    text = (output / "D11.json").read_text(encoding="utf-8")
    assert "1234567" not in text and "@example" not in text
    with pytest.raises(ValueError):
        export(tmp_path, tmp_path, tmp_path, output, key, None)
