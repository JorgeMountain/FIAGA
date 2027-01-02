"""Contraste local de cantidades enteras por aparición y por unidad."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from .citation_identity import _fold
from .claim_values import _VALUE, _value, claim_values

_WORDS = (
    "cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince "
    "dieciseis diecisiete dieciocho diecinueve veinte veintiuno veintidos veintitres "
    "veinticuatro veinticinco veintiseis veintisiete veintiocho veintinueve treinta"
).split()
_CARDINAL = {word: str(i) for i, word in enumerate(_WORDS)}
_CARDINAL.update(un="1", una="1", veintiun="21", veintiuna="21")
_TENS = "treinta cuarenta cincuenta sesenta setenta ochenta noventa".split()
for _i, _word in enumerate(_TENS, 3):
    _CARDINAL[_word] = str(_i * 10)
_PAIR = re.compile(
    r"\b(?:(?P<tens>" + "|".join(_TENS) + r")\s+y\s+)?"
    r"(?P<word>" + "|".join(_CARDINAL) + r")\s*\(\s*$"
)
_COMPOUND = re.compile(r"\b(?:mil|ciento|[a-z]+cient[oa]s|millones?)\s*$")
_IDENTIFIER = re.compile(
    r"\b(?:codigo|radicado|referencia|resolucion|acuerdo|decreto|ley|circular|"
    r"oficio|acta|articulo|art|numeral|literal|inciso|paragrafo|ficha|folio|"
    r"registro|formato|version|lote|serie|clave|expediente|contrato|convenio|"
    r"cuenta|tarjeta|cedula|nit|id|consecutivo|identificador)\b"
)
_ID_END = re.compile(
    r"(?:\s+(?:intern[ao]|academico|rectoral|superior|del?\s+(?:la\s+)?[a-z]+|"
    r"es|el|numero|no\.?|n\.?\s*[°ºo])){0,6}\s*[:#-]?\s*$"
)
_UNIT = re.compile(
    r"\b(?:estudiantes?|alumn[oa]s?|participantes?|personas?|cupos?|aspirantes?|"
    r"salarios?|smmlv|smlmv|creditos?|semestres?|mes(?:es)?|dias?|anos?|horas?|"
    r"semanas?|puntos?|unidad(?:es)?|miembros?|integrantes?|sedes?|programas?|"
    r"cursos?|grupos?|plazas?|becas?|cohortes?|ejemplar(?:es)?|copias?|vez|veces|"
    r"equipos?|docentes?|profesor(?:es|as?)?|funcionarios?|proyectos?|informes?|"
    r"sesion(?:es)?|requisitos?|criterios?|opcion(?:es)?|etapas?|fases?|pasos?|"
    r"nivel(?:es)?|cargos?|votos?|solicitud(?:es)?|por\s+ciento)\b"
)
_PREDICATE = re.compile(
    r"\b(?:minimo|maximo|cantidad|total|plazo|duracion|al\s+menos|"
    r"numero\s+de|capacidad|aforo|cupo)\b"
)
_BOUND = re.compile(r"\b(minimo|maximo)(?:\s+(?:es|sera|de|del|debe|ser)){0,3}\s*$")
_DAYS = re.compile(r"^\s*dias?\s+(habil(?:es)?|calendario|naturales?)\b")
_EQUIVALENT = {
    "alumno": "estudiante", "alumna": "estudiante", "smmlv": "salario", "smlmv": "salario",
    "meses": "mes", "mes": "mes", "solicitudes": "solicitud",
    "profesor": "docente", "profesora": "docente", "profesores": "docente", "niveles": "nivel",
    "unidades": "unidad", "ejemplares": "ejemplar", "opciones": "opcion",
    "veces": "vez", "sesiones": "sesion", "plaza": "cupo",
}
_QUOTES = re.compile(r'«[^«»]*»|“[^“”]*”|"[^"]*"')
_REPORT = re.compile(
    r"\b(?:dice|indica|consigna|reproduce|transcribe|menciona|se lee|senala|"
    r"consta|expresa|figura|registra|contiene|presenta|discrepancia entre)\s*:?\s*$"
)


def _unit(word):
    singular = word.removesuffix("s")
    return _EQUIVALENT.get(word, _EQUIVALENT.get(singular, singular))


def same_count_unit(left, right):
    """Unidades comparables para el cotejo local, sin decidir la paráfrasis."""
    return left == right or {left, right} == {"participante", "persona"}


_WRITTEN = (
    r"(?:(?:" + "|".join(_TENS) + r")\s+y\s+(?:" + "|".join(_WORDS[1:10]) + r")"
    r"|" + "|".join(_CARDINAL) + r")"
)
_COUNT = re.compile(
    r"(?<![\w.,:/+−$€(-])(?:(?P<word>" + _WRITTEN + r")"
    r"(?:\s*\(\s*(?P<pair>[0-9]+)\s*\))?|(?P<digits>[0-9]+))"
    r"\s+(?P<unit>" + _UNIT.pattern + r")"
)


def count_phrases(folded):
    """Enteros con unidad contigua. Nunca tomar la cola de un número compuesto."""
    for match in _COUNT.finditer(folded):
        left = folded[:match.start()]
        if _COMPOUND.search(left) or re.search(r"\b\d+\s*$", left):
            continue
        word = match["word"]
        if word in {"un", "una"} and not match["pair"]:
            continue
        if word:
            parts = re.split(r"\s+y\s+", word)
            value = str(sum(int(_CARDINAL[p]) for p in parts))
        else:
            value = match["digits"].lstrip("0") or "0"
        conflict = bool(match["pair"] and value != (match["pair"].lstrip("0") or "0"))
        yield match, value, _unit(match["unit"]), conflict


@dataclass(frozen=True)
class CountFrame:
    left: str
    value: str
    unit: str
    right: str
    digits: str | None
    written: bool

    @property
    def meaning(self):
        return self.left, self.value, self.unit, self.right


def count_frame(text) -> CountFrame | None:
    """Una sola cantidad en la misma frase, sin otras cifras ni identificadores."""
    if len(text) > 300 or re.search(r'[«»“”"]', text):
        return None
    folded = " ".join(_fold(text).split())
    if _IDENTIFIER.search(folded):
        return None
    phrases = list(count_phrases(folded))
    if len(phrases) != 1:
        return None
    match, value, unit, conflict = phrases[0]
    if conflict or value == "0" or len(value) > 2:
        return None
    left, right = folded[:match.start()], folded[match.end():]
    if re.search(r"[\d()]", left + right) or unit == "por ciento":
        return None
    return CountFrame(
        left, value, unit, right, match["pair"] or match["digits"], written=bool(match["word"])
    )


def aligned_count(frame: CountFrame, source: str) -> bool:
    """Solo de una expresión documental a su valor entero, nunca a otro formato."""
    if frame.written or frame.digits != frame.value:
        return False
    original = count_frame(source)
    if not original or frame.meaning != original.meaning:
        return False
    digits = original.digits
    return not digits or (len(digits) <= 3 and digits.startswith("0"))


# Solo para contrastar una afirmación en letras con la misma frase de la fuente.
# Un cardinal aislado en otro contexto no acredita un dígito ni un identificador.
_SMALL_WORD = r"\b(?:" + "|".join(_WORDS[2:10]) + r")\b"
_SPELLED = re.compile(_SMALL_WORD + r"(?= " + _UNIT.pattern + r")")
_COUNT_TOKEN = re.compile(
    r"(?P<word>" + _SMALL_WORD + r")(?:\s*\(\s*(?P<pair>\d+)\s*\))?|(?P<digit>\b\d+\b)"
)


def _spelling_issue(text, source):
    claim = " ".join(_fold(text).split())
    if not (word := _SPELLED.search(claim)) or _IDENTIFIER.search(claim):
        return None
    original = " ".join(_fold(source).split())
    start = word.start()
    token = _COUNT_TOKEN.match(original, start)
    if not token or original[:start] != claim[:start]:
        return None
    if original[token.end():] != claim[word.end():]:
        return None
    digits = token["digit"] or token["pair"]
    written = _CARDINAL.get(token["word"])
    if digits and written and (digits.lstrip("0") or "0") != written:
        return "source_number_conflict"
    if (written or digits.lstrip("0")) != _CARDINAL[word[0]]:
        return "number_word_mismatch"
    return None


@dataclass(frozen=True)
class Number:
    digits: str
    unit: str = ""
    paired: bool = False
    conflict: bool = False
    standalone: bool = False
    bound: str = ""
    days: str = ""
    frame: str = ""

    @property
    def bucket(self):
        # Solo agrupar candidatos. La comparación decide si son intercambiables.
        return self.digits[1:] if re.fullmatch("0[1-9]", self.digits) else self.digits


def _role(left, right):
    # Un predicado intermedio separa «Resolución 08» de «fija 08 días».
    ids = list(_IDENTIFIER.finditer(left))
    if ids and _ID_END.fullmatch(left[ids[-1].end():]):
        return "id"
    after = re.sub(r"^\s+(?:de\s+)?", "", right)
    if match := _UNIT.match(after):
        return _unit(match[0])
    clause = re.split(r"[.;:!?,]|\d+", left)[-1]
    if _PREDICATE.search(clause):
        names = {_unit(m[0]) for m in _UNIT.finditer(clause)}
        return names.pop() if len(names) == 1 else "cantidad"
    return ""


def number_at(text, match):
    """Clasificar solo enteros completos, conservando las posiciones del texto original."""
    if not re.fullmatch(r"[0-9]+", match[0]):
        return None
    digits = match[0]
    left = _fold(text[max(0, match.start() - 240):match.start()])
    right = _fold(text[match.end():match.end() + 60])
    pair = _PAIR.search(left) if re.match(r"\s*\)", right) else None
    if pair and _COMPOUND.search(left[:pair.start()]):
        # No comparar el final de «ciento ocho (108)» como si fuera «ocho (108)».
        pair = None
    written = None
    if pair:
        written = _CARDINAL[pair["word"]]
        if pair["tens"]:
            written = _CARDINAL[pair["tens"]][0] + written if len(written) == 1 else None
        left = left[:pair.start()]
        right = re.sub(r"^\s*\)", "", right)
    unit = _role(left.rstrip('«“"'), right.lstrip('»”"'))
    conflict = bool(
        written and unit != "id" and written != (digits.lstrip("0") or "0")
    )
    standalone = not (
        re.search(r"[\w.,:/(-]$", left) or re.match(r"[\w/)-]|[.,:]\d", right)
    )
    bound = _BOUND.search(left)
    days = _DAYS.match(right)
    # Sin palabra concordante solo admitir el cambio de un cero en la misma
    # frase de cantidad, sin otros números, códigos ni paréntesis.
    frame = ""
    if (standalone and not pair and unit not in {"", "id", "cantidad"}
            and re.fullmatch("0?[1-9]", digits) and len(text) <= 300
            and not _IDENTIFIER.search(_fold(text))):
        rest = text[:match.start()] + "#" + text[match.end():]
        if not re.search(r'[\d()«»“”"]', rest):
            frame = " ".join(rest.split())
    return Number(
        digits, unit, paired=bool(pair), conflict=conflict, standalone=standalone,
        bound=bound[1] if bound else "",
        days=("habil" if days[1].startswith("habil") else "calendario") if days else "",
        frame=frame,
    )


def _compatible(wanted, found):
    if found.conflict:
        return False
    if wanted.bound and found.bound and wanted.bound != found.bound:
        return False
    if wanted.days and found.days and wanted.days != found.days:
        return False
    # Una paráfrasis de participantes como personas queda a cargo del lector.
    if wanted.unit != found.unit:
        if same_count_unit(wanted.unit, found.unit):
            return wanted.digits == found.digits
        if "id" in (wanted.unit, found.unit) or "cantidad" not in (wanted.unit, found.unit):
            return False
    if wanted.digits == found.digits:
        return True
    # Nunca aplicar la equivalencia a identificadores o a paréntesis sin palabra.
    return (
        wanted.bucket == found.bucket and wanted.unit != "id"
        and wanted.standalone and found.standalone
        and (wanted.paired or found.paired or bool(wanted.frame and wanted.frame == found.frame))
    )


def matching_indices(wanted, candidates):
    """Índices relativos a los pasajes de esta selección y posible discrepancia."""
    exact = [i for i, c in enumerate(candidates) if c.digits == wanted.digits]
    if wanted.conflict:
        return [], "number_word_mismatch"
    if not wanted.unit:
        return exact, None
    matches = [i for i, c in enumerate(candidates) if c.unit and _compatible(wanted, c)]
    if matches:
        return matches, None
    # La ausencia de una unidad reconocible queda a cargo del cotejo semántico.
    unknown = [i for i in exact if not candidates[i].unit and not candidates[i].conflict]
    if unknown or not exact:
        return unknown, None
    if any(candidates[i].conflict for i in exact):
        return [], "source_number_conflict"
    return [], "number_role_mismatch"


def checked_values(text, evidence):
    """Conservar las comprobaciones por aparición antes de reducir a un conjunto."""
    values = set()
    index = None
    issue = None
    if not re.search(r"\d", text):
        issue = _spelling_issue(text, evidence[0]["text"]) if len(evidence) == 1 else None
        return values, issue
    if frame := count_frame(text):
        for passage in evidence:
            if aligned_count(frame, passage["text"]):
                return claim_values(passage["text"]), None
    # Las comillas ya debieron pasar el cotejo literal de _problem. Una cita
    # no exime ninguna conclusión escrita fuera de ella ni un número suelto.
    reported = [
        q.span() for q in _QUOTES.finditer(text)
        if re.search(r"[^\W\d_]", q[0]) and (
            _REPORT.search(_fold(text[max(0, q.start() - 50):q.start()]))
            or text.strip(" .\t\r\n") == q[0]
        )
    ]
    for m in _VALUE.finditer(text):
        key = _value(m)
        wanted = number_at(text, m)
        if wanted and (wanted.unit or wanted.conflict) and not any(
            a <= m.start() < b for a, b in reported
        ):
            if index is None:
                index = defaultdict(list)
                for passage in evidence:
                    source = passage["text"]
                    for other in _VALUE.finditer(source):
                        if found := number_at(source, other):
                            index[found.bucket].append(found)
            candidates = index[wanted.bucket]
            matches, error = matching_indices(wanted, candidates)
            issue = issue or error
            if matches:
                key = ("number", candidates[matches[0]].digits)
        values.add(key)
    return values, issue
