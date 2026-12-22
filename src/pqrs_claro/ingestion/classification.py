"""Clasificación local de evidencia. La clasificación no certifica contenido ni vigencia."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..corpus_entities import fold_ascii


def _flat(text):
    return re.sub("[^a-z0-9]+", " ", fold_ascii(text.lower())).strip()


def _match(rule):
    return re.compile(r"\b(?:" + rule + r")\b")


# Primero la función del documento, después el objeto del que trata.
_ANSWER = _match(
    r"(?:respuesta|contestacion|alcance a la respuesta) (?:a |al |de |del )?"
    r"(?:(?:su|la|el|un) )?(?:solicitud|oficio|comunicacion|requerimiento|radicado|"
    r"derecho de peticion|peticion|queja|reclamo|pqr\w*)|"
    r"(?:damos|dar|doy) respuesta a (?:su|la|el)|respuesta p\s*q\s*r\s*s"
)
_INCOMING = _match(
    r"interpongo (?:esta )?peticion|(?:presento|formulo|ejerc\w*|invoco) "
    r"(?:el |un |mi )?(?:derecho de peticion|queja|peticion|reclamo)|"
    r"respetuosamente solicito|solicito (?:que )?se me (?:informe|entregue|remita)|"
    r"peticion (?:recibida|inicial)|pqr\w* (?:recibida|entrante)"
)
_PETITION = _match(r"derecho de peticion|pqr\w*|queja|reclamo|peticionari[oa]")
_SENSITIVE = _match(
    r"historia clinica|historia ocupacional|diagnostico medico|incapacidad medica|"
    r"historia laboral|desprendible de (?:pago|nomina)|certifica\w* bancaria|"
    r"cuenta (?:corriente|de ahorros) (?:n\w* )?(?:\d ){0,5}\d{6,}|"
    r"(?:anexo|adjunto|copia) (?:de )?(?:mi |la )?cedula de ciudadania|"
    r"hoja de vida (?:funcion|persona natural|formato unico)|"
    r"informacion (?:estrictamente confidencial|de caracter reservado)|"
    r"proceso disciplinario|historia academica|datos (?:clinicos|sensibles del paciente)"
)
_CONTACT = _match(
    r"cedula (?:de ciudadania )?(?:n\w* )?\d{4,}|notificaciones personales|"
    r"domiciliad[oa] en|mi direccion|correo personal|celular \d{4,}"
)
_RULES = [
    ("liquidacion", "liquidacion", r"(?:acta (?:de )?)?liquidacion|paz y salvo contractual"),
    (
        "suspension",
        "suspension",
        r"acta (?:de )?(?:suspension|reinicio|reanudacion)|suspension del contrato",
    ),
    ("modificacion", "prorroga", r"prorrog\w*|ampliacion (?:de |del )?plazo"),
    (
        "modificacion",
        "adicion_otrosi",
        r"otrosi\w*|otro si|adicion(?:al)? (?:n|al|de|a|contrato)|"
        r"modificatorio|modificacion (?:al |del )?(?:contrato|convenio)",
    ),
    ("inicio", "acta_inicio", r"acta (?:de )?(?:inicio|iniciacion)|orden de inicio"),
    ("terminacion", "acta", r"acta (?:de )?(?:finalizacion|terminacion|recibo|entrega|cierre)"),
    (
        "supervision",
        "informe",
        r"informe (?:de |del )?(?:supervis\w*|interventor\w*|ejecucion|avance|seguimiento)",
    ),
    (
        "comprobante",
        "factura_pago",
        r"comprobante (?:de )?(?:pago|egreso|giro|transferencia)|"
        r"soporte (?:de )?(?:pago|giro)|orden de pago|recibo de caja",
    ),
    ("factura", "factura_pago", r"factura (?:de venta|electronica|n\w*)"),
    ("acta", "acta", r"actas?"),
    ("directriz", "oficio_comunicacion", r"circular|directriz|lineamientos?"),
    ("oficio", "oficio_comunicacion", r"oficio|comunicacion oficial|cordial saludo"),
    ("contrato", "minuta", r"convenios?|contratos?|minutas?|interadministrativ\w+"),
    ("informe", "informe", r"informes?"),
]
_PATTERNS = [(label, role, _match(expr)) for label, role, expr in _RULES]


@dataclass(frozen=True)
class Decision:
    label: str
    role: str
    basis: str
    restricted: bool = False
    review: bool = False


def classify_evidence(name, header="", *, correspondence=False, restricted=False):
    """Prioriza la dirección de una comunicación frente a los contratos mencionados."""
    filename, body = _flat(name[:600]), _flat(header[:7000])
    lead = body[:1800]
    both = filename + " " + lead
    if restricted or _SENSITIVE.search(filename) or _SENSITIVE.search(body):
        return Decision("reservado", "soporte", "restriccion", True, True)
    answer = _ANSWER.search(both)
    incoming = _INCOMING.search(both)
    if incoming or (not answer and _PETITION.search(filename)):
        return Decision("peticion", "peticion_pqrs", "remitente", True, True)
    if (correspondence or _PETITION.search(both)) and _CONTACT.search(body):
        return Decision("reservado", "soporte", "datos_personales", True, True)
    if answer:
        if not _ANSWER.search(lead):
            return Decision("oficio", "oficio_comunicacion", "nombre", review=True)
        return Decision("respuesta", "oficio_comunicacion", "respuesta_explicita", review=True)
    if _PETITION.search(lead):
        return Decision("correspondencia", "soporte", "direccion_ambigua", True, True)
    # El objeto de un informe o de un oficio puede aludir a un convenio ajeno.
    for origin, probe in (("encabezado", lead[:420]), ("nombre", filename), ("texto", lead)):
        for label, role, rule in _PATTERNS:
            if rule.search(probe):
                return Decision(label, role, origin, review=origin != "encabezado")
    return Decision(
        "correspondencia" if correspondence else "sin_precisar", "soporte", "sin_senal", review=True
    )


_RADICADO = re.compile(
    r"\b(radicado|pqrs?|otrs|ticket|derecho de peticion)[\s_]*"
    r"(?:(?:numero|nro|no|n[º°])\.?\s*)?[:# _-]*"
    r"([0-9]{6,20}(?:-[0-9]{1,6})?)(?![\d-])",
    re.I,
)


def explicit_case_reference(title, header):
    """Solo una referencia explícita, sin inferir que dos oficios constituyen un caso."""
    refs = {
        (kind.lower(), code)
        for kind, code in _RADICADO.findall(fold_ascii(title[:600] + "\n" + header[:3000]))
    }
    return next(iter(refs)) if len(refs) == 1 else None
