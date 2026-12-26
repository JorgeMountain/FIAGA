"""Entradas privadas para el contrafactual del lector. Solo en el piloto aislado."""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from time import perf_counter
from unittest.mock import patch

from pqrs_claro.source_assessment import OpenAISourceAssessor


def encoded(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


@contextmanager
def capture(dest, *, enabled):
    if not enabled:
        yield
        return
    folder = dest / "frozen"
    folder.mkdir()
    original = OpenAISourceAssessor.assess

    def record(self, request, candidates):
        if self.compact_assessment or self.low_reasoning or self.adaptive_assessment:
            raise ValueError("Solo se congela la referencia convencional.")
        inputs = encoded({"request": request, "candidates": candidates})
        start = perf_counter()
        finding = original(self, request, candidates)
        item = {"inputs": json.loads(inputs), "reference": finding,
                "seconds": round(perf_counter() - start, 6)}
        data = encoded(item)
        with (folder / (hashlib.sha256(data).hexdigest() + ".json")).open("xb") as stream:
            stream.write(data)
        return finding

    with patch.object(OpenAISourceAssessor, "assess", record):
        yield
