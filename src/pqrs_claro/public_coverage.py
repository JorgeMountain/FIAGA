"""Auditar solicitudes ausentes y contrastes, sin usar la consulta como evidencia."""

import re
from typing import Literal

from pydantic import StrictInt

from .models import StrictModel
from .request_parts import numbered_blocks
from .request_requirements import build_requirements

_NOTE = re.compile(
    r"\b(?:nota|orientaci[oó]n|ficha|afirmaci[oó]n|comunicado|aviso|mensaje)\b"
    r"[^«“\"?]{0,140}(?:«([^»]+)»|“([^”]+)”|\"([^\"]+)\")", re.I,
)


class PartCheck(StrictModel):
    apartado: StrictInt
    unidades: list[StrictInt]
    estado: Literal["respondido", "reserva", "omitido"]


Relation = Literal["coincide", "contradice", "parcial", "indeterminada", "no_aplica"]


_PARTS = """
Evalúa también cada apartado solicitado, incluso si se omitió por completo. Devuelve
apartados en el orden dado con los números de las unidades que lo atienden. Respondido
exige contestar todos sus puntos, incluidas excepciones. Reserva significa que se
identifica precisamente la parte faltante y qué constancia la probaría. Omitido si
falta algún punto sin esa explicación. No des crédito por el mero número del apartado.
Una unidad puede atender varios apartados solo si su texto los contesta expresamente.
Un inciso que solo precisa el alcance se verifica junto al asunto al que se refiere.
"""

COVERAGE = _PARTS + """\
Si hay nota, evalúa primero nota_segun_citas comparando literalmente lo que sostiene
con las citas. Compara permiso y prohibición, negación, umbral y condiciones. Después,
en nota_segun_respuesta, clasifica la conclusión que el borrador da sobre la misma nota.
Usa coincide, contradice, parcial si solo coincide en parte o indeterminada si no hay
base. Si omite el contraste, marca el apartado omitido. Si dice que coincide pero
explica lo contrario, marca la unidad contradicho y corrige la conclusión en ajuste.
Sin nota usa no_aplica en ambos campos.
"""

NOTE_COVERAGE = _PARTS + """
Hay una nota citada por el usuario. Compara DOS veces la misma proposición de la nota.
Primero lee exclusivamente las citas. En evidencias_sobre_nota indica si confirman
la tesis de la nota, la refutan, acreditan una mezcla de aciertos y errores o faltan
datos. Una condición que cambia un permiso, plazo o umbral refuta la tesis alterada.
Después lee la respuesta. En postura_del_borrador indica qué hace el borrador con
la NOTA DEL USUARIO. No juzgues en ese campo si el borrador está bien respaldado.
Si dice que la nota es incompatible con la norma, elige rechaza_la_nota, aunque la
explicación sea correcta. Si valida toda la nota elige acepta_la_nota. Clasifica el
acuerdo parcial, la reserva y la ausencia de contraste por separado. Si afirma que
la nota es cierta y luego explica lo contrario, marca contradiccion_interna, juicio
contradicho y propone la corrección solo en la unidad correspondiente.
En unidad_de_contraste indica el número de la unidad que declara esa postura, o 0
si no se expresa. Ninguna premisa de la nota es evidencia de un hecho.
"""

EvidencePosition = Literal["confirman_tesis", "refutan_tesis", "mixtas", "insuficientes"]
DraftPosition = Literal[
    "acepta_la_nota", "rechaza_la_nota", "acepta_en_parte", "reserva", "omite",
    "contradiccion_interna",
]

_MATCH = {
    "confirman_tesis": "acepta_la_nota",
    "refutan_tesis": "rechaza_la_nota",
    "mixtas": "acepta_en_parte",
    "insuficientes": "reserva",
}

RESERVATIONS = """
En apartados_reservados lista una vez y en orden los números de los apartados para
los que el texto reconoce específicamente sus límites y cómo se podrían verificar.
No cuentes una respuesta genérica que omita alguno de los asuntos. Una precisión de
alcance puede compartir la misma reserva y constancia con su asunto.
"""


def requests(question):
    """La redacción sigue recibiendo el original, no etiquetas de evaluación."""
    blocks = numbered_blocks(question)
    note = _NOTE.search(question)
    if len(blocks) == 1 and not note:
        parts = build_requirements({"description": question})
        if len(parts) > 1:
            blocks = tuple(p["text"] for p in parts)
    if len(blocks) == 1 and not note:
        return {}
    return dict(apartados=[dict(apartado=i, solicitud=text) for i, text in enumerate(blocks, 1)],
                nota=next((x for x in note.groups() if x), "") if note else "")


def audit(data, result, log, state):
    """Los enlaces de cobertura nunca sustituyen la verificación de afirmaciones."""
    parts = result["apartados"]
    if [p["apartado"] for p in parts] != [p["apartado"] for p in data["apartados"]]:
        return [dict(n=0, code="incomplete_request_check")]
    issues = []
    for part in parts:
        i, units, status = part["apartado"], part["unidades"], part["estado"]
        if (len(set(units)) != len(units)
                or any(n < 1 or n > len(log) for n in units)):
            issues.append(dict(n=0, code="invalid_request_links", part=i))
            continue
        for n in units:
            log[n - 1].setdefault("parts", []).append(dict(part=i, status=status))
        if status == "omitido" or not units:
            issues.append(dict(n=0, code="omitted_request", part=i))
        elif status == "reserva" and state == "completa":
            issues.append(dict(n=0, code="unresolved_request", part=i))
        elif status == "respondido" and not any(
            log[n - 1]["aliases"] and log[n - 1]["verdict"] != "limite" for n in units
        ):
            issues.append(dict(n=0, code="unsupported_request", part=i))
    if data["nota"]:
        source = result["evidencias_sobre_nota"]
        conclusion = result["postura_del_borrador"]
        index = result["unidad_de_contraste"]
        if not 1 <= index <= len(log) or conclusion == "omite":
            issues.append(dict(n=0, code="missing_contrast"))
        else:
            target = log[index - 1]
            target["contrast"] = dict(citations=source, answer=conclusion)
            if _MATCH[source] != conclusion:
                issues.append(dict(n=0, code="contradictory_conclusion"))
            elif conclusion == "reserva":
                if state == "completa":
                    issues.append(dict(n=0, code="unresolved_contrast"))
            elif not target["aliases"] or target["verdict"] == "limite":
                issues.append(dict(n=0, code="unsupported_contrast"))
    return issues
