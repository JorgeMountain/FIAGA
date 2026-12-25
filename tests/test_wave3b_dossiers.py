from hashlib import sha256

import pytest

from pqrs_claro import financial_cache
from pqrs_claro.dossier_review import _display, _end_agrees, paragraphs
from pqrs_claro.financial_cache import VerifiedCache, scope_key
from pqrs_claro.retrieval_local import _identifiers
from pqrs_claro.sap_projects import _consistent, _ref

ID = "CO1.PCCNTR.1234567"
PAGE = "Número del contrato 4600123456\nFecha de inicio del contrato  5/03/2025"
CONTRACT = dict(
    referencia_del_contrato="4600123456",
    fecha_de_inicio_del_contrato="2025-03-05T10:00:00",
    fecha_de_fin_del_contrato="2025-12-01T10:00:00",
)


def test_prefers_current_version_and_only_confirms_explicit_start():
    pages = [(1, PAGE)]
    assert _display(pages, CONTRACT) == (1, 1, 2, "2025-03-05")
    assert _display(pages * 2, CONTRACT) is None
    assert _display([(1, PAGE.replace("5/03", "6/03"))], CONTRACT) is None
    assert _display([(1, PAGE.replace("5/03", "31/02"))], CONTRACT) is None
    assert _display([(1, PAGE.replace("4600123456", "4600123457"))], CONTRACT) is None
    assert not _end_agrees(pages, CONTRACT)
    assert _end_agrees([(1, PAGE + "\nFecha de terminación del\n1/12/2025")], CONTRACT)
    assert not _end_agrees([(1, PAGE + "\nFecha de terminación del\n2/12/2025")], CONTRACT)


def test_official_id_is_not_a_purchase_order_or_prefix():
    assert _identifiers("CO1_PCCNTR_1234567 " + ID)["secop_id"] == {ID}
    assert "order_no" not in _identifiers("CO1_PCCNTR_4600123456")
    for invalid in [ID + "A", ID + ".1", "A" + ID, ID.replace("CO1.", "CO1_")]:
        assert "secop_id" not in _identifiers(invalid)


def test_both_quotes_same_document_unaltered():
    def make(field, text):
        return dict(
            chunk_id=field,
            source_id="a",
            quote=text,
            sha256="a" * 64,
            dossier_citation=dict(
                kind="contract_start",
                official=ID,
                day="2025-03-05",
                field=field,
                literal=sha256(text.encode()).hexdigest(),
            ),
        )

    a = make("start", PAGE)
    b = make("official_id", ID.replace(".", "_"))
    assert paragraphs([a, b], "inv")[0]["cited_chunk_ids"] == ["inv", "start", "official_id"]
    assert not paragraphs([a], "inv")
    for bad in [{"source_id": "b"}, {"sha256": "b"}, {"quote": ID}, {"needs_review": True}]:
        assert not paragraphs([a, b | bad], "inv")


def test_project_link_requires_both_matrices():
    value = "ASCON24-123 · CV12345678 Contrato 123456 Punto_15_16, fila 7. PS Pagos, fila 8."
    pointer = _ref(value)
    assert pointer and not _ref(value + " y otros")
    a = {"Código Proyecto": "CV12345678", "N° Contrato": "123456", "CRP": "1234567"}
    b = {"Contrato": "123456", "Fila matriz": "7", "Doc. de pago": "111111", "CRP": "1234567"}
    assert _consistent(pointer, a, b)
    for k in b:
        assert not _consistent(pointer, a, b | {k: "x"})
    for k in a:
        assert not _consistent(pointer, a | {k: ""}, b)


@pytest.mark.parametrize("key", ["case_id", "input_sha", "allowed_collection_ids"])
def test_cache_respects_scope_and_detects_edits(key, tmp_path, monkeypatch):
    monkeypatch.setattr(financial_cache, "_stamp", lambda folder: "generation")
    scope = dict(case_id="c", input_sha="h", allowed_collection_ids=["a", "b"])
    original = scope_key(tmp_path, scope)
    f = tmp_path / "doc.txt"
    f.write_bytes(b"test")
    cache = VerifiedCache()
    cache.put(original, [f], (1,))
    assert cache.get(original) == (1,)
    assert cache.get(scope_key(tmp_path, scope | {key: "a"})) is None
    f.write_bytes(b"changed")
    assert cache.get(original) is None
    cache.put(original, [f], (2,))
    f.unlink()
    assert cache.get(original) is None


@pytest.mark.parametrize(
    "value",
    [
        "",
        "Contrato de 2024 " * 400,
        "Tesorería · innovación en Ingeniería",
        "i\u0301 n\u0303 \u0323",
        "\u00bd · ㍿ · ø · 中文 🌍 — № 42",
        "áÇß가\U0001d165\U0001d16d",
    ],
)
def test_normalization_exactly_matches_full_character_scan(value):
    import unicodedata

    from pqrs_claro.corpus_entities import fold_ascii

    expected = "".join(
        ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch)
    )
    assert fold_ascii(value) == expected


def test_official_codes_use_identical_rules_for_document_and_citation():
    from pqrs_claro.retrieval_local import _secop_ids

    text = "co1_pccntr_8209445 y CO1.PCCNTR.1234567, pedido 4500001234"
    assert _secop_ids(text) == {ID, "CO1.PCCNTR.8209445"}
    assert _identifiers(text)["secop_id"] == _secop_ids(text)


def test_staging_signals():
    from scripts.wave3b_archive import signal

    assert signal("ASCON/Contrato CO1_PCCNTR_1234567.pdf") == "id"
    assert signal("ASCON/2024/acta de inicio.pdf") == "instrumento"
    assert not signal("ASCON/2024/antecedentes CO1_PCCNTR_1234567.pdf")
    assert not signal("ASCON/2024/poliza de salud.pdf")
