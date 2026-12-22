"""Compatibilidad con pqrs_claro.ingestion.conversion."""

import sys

if __name__ == "__main__":
    from runpy import run_module

    run_module("pqrs_claro.ingestion.conversion", run_name="__main__", alter_sys=True)
else:
    from .ingestion import conversion as _impl

    sys.modules[__name__] = _impl
