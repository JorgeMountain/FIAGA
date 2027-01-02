"""Análisis de inventarios de contratos sobre todas las filas de la hoja autorizada."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from decimal import Decimal, localcontext

from .corpus_entities import fold_ascii
from .corpus_master import open_corpus_master
from .corpus_tabular import open_tabular_store
from .tabular_engine import parse_amount, parse_date
from .unified_vector_candidates import _allowed_ids

# Los campos semánticos no dependen del número de la pregunta, nombre del archivo
# ni posición física de una columna. Dos alternativas igualmente válidas exigen revisión.
ALIASES = {
    "id": (
        "numero del convenio o contrato interadministrativo",
        "numero del contrato",
        "numero de contrato",
        "numero de convenio",
        "numero del convenio",
        "contrato",
        "convenio",
        "n contrato",
        "id contrato",
        "referencia del contrato",
    ),
    "party": ("entidad contraparte", "contraparte", "entidad contratante", "contratista"),
    "value": (
        "valor total",
        "valor del contrato",
        "valor total del contrato",
        "valor contractual",
        "valor del convenio",
        "cuantia",
    ),
    "date": (
        "fecha de suscripcion",
        "fecha de firma",
        "fecha de firma del contrato",
        "fecha suscripcion",
        "fecha firma",
    ),
    "paid": (
        "valor girado por entidad a fecha de corte",
        "valor efectivamente girado por la entidad",
        "aportes girados por la entidad",
        "valor girado por la entidad",
        "valor girado",
    ),
    "process": (
        "numero del proceso en secop",
        "numero de proceso secop",
        "proceso secop",
        "proceso de compra",
    ),
    "unit": ("dependencia que reporta", "dependencia", "unidad que reporta"),
    "official": ("id contrato secop ii", "id del contrato secop ii", "id secop ii"),
}
_DETAIL = re.compile(
    r"^(?:nombre y cargo de quien firmo|objeto\b|fecha de aprobacion de garantias|"
    r"fecha del acta de inicio|plazo (?:inicial|final)|aporte en (?:dinero|especie)|"
    r"porcentaje o valor reconocido a contraparte|valor (?:ejecutado|pendiente por ejecutar)|"
    r"supervisor (?:entidad|contraparte)|estado$)"
)
_ID = re.compile(r"\bCO1\.PCCNTR\.\d{5,12}\b", re.I)


def norm(value):
    return re.sub(r"[^a-z0-9]+", " ", fold_ascii(str(value or "")).lower()).strip()


def _schema(fields):
    result = {}
    normalized = [(field, norm(field)) for field in fields]
    for key, labels in ALIASES.items():
        matches = [field for field, label in normalized if label in labels]
        if len(matches) == 1:
            result[key] = matches[0]
    return result


def choose_sheet(engine, scope, *, interadmin):
    """Solo un esquema inequívoco entre las hojas autorizadas. No se mezclan versiones."""
    with (
        closing(open_corpus_master(engine.master_db, readonly=True)) as master,
        closing(open_tabular_store(engine.tabular_db, readonly=True)) as db,
    ):
        allowed = engine._resolve_allowed_collections(master, scope["allowed_collection_ids"])
        ids = _allowed_ids(
            master, allowed, scope["case_id"], scope["input_sha"], ("tabular",), allow_norms=False
        )
        # Un extracto de filas admisibles nunca representa el inventario completo.
        ids = set(ids).difference(
            row[0]
            for row in master.execute(
                "SELECT doc_id FROM documents WHERE doc_family='financial_extract'"
            )
        )
        if not ids:
            return None
        candidates = []
        for sid, did, name, raw in db.execute(
            """SELECT sheet_id,doc_id,sheet_name,columns_json FROM workbook_sheets
               WHERE row_count>0 AND truncated=0 AND
               (lower(columns_json) LIKE '%valor%' OR lower(columns_json) LIKE '%cuant%')"""
        ):
            if did not in ids:
                continue
            fields = json.loads(raw)
            cols = _schema(fields)
            if not {"id", "date", "party", "value"} <= cols.keys():
                continue
            subject = norm(name + " " + cols["id"])
            if interadmin and not re.search(r"\binteradministra\w*", subject):
                continue
            if not interadmin and not re.search(r"\b(?:contratos?|convenios?)\b", subject):
                continue
            if re.search(r"\b(?:ejemplo|simulacion|plantilla|prueba)\b", subject):
                continue
            candidates.append(sid)
        return candidates[0] if len(candidates) == 1 else None


def _links(engine, book, cols, scope):
    """Relación explícita de fila, referencia y contraparte en una hoja del mismo libro."""
    with closing(open_tabular_store(engine.tabular_db, readonly=True)) as db:
        matches = []
        for sid, raw in db.execute(
            "SELECT sheet_id,columns_json FROM workbook_sheets "
            "WHERE doc_id=? AND sheet_id!=? AND truncated=0",
            (book["doc_id"], book["sheet_id"]),
        ):
            labels = {norm(f): f for f in json.loads(raw)}
            link = next(
                (
                    f
                    for k, f in labels.items()
                    if k.startswith("fila en ") and norm(book["sheet_name"]).startswith(k[8:] + " ")
                ),
                None,
            )
            key = labels.get("convenio o contrato")
            mode = labels.get("secop ii y modalidad documentada")
            party = labels.get("contraparte")
            if all((link, key, mode, party)):
                matches.append((sid, link, key, mode, party))
    if len(matches) != 1:
        return {}
    sid, link, key, mode, party = matches[0]
    aux = engine.query_tabular_sheet(sid, limit=30000, **scope)
    if aux["sha256"] != book["sha256"] or aux["rows_limited"] or not aux["complete"]:
        return {}
    related = defaultdict(list)
    for row in aux["rows"]:
        values = row["data"]
        triple = tuple(str(values.get(f) or "").strip() for f in (link, key, party))
        if all(triple):
            related[triple].append(str(values.get(mode) or ""))
    results = {}
    for row in book["rows"]:
        data = row["data"]
        k = row["excel_row_num"]
        triple = (
            str(k),
            str(data.get(cols["id"]) or "").strip(),
            str(data.get(cols["party"]) or "").strip(),
        )
        if len(related[triple]) == 1:
            results[k] = related[triple][0]
    return results


def _stats(rows, cols, year="", party=""):
    item = dict(year=year, party=party, count=len(rows))
    for field in ("value", "paid"):
        amounts = [parse_amount(r["data"].get(cols.get(field))) for r in rows]
        numbers = [n for n in amounts if n is not None]
        with localcontext() as ctx:
            ctx.prec = 512
            item[field] = format(sum(numbers, Decimal(0)), "f") if numbers else None
        item[field + "_count"] = len(numbers)
    return item


def _inventory(payload, sha):
    if not payload and not sha:
        return {}
    if not payload or hashlib.sha256(payload).hexdigest() != sha:
        raise ValueError("La constancia SECOP no corresponde al inventario consultado.")
    ids = {}
    for item in json.loads(payload)["rows"]:
        cid = str(item.get("id_contrato") or "").upper().strip()
        if _ID.fullmatch(cid):
            ids[cid] = None if cid in ids else item
    return ids


def _reconcile(rows, cols, inventory):
    frequencies = Counter(r["official_id"] for r in rows if r["official_id"])
    matched = []
    price_diff = []
    date_diff = []
    for row in rows:
        cid = row["official_id"]
        if not cid:
            continue
        if frequencies[cid] > 1:
            row.update(
                reason="Identificador SECOP repetido. Conciliar antes de sumar.", match="Duplicado"
            )
            continue
        contract = inventory.get(cid)
        if not contract:
            row["match"] = (
                "Sin correspondencia en el inventario evaluado"
                if inventory
                else "ID informado en matriz"
            )
            continue
        matched.append(row)
        info = ["ID coincidente"]
        for key, public, parse, issues, label in (
            ("value", "valor_del_contrato", parse_amount, price_diff, "valor"),
            ("date", "fecha_de_firma", parse_date, date_diff, "fecha de firma"),
        ):
            local = parse(row["data"].get(cols[key]))
            value = contract.get(public)
            other = parse(str(value)[:10] if key == "date" else value)
            if local is not None and other is not None and local != other:
                issues.append(row["excel_row_num"])
                info.append(f"conciliar {label} con SECOP ({other})")
        row["match"] = ". ".join(info)
    return dict(
        matched=len(matched),
        value_conflicts=price_diff,
        date_conflicts=date_diff,
        matched_paid=_stats(matched, cols)["paid_count"],
    )


def reference_counts(report):
    """Contar textos distintos en las filas incluidas sin inferir contratos únicos."""
    cols = report["columns"]
    refs, parties = set(), set()
    blanks = 0
    groups = defaultdict(set)
    missing = Counter()
    for row in report["rows"]:
        if row.get("reason"):
            continue
        data = row["data"]
        party = str(data.get(cols["party"]) or "").strip()
        if party:
            parties.add(party)
        label = str(data.get(cols["party"]) or "Sin contraparte informada").strip()
        key = (row["year"], label)
        raw = data.get(cols["id"])
        ref = str(raw).strip() if raw is not None else ""
        if norm(ref):
            refs.add(ref)
            groups[key].add(ref)
        else:
            blanks += 1
            missing[key] += 1
    return (
        dict(distinct=len(refs), missing=blanks, parties=len(parties)),
        {k: (len(groups[k]), missing[k]) for k in groups.keys() | missing.keys()},
    )


_EMPTY = {"", "s d", "s n", "n d", "n a", "na", "sin dato", "sin numero", "no aplica",
          "no registra", "no informado", "por confirmar", "pendiente"}


def _scoped_rows(book, plan, cols, links, start, end):
    """No trasladar al informe ni al anexo filas fuera del universo solicitado."""
    mode = plan["mode"]
    source = book["rows"]
    unit = norm(plan["unit"])
    if not unit or "unit" not in cols or plan.get("inventory_sha256"):
        raise ValueError("No se acreditó el alcance de la matriz.")
    if mode == "records":
        from .matrix_records import select_records

        source, date_field, skipped = select_records(plan, source, cols)
        if date_field == cols["date"] or date_field not in book["columns"]:
            raise ValueError("Falta una columna de inicio distinta de la firma.")
        cols["date"] = date_field
        exclusions = Counter(skipped)
    elif mode == "grouped":
        exclusions = Counter()
    else:
        raise ValueError("Consulta de matriz desconocida.")

    selected = []
    for item in source:
        if norm(item["data"].get(cols["unit"])) != unit:
            exclusions["outside_unit"] += 1
            continue
        selected.append(item)
    # Contrastar las claves antes de filtrar por fecha. Una copia sin fecha
    # o con una fecha discrepante tampoco permite sumar la otra con seguridad.
    keys = Counter()
    candidates = []
    for item in selected:
        num, data = item["excel_row_num"], item["data"]
        key = norm(data.get(cols["id"])), norm(data.get(cols["party"]))
        keys[key] += 1
        ids = set(_ID.findall(" ".join(str(v or "") for v in (
            data.get(cols.get("official")), data.get(cols["id"]), links.get(num)
        )).upper()))
        candidates.append((item, key, ids))
    frequencies = Counter(cid for _, _, ids in candidates for cid in ids)
    kept = []
    for item, key, ids in candidates:
        observed = parse_date(item["data"].get(cols["date"]))
        if not observed:
            exclusions["undated"] += 1
        elif observed < start:
            exclusions["earlier"] += 1
        elif observed > end:
            exclusions["later"] += 1
        elif key[0] in _EMPTY or key[1] in _EMPTY:
            exclusions["unidentified"] += 1
        elif len(ids) > 1:
            exclusions["conflict"] += 1
        elif keys[key] > 1 or any(frequencies[cid] > 1 for cid in ids):
            exclusions["duplicate"] += 1
        else:
            kept.append(dict(excel_row_num=item["excel_row_num"], data=item["data"],
                             year=str(observed.year), reason="", match="",
                             official_id=next(iter(ids), "")))
    if len(kept) + sum(exclusions.values()) != len(book["rows"]):
        raise ValueError("No se pudo reproducir el reparto de filas de la matriz.")
    return kept, dict(exclusions)


def _scoped_report(book, plan, cols, links, start, end):
    rows, excluded = _scoped_rows(book, plan, cols, links, start, end)
    keys = ["id", "party", "date", "value"]
    if plan["mode"] == "records":
        keys.extend(["object", "status"])
    fields = [cols[k] for k in keys]
    by_year, by_party = defaultdict(list), defaultdict(list)
    for row in rows:
        party = str(row["data"][cols["party"]]).strip()
        by_year[row["year"]].append(row)
        by_party[row["year"], party].append(row)
    totals = _stats(rows, cols)
    return dict(
        **{k: book[k] for k in ("filename", "sheet_name", "sha256", "sheet_index",
                                 "doc_id", "sheet_id")},
        start=plan["start"], end=plan["end"], provisional=plan["provisional"],
        mode=plan["mode"], unit=rows[0]["data"][cols["unit"]] if rows else "",
        columns=cols, fields=fields, rows=rows, exclusions=excluded,
        years=[_stats(rs, cols, y) for y, rs in sorted(by_year.items())],
        groups=[{**_stats(rs, cols, y, p), "excel_rows": [r["excel_row_num"] for r in rs]}
                for (y, p), rs in sorted(by_party.items())],
        totals=totals, all_rows={"count": len(book["rows"])},
        earlier=excluded.get("earlier", 0), later=excluded.get("later", 0),
        undated=excluded.get("undated", 0), unknown=excluded.get("unidentified", 0),
        reconciliation=_reconcile(rows, cols, {}), process_count=0,
        only_zero_payments=False, warnings=[],
    )


def build_report(engine, plan, scope, payload=None):
    book = engine.query_tabular_sheet(plan["sheet_id"], limit=30000, **scope)
    if book["truncated"] or book["rows_limited"] or not book["complete"] or not book["rows"]:
        raise ValueError("La extracción de esta hoja está incompleta.")
    fields = book["columns"]
    cols = _schema(fields)
    if not {"id", "party", "value", "date"} <= cols.keys():
        raise ValueError("Faltan columnas inequívocas para la consulta.")
    start, end = date.fromisoformat(plan["start"]), date.fromisoformat(plan["end"])
    if end < start:
        raise ValueError("Periodo de consulta inválido.")
    links = _links(engine, book, cols, scope)
    if plan.get("mode"):
        return _scoped_report(book, plan, cols, links, start, end)
    inventory = _inventory(payload, plan.get("inventory_sha256"))
    rows = []
    instruments = Counter()
    for item in book["rows"]:
        data = item["data"]
        ref = norm(data.get(cols["id"]))
        if ref:
            instruments[(ref, norm(data.get(cols["party"])))] += 1
    earlier = undated = later = unknown = 0
    for item in book["rows"]:
        num = item["excel_row_num"]
        data = item["data"]
        signed = parse_date(data.get(cols["date"]))
        ref = norm(data.get(cols["id"]))
        key = (ref, norm(data.get(cols["party"])))
        reason = ""
        if not signed:
            reason = "Falta fecha de firma verificable."
            undated += 1
        elif signed < start:
            reason = "Firma anterior. Verificar ejecución o actuaciones en el periodo."
            earlier += 1
        elif signed > end:
            reason = "Firma posterior al corte."
            later += 1
        elif instruments[key] > 1:
            reason = "Referencia y contraparte repetidas. Verificar duplicidad."
        if not ref:
            unknown += 1
        cross = links.get(num, "")
        ids = set(_ID.findall((cross + " " + str(data.get(cols.get("official")) or "")).upper()))
        rows.append(
            dict(
                excel_row_num=num,
                data=data,
                year=str(signed.year) if signed else "",
                reason=reason,
                official_id=next(iter(ids)) if len(ids) == 1 else "",
                match="",
            )
        )
    reconcile = _reconcile(rows, cols, inventory)
    dated = [row for row in rows if not row["reason"]]
    by_year = defaultdict(list)
    by_party = defaultdict(list)
    for row in dated:
        year = row["year"]
        party = str(row["data"].get(cols["party"]) or "Sin contraparte informada").strip()
        by_year[year].append(row)
        by_party[year, party].append(row)
    units = {r["data"].get(cols.get("unit")) for r in rows}
    units.discard(None)
    warnings = [
        "Los subtotales comprenden las cuantías informadas de firmas en el periodo. "
        "Verificar modalidad, duplicados y ejecución de los instrumentos anteriores.",
        "Las celdas vacías no equivalen a cero. Los aportes pactados, el valor ejecutado "
        "y los giros son conceptos diferentes.",
        "No sumar la matriz al inventario de SECOP II. Puede haber duplicados.",
    ]
    if unknown:
        warnings.append(
            f"Hay {unknown} filas sin referencia. El recuento corresponde a filas de la matriz."
        )
    if reconcile["matched"]:
        warnings.append(
            f"{reconcile['matched']} identificadores coinciden con el inventario de SECOP II. "
            f"Revisar diferencias de valor en {len(reconcile['value_conflicts'])} filas "
            f"y de firma en {len(reconcile['date_conflicts'])}."
        )
    return dict(
        **{
            k: book[k]
            for k in ("filename", "sheet_name", "sha256", "sheet_index", "doc_id", "sheet_id")
        },
        start=plan["start"],
        end=plan["end"],
        provisional=plan["provisional"],
        unit=next(iter(units)) if len(units) == 1 else "",
        columns=cols,
        fields=[f for f in fields if f in cols.values() or _DETAIL.match(norm(f))],
        years=[_stats(rs, cols, y) for y, rs in sorted(by_year.items())],
        groups=[_stats(rs, cols, y, p) for (y, p), rs in sorted(by_party.items())],
        totals=_stats(dated, cols),
        all_rows=_stats(rows, cols),
        only_zero_payments=all(
            parse_amount(r["data"].get(cols.get("paid"))) in (None, 0) for r in rows
        ),
        rows=rows,
        earlier=earlier,
        undated=undated,
        later=later,
        unknown=unknown,
        warnings=warnings,
        reconciliation=reconcile,
        process_count=sum(bool(r["data"].get(cols.get("process"))) for r in rows),
    )
