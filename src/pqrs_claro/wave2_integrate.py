"""Compatibilidad con pqrs_claro.ingestion.integration."""

import sys

from .ingestion import integration as _impl

sys.modules[__name__] = _impl
