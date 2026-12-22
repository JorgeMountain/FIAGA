"""Enrutamiento por campos. Las coincidencias orientan la búsqueda, nunca acreditan el hecho."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from itertools import chain

from .corpus_entities import fold_ascii
from .execution_rows import match, pick_example
from .execution_rows import schemas as execution_schemas
from .tabular_engine import parse_amount


def flat(text):
    return re.sub(r"[^a-z0-9]+", " ", fold_ascii(text or "").lower()).strip()


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    pattern: re.Pattern
    sources: tuple[str, ...]
    hint: str


def _field(name, label, expr, sources, hint):
    return Field(name, label, re.compile(r"\b(?:" + expr + r")\b"), sources, hint)


_DOC = ("contrato", "modificaciones", "matriz")
_SECOP = ("secop", "contrato", "matriz")
_PAY = ("comprobante_egreso", "tesoreria", "informe_supervision", "liquidacion", "matriz")
_RUN = ("informe_supervision", "acta", "matriz")
FIELDS = (
    _field(
        "count",
        "Cantidad",
        r"cuant[oa]s?|numero total|cantidad|total de (?:convenios?|contratos?)|"
        r"numero de (?:contratos|convenios|pedidos)",
        _SECOP,
        "inventario contratos convenios",
    ),
    _field(
        "amount",
        "Valor contratado",
        r"valor(?:es)? (?:total|inicial|final|adjudicado|contratado|contractual|"
        r"del contrato|del convenio|de los contratos)\w*|cuantias?|monto total|"
        r"honorarios|(?:importe|monto|valor)(?:s|es)? (?:contractual|acumulad[oa]|mensual|"
        r"promedio|global|por contrato|por convenio|informado)\w*",
        _SECOP,
        "valor total contrato adiciones",
    ),
    _field(
        "paid",
        "Giro efectivo",
        r"girad\w*|giros?|pagos?|pagad\w*|pagaron|desembols\w*|egresos?|transferencias?|"
        r"anticipo\w*",
        _PAY,
        "comprobante de egreso transferencia tesorería desembolso",
    ),
    _field(
        "party",
        "Contraparte",
        r"contrapartes?|contratistas?|por entidad|entidades|entidad (?:contratante|ejecutora)|"
        r"proveedores?",
        _SECOP,
        "contratista entidad contraparte",
    ),
    _field(
        "process",
        "Proceso SECOP",
        r"procesos? (?:de compra|de contratacion|en secop|secop)|codigo secop|"
        r"numero (?:del |de )?proceso",
        _SECOP,
        "número del proceso SECOP",
    ),
    _field(
        "reference",
        "Número interno",
        r"numero (?:del |de )?(?:contrato|convenio|pedido)|identificador contractual|"
        r"referencia del contrato|(?:n|no|nro) (?:de )?(?:contrato|convenio|pedido)",
        _DOC,
        "número contrato convenio referencia interna",
    ),
    _field(
        "signature",
        "Firmantes y cargos",
        r"firmantes?|quien(?:es)? (?:lo )?firm\w*|cargo de quien|signatarios?",
        ("contrato",),
        "minuta firmada representantes legales",
    ),
    _field(
        "object",
        "Objeto",
        r"objetos?|actividades? (?:de planta|contratadas)|funciones de planta",
        _SECOP,
        "objeto del contrato",
    ),
    _field(
        "signed",
        "Fecha de firma",
        r"fecha (?:de )?(?:suscripcion|firma|celebracion)|suscritos?|celebrados?",
        _SECOP,
        "fecha de firma suscripción",
    ),
    _field(
        "published",
        "Publicación",
        r"publicacion|publicad\w*|publico en (?:el )?secop",
        ("secop", "matriz"),
        "fecha publicación SECOP",
    ),
    _field(
        "guarantee",
        "Garantías",
        r"garantias?|polizas?",
        ("poliza", "acta"),
        "aprobación de garantías pólizas",
    ),
    _field(
        "start",
        "Inicio",
        r"acta (?:de )?(?:inicio|iniciacion)|fecha (?:de )?inicio",
        ("acta_inicio", "secop", "matriz"),
        "acta de inicio",
    ),
    _field(
        "duration", "Plazos", r"plazos?|duracion|fecha (?:de )?fin", _DOC, "plazo prórroga otrosí"
    ),
    _field(
        "changes",
        "Cambios contractuales",
        r"adicion\w*|prorrog\w*|otrosi\w*|modific\w*|suspend\w*|suspension\w*|cedidos?|"
        r"cesion\w*|terminad\w* anticipadamente",
        ("modificaciones", "acta", "secop", "matriz"),
        "otrosí prórroga adición suspensión",
    ),
    _field(
        "contribution",
        "Aportes pactados",
        r"aportes? (?:en |de )?(?:dinero|especie|la entidad|la contraparte)|"
        r"aportes? (?:pactados?|comprometidos?)",
        _DOC,
        "aportes pactados dinero especie",
    ),
    _field(
        "fee",
        "Administración",
        r"administracion|gerencia|gastos administrativos",
        _DOC,
        "gastos de administración",
    ),
    _field(
        "executed",
        "Valor ejecutado",
        r"valor ejecutado|ejecucion (?:financiera|presupuestal)|recursos ejecutados",
        _RUN,
        "ejecución financiera informe de supervisión",
    ),
    _field(
        "balance",
        "Saldo pendiente",
        r"saldos?|pendiente(?:s)? (?:por |de )?ejecutar|no ejecutad\w*",
        _RUN,
        "saldo pendiente ejecución financiera",
    ),
    _field(
        "supervisor",
        "Supervisión",
        r"supervis\w*|interventor\w*",
        ("informe_supervision", "contrato", "matriz"),
        "designación supervisor informe de supervisión",
    ),
    _field(
        "status",
        "Estado",
        r"estado|en ejecucion|terminacion|terminados?",
        ("acta", "informe_supervision", "secop", "matriz"),
        "estado ejecución terminación",
    ),
    _field(
        "settled",
        "Liquidación",
        r"liquidaci\w*|liquidad\w*|liquidar",
        ("liquidacion", "secop", "matriz"),
        "acta de liquidación",
    ),
    _field(
        "procurement",
        "Plan de compras",
        r"plan anual|plan de compras|plan de adquisiciones",
        ("matriz", "plan_compras"),
        "plan anual de compras",
    ),
    _field(
        "bids",
        "Oferentes",
        r"oferentes?|proponentes?|habilitados?",
        ("matriz", "secop", "acta"),
        "oferentes habilitados",
    ),
    _field(
        "legal",
        "Fundamento jurídico",
        r"ley|decreto|reglamento|normativ\w*|articulos?|acuerdo superior|fundamento juridico",
        ("normativa",),
        "fundamento normativo",
    ),
    _field(
        "history",
        "Antecedentes",
        r"antecedentes?|respuesta anterior|oficios?|radicados?",
        ("oficio", "respuesta"),
        "oficio respuesta radicado",
    ),
    _field(
        "copies",
        "Copias",
        r"copias?|adjunt\w*|anex\w*|remitir los documentos",
        ("original",),
        "documentos originales",
    ),
)
BY_NAME = {f.name: f for f in FIELDS}
_CONTRACT = re.compile(
    r"\b(?:contrat\w*|convenios?|interadministrativ\w*|pedidos?|secop|ascon\w*|buppe\w*|"
    r"proveedores?|compra\w*|licitacion\w*)\b"
)
_TABLE = re.compile(
    r"\b(?:matri\w*|excel|tablas?|columnas?|listado\w*|por ano|por entidad|por vigencia|"
    r"discrimin\w*|cuantos?|cuantas?|cada|cuales|por contratista|promedio|total de|"
    r"valor total|porcentaje)\b"
)
_IDENT = re.compile(
    r"\b(?:co1 (?:pccntr|req)|(?:45|80)\d{8}|(?:ascon|buppe)\s*\d+|(?:contrato|convenio|"
    r"pedido) (?:n\w* )?\d+)\b"
)
_ORDERING = re.compile(
    r"\b(?:mayor(?:es)?|menor(?:es)?|mas (?:alt[oa]s?|baj[oa]s?)|ranking|top|"
    r"ordenad[oa]s? (?:por|de)|principales|primer[oa]s)\b"
)
_MONEY = re.compile(
    r"\b(?:valor(?:es)?(?! (?:juridico|probatorio|institucional))|montos?|importes?|"
    r"cuantias?|honorarios)\b"
)
_PLURAL = re.compile(r"\b(?:contratos|convenios|pedidos)\b")
_LIMIT = re.compile(
    r"\b(?:top|los|las|primeros|primeras)\s+([1-9]\d{0,2})\s+"
    r"(?:principales )?(?:contratos|convenios|pedidos|personas|contratistas|proveedores|"
    r"entidades|empresas)\b"
)
_BY_PARTY = re.compile(
    r"\b(?:sumando|acumulan|por (?:contratista|proveedor|persona|entidad)|"
    r"personas (?:naturales|juridicas) que|numero de contratos de cada)\b"
)
_ENTITY = re.compile(
    r"\b(?:ministerio|departamento|gobernacion|alcaldia|distrito|municipio|secretaria|"
    r"universidad|empresa|instituto|fundacion|hospital|asociacion)\s+(?:de|del)\s+\w+"
    r"|\b(?:entidades nacionales|conglomerado|contraparte denominada|razon social)\b"
)
# Nombres y siglas aportados por la pregunta. Evitar confundir «con cada entidad»
# o «con personas naturales» con la identidad de una contraparte concreta.
_NAMED = re.compile(
    r"(?i:\b(?:con|proveedor|contratista|contraparte|entidad)\s+(?:(?:la|el)\s+)?)"
    r"([A-ZÁÉÍÓÚÑ][\w-]{2,}(?:\s+(?:(?:de|del|la|y)\s+)?[A-ZÁÉÍÓÚÑ][\w-]+){0,5})"
)


def _ranked(query):
    return bool(
        _ORDERING.search(query)
        and (
            _MONEY.search(query)
            or _LIMIT.search(query)
            or re.search(r"\b(?:contratistas|proveedores|pagos)\b", query)
        )
    )


def _party_focus(text, query):
    if _NAMED.search(text or ""):
        return True
    return bool(
        _ENTITY.search(query)
        and (_PLURAL.search(query) or _TABLE.search(query) or " con " in query)
    )


@dataclass(frozen=True)
class Route:
    fields: tuple[str, ...]
    contract: bool
    matrix: bool
    specific: bool

    def sources(self):
        return {k: list(BY_NAME[k].sources) for k in self.fields}


def route(text):
    query = flat(text)
    selected = {f.name for f in FIELDS if f.pattern.search(query)}
    contract = bool(_CONTRACT.search(query))
    specific = bool(_IDENT.search(query))
    ranked = named = amounts = False
    if contract and not specific:
        ranked = _ranked(query)
        amounts = bool(_PLURAL.search(query) and _MONEY.search(query))
        named = _party_focus(text, query)
        if named or (ranked and _BY_PARTY.search(query)):
            selected.add("party")
        if (
            (amounts or ranked)
            and _MONEY.search(query)
            and not selected.intersection({"paid", "executed", "balance"})
        ):
            selected.add("amount")
    fields = tuple(f.name for f in FIELDS if f.name in selected)
    table = bool(
        ranked
        or (
            not specific
            and any(contract or s.purpose == "program" for s in execution_schemas(query))
        )
        or named
        or amounts
        or (
            _TABLE.search(query)
            and (
                contract or selected & {"paid", "amount", "executed", "balance", "process", "bids"}
            )
        )
        or (contract and not specific and ("bids" in fields or {"paid", "party"} <= selected))
    )
    return Route(fields, contract, table, specific)


def _terms(text):
    return {
        word.removesuffix("s")
        for word in text.split()
        if len(word) > 4
        and word
        not in {
            "entregue",
            "indique",
            "cuales",
            "durante",
            "todos",
            "todas",
            "entidad",
            "periodo",
            "fecha",
            "solicito",
            "solicita",
            "dentro",
            "estos",
            "total",
            "tabla",
            "listado",
            "contratos",
            "contrato",
            "valor",
            "convenio",
            "convenios",
            "siguiente",
            "informacion",
            "completo",
            "primero",
            "columna",
            "columnas",
        }
    }


@lru_cache(maxsize=384)
def _columns(headers):
    result = {}
    for i, h in enumerate(headers):
        value = flat(h)
        if len(value) > 210:
            continue
        for field in FIELDS:
            if field.pattern.search(value):
                result.setdefault(field.name, set()).add(i)
    return result


@lru_cache(maxsize=384)
def _sheet_features(name, file, raw):
    """Solo rasgos del contenido, nunca permisos, identificadores ni resultados."""
    title = flat(name + " " + file)
    if re.search(
        r"\b(?:prueba|plantilla vacia|ejemplo|simulacion|reparto|"
        r"distribucion de preguntas)\b",
        title,
    ):
        return None
    headers = tuple(json.loads(raw))
    all_headers = flat(" ".join(headers))
    if len(headers) < 2 or not re.search(
        r"\b(?:contrat\w*|convenio\w*|entidad|compra|crp|proveedor|desembols\w*|"
        r"pedido|contraparte|egreso|pagos?|proyecto|programa|oferentes?|honorarios)\b",
        all_headers + " " + title,
    ):
        return None
    words = frozenset(_terms(all_headers + " " + flat(name)))
    return title, headers, all_headers, _columns(headers), words


@lru_cache(maxsize=1536)
def _sample_features(raw):
    body = flat(raw)
    return body, frozenset(_terms(body))


@lru_cache(maxsize=2048)
def _sample_matches(body, fields):
    return frozenset(k for k in fields if BY_NAME[k].pattern.search(body))


def _examples(db, sid, *, include_cells=True):
    """Muestreo acotado por número de fila, sin leer un libro entero para ordenar."""
    first, last = (
        db.execute(
            "SELECT excel_row_num FROM sheet_rows WHERE sheet_id=? "
            f"ORDER BY excel_row_num {order} LIMIT 1",
            (sid,),
        ).fetchone()
        for order in ("ASC", "DESC")
    )
    if not first or not last:
        return
    span = last[0] - first[0]
    # Los campos de una matriz compartida pueden concentrarse en un tramo
    # intermedio. Distribuir el mismo presupuesto de 64 filas por todo el libro.
    if span >= 512:
        starts = [first[0] + (span - 1) * n // 31 for n in range(32)]
    elif span >= 64:
        starts = [first[0], first[0] + span // 3, first[0] + 2 * span // 3, last[0] - 15]
    else:
        starts = [first[0]]
    previous = -1
    cells_sql = "row_json" if include_cells else "NULL"
    for start in starts:
        for num, raw, cells in db.execute(
            f"SELECT excel_row_num,row_text,{cells_sql} FROM sheet_rows WHERE sheet_id=? "
            "AND excel_row_num>=? ORDER BY excel_row_num LIMIT ?",
            (sid, start, 64 // len(starts)),
        ):
            if num > previous:
                yield num, raw, cells
                previous = num


@lru_cache(maxsize=384)
def _ranking_headers(headers):
    """Un extracto puede abreviar las columnas de una matriz más extensa."""
    cols = _columns(headers).copy()
    aliases = {
        "amount": {"valor", "valor cop", "monto", "importe", "cuantia"},
        "reference": {"documento de compra", "id contrato", "id convenio"},
        "party": {"nombre", "razon social", "nombre completo"},
    }
    names = tuple(flat(h) for h in headers)
    for field, forms in aliases.items():
        if field == "party" and "reference" not in cols:
            continue
        indexes = {i for i, h in enumerate(names) if h in forms}
        if indexes:
            cols[field] = indexes.union(cols.get(field, ()))
    return cols


def _ranking_bonus(text, cols, size):
    """Compatibilidad de un listado; la dimensión nunca acredita un top ni un total."""
    if not ({"amount", "paid"} & cols.keys() and {"reference", "party"} & cols.keys()):
        return 0
    limit = _LIMIT.search(text)
    if not limit:
        return 3
    n = int(limit[1])
    # Un agrupamiento puede enumerar varios contratos para un mismo proveedor.
    margin = max(1, n // 10)
    if _BY_PARTY.search(text) and n + margin < size <= 5 * n:
        return 17
    return 13 if abs(n - size) <= margin else 3


def _party_score(text, value):
    """Afinidad de una celda de contraparte. No constituye un vínculo contractual."""
    cell = flat(str(value or ""))
    if (
        len(cell) < 3
        or cell.isdigit()
        or cell
        in {
            "sin dato",
            "no aplica",
            "entidad",
            "pendiente",
            "empresa",
            "persona natural",
            "persona juridica",
            "contratista",
            "contraparte",
        }
    ):
        return 0
    if f" {cell} " in f" {text} ":
        return 24
    # Variantes territoriales solo para localizar candidatos a revisión.
    for a, b in (("departamento de ", "gobernacion de "), ("municipio de ", "alcaldia de ")):
        for label, other in ((a, b), (b, a)):
            if cell.startswith(label) and f" {other}{cell[len(label) :]} " in f" {text} ":
                return 18
    if "entidades nacionales" in text and "nacional" in cell.split():
        return 7
    return 0


def _populated_fields(focus, data):
    """Rótulos y números sueltos en observaciones no bastan para elegir importes."""
    return frozenset(
        k
        for k, names in focus.items()
        if any(
            parse_amount(data.get(h)) is not None
            if k in {"amount", "paid"}
            else data.get(h) is not None and str(data[h]).strip()
            for h in names
        )
    )


def _named_examples(db, selected, query):
    """Hasta 24 filas extra fuera de la muestra uniforme, en hojas ya autorizadas."""
    phrases = list(dict.fromkeys(flat(m[1]) for m in _NAMED.finditer(query)))[:4]
    # Los términos se normalizan antes de formar expresiones FTS y se pasan como parámetros.
    expr = " OR ".join(f'"{p}"' for p in phrases if len(p) >= 4 and len(p.split()) <= 8)
    if not expr or not selected:
        return {}
    try:
        rows = db.execute(
            """
            SELECT r.sheet_id,r.excel_row_num,r.row_text,r.row_json
            FROM rows_fts f CROSS JOIN sheet_rows r
            ON f.sheet_id=r.sheet_id AND f.excel_row_num=r.excel_row_num
            WHERE rows_fts MATCH ? AND f.sheet_id IN (SELECT value FROM json_each(?))
            ORDER BY f.rowid LIMIT 24
            """,
            (expr, json.dumps(selected)),
        ).fetchall()
    except sqlite3.OperationalError:
        # Almacenes de prueba o versiones sin FTS conservan el muestreo normal.
        return {}
    extra = {}
    for sid, num, raw, cells in rows:
        # La pista textual no sustituye la fila vigente ni identifica a una persona.
        extra.setdefault(sid, []).append((num, raw, cells))
    return extra


def suggested_rows(master, db, query, authorized, *, execution=None):
    """Busca esquemas complementarios dentro de los libros de control autorizados.

    Los ejemplos son filas reales. Jamás se obtiene un total sumando estos ejemplos.
    """
    plan = route(query)
    if not plan.matrix or plan.specific:
        return {}
    ids = {
        did: sha
        for did, sha in master.execute(
            "SELECT doc_id,sha256 FROM documents WHERE lane='tabular' "
            "AND sensitivity='control_matrix' "
            "AND extract_status='ready'"
        )
        if did in authorized
    }
    if not ids:
        return {}
    text = flat(query)
    intents = execution_schemas(text) if execution is not None else ()
    supports = {}
    # Los catálogos anteriores a la marca de truncado conservan la ruta ordinaria.
    if intents and not any(
        col[1] == "truncated" for col in db.execute("PRAGMA table_info(workbook_sheets)")
    ):
        intents = ()
    tokens = _terms(text)
    requested = set(plan.fields) - {"legal", "history", "copies", "count"}
    ranked = _ranked(text)
    named = "party" in requested and _party_focus(query, text)
    focused = ranked or named or ("amount" in requested and bool(_PLURAL.search(text)))
    choices = []
    # Tratamos los indicadores sí/no como ejemplos, nunca como recuentos.
    predicate = bool(re.search(r"\b(?:cuantos?|cuantas?|cuales|coinciden?|superan?)\b", text))
    expected = "no" if re.search(r"\b(?:sin|no|carecen)\b", text) else "si"
    for sid, did, name, raw, file, sha, size in db.execute(
        """
        SELECT s.sheet_id,s.doc_id,s.sheet_name,s.columns_json,b.filename,b.sha256,s.row_count
        FROM workbook_sheets s JOIN workbooks b USING(doc_id)
        WHERE s.doc_id IN (SELECT value FROM json_each(?)) AND s.row_count>0
        ORDER BY s.doc_id,s.sheet_index""",
        (json.dumps(sorted(ids)),),
    ):
        if ids.get(did) != sha:
            continue
        features = _sheet_features(name, file, raw)
        if not features:
            continue
        title, headers, all_headers, cols, words = features
        for schema in intents:
            if schema.purpose == "shortlist":
                limit = _LIMIT.search(text)
                if not ranked or not limit or _BY_PARTY.search(text) or "juridicas" in text:
                    continue
                target = int(limit[1])
                if abs(target - size) > max(1, target // 10):
                    continue
            groups = match(schema, headers, flat)
            if (
                not groups
                or db.execute(
                    "SELECT truncated FROM workbook_sheets WHERE sheet_id=?", (sid,)
                ).fetchone()[0]
                != 0
            ):
                continue
            number = pick_example(schema, groups, _examples(db, sid), flat, text)
            if number is not None:
                key = sid, number
                supports[key] = (did, 200, [])
                execution[key] = schema.purpose
        if focused:
            cols = _ranking_headers(headers)
        fields = frozenset(requested.intersection(cols))
        overlap = tokens & words
        if not fields and not overlap:
            continue
        topical = sum(
            1
            for k in overlap
            if k not in {"interadministrativo", "entidade", "contratista", "contraparte"}
        )
        score = len(fields) * 2.5 + min(9, topical) * 1.25 + min(10, len(overlap)) * 0.4
        if ranked:
            score += _ranking_bonus(text, cols, size)
        if named and "party" in fields:
            score += 4
            if "valor acumulado" in text and "valor acumulado" in all_headers:
                score += 12
        if "interadministrativ" in text or "convenio" in text:
            if "interadministra" in all_headers or "convenio" in title:
                score += 3.5
        if "prestacion de servicios" in text or "personas naturales" in text:
            if "interadministrativ" in all_headers:
                score -= 4
            if (
                "prestacion de servicios" in title + " " + all_headers
                or "personas naturales" in all_headers
            ):
                score += 4
        if "changes" in requested:
            score += min(5, len(cols.get("changes", ()))) * 0.75
        if re.search(r"\b(?:consolidada|consolidado|entrega)\b", title):
            score += 0.8
        if re.search(r"\b(?:pendientes|revision|control interno|cambios|reparto)\b", title):
            score -= 2
        if score >= 2:
            related = frozenset(
                key for key in headers if predicate and (tokens & _terms(flat(key)))
            )
            focus = {
                k: tuple(headers[i] for i in cols[k])
                for k in fields
                if ranked or (named and k == "party") or (focused and k == "amount")
            }
            choices.append((score, sid, did, all_headers, fields, related, focus, size))
    # Seleccionar valores presentes de los campos solicitados en vez de repetir
    # los primeros renglones, que pueden estar vacíos o ser notas de diligenciamiento.
    rows = {}
    seen = Counter()
    schemas = Counter()
    selected = sorted(choices, key=lambda item: (-item[0], item[1]))[:14]
    large = [sid for _, sid, _, _, _, _, focus, size in selected if "party" in focus and size > 64]
    extras = _named_examples(db, large, query) if named and large else {}
    for score, sid, did, schema, fields, related, focus, _ in selected:
        if seen[did] >= 4:
            continue
        options = []
        samples = _examples(db, sid, include_cells=bool(related or focus))
        other_fields = fields.difference(focus)
        visited = set()
        for num, raw, cells in chain(samples, extras.get(sid, ())):
            if num in visited:
                continue
            visited.add(num)
            # Leer siempre la fila vigente. No conservar en memoria celdas extensas.
            small = len(raw or "") <= 4096
            features_for = _sample_features if small else _sample_features.__wrapped__
            body, terms = features_for(raw)
            if not body or text[:110] in body and len(text) > 110:
                continue
            matches_for = _sample_matches if small else _sample_matches.__wrapped__
            data = json.loads(cells) if related or focus else {}
            cover = matches_for(body, other_fields)
            if focus:
                cover |= _populated_fields(focus, data)
            hits = terms & tokens
            if not hits and not cover:
                continue
            value = score + len(cover) * 2 + min(len(hits), 10) + min(len(body), 1000) / 2000
            affinity, identity = 0, ""
            if named:
                for key in focus.get("party", ()):
                    score_for_party = _party_score(text, data.get(key))
                    if score_for_party > affinity:
                        affinity = score_for_party
                        identity = flat(str(data[key]))
            value += affinity
            if related:
                # Relevancia de la columna, sin dar valor probatorio a una muestra.
                matches = [
                    len(tokens & _terms(flat(key)))
                    for key in related
                    if key in data and flat(str(data[key])) == expected
                ]
                value += min(6, max(matches, default=0) * 2.0)
            options.append((value, num, cover, affinity, identity))
        if not options:
            continue
        value, num, cover, affinity, identity = max(options, key=lambda obj: (obj[0], -obj[1]))
        # Las versiones de una plantilla siguen accesibles detrás de los esquemas complementarios.
        rows[sid, num] = (did, value / (1 + 0.55 * schemas[schema]), sorted(cover))
        if affinity and predicate and seen[did] < 3:
            # Una consulta plural puede nombrar varias contrapartes en la misma hoja.
            others = [o for o in options if o[4] != identity and o[3] >= 18]
            if others:
                alt, n, alt_cover, _, _ = max(others, key=lambda obj: (obj[0], -obj[1]))
                rows[sid, n] = (did, alt / (1 + 0.55 * schemas[schema]), sorted(alt_cover))
                seen[did] += 1
        schemas[schema] += 1
        seen[did] += 1
    return {**rows, **supports}


def prioritize_supports(query, candidates):
    """Un pasaje orientador solo desempata, sin desplazar el vínculo exacto o su prueba."""
    plan = route(query)
    if not plan.contract or not plan.fields or not candidates:
        return
    aliases = {
        "payment_record": "comprobante_egreso",
        "ejecucion_financiera": "informe_supervision",
        "financial_report": "informe_supervision",
        "informe": "informe_supervision",
        "minuta": "contrato",
        "adicion_otrosi": "modificaciones",
        "prorroga": "modificaciones",
        "acta_liquidacion": "liquidacion",
        "acta_inicio": "acta_inicio",
    }

    def priority(candidate):
        meta = candidate.get("retrieval_metadata", {})
        if meta.get("coverage_priority"):
            return 0
        if meta.get("contract_match") in {"exact", "linked", "project_only"}:
            return 1
        if meta.get("is_external_case_antecedent") or candidate.get("category") in {
            "historical_petition",
            "historical_response",
            "previous_response",
        }:
            return 4
        role = meta.get("dossier_role") or meta.get("doc_family")
        source = aliases.get(role, role)
        fields = [k for k in plan.fields if source in BY_NAME[k].sources]
        if fields and not candidate.get("needs_review"):
            quote = flat(candidate.get("quote"))
            if any(BY_NAME[k].pattern.search(quote) for k in fields):
                meta["routed_fields"] = fields
                return 2
        return 3

    candidates.sort(key=priority)
