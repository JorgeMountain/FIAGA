"""La selección recupera campos literales sin reactivar documentos completos."""

import hashlib
from types import SimpleNamespace

import pytest

from pqrs_claro.corpus_text import ExtractedPage
from pqrs_claro.financial_pages import _recover_pages, extract_fragments, fields


def extract(text, method="native", word=False):
    return extract_fragments(
        [ExtractedPage(page_no=3, method=method, needs_review=method == "ocr", literal_text=text)],
        word=word,
    )


def test_labeled_amount_and_contract_survive_sensitive_fields():
    body, stats = extract(
        "Liquidación de giro\nContrato 143-2025 | CC 998811234\n"
        "Valor girado: $1.500.000,00 | Cuenta corriente 99887766\n"
        "Correo: ficticio@example.org\nTeléfono: 3121122334\n"
        "Contratista: Empresa de Prueba | NIT 881123456\n"
        "Firma de la responsable\nPersona Aislada"
    )
    assert stats["contract"] == stats["amount"] == stats["party"] == 1
    assert "Línea 2 | Contrato 143-2025" in body
    assert "Línea 3 | Valor girado: $1.500.000,00" in body
    assert "Contratista: Empresa de Prueba" in body
    for private in ("9988", "@", "example", "31211", "88112", "Firma", "Persona"):
        assert private not in body


def test_receipt_title_is_only_a_locator():
    body, stats = extract("LIQUIDACIÓN DE GIRO\nValor pagado\n1.234.500,00\n7654321", "ocr")
    assert "Página original 3 (OCR pendiente de cotejo)" in body
    assert stats["locator_only"] == 1 and stats["fragments"] == 1
    assert "7654321" not in body and "1.234" not in body


def test_unassigned_amount_cannot_be_used_as_a_payment():
    body, stats = extract("Comprobante de pago\n$ 3.400.000,00")
    assert stats["locator_only"] == 1 and not stats.get("amount")
    assert "importe sin concepto verificable" in body


def test_word_pages_and_negation_are_preserved():
    body, stats = extract(
        "Estado de la transacción: no realizada\nPago anulado. Valor pagado: $2.400.000", word=True
    )
    assert "segmento virtual de Word" in body and "no realizada" in body
    assert stats["status"] == 1
    assert not stats.get("amount")


def test_payroll_no_name_or_payment_or_unlabeled_reference():
    body, _ = extract(
        "Nómina del empleado\nPago realizado\n"
        "Contratista: Nombre Particular\n"
        "Valor girado: $410.000\nCuenta 4567890123"
    )
    assert body == ""


@pytest.mark.parametrize(
    "line",
    [
        "Cuenta de ahorros 4567890123",
        "Giro No. 3123456789",
        "Contrato 3001234567",
        "Contrato 301 321 8888",
        "Contratista: Apellido Persona correo@ejemplo.co",
        "Giro 123456789000",
        "Pago de nómina: $390.000",
        "Fecha de nacimiento: 21/01/2020",
        "Valor: $1.234.567,002",
        "Valor: 987654321",
        "Contacto Nombre Apellido",
    ],
)
def test_ambiguous_number_or_unrelated_information_never_emitted(line):
    assert not fields(line, financial=True, payroll=False)


def test_project_and_secop_refs_do_not_require_exposing_contact():
    body, stats = extract("CO1.PCCNTR.1578342, ficticio@example.org\nProyecto: ASCON 1234-2026")
    assert "CO1.PCCNTR.1578342" in body
    assert stats["has_reference"] == 1 and "@" not in body


def test_source_or_ocr_tampering_is_fatal(tmp_path):
    raw = tmp_path / "demo.pdf"
    raw.write_bytes(b"original")
    sha = hashlib.sha256(b"original").hexdigest()
    row = ("d", sha, ".pdf", "", None, None, str(tmp_path), raw.name)
    fake = SimpleNamespace(sha256=sha, pages=())
    with pytest.raises(ValueError, match="transcripción"):
        _recover_pages(tmp_path, row, {("d", "ocr"): (sha, "f" * 64)}, {"d": fake})
    raw.write_bytes(b"alterado")
    with pytest.raises(ValueError, match="huella"):
        _recover_pages(tmp_path, row, {}, {})


def test_existing_output_must_not_be_replaced(tmp_path):
    from pqrs_claro.financial_pages import recover

    with pytest.raises(ValueError):
        recover(tmp_path, tmp_path)
