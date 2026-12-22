"""Compatibilidad con pqrs_claro.ingestion.financial."""

import sys

from .ingestion import financial as _impl

sys.modules[__name__] = _impl
