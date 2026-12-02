"""Controles del rescate de una obra con nombre y ámbito explícito."""

import unittest
from types import SimpleNamespace

from pqrs_claro.source_named_work_evidence import aplicar


def row(sid, page, quote, **kwargs):
    return dict(
        source_id=sid,
        document_id=sid,
        version=1,
        sha256=sid,
        page=page,
        line_start=1,
        line_end=8,
        chunk_id=f"{sid}:{page}:1:8",
        quote=quote,
        category="institutional_norm",
        collection_id="publica",
        title=kwargs.get("title", "Manual_Operativo_Laboratorios.pdf"),
    )


class NamedWorkTest(unittest.TestCase):
    def setUp(self):
        self.req = {
            "title": "¿Cómo se calibra la balanza usando una pesa certificada?",
            "retrieval_context": (
                "Consulta exclusivamente de laboratorios sobre el Manual Operativo."
            ),
            "request_requirements": [
                {"text": "¿Cómo se calibra la balanza con una pesa certificada?"},
                {"text": "¿Quién registra los resultados de la calibración?"},
            ],
            "allowed_collection_ids": ["publica"],
        }
        self.existing = row(
            "otra", 1, "Introducción al mantenimiento.", title="Guía de instrumentos"
        )
        self.a = row("libro", 4, "La balanza se calibra usando una pesa certificada.")
        self.b = row(
            "libro",
            7,
            "La analista registra los resultados de la calibración de la balanza con la pesa.",
        )
        self.idx = SimpleNamespace(chunks=[self.a, self.b, self.existing])

    def test_cita_integra_para_cada_obligacion(self):
        results = aplicar(self.req, [self.existing], self.idx)
        self.assertEqual(
            [r["chunk_id"] for r in results],
            [r["chunk_id"] for r in [self.existing, self.a, self.b]],
        )
        for result, canonical in zip(results[1:], (self.a, self.b)):
            self.assertEqual(result, {**canonical, "retrieval_channel": "named_work_requirement"})

    def test_cambio_de_ambito_ausencia_de_titulo_edicion_ambigua(self):
        for text in (
            "Consulta de oficinas sobre el Manual Operativo.",
            "Consulta sobre balanzas.",
            "Consulta del Manual Operativo de Laboratorios de 2013.",
            "Consulte la versión anterior del Manual Operativo de Laboratorios.",
            "No se refiere al Manual Operativo de Laboratorios.",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    aplicar({**self.req, "retrieval_context": text}, [self.existing], self.idx),
                    [self.existing],
                )
        other_edition = row("otra_version", 2, self.b["quote"])
        idx = SimpleNamespace(chunks=[*self.idx.chunks, other_edition])
        self.assertEqual(aplicar(self.req, [self.existing], idx), [self.existing])

    def test_no_descarta_el_ambito_en_mayusculas(self):
        idx = SimpleNamespace(
            chunks=[
                {**r, "title": "Manual_Operativo_Laboratorios_NORTE.pdf"} for r in (self.a, self.b)
            ]
            + [self.existing]
        )
        self.assertEqual(aplicar(self.req, [self.existing], idx), [self.existing])

    def test_permisos_y_consulta_repetida(self):
        first = aplicar(self.req, [self.existing], self.idx)
        self.assertEqual(aplicar(self.req, first, self.idx), first)
        withdrawn = {**self.req, "allowed_collection_ids": []}
        self.assertEqual(aplicar(withdrawn, first, self.idx), [])


if __name__ == "__main__":
    unittest.main()
