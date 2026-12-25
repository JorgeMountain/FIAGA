"""Revisa las hojas que superaron el límite. No genera datos para el buscador."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

from lxml import etree

from pqrs_claro.corpus_tabular import (
    MAX_COLS_PER_SHEET,
    MAX_ROWS_PER_SHEET,
    _col_letters_to_index,
    _dedup_headers,
    _detect_header_index,
    _load_shared_strings,
    _resolve_workbook_sheets,
)
from pqrs_claro.wave2_convert import converted_path
from scripts.wave5_sheets import _hash
from scripts.wave5_sheets_extract import _role, aliases

_REF = re.compile(
    r"\d{6,14}|CO1[._-](?:PCCNTR|REQ)[._-]\d{4,14}|"
    r"(?:ASCON|EDNOF)[ _.-]?\d{2}[ _.-]?\d{3,4}",
    re.I,
)
_COLUMN = re.compile("[A-Za-z]+")
_ZERO = re.compile(r"[-+]?0+(?:\.0+)?|#(?:N/A|REF!|VALUE!|DIV/0!|NUM!|NAME\?|NULL!)", re.I)


@lru_cache(maxsize=32768)
def _col(s):
    return _col_letters_to_index(s)


def _keys(targets):
    ids = defaultdict(set)
    for k, group in targets.items():
        for item in group:
            value = str(item).upper().strip()
            if value.isdigit() and len(value) < 6:
                continue
            ids[value].add(k)
            if k == "project":
                ids[re.sub("[^A-Z0-9]", "", value)].add(k)

    @lru_cache(maxsize=32768)
    def find(value):
        v = value.upper()
        if v in ids:
            return tuple(ids[v])
        if v.isdigit():
            return ()
        matches = set()
        for m in _REF.finditer(v):
            if (m.start() and v[m.start() - 1].isalnum()) or (
                m.end() < len(v) and v[m.end()].isalnum()
            ):
                continue
            key = m.group()
            if key.startswith(("ASCON", "EDNOF")):
                key = re.sub("[^A-Z0-9]", "", key)
            matches.update(ids.get(key, ()))
        return tuple(matches)

    return find


def _scan(stream, shared, find, *, limit=MAX_ROWS_PER_SHEET + 15):
    seen = 0
    probe = []
    roles = {}
    counts = Counter()
    for _, row in etree.iterparse(
        stream, events=("end",), tag="{*}row", resolve_entities=False, no_network=True
    ):
        values = {}
        formulas = set()
        index = -1
        for cell in row:
            col = _COLUMN.match(cell.get("r", ""))
            index = _col(col.group()) if col else index + 1
            if index >= MAX_COLS_PER_SHEET:
                continue
            kind = cell.get("t")
            val = None
            for tag in cell:
                local = tag.tag.rsplit("}", 1)[-1]
                if local == "f":
                    formulas.add(index)
                elif local == "v":
                    val = tag.text
                elif local == "is":
                    val = "".join(tag.itertext())
            if not val:
                continue
            if kind == "s":
                val = shared[int(val)]
            val = val.strip()
            if val:
                values[index] = val
        hidden = row.get("hidden") in {"1", "true"}
        row.clear()
        while row.getprevious() is not None:
            del row.getparent()[0]
        if not values:
            continue
        seen += 1
        if seen <= 15:
            probe.append((seen, values))
            if seen == 15:
                header = probe[_detect_header_index(probe)][1]
                cols = max(header) + 1
                roles = {
                    i: _role(k)
                    for i, k in enumerate(
                        _dedup_headers([header.get(i, "") for i in range(cols)], cols)
                    )
                }
            continue
        marker = "tail_" if seen > limit else ""
        counts[marker + "body"] += 1
        if hidden:
            counts[marker + "hidden"] += 1
        literal = 0
        hits = set()
        anchor = measure = False
        for i, v in values.items():
            if len(v) >= 6:
                hits.update(find(v))
            if i in formulas or _ZERO.fullmatch(v):
                continue
            literal += 1
            role = roles.get(i)
            if role in {"project", "contract", "doc", "cdp", "budget"}:
                anchor = True
            if role in {"amount", "date", "duration"}:
                measure = True
        if literal:
            counts[marker + "literal"] += 1
            if literal >= 2:
                counts[marker + "multiple"] += 1
            if anchor and measure and not hidden:
                counts[marker + "pair"] += 1
        elif formulas:
            counts[marker + "formula_or_zero"] += 1
        else:
            counts[marker + "zero_error"] += 1
        for k in hits:
            counts[marker + "hit_" + k] += 1
        if len(hits) >= 2:
            counts[marker + "several"] += 1
    if seen <= limit:
        return None
    counts["populated"] = seen
    counts["sheets"] = 1
    counts["tail_sheets_with_literals"] = int(bool(counts["tail_literal"]))
    for role in set(filter(None, roles.values())):
        counts["header_" + role] = 1
    return counts


def _work(job):
    sha, path, expected, targets = job
    if _hash(path) != sha:
        raise ValueError("Cambió la fuente.")
    find = _keys(targets)
    output = []
    with ZipFile(path) as book:
        shared = _load_shared_strings(book)
        for index, (_, member) in enumerate(_resolve_workbook_sheets(book), 1):
            with book.open(member) as f:
                if (
                    sum(part.count(b"<row") for part in iter(lambda: f.read(1048576), b""))
                    < MAX_ROWS_PER_SHEET
                ):
                    continue
            with book.open(member) as f:
                result = _scan(f, shared, find)
            if result:
                output.append((index, dict(result)))
    if len(output) != expected:
        raise ValueError("No coincide la cantidad de hojas truncadas.")
    return output


def run(work, archive, target_path, workers):
    targets = json.loads(target_path.read_text(encoding="utf-8-sig"))
    docs = [
        d
        for d in json.loads((work / "manifest.json").read_text(encoding="utf8"))
        if d.get("truncated_sheets")
    ]
    _, files = aliases(archive, [d["source_sha"] for d in docs])
    jobs = []
    for d in docs:
        sha = d["source_sha"]
        ext, path = files[sha]
        if ext == "xls":
            if _hash(path) != sha:
                raise ValueError("Cambió el original XLS.")
            path = converted_path(work / "conversion", sha, "xls")
            sha = d["derived_sha"]
        args = (sha, path, d["truncated_sheets"], targets)
        jobs.append(args)
    jobs.sort(key=lambda a: a[1].stat().st_size)
    total = Counter()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i, result in enumerate(pool.map(_work, jobs), 1):
            for index, counts in result:
                total.update(counts)
                print(json.dumps({"book": i, "sheet": index, "counts": counts}), flush=True)
    print(json.dumps({"total": total, "books": len(jobs)}))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("work", type=Path)
    p.add_argument("--archive", type=Path, default=Path("D:/fiaga_ola2/archivo.sqlite"))
    p.add_argument("--targets", type=Path, default=Path("D:/fiaga_ola4/targets.json"))
    p.add_argument("--workers", type=int, choices=(1, 2), default=1)
    args = p.parse_args()
    run(args.work, args.archive, args.targets, args.workers)
