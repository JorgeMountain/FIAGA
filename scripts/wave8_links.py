"""Generar índices auxiliares en la copia en preparación del corpus local."""

import argparse
import json
from pathlib import Path

from pqrs_claro.document_links import build

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.corpus)))
