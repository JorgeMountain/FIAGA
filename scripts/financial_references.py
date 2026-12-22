"""Mide el cruce de claves recuperadas con la PQRS de prueba sin convertirlo en prueba de giro."""

import argparse
import json
import re
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from pqrs_claro.dossier_links import LINK_TABLE
from pqrs_claro.financial_pages import _FIELDS, _ID, _INSTRUMENT, _NUM, _SEP
from pqrs_claro.financial_sheets import _kind
from pqrs_claro.ingestion.financial import _readonly
from scripts.wave2_eval import _reference, read


def _key(value):
    # Conservar ceros, guiones y años. Una coincidencia parcial no enlaza instrumentos.
    return " ".join(str(value or "").strip().upper().split())


def _solid(key):
    return bool(
        re.fullmatch(r"(?:45|80)\d{8}|21\d{6}(?:-\d+)?", key)
        or (re.search(r"\d[-./]\d", key) and len(key) >= 6)
    )


def references(folder, previous, audit, pilot):
    labels, _ = _reference(previous, audit)
    expected = set(labels["P33"])
    keys = defaultdict(set)
    for path in (previous / "local/library").glob("*/secop-inventory.json"):
        stored = read(path)
        for r in [*stored["rows"], *stored["other_rows"]]:
            if r["id_contrato"] not in expected:
                continue
            for k in ("referencia_del_contrato", "id_del_proceso", "proceso_de_compra"):
                key = _key(r.get(k))
                if key:
                    keys[key].add(r["id_contrato"])
    scope = read(pilot / "scope.json")
    new = defaultdict(set)
    contract = re.compile(
        _INSTRUMENT + r"(?:\s+|\s*[:=]\s*)" + _NUM + _SEP + r"(" + _ID + r")$", re.I
    )
    with (
        closing(_readonly(folder / "corpus_master.sqlite")) as m,
        closing(_readonly(folder / "corpus_text.sqlite")) as t,
        closing(_readonly(folder / "tabular_store.sqlite")) as x,
    ):
        docids = [
            r[0]
            for r in m.execute(
                """SELECT DISTINCT f.doc_id FROM financial_extracts f
                  JOIN documents d ON f.doc_id=d.doc_id AND f.extract_sha=d.sha256
                  JOIN document_locations l ON d.doc_id=l.doc_id AND l.is_active=1
                  WHERE d.doc_family='financial_extract' AND d.needs_review=1
                  AND d.is_latest=1 AND d.catalog_validity!='superseded'
                  AND d.sensitivity='contractual_general' AND l.collection_id IN
                  (SELECT value FROM json_each(?))""",
                (json.dumps(scope),),
            )
        ]
        ids = (json.dumps(docids),)
        for did, raw in t.execute(
            """SELECT doc_id,literal_text FROM document_pages
                WHERE doc_id IN (SELECT value FROM json_each(?))""",
            ids,
        ):
            for phrase in _FIELDS["contract"].findall(raw):
                if found := contract.fullmatch(phrase):
                    new[_key(found[1])].add(did)
            for phrase in _FIELDS["official"].findall(raw):
                new[_key(phrase)].add(did)
        for did, raw in x.execute(
            """SELECT doc_id,row_json FROM workbook_sheets
                   JOIN sheet_rows USING(sheet_id)
                   WHERE doc_id IN (SELECT value FROM json_each(?))""",
            ids,
        ):
            for h, value in json.loads(raw).items():
                if _kind(h) == "contract" and _key(value):
                    new[_key(value)].add(did)
        matrix = set()
        result = read(audit)["results"][0]
        for num, raw in x.execute(
            """SELECT excel_row_num,row_json FROM workbook_sheets
                    JOIN workbooks USING(doc_id) JOIN sheet_rows USING(sheet_id)
                    WHERE sha256=? AND sheet_name=?""",
            (result["origin_sha"], result["matrix"]["sheet_name"]),
        ):
            if num in result["included_rows"]:
                for col, value in json.loads(raw).items():
                    if re.match("Número del (?:convenio|proceso)", col) and _key(value):
                        matrix.add(_key(value))
        # Exigir que una pieza autorizada contenga la clave y el código oficial.
        bridge = {
            ref
            for (ref,) in m.execute(
                f"""SELECT DISTINCT c.ref FROM {LINK_TABLE} a
                JOIN {LINK_TABLE} b ON a.kind=b.kind AND a.ref=b.ref AND a.doc_id!=b.doc_id
                JOIN {LINK_TABLE} c ON c.doc_id=b.doc_id AND c.kind='secop_id'
                JOIN document_locations l ON c.doc_id=l.doc_id AND l.is_active=1
                WHERE a.doc_id IN (SELECT value FROM json_each(?))
                AND l.collection_id IN (SELECT value FROM json_each(?))""",
                (*ids, json.dumps(scope)),
            )
        }
    matches = set(new).intersection(keys)
    return dict(
        extracts=len(docids),
        contract_references=len(new),
        references_with_structure=sum(_solid(k) for k in new),
        inventory_matches=len(matches),
        unique_structured_matches=sum(_solid(k) and len(keys[k]) == 1 for k in matches),
        matrix_matches=len(matrix.intersection(new)),
        bridge_ids=len(bridge.intersection(expected)),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("previous", type=Path)
    cli.add_argument("--audit", type=Path, default=Path("output/qa/ola-3a/ensayo/resultado.json"))
    cli.add_argument("--pilot", type=Path, default=Path("output/qa/rag-vectorial/piloto"))
    args = cli.parse_args()
    print(json.dumps(references(args.folder, args.previous, args.audit, args.pilot)))
