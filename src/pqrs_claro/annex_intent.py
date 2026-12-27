"""Identificar el entregable de cada punto sin trasladar encargos entre solicitudes."""

import re
from dataclasses import dataclass

from .source_documents import delivery_document_target
from .source_scope import _plain_lexical_text

_ORDER = (
    r"solicito|requiero|necesito|pido|quiero|remit(?:ir|an?)|env(?:iar|ien?)|present(?:ar|en?)|"
    r"entreg(?:ar|uen?)|elabor(?:ar|en?)|aport(?:ar|en?)|adjunt(?:ar|en?)|anex(?:ar|en?)|"
    r"facilit(?:ar|en?)|prepar(?:ar|en?)|gener(?:ar|en?)|suministr(?:ar|en?)|"
    r"compart(?:ir|an?)|consolid(?:ar|en?)|relacion(?:ar|en?)|discrimin(?:ar|en?)|"
    r"inclu(?:ir|yan?)|desglos(?:ar|en?)"
)
_FORMAT = re.compile(
    r"\b(?:xlsx|excel|formato tabular|hoja de calculo|matriz|tabla|cuadro|listado|"
    r"desglose|desglosad[oa]s?|desagreg\w*|discriminad[oa]s?|discriminando|"
    r"consolidado|relacion (?:detallada |completa )?de)\b"
)
_REPORT = re.compile(
    r"\b(?:(?:informe|analisis|reporte|estudio) comparativo|comparacion (?:de|entre))\b"
)
_BUDGET = re.compile(r"\b(?:presupuest\w*|rubros?|partidas?|apropiaciones|ejecucion financiera)\b")
_NEGATIVE = re.compile(
    r"\b(?:sin (?:necesidad de )?|no (?:se )?(?:requi\w*|solicit\w*|quiero|necesito|pido|"
    r"remit\w*|inclu\w*|adjunt\w*|entreg\w*|anex\w*|envie\w*|es necesario) )"
    r"[^.;,\n]*\b(?:anex\w*|adjunt\w*|archivos?|copias?|listado|tabla|cuadro|"
    r"matriz|excel|xlsx|documentos?|informe|desglose)\b"
)


@dataclass(frozen=True)
class AnnexIntent:
    original: bool
    formats: tuple[str, ...]
    inventory: bool
    certified: bool


def _asks_for(clause, pattern):
    for match in pattern.finditer(clause):
        prefix = clause[: match.start()]
        if re.search(
            r"\b(?:segun|conforme a|de acuerdo con|respecto de|sobre|de|del) "
            r"(?:(?:la|el) )?$",
            prefix,
        ):
            continue
        if re.search(
            r"\b(?:existe|existencia|consultar|contiene|aportado|remitido|"
            r"mencionado|anterior|obtener|descargar|verificar si)\b",
            prefix,
        ):
            continue
        if (
            re.search(rf"\b(?:{_ORDER})\b", prefix)
            or re.fullmatch(r"\s*(?:\d+[.)] )?(?:(?:un|una|el|la|en) )?", prefix)
            or re.search(r"\b(?:en|mediante|como) (?:format[o] )?(?:(?:un|una) )?$", prefix)
            and re.search(r"\b(?:informe|indique|explique|detalle|presente|liste|senale)\b", prefix)
            or match.group() == "discriminando"
            and re.search(r"\b(?:indique|informe)\b", prefix)
        ):
            return True
    return False


def annex_intent(request):
    text = " ".join(_plain_lexical_text(request["description"]).split())
    negative = _NEGATIVE.search(text)
    affirmative = _NEGATIVE.sub("", text)
    table = report = False
    for clause in re.split(
        rf"[;!?]|\.(?=\s|$)|\b(?:y|e|ademas|tambien) (?=(?:{_ORDER})\b)", affirmative
    ):
        if re.search(r"\b(?:copias?|original(?:es)?)\b", clause) and not re.search(
            r"\b(?:elabor\w*|prepar\w*|gener\w*)\b", clause
        ):
            continue
        table |= _asks_for(clause, _FORMAT)
        report |= _asks_for(clause, _REPORT)
    kinds = []
    if report:
        kinds.append("report")
    if table:
        kinds.append("budget" if _BUDGET.search(affirmative) else "table")
    target = delivery_document_target(request)
    original = target["status"] != "not_requested" and (
        not kinds
        or bool(
            re.search(
                r"\b(?:copias?|original(?:es)?|(?:junto con|y|e|ademas de) (?:el|la|los|las) "
                r"(?:contratos?|convenios?|actas?|resolucion(?:es)?|informes?|minutas?))\b",
                affirmative,
            )
        )
    )
    if negative and not re.search(r"\b(?:copias?|original(?:es)?)\b", affirmative):
        original = False
    certified = bool(
        re.search(r"\b(?:certificad[ao]s?|autenticad[ao]s?|certificacion)\b", affirmative)
    )
    inventory = not negative and (
        table
        or bool(
            re.search(
                r"\b(?:numero total|cantidad|cuantos|valor total|por ano|por entidad|inventario|"
                r"relacion de|detalle de|relacione|liste|enumere)\b|"
                r"^(?:\d+[.)] )?(?:relacionar|listar|enumerar) (?:los |las )?"
                r"(?:contratos|convenios|instrumentos)\b",
                affirmative,
            )
        )
    )
    return AnnexIntent(original, tuple(kinds), inventory, certified)
