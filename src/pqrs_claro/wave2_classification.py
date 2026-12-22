"""Compatibilidad con pqrs_claro.ingestion.classification."""

import sys

from .ingestion import classification as _impl

sys.modules[__name__] = _impl
