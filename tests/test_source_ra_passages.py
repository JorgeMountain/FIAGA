import unittest
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from pqrs_claro.source_ra_passages import PassageIndex


def _index(*data):
    return PassageIndex(
        [{"source_id": sid, "quote": text} for _, sid, text in data],
        [channel for channel, _, _ in data],
    )


class PassageIndexTests(unittest.TestCase):
    def test_numeric_bonuses_are_exactly_the_diagnostic_weights(self):
        index = _index(
            ("N", "a", "sol " * 72 + " mar nube tierra"),
            ("N", "a", "mar"),
            ("N", "b", "sol nube"),
            ("P", "p", "río"),
        )
        support = index.written_support([np.array([3, 1, 5, 6], dtype=np.float32)])
        for text in ("sol nube mar río", "sol", "ausente"):
            details = index.propose("", text, support)
            numeric = index.bonuses("", text, support)
            for channel, selected in details.items():
                ids, values = numeric[channel]
                self.assertEqual(ids.tolist(), [i for i, _ in selected])
                np.testing.assert_array_equal(values, [
                    0.20 * d["unidad"] + 0.10 * d["documento"] + 0.15 * d["escrito"]
                    for _, d in selected
                ])

    def test_empty_scope_and_no_indexable_tokens(self):
        for data in [(), (("D", "d", "sol"),), (("P", "p", "de la y"), ("N", "n", ""))]:
            with self.subTest(data=data):
                index = _index(*data)
                support = index.written_support([np.ones(len(data), dtype=np.float32)])
                self.assertEqual(index.propose("sol", "luna", support), {"N": [], "P": []})

    def test_only_authorized_channels_keep_original_positions(self):
        index = PassageIndex(
            [{}, {"source_id": "a", "quote": "sol"}, {}, {}, {"source_id": "p", "quote": "sol"}],
            ["E", "N", "H", "D", "P"],
        )
        support = index.written_support([np.array([999, 8, 999, 999, 1], dtype=np.float32)])
        np.testing.assert_array_equal(support, [1.0, 1.0])
        details = dict(valor=1.0, unidad=1.0, documento=1.0, escrito=1.0, unidad_en_pasaje=1)
        found = index.propose("", "sol", support)
        self.assertEqual(found, {"N": [(1, details)], "P": [(4, details)]})

    def test_per_document_maximum_then_cubed_channel_support(self):
        index = _index(
            ("N", "a", "sol"),
            ("N", "a", "mar"),
            ("N", "b", "sol"),
            ("P", "p", "río"),
        )
        rows = np.array([[1, 4, 2, 0], [2, 1, 0, 0]], dtype=np.float32)
        before = rows.copy()
        support = index.written_support(iter(rows))
        self.assertEqual(support.dtype, np.float32)
        np.testing.assert_array_equal(support, [1.0, 0.0625, 0.0])
        np.testing.assert_array_equal(rows, before)
        result = index.propose("", "sol", support)
        self.assertEqual([i for i, _ in result["N"]], [0, 2])
        self.assertAlmostEqual(result["N"][1][1]["valor"], 0.55 + 0.18 + 0.27 * 0.0625)
        self.assertEqual(index.propose("", "estrella", support), {"N": [], "P": []})

    def test_three_best_with_ties_per_document(self):
        index = _index(*([("N", "a", "sol")] * 4 + [("N", "b", "sol")]))
        result = index.propose("", "sol", index.written_support([]))["N"]
        self.assertEqual([i for i, _ in result], list(range(5)))
        self.assertAlmostEqual(result[-1][1]["documento"], 1 / 1.75)

    def test_title_groups_independent_of_each_other_and_multiline_description(self):
        index = _index(("P", "a", "luna azul"), ("P", "b", "azul luna"))
        support = index.written_support([])
        split = index.propose("luna · azul", "azul\nazul", support)["P"]
        self.assertEqual(split[0][1], split[1][1])
        contiguous = index.propose("azul luna", "", support)["P"]
        self.assertEqual(contiguous[0][0], 1)
        singles = 4 * np.sqrt(np.log1p(2 / 2))
        pair = 3.2 * np.sqrt(np.log1p(2 / 1))
        self.assertAlmostEqual(contiguous[1][1]["unidad"], singles / (singles + pair), places=6)

    def test_window_and_section_boundaries(self):
        index = _index(
            ("N", "a", "luna " * 64 + "azul"),
            ("N", "b", "luna\n   Artículo 1. AZUL\nParágrafo 2. río"),
            ("N", "c", "luna\nCAPÍTULO 3. Río"),
        )
        support = index.written_support([])
        self.assertEqual(index.propose("", "azul", support)["N"][0][1]["unidad_en_pasaje"], 2)
        found = dict(index.propose("", "río", support)["N"])
        self.assertEqual(found[1]["unidad_en_pasaje"], 3)
        self.assertEqual(found[2]["unidad_en_pasaje"], 2)
        self.assertEqual(
            index.propose("luna azul", "", support), index.propose("luna · azul", "", support)
        )
        self.assertEqual(
            index.propose("luna artículo", "", support),
            index.propose("luna · artículo", "", support),
        )

    def test_number_and_title_weights(self):
        index = _index(("N", "a", "nube"), ("N", "b", "42"), ("N", "c", "roca"))
        found = dict(index.propose("nube", "42 roca", index.written_support([]))["N"])
        self.assertAlmostEqual(found[1]["unidad"], 0.30)
        self.assertAlmostEqual(found[2]["unidad"], 0.50)

    def test_stable_cutoff_and_single_empty_channel(self):
        index = _index(*[("N", str(i), "río") for i in range(260)])
        scores = np.zeros(260, dtype=np.float32)
        scores[-1] = 5
        found = index.propose("", "río", index.written_support([scores]))
        self.assertEqual([i for i, _ in found["N"]], [259, *range(255)])
        self.assertEqual(found["P"], [])

    def test_parallel_writings_do_not_share_support(self):
        index = _index(("N", "a", "mar"), ("N", "b", "mar"))

        def first(i):
            support = index.written_support([np.eye(2, dtype=np.float32)[i]])
            return index.propose("mar", "", support)["N"][0][0]

        order = [1, 0] * 12
        with ThreadPoolExecutor(max_workers=6) as workers:
            self.assertEqual(list(workers.map(first, order)), order)

    def test_mismatched_rows_channels_and_scores(self):
        with self.assertRaises(ValueError):
            PassageIndex([], ["P"])
        with self.assertRaises(ValueError):
            _index(("N", "a", "sol"), ("P", "b", "mar"), ("N", "a", "río"))
        with self.assertRaises(ValueError):
            _index(("N", "a", "sol"), ("P", "a", "sol"))
        index = _index(("N", "a", "sol"), ("P", "b", "mar"))
        with self.assertRaises(ValueError):
            index.written_support([np.ones(3)])
        with self.assertRaises(ValueError):
            index.propose("sol", "", np.ones(1))
