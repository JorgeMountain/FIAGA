"""Esquemas de ejecución contractual. Sus filas orientan el cotejo, sin inferir totales."""

import json
import re
from dataclasses import dataclass

from .tabular_engine import parse_amount


@dataclass(frozen=True)
class Schema:
    purpose: str
    signals: tuple[str, ...]
    columns: tuple[str, ...]
    numeric: int | None = None


_REPORT = r"\binformes?\b"
_PAYMENT = r"\b(?:pagos?|pagad[oa]s?|desembolso\w*)\b"
_SUSPENSION = r"\bsuspen(?:sion\w*|did\w*|der)\b"
_PUBLISH = r"\b(?:publica(?:cion\w*|d\w*|r\w*)|publico en (?:el )?secop|carga\w*)\b"
_SCHEMAS = (
    Schema(
        "publication",
        (r"\bsecop\b", _PUBLISH, r"\b(?:archivos?|documentos?|informes?)\b"),
        (r"^(?:documento|archivo) (?:en )?secop\b", r"^fecha (?:de )?(?:carga|publicacion)\b"),
    ),
    Schema(
        "publication_date",
        (r"\bsecop\b", _PUBLISH, r"\b(?:fechas?|dias|plazo)\b"),
        (r"^fecha (?:de )?publicacion\b", r"^(?:objeto|numero del (?:contrato|convenio))\b"),
    ),
    Schema(
        "bids",
        (r"\b(?:oferentes|proponentes)\b", r"\b(?:habilitados|presentados)\b"),
        (
            r"\b(?:oferentes|proponentes) habilitados\b",
            r"\b(?:oferentes|proponentes) presentados\b",
        ),
        0,
    ),
    Schema(
        "procurement",
        (r"\bmodalidad\b", r"\bcausal\b", r"\b(?:contratante|recibido|operacion)\b"),
        (
            r"^modalidad (?:y )?causal\b",
            r"^entidad contratante\b",
            r"^valor (?:inicial|recibido)\b",
        ),
        2,
    ),
    Schema(
        "staff_execution",
        (r"\b(?:ejecucion|ejecutad\w*)\b", r"\bcontratistas vinculados\b"),
        (
            r"^valor ejecutado con contratistas\b",
            r"^entidad contratante\b",
            r"^(?:n|no|numero)\b",
        ),
        0,
    ),
    Schema(
        "subcontract",
        (r"\b(?:ejecucion|ejecutad\w*)\b", r"\b(?:subcontrat\w*|terceros|personal de planta)\b"),
        (r"^valor (?:ejecutado mediante|subcontratado)\b", r"^(?:objeto|entidad contratante)\b"),
        0,
    ),
    Schema(
        "shortlist",
        (
            r"\b(?:mayor\w*|menor\w*|mas alt\w*|top)\b",
            r"\b(?:contratos|pedidos)\b",
            r"\b(?:valor|monto|importe)\b",
        ),
        (
            r"^(?:valor|importe|monto)$",
            r"^(?:n|no|numero) (?:del? )?(?:contrato|pedido)$",
            r"^nombre\b",
        ),
        0,
    ),
    Schema(
        "suspended_payment",
        (_SUSPENSION, _PAYMENT),
        (
            r"^(?:fecha )?(?:de )?inicio (?:de )?(?:la )?susp",
            r"^(?:fecha )?(?:de )?fin (?:de )?(?:la )?susp",
            r"^(?:doc\w*|comprobante|fecha) (?:de )?pago",
        ),
    ),
    Schema(
        "procedure",
        (r"\b(?:suspension\w*|suspendid\w*|termin\w+ anticip\w+|cedid\w*|cesion\w*)",),
        (r"^tipo (?:de )?(?:tramite|novedad)\b", r"^fecha (?:de )?ini"),
    ),
    Schema(
        "approval",
        (_REPORT, _PAYMENT, r"\b(?:aval\w*|aprob\w*|previo|anterior)"),
        (
            r"^fecha (?:del? )?informe\b",
            r"^(?:revision (?:del? )?)?(?:aval|aprobacion)\b",
            r"^(?:doc\w*|comprobante|fecha) (?:de )?pago\b",
        ),
    ),
    Schema(
        "report",
        (_REPORT, r"\b(?:actividades|supervision|interventoria|ejecucion|honorarios)\b"),
        (r"^fecha (?:del? )?informe\b", r"^(?:interventor|honorarios|supervisor)\b"),
    ),
    Schema(
        "payment_date",
        (_PAYMENT, r"\bfechas?\b", _REPORT),
        (r"^fecha (?:de )?pago\b", r"^(?:comprobante|importe|fecha programada)\b"),
    ),
    Schema(
        "expenses",
        (r"\b(?:viaticos?|gastos? de viaje|bonificaciones|gastos? adicionales)\b",),
        (
            r"^(?:valor|importe)(?: informado| del gasto)?\b",
            r"^(?:acto|fecha del acto)\b",
            r"^(?:crp|concepto) del gasto\b",
        ),
        0,
    ),
    Schema(
        "paid",
        (
            r"\b(?:valor|total|importe|monto)\b",
            r"\bpagad[oa]s?\b",
            r"\b(?:vigencia\w*|anual\w*|tipolog\w*)",
        ),
        (
            r"^(?:valor|importe|monto) (?:total )?pagado\b",
            r"^(?:tipologia|tipo (?:de )?contrato|vigencia)\b",
        ),
        0,
    ),
    Schema(
        "program",
        (
            r"\b(?:programas?|raciones|cupos)\b",
            r"\b(?:beneficiari\w*|aliment\w*|primera infancia|raciones)\b",
        ),
        (r"^programa\b", r"^beneficiarios? (?:contratados?|atendidos?)\b"),
    ),
    Schema(
        "purchasing_plan",
        (r"\bplan anual de (?:compras|adquisiciones)\b",),
        (r"\bplan anual de (?:compras|adquisiciones)\b",),
    ),
    Schema(
        "object",
        (
            r"\bobjeto\b",
            r"\b(?:comunicaciones|redes sociales|prensa|fotografia|audiovisual|eventos)\b",
        ),
        (
            r"\b(?:columna \w+ objeto|objeto (?:de )?comunicaciones)\b",
            r"^objeto (?:del? )?contrato\b",
        ),
    ),
)


def schemas(query):
    """Entrada normalizada. Evitar desviar consultas de normas hacia ejemplos de contratos."""
    if re.search(r"\b(?:articulo|reglamento|normativa|normas?)\b", query) and not re.search(
        r"\b(?:por|para) cada (?:convenio|contrato|pedido)\b", query
    ):
        return ()
    return tuple(s for s in _SCHEMAS if all(re.search(sig, query) for sig in s.signals))


def match(schema, headers, flat):
    groups = tuple(
        tuple(h for h in headers if len(h) <= 210 and re.search(pattern, flat(h)))
        for pattern in schema.columns
    )
    return groups if all(groups) else None


def pick_example(schema, groups, examples, flat, query):
    # Una bandera afirmativa de una columna genérica por sí sola no dice cuál era el objeto.
    options = []
    for number, raw, cells in examples:
        data = json.loads(cells)
        if len(query) > 110 and query[:110] in flat(raw):
            continue
        values = []
        for i, keys in enumerate(groups):
            value = next(
                (
                    data[k]
                    for k in keys
                    if k in data
                    and data[k] is not None
                    and flat(str(data[k]))
                    not in {"", "n a", "na", "no aplica", "pendiente", "sin dato"}
                    and (i != schema.numeric or parse_amount(data[k]) is not None)
                ),
                None,
            )
            if value is None:
                break
            values.append(flat(str(value)))
        if len(values) != len(groups):
            continue
        if schema.purpose == "object" and (
            values[0] != "si"
            or not re.search(
                r"\b(?:comunica\w*|prensa|redes sociales|periodis\w*|audiovisual\w*|"
                r"fotograf\w*|diseno grafico|relaciones publicas|eventos?|logistica)\b",
                values[1],
            )
        ):
            continue
        # Favorecer el renglón con cobertura de ambas magnitudes, si las hay.
        priority = sum(
            1
            for keys in groups
            for k in keys
            if data.get(k) is not None
            and flat(str(data[k])) not in {"", "n a", "na", "no aplica", "pendiente", "sin dato"}
        )
        if schema.purpose == "purchasing_plan":
            expected = "no" if re.search(r"\b(?:no|sin)\b", query) else "si"
            priority = int(values[0] == expected)
        if schema.purpose in {"procurement", "staff_execution"}:
            priority += sum(
                1 for term in values[1].split() if len(term) >= 5 and term in query.split()
            )
        if schema.purpose == "procedure":
            if re.search(r"\bsuspen", query) and values[0].startswith("susp"):
                priority += 1
            if re.search(r"\btermin", query) and values[0].startswith("termin"):
                priority += 1
        options.append((priority, -number))
    return -max(options)[1] if options else None
