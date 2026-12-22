"""Los datos de contacto no se convierten en términos de búsqueda contractual."""

import pytest

from pqrs_claro.external_connectors import extract_suggested_secop_query
from pqrs_claro.secop_preparation import _excluded, _references, contract_ids, criteria


def _queries(description, **options):
    return [query for query, _, _ in criteria(dict(description=description, **options))]


@pytest.mark.parametrize(
    "label",
    [
        "C.C.:",
        "CC No.",
        "C. C. N.º",
        "Cédula de ciudadanía número",
        "C.E. N°:",
        "Cédula de extranjería:",
        "Documento de identidad Nro.",
        "N.I.T.:",
        "Celular:",
        "Teléfono de contacto:",
        "Móvil +57",
        "WhatsApp:",
    ],
)
def test_contact_number_is_not_a_purchase_order(label):
    contact = f"{label} 4500134128."
    assert not _references(contact)
    assert "4500134128" not in extract_suggested_secop_query(contact)
    assert _queries("Consultar SECOP II. " + contact) == [""]
    assert _queries("Consultar SECOP II el contrato 123-2024. " + contact) == ["123-2024"]


def test_email_cannot_supply_a_contract_id_process_or_reference():
    email = "co1.pccntr.9999999@ejemplo.invalid"
    assert not contract_ids(f"Notificar a {email}.")
    assert not _queries(f"Notificar a {email}, co1.bdos.9999998@ejemplo.invalid.")
    assert _queries(
        "Contrato CO1.PCCNTR.1234567 y contrato 31-2025.",
        source_refs=[{"quote": f"Enviar a contrato123@ejemplo.invalid y {email}."}],
    ) == ["CO1.PCCNTR.1234567", "31-2025"]
    assert not _queries("¿Cuál es el plazo?", context={"ancestors": [{"title": email}]})


def test_contract_code_must_contain_digits_but_matrix_orders_need_no_label():
    assert not _references("Valor económico del contrato y estudio de economía.")
    assert _queries("Valor económico del contrato UPME de 2024") == ["upme 2024"]
    assert _references("ECON-2024 ASCON25-726") == ["ECON-2024", "ASCON25-726"]
    assert _references("Fila 2 | 4500134128 | CO1.PCCNTR.9999999") == ["4500134128"]
    assert _queries("SECOP II. C.C.: 4500134128. Pedido 4500134999.") == ["4500134999"]


def test_exclusions_preserve_explicit_requests_for_secop_ii():
    for text in ("contrato privado", "entre privados", "secop i", "secop 1"):
        assert _excluded(text)
        assert not _excluded(f"comparar {text} con secop ii")
    assert not _queries("Estado del contrato 127 de SECOP I")
    assert _queries("Comparar contrato 127 de SECOP I con SECOP II") == ["127"]
