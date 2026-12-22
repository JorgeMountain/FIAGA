"""Compatibilidad con pqrs_claro.dossier_links."""

import sys

from . import dossier_links as _impl

sys.modules[__name__] = _impl
