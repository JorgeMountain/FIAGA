"""Reconciliar la salida local de OnBase Ingeniería sin ejecutar su navegador.

Se cotejan pedido, código y SHA-256. Solo se preparan originales nuevos para
revisión. Un archivo nuevo no adquiere permisos por compartir número de pedido.
"""

import argparse
import hashlib
import json
import re
import shutil
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from scripts.wave2 import readonly

ROOT = Path(__file__).resolve().parents[1]


def fingerprint(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def reconcile(export, corpus, output):
    export = export.resolve(strict=True)
    corpus = corpus.resolve(strict=True)
    output = output.resolve()
    if any(output.is_relative_to(base) for base in (ROOT, export, corpus)):
        raise ValueError(
            "Usar una carpeta privada nueva, fuera de la exportación, FIAGA y el corpus."
        )
    manifest = export / "documentos.jsonl"
    if manifest.resolve() != manifest:
        raise ValueError("No se admiten manifiestos redirigidos.")
    source = manifest.read_bytes()
    indexed = set()
    registered = set()
    with closing(readonly(corpus / "corpus_master.sqlite")) as db:
        for sha, data in db.execute("""
            SELECT e.sha256, e.payload_json FROM external_records e JOIN documents d
            ON e.linked_doc_id=d.doc_id AND d.sha256=e.sha256
            WHERE e.source_system='onbase' AND d.is_latest=1 AND d.case_id IS NULL
              AND d.sensitivity!='restricted_pii' AND EXISTS(
                 SELECT 1 FROM document_locations l WHERE l.doc_id=d.doc_id AND l.is_active=1
                 AND l.collection_id IN ('onbase-ingenieria','archivo-z-general')
                 AND l.sensitivity_override NOT IN ('restricted_pii','case_private'))
        """):
            row = json.loads(data)
            indexed.add((sha, row["pedido"], row["codigo"]))
        registered.update(r[0] for r in db.execute("SELECT sha256 FROM documents"))
    lines = [json.loads(s) for s in source.decode("utf-8-sig").splitlines() if s.strip()]
    by_hash = defaultdict(list)
    for row in lines:
        if (
            not isinstance(row, dict)
            or not re.fullmatch(r"[a-f0-9]{64}", str(row.get("sha256", "")))
            or not re.fullmatch(r"[0-9]{10}", str(row.get("pedido", "")))
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", str(row.get("codigo", "")))
            or row.get("formato") not in ("PDF", "PDF/A")
        ):
            raise ValueError("Registro de OnBase inválido. Revise la exportación.")
        by_hash[row["sha256"]].append(row)
    files = {}
    for path in sorted(export.rglob("*")):
        if (
            path.suffix.lower() != ".pdf"
            or not path.is_file()
            or path.resolve() != path
            or not path.resolve().is_relative_to(export)
        ):
            continue
        with path.open("rb") as f:
            if f.read(5) != b"%PDF-":
                continue
        sha = fingerprint(path)
        if sha in by_hash:
            files.setdefault(sha, path)
    if manifest.read_bytes() != source:
        raise RuntimeError("La exportación cambió durante la lectura.")
    output.mkdir(exist_ok=False, parents=True)
    pending = []
    totals = Counter()
    for sha, rows in by_hash.items():
        for row in rows:
            key = (sha, row["pedido"], row["codigo"])
            if key in indexed:
                totals["already_linked"] += 1
                continue
            if sha in registered:
                status = "check_link"
            elif sha not in files:
                status = "missing_pdf"
            else:
                status = "review"
                dest = output / (sha + ".pdf")
                if not dest.exists():
                    with files[sha].open("rb") as origin, dest.open("xb") as dst:
                        shutil.copyfileobj(origin, dst)
                    if fingerprint(dest) != sha:
                        raise ValueError("Original inestable. Descartar el lote incompleto.")
            totals[status] += 1
            pending.append(dict(status=status, metadata=row))
    (output / "pendientes.json").write_text(json.dumps(pending, indent=2), encoding="utf8")
    summary = dict(
        records=len(lines),
        unique=len(by_hash),
        verified_local_pdfs=len(files),
        missing_local_pdfs=len(by_hash.keys() - files.keys()),
        pending=len(pending),
        **totals,
    )
    (output / "resumen.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("export", "corpus", "output"):
        cli.add_argument("--" + key, required=True, type=Path)
    print(json.dumps(reconcile(**vars(cli.parse_args()))))
