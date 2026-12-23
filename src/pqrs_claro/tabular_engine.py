"""Agregaciones locales sobre una hoja autorizada del corpus, sin ejecutar SQL del cliente."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext

from .corpus_entities import fold_ascii
from .corpus_master import open_corpus_master
from .corpus_tabular import open_tabular_store
from .generation_cache import Versions

_CALCULATIONS = Versions(limit=16, ttl=180)

_MONTHS = {
    key: number
    for number, month in enumerate(
        (
            "enero febrero marzo abril mayo junio julio agosto septiembre "
            "octubre noviembre diciembre"
        ).split(),
        1,
    )
    for key in (month, month[:3])
}
_MONTHS.update(setiembre=9, sept=9)
_MONEY = re.compile(
    r"(?P<sign>[+-]?)\s*(?:COP\s*)?\$?\s*(?P<digits>[0-9][0-9., ]*)\s*(?:COP)?",
    re.I,
)


def parse_date(value) -> date | None:
    """Fecha civil. Admite ISO, día/mes/año colombiano o serial Excel de base 1900."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ].+)?", text):
            return datetime.fromisoformat(text).date()
        if re.fullmatch(r"\d{4}/\d{1,2}/\d{1,2}", text):
            return date(*map(int, text.split("/")))
        if re.fullmatch(r"\d{5}(?:[.,]\d+)?", text):
            # Mismo intervalo que corpus_tabular. Un año suelto no es un serial.
            days = int(text[:5])
            if 18_000 <= days <= 74_000:
                return date(1899, 12, 30) + timedelta(days=days)
            return None
        text = " ".join(text.lower().split()).replace(" de ", " ")
        match = re.fullmatch(
            r"(\d{1,2})[ /.-](\d{1,2}|[a-z]+)\.?[ /.-](\d{4})"
            r"(?: (?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?)?",
            text,
        )
        if match:
            day, month, year = match.groups()
            number = int(month) if month.isdigit() else _MONTHS.get(month, 0)
            return date(int(year), number, int(day))
    except ValueError:
        return None
    return None


def _amount(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, "missing"
    text = str(value).strip().replace("\xa0", " ").replace("\u202f", " ")
    if len(text) > 128 or isinstance(value, bool):
        return None, "invalid"
    # Una cifra JSON numérica tiene sintaxis decimal conocida. En cambio, el
    # extractor de hojas almacena texto, donde 1.234 puede significar 1234 o 1,234.
    if isinstance(value, (int, float, Decimal)) or re.fullmatch(
        r"[+-]?\d+(?:\.\d+)?[Ee][+-]?\d{1,2}", text
    ):
        try:
            number = Decimal(text)
        except InvalidOperation:
            return None, "invalid"
        if number.is_finite() and abs(number.as_tuple().exponent) <= 128:
            return number, "numeric"
        return None, "invalid"
    negative = text.startswith("(") and text.endswith(")")
    match = _MONEY.fullmatch(text[1:-1].strip() if negative else text)
    if not match or (negative and match["sign"]):
        return None, "invalid"
    digits = match["digits"].strip()
    sign = "-" if negative else match["sign"]
    if digits.isdigit():
        return Decimal(sign + digits), "numeric"
    if re.fullmatch(r"\d{1,3}[.,]\d{3}", digits):
        return None, "ambiguous"
    if re.fullmatch(r"\d+[.,]\d+", digits):
        return Decimal(sign + digits.replace(",", ".")), "numeric"
    # Separadores de miles consistentes, seguidos opcionalmente por los decimales.
    match = re.fullmatch(r"\d{1,3}([ ,.])\d{3}(?:\1\d{3})*(?:([.,])\d+)?", digits)
    if not match or match[1] == match[2]:
        return None, "invalid"
    return Decimal(sign + digits.replace(match[1], "").replace(",", ".")), "numeric"


def parse_amount(value) -> Decimal | None:
    """Devuelve un importe exacto si su representación tiene una única lectura."""
    return _amount(value)[0]


@dataclass(slots=True)
class _Sum:
    value: Decimal = Decimal(0)
    numeric_count: int = 0
    missing_count: int = 0
    ambiguous_count: int = 0
    invalid_count: int = 0

    def add(self, amount, status):
        if status == "numeric":
            self.value += amount
            self.numeric_count += 1
        elif status == "missing":
            self.missing_count += 1
        elif status == "ambiguous":
            self.ambiguous_count += 1
        else:
            self.invalid_count += 1

    def result(self, source_complete):
        return dict(
            total=format(self.value, "f") if self.numeric_count else None,
            numeric_count=self.numeric_count,
            missing_count=self.missing_count,
            ambiguous_count=self.ambiguous_count,
            invalid_count=self.invalid_count,
            complete=source_complete
            and not (self.missing_count or self.ambiguous_count or self.invalid_count),
        )


class _Totals:
    __slots__ = ("sums", "excel_rows", "distinct", "missing")

    def __init__(self, columns):
        self.sums = {col: _Sum() for col in columns}
        self.excel_rows = []
        self.distinct = None
        self.missing = 0

    def add(self, row, amounts, identity):
        self.excel_rows.append(row)
        if identity:
            if all(identity):
                if self.distinct is None:
                    self.distinct = set()
                self.distinct.add(identity)
            else:
                self.missing += 1
        for col, pair in amounts.items():
            self.sums[col].add(*pair)

    def result(self, source_complete, distinct_by):
        sums = {col: acc.result(source_complete) for col, acc in self.sums.items()}
        return dict(
            matched_count=len(self.excel_rows),
            distinct_count=len(self.distinct or ()) if distinct_by else None,
            distinct_missing_count=self.missing if distinct_by else None,
            sums=sums,
            complete=bool(
                source_complete and not self.missing and all(s["complete"] for s in sums.values())
            ),
        )


def _authorized_sheet(engine, master, table, sheet_id, collections, case_id, input_sha):
    sheet = table.execute(
        """SELECT s.sheet_id, s.doc_id, s.sheet_index, s.sheet_name, s.header_row_num,
                  s.row_count, s.truncated, s.columns_json, s.schema_fingerprint, w.sha256
           FROM workbook_sheets s JOIN workbooks w USING(doc_id) WHERE s.sheet_id=?""",
        (sheet_id,),
    ).fetchone()
    if sheet is None:
        raise ValueError("Hoja no encontrada.")
    scope = engine._resolve_allowed_collections(master, collections)
    # Mismos predicados que unified_vector_candidates._allowed_ids, restringidos a un
    # libro y su ubicación autorizada. Un duplicado podría tener otro nombre privado.
    meta = master.execute(
        """SELECT l.collection_id, l.original_filename, d.extract_status,
                  d.doc_id, d.sha256, d.doc_family, d.needs_review
           FROM documents d JOIN document_locations l ON l.doc_id=d.doc_id AND l.is_active=1
           JOIN collections c ON c.collection_id=l.collection_id
           WHERE d.doc_id=? AND d.sha256=? AND d.lane='tabular'
             AND d.extract_status IN ('ready','partial')
             AND d.is_latest=1 AND d.catalog_validity!='superseded'
             AND d.sensitivity!='restricted_pii' AND l.sensitivity_override!='restricted_pii'
             AND c.default_sensitivity!='restricted_pii' AND l.collection_id!='restringido-pii'
             AND ((d.sensitivity!='case_private' AND l.sensitivity_override!='case_private'
                   AND c.default_sensitivity!='case_private') OR d.case_id=?)
             AND (? IS NULL OR d.sha256!=? COLLATE NOCASE)
           ORDER BY l.loc_id""",
        (sheet["doc_id"], sheet["sha256"], case_id or None, input_sha, input_sha),
    )
    location = next((row for row in meta if row["collection_id"] in scope), None)
    from .financial_access import in_scope

    if location is None or not in_scope(master, location, input_sha):
        raise PermissionError("Hoja fuera del alcance autorizado o versión desactualizada.")
    schema = hashlib.sha256(sheet["columns_json"].encode("utf-8")).hexdigest()[:24]
    if schema != sheet["schema_fingerprint"]:
        raise ValueError("El esquema de la hoja cambió. Actualice el índice tabular.")
    return sheet, location


def _version(db, path):
    # data_version cubre commits en WAL. La identidad del archivo también cubre
    # la sustitución de la base completa durante una lectura.
    stat = path.stat()
    return db.execute("PRAGMA data_version").fetchone()[0], stat.st_ino, stat.st_mtime_ns


def _fold(value):
    return fold_ascii(str(value)).lower().strip()


def _keys(data, fields):
    return tuple(str(data[col]).strip() if data.get(col) is not None else "" for col in fields)


def _fields(values):
    if values is None:
        return []
    if not isinstance(values, (list, tuple)) or any(not isinstance(c, str) for c in values):
        raise ValueError("Se esperaba una lista de nombres de columna.")
    return list(dict.fromkeys(values))


def _range(date_from, date_to, start_column, end_column):
    left, right = parse_date(date_from), parse_date(date_to)
    if (date_from is not None and not left) or (date_to is not None and not right):
        raise ValueError("El intervalo contiene una fecha inválida.")
    if left and right and left > right:
        raise ValueError("La fecha inicial supera a la final.")
    if (left or right or end_column) and not start_column:
        raise ValueError("Indique la columna de fecha inicial.")
    return left or date.min, right or date.max


def query_sheet(
    engine,
    sheet_id,
    *,
    allowed_collection_ids=None,
    case_id=None,
    input_sha=None,
    equals_filters=None,
    contains_filters=None,
    sum_column=None,
    limit=50,
    sum_columns=None,
    group_by=None,
    distinct_by=None,
    date_from=None,
    date_to=None,
    start_column=None,
    end_column=None,
):
    """Calcula la hoja completa aunque solo se devuelvan las primeras filas.

    Los intervalos se solapan en ambos extremos inclusivos. Sin columna de fin
    se evalúa una fecha puntual. Las claves distintas son tuplas de valores no
    vacíos, sin plegar tildes ni mayúsculas. El conteo distinto no descarta
    filas de las sumas. Cada total decimal describe solo los valores válidos.
    """
    if type(limit) is not int or not 0 <= limit <= 30_000:
        raise ValueError("El límite de filas debe estar entre 0 y 30000.")
    with (
        closing(open_corpus_master(engine.master_db, readonly=True)) as master,
        closing(open_tabular_store(engine.tabular_db, readonly=True)) as table,
        localcontext() as context,
    ):
        # Mantisas y exponentes acotados en _amount, con margen para las 25.000 filas.
        context.prec = 512

        def versions():
            return _version(master, engine.master_db), _version(table, engine.tabular_db)

        before = versions()
        sheet, location = _authorized_sheet(
            engine, master, table, sheet_id, allowed_collection_ids, case_id, input_sha
        )
        columns = json.loads(sheet["columns_json"])
        known = set(columns)
        if len(known) != len(columns):
            raise ValueError("La hoja tiene nombres de columna repetidos.")
        sums = _fields(sum_columns)
        if sum_column is not None and sum_column not in sums:
            sums.insert(0, sum_column)
        group, distinct = _fields(group_by), _fields(distinct_by)
        eq = {k: _fold(v) for k, v in (equals_filters or {}).items()}
        ct = {k: _fold(v) for k, v in (contains_filters or {}).items()}
        requested = [*sums, *group, *distinct, *eq, *ct, start_column, end_column]
        if any(c is not None and c not in known for c in requested):
            raise ValueError("Se solicitó una columna que no existe en la hoja.")
        left, right = _range(date_from, date_to, start_column, end_column)
        # La autorización se repite incluso para cálculos recientes sobre la misma hoja.
        from .unified_retriever import _stable_files

        files = (engine.master_db, engine.tabular_db)
        stamp = _stable_files(*files)
        cache_key = None
        if stamp is not None and limit <= 200:
            cache_key = (stamp, case_id, input_sha, sheet_id, location["collection_id"],
                         sheet["sha256"], limit, sum_column, tuple(sums), tuple(group),
                         tuple(distinct), tuple(sorted(eq.items())), tuple(sorted(ct.items())),
                         date_from is not None, date_to is not None, left, right,
                         start_column, end_column)
            cached = _CALCULATIONS.get(cache_key)
            if cached is not None and before == versions() and _stable_files(*files) == stamp:
                return cached
        total = _Totals(sums)
        groups = {}
        rows = []
        scanned = date_missing = date_invalid = 0
        for row_num, raw in table.execute(
            "SELECT excel_row_num,row_json FROM sheet_rows WHERE sheet_id=? ORDER BY excel_row_num",
            (sheet_id,),
        ):
            scanned += 1
            data = json.loads(raw)
            if not isinstance(data, dict) or not known.issuperset(data):
                raise ValueError("El contenido de una fila no coincide con el esquema de la hoja.")
            if row_num <= sheet["header_row_num"]:
                raise ValueError("Hay filas sin una posición válida después del encabezado.")
            if any(_fold(data.get(k, "")) != v for k, v in eq.items()):
                continue
            if any(v not in _fold(data.get(k, "")) for k, v in ct.items()):
                continue
            if date_from is not None or date_to is not None:
                dates = _keys(data, (start_column, end_column or start_column))
                if not all(dates):
                    date_missing += 1
                    continue
                start, end = map(parse_date, dates)
                if not start or not end or end < start:
                    date_invalid += 1
                    continue
                if start > right or end < left:
                    continue
            amounts = {col: _amount(data.get(col)) for col in sums}
            identity = _keys(data, distinct)
            total.add(row_num, amounts, identity)
            if group:
                key = _keys(data, group)
                if key not in groups:
                    groups[key] = _Totals(sums)
                groups[key].add(row_num, amounts, identity)
            if len(rows) < limit:
                rows.append(dict(excel_row_num=row_num, data=data))
        if scanned != sheet["row_count"]:
            raise ValueError("El número de filas no coincide con la versión indexada.")
        truncated = bool(sheet["truncated"])
        excerpt = location["doc_family"] == "financial_extract"
        source_complete = not (
            truncated or excerpt or location["extract_status"] == "partial"
            or date_missing or date_invalid
        )
        legacy = total.sums.get(sum_column)
        result = dict(
            sheet_id=sheet_id,
            doc_id=sheet["doc_id"],
            sha256=sheet["sha256"],
            collection_id=location["collection_id"],
            extract_status=location["extract_status"],
            **({"partial_extract": True, "needs_review": True} if excerpt else {}),
            filename=location["original_filename"],
            sheet_name=sheet["sheet_name"],
            sheet_index=sheet["sheet_index"],
            header_row_num=sheet["header_row_num"],
            schema_fingerprint=sheet["schema_fingerprint"],
            columns=columns,
            sheet_total_rows=scanned,
            truncated=truncated,
            rows_limited=len(rows) < len(total.excel_rows),
            date_missing_count=date_missing,
            date_invalid_count=date_invalid,
            sum_column=sum_column,
            sum_total=float(round(legacy.value, 2)) if legacy and legacy.numeric_count else None,
            sum_numeric_count=legacy.numeric_count if legacy else None,
            rows=rows,
            group_by=group,
            distinct_by=distinct,
            groups=[
                dict(
                    key=dict(zip(group, key, strict=True)),
                    excel_rows=acc.excel_rows,
                    **acc.result(source_complete, distinct),
                )
                for key, acc in groups.items()
            ],
            **total.result(source_complete, distinct),
        )
        if before != versions():
            raise ValueError("El catálogo o la hoja cambió durante el cálculo. Repita la consulta.")
        if (cache_key and scanned <= 2500 and len(groups) <= 100
                and _stable_files(*files) == stamp and len(str(result)) <= 256000):
            _CALCULATIONS.store(cache_key, result)
        return result
