import hashlib
import unittest
from types import SimpleNamespace

from pqrs_claro.source_heading_evidence import aplicar


def case(title, header, body):
    common = dict(
        document_id="manual",
        source_id="src",
        version=4,
        category="historical_attachment",
        sha256=hashlib.sha256(b"datos de prueba").hexdigest(),
        page=7,
        title=title,
        collection_id="laboratorio",
        retrieval_channel="lexical",
    )
    length = len(header.splitlines())
    return (
        dict(common, chunk_id="enc", line_start=1, line_end=length, quote=header),
        dict(
            common,
            chunk_id="dato",
            line_start=length + 1,
            line_end=length + len(body.splitlines()),
            quote=body,
        ),
    )


def result(question, pair, *, scope=None):
    index = SimpleNamespace(chunks=[*reversed(pair)])
    request = {
        "title": question,
        "allowed_collection_ids": ["laboratorio"] if scope is None else scope,
    }
    return aplicar(request, [pair[0]], index)


class ControlEstructura(unittest.TestCase):
    q = ("Según la Circular 314, ¿qué fechas tuvo la inscripción de talleres "
         "de la Facultad de Diseño?")
    header = "Inscripción de talleres\nDesde\nHasta\nFacultad de Música\n05/08/2023\n08/08/2023"
    row = "Facultad de Diseño\n02/09/2023\n10/09/2023"

    def test_recupera_unidad_y_fecha_coherentes(self):
        pair = case("Circular 314", self.header, self.row)
        found = result(self.q, pair)
        self.assertEqual([r["chunk_id"] for r in found], ["enc", "dato"])
        self.assertEqual(found[1]["quote"], self.row)
        self.assertEqual(found[1]["adjacent_to"], "enc")

    def test_igual_fecha_de_otra_unidad(self):
        pair = case("Circular 314", self.header, self.row.replace("Diseño", "Historia"))
        self.assertEqual(result(self.q, pair), [pair[0]])

    def test_columna_temporal_ajena(self):
        pair = case(
            "Circular 314",
            self.header.replace("Inscripción de talleres", "Días de vacaciones"),
            self.row,
        )
        self.assertEqual(result(self.q, pair), [pair[0]])

    def test_norma_solo_citada_en_el_titulo(self):
        pair = case("Circular 271 que desarrolla la Circular 314", self.header, self.row)
        self.assertEqual(result(self.q, pair), [pair[0]])

    def test_otra_sesion_con_dato_parecido(self):
        pair = case(
            "Sesión técnica · 2023/02/15",
            "Fase 1. Preparación",
            "Fase 2. Se asignaron doce minutos de carga.",
        )
        self.assertEqual(
            result(
                "En la sesión del 7 de marzo de 2023, "
                "¿cuántos minutos de carga se asignaron a la fase 2?",
                pair,
            ),
            [pair[0]],
        )

    def test_no_pasar_a_un_articulo_distinto(self):
        pair = case(
            "Circular 314",
            "Artículo 45. Presentación de recibos.",
            "Artículo 46. Los recibos de matrícula se presentan el 6 de julio.",
        )
        self.assertEqual(
            result(
                "Según el artículo 45, ¿en qué fecha se presentan los recibos de matrícula?", pair
            ),
            [pair[0]],
        )

    def test_periodo_contradictorio_en_sucesor(self):
        pair = case(
            "Calendario anual 2023-1",
            "Trámites     Inicio\nPagos     5 de febrero",
            "Semestre 2023-2\nPago de matrícula     8 de septiembre",
        )
        self.assertEqual(result("¿Cuándo es el pago de matrícula en 2023-1?", pair), [pair[0]])

    def test_misma_identidad_y_contiguidad(self):
        a, b = case("Circular 314", self.header, self.row)
        for change in (
            {"page": 8},
            {"version": 5},
            {"sha256": "otra"},
            {"line_start": a["line_end"] + 2},
            {"document_id": "otro"},
            {"collection_id": "reservada"},
        ):
            with self.subTest(change=change):
                self.assertEqual(result(self.q, (a, {**b, **change})), [a])
        self.assertEqual(result(self.q, (a, b), scope=[]), [])

    def test_pares_y_fuentes_prioritarias_reservadas(self):
        a, b = case("Circular 314", self.header, self.row)
        rest = [
            dict(a, source_id=str(i), chunk_id=str(i), retrieval_channel="document_content")
            for i in range(1, 24)
        ]
        index = SimpleNamespace(chunks=[a, b, *rest])
        req = {"title": self.q, "allowed_collection_ids": ["laboratorio"]}
        original = [a, *rest]
        self.assertEqual(aplicar(req, original, index), original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
