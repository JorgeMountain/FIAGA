"""Punto de entrada local para la conversión incremental de la ola 2."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pqrs_claro.wave2_convert import main  # noqa: E402

if __name__ == "__main__":
    main()
