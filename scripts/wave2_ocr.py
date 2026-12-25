"""Lectura por lotes de las copias de OCR de la segunda etapa."""

import argparse
import json
from pathlib import Path

from pqrs_claro.wave2_ocr import ARCHIVE, COLLECTIONS, retry_ink, run, status

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, help="Carpeta de resultados y reanudación.")
    parser.add_argument("--corpus-dir", type=Path, help="Copia de los índices de solo lectura.")
    parser.add_argument("--archive", action="store_true", help="Priorizar P2 y actas de P3.")
    parser.add_argument("--priority", type=Path, help="JSON con candidatos y doc_id.")
    parser.add_argument(
        "--priority-only",
        action="store_true",
        help="Procesar solo el archivo de prioridad. --limit fija sus primeras N entradas.",
    )
    parser.add_argument("--status", action="store_true", help="Consultar solo los recuentos.")
    parser.add_argument("--collection", action="append")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--dpi", type=int, default=160)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--retry-ink", action="store_true")
    parser.add_argument("--retry-only", action="store_true")
    args = parser.parse_args()
    if args.priority_only and not args.priority:
        parser.error("--priority-only requiere --priority.")
    if args.limit is not None and args.limit < 0:
        parser.error("--limit requiere un valor positivo o cero.")
    if args.folder is None:
        args.folder = Path("D:/fiaga_ola2") / ("ocr_archivo" if args.archive else "ocr")
    if args.status:
        print(json.dumps(status(args.folder), ensure_ascii=False, indent=2))
        raise SystemExit(0)
    if args.archive and args.corpus_dir is None:
        args.corpus_dir = Path("D:/fiaga_ola2/corpus")
    priority = []
    if args.priority:
        priority = [
            r["doc_id"]
            for r in json.loads(args.priority.read_text(encoding="utf-8-sig"))["candidatos"]
        ]
    options = dict(
        priority=priority,
        priority_only=args.priority_only,
        limit=args.limit,
        collections=args.collection or (ARCHIVE if args.archive else COLLECTIONS),
        threads=args.threads,
        corpus_dir=args.corpus_dir,
    )
    if not args.retry_only:
        run(args.folder, workers=args.workers, dpi=args.dpi, **options)
    if args.retry_ink or args.retry_only:
        print(json.dumps(dict(retry=retry_ink(args.folder, **options))))
