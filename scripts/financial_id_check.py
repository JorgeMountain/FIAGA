"""Contrasta identificadores literales en el lote P4, sin publicar contenido de los archivos."""

import argparse
import json
import re
from collections import Counter
from contextlib import closing
from pathlib import Path

from pqrs_claro.corpus_tabular import extract_xlsx_file
from pqrs_claro.financial_pages import _recover_pages
from pqrs_claro.financial_recovery import _digest
from pqrs_claro.wave2_convert import converted_path
from pqrs_claro.wave2_ocr import iter_outcomes
from pqrs_claro.wave3_financial import _readonly, _rows
from scripts.wave2_eval import _reference

ID = re.compile(r"(?<![A-Z0-9])CO1\s*\.\s*PCCNTR\s*\.\s*\d{5,14}(?![A-Z0-9])", re.I)


def _codes(parts):
    return {re.sub(r"\s+", "", matched.upper()) for text in parts for matched in ID.findall(text)}


def audit(origin, previous, audit):
    labels, _ = _reference(previous, audit)
    transcripts = {r.doc_id: r for r in iter_outcomes(origin / "ocr")}
    with closing(_readonly(origin / "corpus/corpus_master.sqlite")) as db:
        rows = {r[0]: tuple(r) for r in _rows(db) if r[5] == "excluded_pii"}
        tags = {
            (did, kind): (sha, dest)
            for did, kind, sha, dest in db.execute(
                "SELECT doc_id,kind,source_sha,derived_sha FROM wave2_derivatives"
            )
        }
    counts = Counter()
    codes = set()
    for i, (did, row) in enumerate(rows.items(), 1):
        _, sha, ext, _, _, _, base, rel = row
        if ext in {".xls", ".xlsx"}:
            file = (Path(base) / rel).resolve()
            if not file.is_relative_to(Path(base).resolve()) or _digest(file) != sha:
                raise ValueError("Original no verificable.")
            if ext == ".xls":
                file = converted_path(origin / "conversion", sha, ext)
                if not file or tags[did, "conversion"] != (sha, _digest(file)):
                    raise ValueError("Conversión inválida.")
            result = extract_xlsx_file(file, "original", "", "original.xlsx", ".xlsx")
            if result.status != "ready":
                raise ValueError("No se pudo leer una matriz.")
            counts["books"] += 1
            counts["truncated"] += sum(s.truncated for s in result.sheets)
            counts["rows"] += sum(len(s.rows) for s in result.sheets)
            found = _codes(
                text
                for sheet in result.sheets
                for _, cells, _ in sheet.rows
                for text in cells.values()
            )
            found |= _codes(c for s in result.sheets for c in [s.sheet_name, *s.columns])
        else:
            pages = _recover_pages(origin, row, tags, transcripts)
            counts["texts"] += 1
            counts["pages"] += len(pages)
            found = _codes(p.literal_text for p in pages)
        counts["with_secop_id"] += bool(found)
        counts["with_pilot_id"] += bool(found.intersection(labels["P33"]))
        codes.update(found)
        if i % 100 == 0:
            print("Revisados", i, flush=True)
    return dict(
        counts=dict(counts),
        ids=len(codes),
        matched=len(codes.intersection(labels["P33"])),
        by_point={k: dict(Counter(v[id_] for id_ in codes if id_ in v)) for k, v in labels.items()},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", type=Path)
    parser.add_argument("previous", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--audit", type=Path, default=Path("output/qa/motor-tabular-33-34/resultado.json")
    )
    args = parser.parse_args()
    result = audit(args.origin, args.previous, args.audit)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2)
    print(json.dumps(result), flush=True)
