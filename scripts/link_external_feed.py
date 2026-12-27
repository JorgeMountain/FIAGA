"""Revisar o vincular una exportación local a una petición confirmada."""

import argparse
import json
from pathlib import Path

from pqrs_claro.config import Settings
from pqrs_claro.external_feeds import ExternalFeeds, Feed
from pqrs_claro.management import ManagementStore
from pqrs_claro.source_library import SourceLibrary
from pqrs_claro.storage import CaseStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True)
    parser.add_argument("--request", required=True)
    parser.add_argument("--system", choices=("onbase", "otrs"), required=True)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--reference", required=True)
    parser.add_argument("--export", required=True, type=Path)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--bind", action="store_true",
                        help="Guardar el vínculo para futuras preparaciones de esta versión")
    action.add_argument("--unbind", action="store_true",
                        help="Desactivar el vínculo conservando los respaldos incorporados")
    args = parser.parse_args()
    settings = Settings.load()
    root = settings.data_dir
    if not all((root / name).is_file() for name in ("expedientes.sqlite", "biblioteca.sqlite")):
        parser.error("Selecciona los datos de una instalación de FIAGA ya inicializada.")
    cases = CaseStore(root)
    if settings.management_enabled:
        cases.management = ManagementStore(cases)
    inputs = ExternalFeeds(cases, SourceLibrary(root, None))
    try:
        feed = Feed(request_id=args.request, system=args.system, instance=args.instance,
                    reference=args.reference, export=args.export.absolute())
        if args.unbind:
            print(json.dumps(inputs.unbind(args.case, feed)))
            return
        result = inputs.register(args.case, feed, bind=args.bind)
    except (OSError, KeyError, ValueError) as exc:
        parser.error(str(exc) if isinstance(exc, ValueError) else "Revisa expediente y archivos.")
    print(json.dumps(dict(bound=args.bind, **result), ensure_ascii=False))


if __name__ == "__main__":
    main()
