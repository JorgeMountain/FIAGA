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


COVERAGE = """
Evalúa también cada apartado solicitado, incluso si se omitió por completo. Devuelve
apartados en el orden dado con los números de las unidades que lo atienden. Respondido
exige contestar todos sus puntos, incluidas excepciones. Reserva significa que se
identifica precisamente la parte faltante y qué constancia la probaría. Omitido si
falta algún punto sin esa explicación. No des crédito por el mero número del apartado.
Una unidad puede atender varios apartados solo si su texto los contesta expresamente.
Un inciso que solo precisa el alcance se verifica junto al asunto al que se refiere.
Si hay nota, evalúa primero nota_segun_citas comparando literalmente lo que sostiene
con las citas. Compara permiso y prohibición, negación, umbral y condiciones. Después,
en nota_segun_respuesta, clasifica la conclusión que el borrador da sobre la misma nota.
Usa coincide, contradice, parcial si solo coincide en parte o indeterminada si no hay
base. Si omite el contraste, marca el apartado omitido. Si dice que coincide pero
explica lo contrario, marca la unidad contradicho y corrige la conclusión en ajuste.
Sin nota usa no_aplica en ambos campos.
"""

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
    source, conclusion = result["nota_segun_citas"], result["nota_segun_respuesta"]
    if data["nota"]:
        log[0]["contrast"] = dict(citations=source, answer=conclusion)
        if "no_aplica" in (source, conclusion):
            issues.append(dict(n=0, code="missing_contrast"))
        elif source != conclusion:
            issues.append(dict(n=0, code="contradictory_conclusion"))
    return issues
