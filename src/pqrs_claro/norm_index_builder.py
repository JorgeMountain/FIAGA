"""Constructor atómico y verificador del índice normativo estructurado v2 (PR 1).

Construye una base SQLite derivada en modo estrictamente de solo lectura (`?mode=ro`)
sobre `biblioteca.sqlite`, sin modificar ni sobrescribir la biblioteca original:
- Preserva intactos `catalog_validity`, `document_id`, `version`, `sha256`,
  `extraction_status`, `extraction_revision`, `is_latest` y `needs_review` por página.
- Separa `norm_role` (`principal|modificatoria`), `inferred_doc_status`
  (`vigente_inferida|derogada_o_sustituida`), `article_status` y períodos fiscales.
- Registra todas las ediciones (`norm_document_editions`) indicando cambios de colección.
- Excluye rastros de firma electrónica / auditoría IP y bloques finales de firma de
  `norm_units`, `norm_unit_segments` y `norm_units_fts` sin alterar el original.
- Materializa `norm_unit_segments` 100 % literales byte a byte contra `sources.pages`.
- Publica de forma atómica (`*.sqlite.tmp` -> verificación -> `.prev.sqlite` -> `os.replace`).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = "2.0.0"
BUILDER_VERSION = "norm_index_builder_v2.0"
SEGMENTATION_VERSION = "article_segments_v2.0"

ALLOWED_TEXT_ORIGINS = frozenset({"native", "ocr"})
ALLOWED_OCR_TIERS = frozenset({"native", "auto_tier_a", "auto_tier_b", "auto_tier_c"})

OFFICIAL_COLLECTION_PREFIXES = (
    "consejo-superior",
    "consejo-academico",
    "rectoria",
    "normativa-rectoria",
    "leyes-nacionales",
    "normativa-nacional",
)

MONTHS_ES = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}

ORDINAL_MAP = {
    "PRIMERO": "1",
    "SEGUNDO": "2",
    "TERCERO": "3",
    "CUARTO": "4",
    "QUINTO": "5",
    "SEXTO": "6",
    "SÉPTIMO": "7",
    "SEPTIMO": "7",
    "OCTAVO": "8",
    "NOVENO": "9",
    "DÉCIMO": "10",
    "DECIMO": "10",
    "UNDÉCIMO": "11",
    "UNDECIMO": "11",
    "DUODÉCIMO": "12",
    "DUODECIMO": "12",
    "ÚNICO": "unico",
    "UNICO": "unico",
}

LIGATURES = str.maketrans(
    {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\xa0": " ",
        "\u200b": "",
        "\ufeff": "",
    }
)

# --- Patrones de calidad OCR ---
ALLOWED_EXTRA_CHARS = set(
    "“”‘’„‚•·▪▫◦►●○■□❖✓✔✕✗§†‡°ºª№€£¥©®™±×÷≤≥≠≈∞½¼¾¹²³\xa0\u200b\uf0b7\uf0a7\uf0d8\uf0fc"
)
RE_WEIRD_REAL = re.compile(
    r"[^\w\s.,;:()\[\]{}/°ºª\"'«»\-–—%$#&@!?¡¿áéíóúÁÉÍÓÚüÜñÑ+*=_<>~\\|]"
)
# Excluye diéresis legítimas del español tras 'g' (antigüedad, bilingüe, plurilingüismo)
RE_OCR_UMLAUT = re.compile(r"(?:[a-fh-z]ü|[a-z](?:ä|ö|ë))[a-z]")
RE_SPACED = re.compile(r"(?:\b[A-Za-zÁÉÍÓÚÑáéíóúñ]\s){4,}[A-Za-zÁÉÍÓÚÑáéíóúñ]\b")
RE_MIXED_OCR = re.compile(r"\b[a-záéíóúñ]{2,}[A-ZÁÉÍÓÚÑ][a-záéíóúñ]{2,}\b")
RE_TITLE_YEAR = re.compile(r"\b(19[5-9]\d|20[0-2]\d)\b")
RE_ART_QUICK = re.compile(
    r"(?m)^\s*(?:ART[ÍI]CULO|Art[íi]culo|ART\.?)\s+(?:\d+|PRIMERO|SEGUNDO|TERCERO|[ÚU]NICO)\b"
)

# --- Patrones de limpieza de cabeceras, pies, auditoría de firma e IPs ---
RE_PROTECTED_LINE = re.compile(
    r"^\s*(?:ART[ÍI]CULO|Art[íi]culo|ART\.|CAP[ÍI]TULO|Cap[íi]tulo|T[ÍI]TULO|T[íi]tulo|"
    r"LIBRO|Libro|SECCI[ÓO]N|Secci[óo]n|PAR[ÁA]GRAFO|Par[áa]grafo|"
    r"CONSIDERANDO|ACUERDA|RESUELVE|DECRETA)\b",
    re.I,
)

RE_BOILERPLATE_EDGE = re.compile(
    r"(?i)^(?:"
    r"[–\-—]?\s*\d{1,4}\s*[–\-—]?|"
    r"p[áa]gina\s+\d+\s+de\s+\d+|"
    r"departamento\s+administrativo\s+de\s+la\s+funci[óo]n\s+p[úu]blica|"
    r"ley\s+\d+\s+de\s+\d{4}\s+\d+\s+eva\s*-\s*gestor\s+normativo|"
    r".*eva\s*-\s*gestor\s+normativo|"
    r".*recepci[óo]n\s+de\s+correspondencia\s*:.*|"
    r".*conmutador\s*:\s*\[?57\+4\]?.*|"
    r".*direcci[óo]n\s+web\s*:\s*www\.udea\.edu\.co.*|"
    r".*correo\s+electr[óo]nico\s*:\s*(?:secretariogeneral|secretar|atencionciudadano)@.*|"
    r".*http://www\.udea\.edu\.co.*medell[íi]n.*|"
    r"antioquia\s*-\s*colombia|"
    r"ciudad\s+universitaria\s*:.*|"
    r"apartado\s+a[ée]reo\s+1226.*|"
    r"direcci[óo]n\s*:\s*calle\s+67\s+no\.?\s*53.*|"
    r"(?:acuerdo\s+(?:superior|acad[ée]mico)|resoluci[óo]n\s+rectoral)\s+\d+"
    r"(?:\s*[-/]\s*\d{2,4}|\s+de\s+[\d\-/]+)?\s+\d{1,3}"
    r")$"
)

RE_AUDIT_TRAIL_START = re.compile(
    r"(?i)(?:"
    r"informe\s+de\s+auditor[íi]a\s+final|"
    r"adobe\s+(?:acrobat\s+)?sign|"
    r"historial\s+de\s+[\"“]|"
    r"direcci[óo]n\s+ip\s*:|"
    r"\bip\s*:\s*\d{1,3}(?:\.\d{1,3}){3}|"
    r"id\s+de\s+transacci[óo]n\s*:|"
    r"fecha\s+de\s+creaci[óo]n\s*:\s*\d{4}-\d{2}-\d{2}"
    r")"
)

RE_FORBIDDEN_AUDIT = re.compile(
    r"(?i)informe\s+de\s+auditor[íi]a\s+final|"
    r"adobe\s+(?:acrobat\s+)?sign|"
    r"direcci[óo]n\s+ip\s*:|"
    r"\bip\s*:\s*\d{1,3}(?:\.\d{1,3}){3}"
)

RE_SIGNER_ROLE_LINE = re.compile(
    r"(?i)^\s*(?:(?:el|la)\s+)?(?:presidente|presidenta|secretari[oa](?:\s+general)?|rector(?:a)?|"
    r"vicerrector(?:a)?(?:\s+general)?(?:\s+en\s+funciones\s+de\s+rector)?)"
    r"(?:\s+(?:(?:el|la)\s+)?(?:presidente|presidenta|secretari[oa](?:\s+general)?|rector(?:a)?|"
    r"vicerrector(?:a)?(?:\s+general)?(?:\s+en\s+funciones\s+de\s+rector)?))*\s*\.?\s*$"
)

RE_PROMULGATION_LINE = re.compile(
    r"(?i)^\s*(?:publ[íi]quese|comun[íi]quese|c[úu]mplase|notif[íi]quese)"
    r"(?:[\s,y]+(?:publ[íi]quese|comun[íi]quese|c[úu]mplase|notif[íi]quese))*\s*[.,!]?\s*$"
)

# --- Patrones de estructura jurídica ---
RE_LIBRO = re.compile(
    r"^[ \t]*(LIBRO\s+(?:[IVXLCDM]+|\d+|PRIMERO|SEGUNDO|TERCERO|CUARTO|QUINTO|PRELIMINAR))\b(.*)$",
    re.I,
)
RE_PARTE = re.compile(
    r"^[ \t]*(PARTE\s+(?:PRIMERA|SEGUNDA|TERCERA|CUARTA|GENERAL|ESPECIAL|[IVXLCDM]+|\d+)|"
    r"(?:Primera|Segunda|Tercera|Cuarta)\s+parte\s*:)(.*)$"
)
RE_TITULO = re.compile(
    r"^[ \t]*(T[ÍI]TULO\s+(?:[IVXLCDM]+|\d+|PRIMERO|SEGUNDO|TERCERO|CUARTO|QUINTO|SEXTO|"
    r"S[ÉE]PTIMO|OCTAVO|NOVENO|D[ÉE]CIMO|UND[ÉE]CIMO|DUOD[ÉE]CIMO|PRELIMINAR|[ÚU]NICO))\b(.*)$",
    re.I,
)
RE_CAPITULO = re.compile(
    r"^[ \t]*(CAP[ÍI]TULO\s+(?:[IVXLCDM]+|\d+|PRIMERO|SEGUNDO|TERCERO|CUARTO|QUINTO|SEXTO|"
    r"S[ÉE]PTIMO|OCTAVO|NOVENO|D[ÉE]CIMO|[ÚU]NICO))\b(.*)$",
    re.I,
)
RE_SECCION = re.compile(
    r"^[ \t]*(SECCI[ÓO]N\s+(?:[IVXLCDM]+|\d+|PRIMERA|SEGUNDA|TERCERA|CUARTA|[ÚU]NICA))\b(.*)$",
    re.I,
)
RE_ARTICULO = re.compile(
    r"^[ \t]*(?:ART[ÍI]CULO|Art[íi]culo|ART\.?|Art\.?)[ \t]+"
    r"(\d+\s*[oº°]?(?:\s*(?:BIS|TER|QUATER|bis|ter|quater|[A-E]))?|"
    r"PRIMERO|SEGUNDO|TERCERO|CUARTO|QUINTO|SEXTO|S[ÉE]PTIMO|OCTAVO|NOVENO|D[ÉE]CIMO|"
    r"UND[ÉE]CIMO|DUOD[ÉE]CIMO|D[ÉE]CIMO\s+[A-ZÁÉÍÓÚ]+|VIG[ÉE]SIMO(?:\s+[A-ZÁÉÍÓÚ]+)?|"
    r"Primero|Segundo|Tercero|Cuarto|Quinto|Sexto|S[ée]ptimo|Octavo|Noveno|D[ée]cimo|"
    r"[ÚU]NICO|[ÚU]nico|TRANSITORIO(?:\s+\d+)?|Transitorio(?:\s+\d+)?)"
    r"(?:[.\-:\s°º]+|$)(.*)$"
)
RE_CONCORDANCIA_START = re.compile(r"^[ \t]*Concordancias?\s*:", re.I)
RE_CONCORDANCIA_CONT = re.compile(
    r"^[ \t]*(?:(?:AS|AA|RS|RA|RR|CR|DR|L\.|Dec\.?|C\.P\.|"
    r"Ley|Acuerdo|Resoluci[óo]n|Circular|Decreto|Sentencia)\b|[-–]\s*por\s+)",
    re.I,
)
RE_CONSIDERANDO = re.compile(r"^[ \t]*CONSIDERANDO\s*:?\s*$", re.I)
RE_RESUELVE_ACUERDA = re.compile(r"^[ \t]*(?:ACUERDA|RESUELVE|DECRETA|DISPONE)\s*:?\s*$", re.I)
RE_LITERAL_OR_NUM = re.compile(r"^[ \t]*(?:[a-z]\.|[a-z]\)|\d+\.|\d+\)|PAR[ÁA]GRAFO)\s+", re.I)
RE_SIGNATURE_END = re.compile(
    r"^[ \t]*(?:PUBL[ÍI]QUESE|COMUN[ÍI]QUESE|C[ÚU]MPLASE|DADO\s+EN|Dado\s+en|"
    r"EL\s+PRESIDENTE|El\s+Presidente|LA\s+SECRETARIA)\b"
)
RE_PEI_HEADING = re.compile(r"^[ \t]*(\d+(?:\.\d+){0,2}\.?)\s+([A-ZÁÉÍÓÚÑ][^\n]{3,95})$")
RE_PEI_NAMED = re.compile(
    r"^[ \t]*(Palabras\s+del\s+Rector|Introducci[óo]n|Referencias(?:\s+bibliogr[áa]ficas)?|"
    r"Ep[íi]logo|Presentaci[óo]n|Cr[ée]ditos|Contenido|Anexos?)\s*$",
    re.I,
)

# --- Patrones de vigencia, referencias y presupuestos ---
RE_ARTICLE_DEROGATED = re.compile(
    r"(?i)(?:^\s*(?:art[íi]culo|art\.?)\s+[\w°º.\-]+\s*[\.\-:]?\s*[^\n]{0,120}?)"
    r"(\(\s*(?:art[íi]culo\s+)?(?:derogad[oa]|suprimid[oa]|inexequible|"
    r"subrogad[oa]\s+o\s+derogad[oa]|sin\s+vigencia)[^)]{0,220}\))"
)
RE_BUDGET_TITLE = re.compile(r"(?i)presupuesto\s+general\s+de\s+la\s+universidad\s+de\s+antioquia")
RE_BUDGET_FY = re.compile(r"(?i)vigencia\s+(?:fiscal\s+)?(?:del\s+a[ñn]o\s+)?(20[12]\d)")

RE_NORM_REF = re.compile(
    r"(?i)\b("
    r"sub?stitu(?:ye|ir)(?:\s+en\s+su\s+integridad)?|"
    r"derog(?:ar|a(?:se|n)?)|"
    r"modific(?:ar|a(?:se|n)?)|"
    r"adicion(?:ar|a(?:se|n)?)|"
    r"reglament(?:ar|a)(?:\s+parcialmente)?|"
    r"subrog(?:ar|a(?:se)?)"
    r")\b"
    r"((?:(?!"
    r"\b(?:sub?stitu(?:ye|ir)|derog(?:ar|a(?:se|n)?)|modific(?:ar|a(?:se|n)?)|"
    r"adicion(?:ar|a(?:se|n)?)|reglament(?:ar|a)|subrog(?:ar|a(?:se)?))\b"
    r")(?:[^.;\n]|(?<=\b[a-zA-Z])\.|(?<=\bNo)\.|(?<=\bArt)\.|(?<=\bNro)\.)){0,180}?)"
    r"\b(Acuerdo\s+Superior|Acuerdo\s+Acad[ée]mico|"
    r"Resoluci[óo]n\s+(?:Superior|Acad[ée]mica|Rectoral)|Ley|Decreto(?:\s+Ley)?)\s+"
    r"(?:N[°ºo.]*\s*)?0*(\d+)"
    r"(?:\s+(?:del\s+\d{1,2}\s+de\s+[a-záéíóú]+\s+de\s+|de(?:l)?\s+|/\s*)(\d{4}))?"
)

RE_PARTIAL_SCOPE = re.compile(
    r"(?i)\b(art[íi]culos?|cap[íi]tulos?|t[íi]tulos?|par[áa]grafos?|"
    r"literales?|numerales?|incisos?|disposiciones?|apartes?|expresiones?)\b"
)


class NormIndexVerificationError(RuntimeError):
    """Fallo en la verificación previa a la publicación atómica del índice normativo."""


@dataclass(frozen=True)
class BuildConfig:
    """Parámetros determinísticos del constructor normativo v2."""

    include_ocr_wave1: bool = True
    native_max_ocr_score: float = 5.0
    native_max_umlaut_rate: float = 0.002
    ocr_wave1_min_year: int = 2015
    ocr_wave1_max_score: float = 6.5
    exclude_petition_collections: bool = True
    include_collections: tuple[str, ...] = ()
    exclude_collections: tuple[str, ...] = ()
    manifest_source_ids: tuple[str, ...] = ()


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:///{db_path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def inspect_noise(full_text: str) -> dict:
    """Estima ruido tipográfico / OCR sobre el texto extraído de un documento."""
    words = full_text.split()
    n_words = max(1, len(words))
    raw_weird = RE_WEIRD_REAL.findall(full_text)
    truly_weird = [c for c in raw_weird if c not in ALLOWED_EXTRA_CHARS]
    umlauts = RE_OCR_UMLAUT.findall(full_text)
    spaced = RE_SPACED.findall(full_text)
    mixed = RE_MIXED_OCR.findall(full_text)
    weird_alnum = [
        w
        for w in words
        if re.search(r"[a-z]{2,}\d+[a-z]*|\d+[a-z]{2,}", w)
        and not re.match(
            r"^(?:art|ley|dec|rad|covid|iso|"
            r"\d+(?:o|a|er|do|to|mo|vo|no|ro|st|nd|rd|th)?\.?)$",
            w,
            re.I,
        )
    ]
    ocr_score = round(
        1000.0
        * (
            len(truly_weird) * 2
            + len(umlauts) * 5
            + len(spaced) * 4
            + len(mixed) * 2
            + len(weird_alnum) * 2
        )
        / n_words,
        2,
    )
    return {
        "words": n_words,
        "truly_weird_cnt": len(truly_weird),
        "umlauts": len(umlauts),
        "umlaut_rate": len(umlauts) / n_words,
        "spaced": len(spaced),
        "mixed": len(mixed),
        "weird_alnum": len(weird_alnum),
        "ocr_score": ocr_score,
    }


def classify_ocr_quality(full_text: str, n_pages: int, noise: dict) -> str:
    """Asigna etiqueta algorítmica honesta (`auto_tier_a|auto_tier_b|auto_tier_c`)."""
    chars = len(full_text)
    chars_per_page = chars / max(1, n_pages)
    nonws = re.sub(r"\s+", "", full_text)
    alpha_latin = len(re.findall(r"[A-Za-zÁÉÍÓÚáéíóúÑñÜü0-9.,;:()\-/%$°º«»\"'¿?¡!]", nonws))
    valid_ratio = alpha_latin / max(1, len(nonws))
    words = re.findall(r"\S+", full_text)
    single_char_words = sum(
        1 for w in words if len(w) == 1 and w.lower() not in ("a", "y", "e", "o", "u", "-", "•")
    )
    single_ratio = single_char_words / max(1, len(words))
    ocr_sc = noise["ocr_score"]
    uml = noise["umlauts"]

    if (
        chars < 200
        or chars_per_page < 150
        or ocr_sc >= 18.0
        or valid_ratio < 0.94
        or single_ratio > 0.14
    ):
        return "auto_tier_c"
    if (
        ocr_sc < 5.0
        and uml == 0
        and valid_ratio >= 0.985
        and single_ratio <= 0.05
        and chars_per_page >= 400
    ):
        return "auto_tier_a"
    return "auto_tier_b"


_DECREE_HEADING = re.compile(
    r"^\s*decreto(?:\s+ley)?\s+(?:n[.°º]?\s*)?0*(\d+)\s+"
    r"de(?:l?\s+\d{1,2}\s+de\s+[a-záéíóú]+\s+de)?\s+(\d{4})(?!\d)", re.I
)


def canonical_key(sid: str, title: str, p1: str, cat: str) -> str:
    """Calcula clave canónica determinística para agrupar ediciones del mismo acto."""
    t = re.sub(r"\b(\d{4})x(\d{2})x(\d{2})\b", r"\1/\2/\3", (title or "").strip())
    m = re.match(r"^(Acuerdo Superior|Acuerdo Acad[ée]mico)\s+0*(\d+)\s*·\s*(\d{4})", t, re.I)
    if m:
        kind = m.group(1).lower().replace(" ", "_").replace("é", "e")
        return f"{kind}:{int(m.group(2))}:{m.group(3)}"
    m_rr = re.match(r"^Rector[íi]a\s*·\s*Resoluci[óo]n\s+0*(\d+)", t, re.I)
    if m_rr:
        return f"resolucion_rectoral:{int(m_rr.group(1))}"
    head = (t + "\n" + p1[:600]).lower()
    if cat == "national_norm":
        decree = _DECREE_HEADING.match(p1) or _DECREE_HEADING.match(t)
        if decree:
            return f"decreto:{int(decree[1])}:{decree[2]}"
        if "constitucion" in t.lower():
            return "constitucion:1991"
        ml = re.search(r"ley[_\s]+(\d+)[_\s]+(?:de\s+)?(\d{4})", head)
        if ml:
            return f"ley:{int(ml.group(1))}:{ml.group(2)}"
    low = t.lower()
    if "07_estatuto_general" in low:
        return "acuerdo_superior:1:1994"
    if "08_reglamento_estudiantil_pregrado" in low:
        return "acuerdo_superior:1:1981"
    if "09_reglamento_posgrado" in low:
        return "acuerdo_superior:432:2014"
    return f"unique:{sid}"


def is_official_collection(col: str, cat: str) -> bool:
    cl = (col or "").lower()
    return cat == "national_norm" or cl.startswith(OFFICIAL_COLLECTION_PREFIXES)


def edition_richness_metrics(full_text: str) -> tuple[int, int, int]:
    """Devuelve `(mods_count, concordancias_count, max_year)` para comparar ediciones."""
    mods = len(
        set(
            re.findall(
                r"(?:AS|Acuerdo Superior|AA|Acuerdo Acad[eé]mico)\s*\d+\s*"
                r"(?:/|de\s*)\s*(?:19[89]\d|20[012]\d)",
                full_text,
                re.I,
            )
        )
    )
    concs = len(re.findall(r"Concordancias?\s*:", full_text, re.I))
    yrs = [int(y) for y in re.findall(r"\b(19[789]\d|20[012]\d)\b", full_text) if int(y) <= 2030]
    max_yr = max(yrs) if yrs else 0
    return mods, concs, max_yr


def edition_sort_key(item: dict) -> tuple:
    """Orden determinístico de mejor edición canónica (consolidada/oficial/limpia)."""
    return (
        item["ocr_score"] >= 2.0,
        not item["is_official_collection"],
        item["concordancias_count"] == 0,
        -item["mods_count"],
        -item["max_year"],
        -item["chars"],
        item["ocr_score"],
        item["id"],
    )


def describe_edition_selection(winner: dict, runner_up: dict | None) -> str:
    if runner_up is None:
        return "Edición única limpia en biblioteca"
    reasons = []
    if winner["is_official_collection"] and not runner_up["is_official_collection"]:
        reasons.append(f"colección oficial ({winner['collection_id']})")
    if winner["concordancias_count"] > runner_up["concordancias_count"]:
        reasons.append(
            f"edición consolidada ({winner['concordancias_count']} vs "
            f"{runner_up['concordancias_count']} concordancias)"
        )
    if winner["mods_count"] > runner_up["mods_count"]:
        reasons.append(
            f"más reformas citadas ({winner['mods_count']} vs {runner_up['mods_count']})"
        )
    if winner["chars"] > runner_up["chars"]:
        reasons.append(
            f"texto más completo ({winner['pages']}p/{winner['chars']:,}ch vs "
            f"{runner_up['pages']}p/{runner_up['chars']:,}ch)"
        )
    if not reasons:
        reasons.append(f"menor ruido OCR ({winner['ocr_score']} vs {runner_up['ocr_score']})")
    return "; ".join(reasons)


def extract_year_hint(title: str, p1: str) -> int | None:
    norm_t = re.sub(r"\b(\d{4})x(\d{2})x(\d{2})\b", r"\1/\2/\3", title or "")
    m = re.search(r"·\s*(\d{4})/", norm_t)
    if m:
        return int(m.group(1))
    m2 = re.search(r"\bde\s+(19[5-9]\d|20[0-2]\d)\b", norm_t + " " + p1[:400], re.I)
    if m2:
        return int(m2.group(1))
    yrs = [int(y) for y in RE_TITLE_YEAR.findall(norm_t[:120]) if 1950 <= int(y) <= 2030]
    return yrs[0] if yrs else None


def line_signature(line: str) -> str:
    s = re.sub(r"\s+", " ", line.strip())
    s = re.sub(r"\d+", "#", s)
    return s[:90]


def normalize_single_line(line: str) -> str:
    """Normaliza una línea individual para clean_text/search_text preservando conteo de líneas."""
    s = line.rstrip("\r\n").translate(LIGATURES).rstrip()
    if len(s) > 140:
        s = re.sub(r"[ \t]{3,}", "  ", s)
    return s


def preprocess_pages_tracked(pages_raw: list[dict]) -> tuple[list[dict], dict]:
    """Limpia cabeceras/pies repetitivos, rastros de auditoría IP y firmas finales,
    conservando la coordenada exacta `(page_num, orig_line_1based)` respecto a
    `sources.pages[page]["text"].splitlines(True)`.
    """
    if not pages_raw:
        return [], {"audit_lines_cut": 0, "signature_lines_cut": 0, "header_footer_cut": 0}

    audit_cut_pos: tuple[int, int] | None = None
    for p_idx, pg in enumerate(pages_raw):
        orig_lines = (pg.get("text") or "").splitlines(True)
        for l_idx, raw_ln in enumerate(orig_lines):
            if RE_AUDIT_TRAIL_START.search(raw_ln):
                audit_cut_pos = (p_idx, l_idx)
                break
        if audit_cut_pos is not None:
            break

    page_items: list[dict] = []
    audit_lines_cut = 0
    for p_idx, pg in enumerate(pages_raw):
        pnum = int(pg.get("number") or (p_idx + 1))
        method = pg.get("method") or "native"
        needs_review = bool(pg.get("needs_review"))
        orig_lines = (pg.get("text") or "").splitlines(True)
        kept = []
        for l_idx, raw_ln in enumerate(orig_lines):
            if audit_cut_pos is not None and (
                p_idx > audit_cut_pos[0]
                or (p_idx == audit_cut_pos[0] and l_idx >= audit_cut_pos[1])
            ):
                audit_lines_cut += 1
                continue
            kept.append((l_idx + 1, raw_ln, normalize_single_line(raw_ln)))
        page_items.append(
            {
                "page_num": pnum,
                "method": method,
                "needs_review": needs_review,
                "orig_lines": orig_lines,
                "lines": kept,
            }
        )

    flat_coords: list[tuple[int, int]] = []
    last_article_flat = -1
    for p_idx, pi in enumerate(page_items):
        for pos, (_, _, nln) in enumerate(pi["lines"]):
            flat_idx = len(flat_coords)
            flat_coords.append((p_idx, pos))
            if RE_ARTICULO.match(nln.strip()):
                last_article_flat = flat_idx

    signature_cut_flat: int | None = None
    tail_start = max(last_article_flat + 1, len(flat_coords) - 35)
    for fi in range(tail_start, len(flat_coords)):
        p_idx, pos = flat_coords[fi]
        st = page_items[p_idx]["lines"][pos][2].strip()
        if not st:
            continue
        if RE_PROMULGATION_LINE.match(st):
            signature_cut_flat = fi
            break
        if RE_SIGNER_ROLE_LINE.match(st):
            cut_at = fi
            back_nonempty = 0
            for bj in range(fi - 1, max(last_article_flat, fi - 5), -1):
                bp, bpos = flat_coords[bj]
                bst = page_items[bp]["lines"][bpos][2].strip()
                if not bst:
                    continue
                back_nonempty += 1
                if (
                    back_nonempty <= 2
                    and len(bst) <= 110
                    and not RE_ARTICULO.match(bst)
                    and not re.search(
                        r"(?i)\b(?:rige|deroga|acuerdo|art[íi]culo|resoluci[óo]n|"
                        r"vigencia|expedici[óo]n|publicaci[óo]n|semestre|programa|facultad)\b",
                        bst,
                    )
                    and not bst.endswith(".")
                ):
                    cut_at = bj
                else:
                    break
            signature_cut_flat = cut_at
            break

    signature_lines_cut = 0
    if signature_cut_flat is not None:
        cut_set = set(flat_coords[signature_cut_flat:])
        for p_idx, pi in enumerate(page_items):
            new_l = []
            for pos, item in enumerate(pi["lines"]):
                if (p_idx, pos) in cut_set:
                    signature_lines_cut += 1
                else:
                    new_l.append(item)
            pi["lines"] = new_l

    top_sigs: Counter[str] = Counter()
    bot_sigs: Counter[str] = Counter()
    nonempty_pages = [pi for pi in page_items if any(ln[2].strip() for ln in pi["lines"])]
    n_active = len(nonempty_pages)
    if n_active >= 4:
        for pi in nonempty_pages:
            ne = [ln[2].strip() for ln in pi["lines"] if ln[2].strip()]
            for ln in ne[:3]:
                top_sigs[line_signature(ln)] += 1
            for ln in ne[-3:]:
                bot_sigs[line_signature(ln)] += 1
    rep_threshold = max(3, int(n_active * 0.40))
    rep_top = {sig for sig, cnt in top_sigs.items() if cnt >= rep_threshold}
    rep_bot = {sig for sig, cnt in bot_sigs.items() if cnt >= rep_threshold}

    header_footer_cut = 0
    cleaned_pages = []
    for pi in page_items:
        lines = list(pi["lines"])
        nonempty_idxs = [idx for idx, it in enumerate(lines) if it[2].strip()]
        remove_idxs: set[int] = set()
        if nonempty_idxs:
            for idx in nonempty_idxs[:3]:
                st = lines[idx][2].strip()
                if RE_PROTECTED_LINE.match(st):
                    break
                if RE_BOILERPLATE_EDGE.match(st) or (
                    n_active >= 4 and line_signature(st) in rep_top and len(st) <= 130
                ):
                    remove_idxs.add(idx)
                else:
                    break
            for idx in reversed(nonempty_idxs[-3:]):
                if idx in remove_idxs:
                    continue
                st = lines[idx][2].strip()
                if RE_PROTECTED_LINE.match(st):
                    break
                if RE_BOILERPLATE_EDGE.match(st) or (
                    n_active >= 4 and line_signature(st) in rep_bot and len(st) <= 130
                ):
                    remove_idxs.add(idx)
                else:
                    break

        kept_tracked = []
        for idx, (orig_lno, raw_ln, norm_ln) in enumerate(lines):
            if idx in remove_idxs:
                header_footer_cut += 1
                continue
            kept_tracked.append((orig_lno, raw_ln, norm_ln))

        cleaned_pages.append(
            {
                "page_num": pi["page_num"],
                "method": pi["method"],
                "needs_review": pi["needs_review"],
                "orig_lines": pi["orig_lines"],
                "tracked_lines": kept_tracked,
                "raw_text": "".join(pi["orig_lines"]),
                "clean_text": "\n".join(x[2] for x in kept_tracked).strip(),
            }
        )

    return cleaned_pages, {
        "audit_lines_cut": audit_lines_cut,
        "signature_lines_cut": signature_lines_cut,
        "header_footer_cut": header_footer_cut,
    }


def parse_spanish_date(text: str) -> tuple[str | None, int | None]:
    """Extrae fecha `YYYY-MM-DD` y año desde texto en español o formato `YYYY/MM/DD`."""
    m_iso = re.search(r"\b(\d{4})[/-](\d{2})[/-](\d{2})\b", text)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        if 1900 <= y <= 2035 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}", y
    m_es = re.search(
        r"\b(\d{1,2})\s+de\s+(enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
        r"septiembre|setiembre|octubre|noviembre|diciembre)\s+de\s+(\d{4})\b",
        text,
        re.I,
    )
    if m_es:
        d = int(m_es.group(1))
        mo = MONTHS_ES[m_es.group(2).lower()]
        y = int(m_es.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}", y
    m_yr = re.search(r"\b(19[5-9]\d|20[0-2]\d)\b", text)
    if m_yr:
        y = int(m_yr.group(1))
        return str(y), y
    return None, None


def extract_por_el_cual_clause(text: str) -> str | None:
    """Extrae la cláusula descriptiva completa `'Por el/la/medio del cual...'`."""
    cleaned = re.sub(
        r"\([^)]*?(?:sentencia|revisado|proyecto\s+de\s+ley)[^)]*?\)",
        " ",
        text[:3500],
        flags=re.I,
    )
    flat = re.sub(r"\s+", " ", cleaned).strip()
    m = re.search(
        r"((?:Por\s+(?:el|la|medio\s+del|medio\s+de\s+la)\s+cual|"
        r"POR\s+(?:EL|LA|MEDIO\s+DEL)\s+CUAL)\b.*?)"
        r"(?=\s+(?:EL\s+(?:CONSEJO|RECTOR|VICERRECTOR|CONGRESO|PRESIDENTE)|"
        r"El\s+(?:CONSEJO|Consejo|Rector|Vicerrector|Congreso)|"
        r"CONSIDERANDO|ACUERDA|RESUELVE|DECRETA|ART[ÍI]CULO\s+1|T[ÍI]TULO\s+I)\b)",
        flat,
    )
    if m:
        clause = m.group(1).strip().rstrip(".,;:- \"”'")
        if 15 <= len(clause) <= 600:
            return clause
    return None


def extract_metadata_v2(
    sid: str, body: dict, cleaned_pages: list[dict], issuer_label: str | None
) -> dict:
    """Normaliza tipo, número, año, órgano, título completo y período fiscal."""
    raw_title_orig = (body.get("title") or "").strip()
    raw_title = re.sub(r"\b(\d{4})x(\d{2})x(\d{2})\b", r"\1/\2/\3", raw_title_orig)
    col = body.get("collection_id") or ""
    cat_raw = body.get("category") or ""
    categoria = "norma_nacional" if cat_raw == "national_norm" else "norma_institucional"
    p1 = cleaned_pages[0]["clean_text"] if cleaned_pages else ""
    p12 = "\n".join(pg["clean_text"] for pg in cleaned_pages[:3])

    tipo_norma = "otro"
    numero_norma: str | None = None
    fecha_exp: str | None = None
    anio: int | None = None
    organo = issuer_label or "Universidad de Antioquia"
    nombre_corto = ""
    objeto = extract_por_el_cual_clause(p12)

    # El decreto puede citar una ley en su preámbulo. La mención no identifica el acto.
    cover = (cleaned_pages[0].get("raw_text") or p1) if cleaned_pages else ""
    decree = _DECREE_HEADING.match(cover) or _DECREE_HEADING.match(raw_title)
    if categoria == "norma_nacional" and decree:
        tipo_norma = "decreto"
        numero_norma = str(int(decree[1]))
        anio = int(decree[2])
        organo = "Emisor por verificar"
        nombre_corto = f"Decreto {numero_norma} de {anio}"
        titulo_completo = nombre_corto
    elif categoria == "norma_nacional":
        is_const = ("constitucion" in raw_title.lower()) or (
            not re.search(r"\bley\b", raw_title, re.I)
            and bool(re.search(r"constitución\s+política\s+de\s+1991", p1[:500], re.I))
        )
        if is_const:
            tipo_norma = "constitucion"
            numero_norma = "1991"
            anio = 1991
            fecha_exp = "1991-07-04"
            organo = "Asamblea Nacional Constituyente"
            nombre_corto = "Constitución Política de Colombia (1991)"
            titulo_completo = "Constitución Política de Colombia de 1991"
        else:
            tipo_norma = "ley"
            organo = "Congreso de Colombia"
            m_ley = re.search(r"\bLey\s+(\d+)\s+de\s+(\d{4})\b", p1[:1000], re.I) or re.search(
                r"Ley_(\d+)_(\d{4})", raw_title, re.I
            )
            if m_ley:
                numero_norma = str(int(m_ley.group(1)))
                anio = int(m_ley.group(2))
            m_paren = re.search(r"\(([A-Za-zÁÉÍÓÚáéíóú]+)\s+(\d{1,2})\)", p1[:1200])
            if m_paren and anio and m_paren.group(1).lower() in MONTHS_ES:
                mo = MONTHS_ES[m_paren.group(1).lower()]
                fecha_exp = f"{anio:04d}-{mo:02d}-{int(m_paren.group(2)):02d}"
            else:
                fecha_exp, y2 = parse_spanish_date(p1[:1200])
                anio = anio or y2
            short_hints = {
                "1437": "Ley 1437 de 2011 (CPACA)",
                "1712": "Ley 1712 de 2014 (Transparencia y Acceso a la Información)",
                "594": "Ley 594 de 2000 (Ley General de Archivos)",
                "1755": "Ley 1755 de 2015 (Derecho de Petición)",
            }
            nombre_corto = short_hints.get(numero_norma or "", f"Ley {numero_norma} de {anio}")
            if objeto:
                obj_clean = objeto.strip(" .\"'«»“”")
                titulo_completo = (
                    f"Ley {numero_norma} de {anio} ({fecha_exp or anio}) — {obj_clean}"
                )
            else:
                titulo_completo = nombre_corto
    elif col == "drive-admisiones-udea-2027-1":
        tipo_norma = "instructivo"
        numero_norma = "2027-1"
        anio = 2026
        fecha_exp = "2026"
        organo = "Departamento de Admisiones y Registro — Vicerrectoría de Docencia"
        nombre_corto = "Instructivo Admisiones Indígenas y NARP 2027-1"
        p1_flat = re.sub(r"\s+", " ", p1[:800]).strip()
        m_ins = re.search(r"(Instrucciones\s+para\s+aspirantes\b[^.]+\.)", p1_flat, re.I)
        titulo_completo = (
            f"Instructivo 2027-1 — {m_ins.group(1).rstrip('.')}"
            if m_ins
            else "Instructivo para aspirantes indígenas y NARP 2027-1"
        )
    elif raw_title == "07_Estatuto_General_UdeA.pdf":
        tipo_norma = "acuerdo_superior"
        numero_norma = "1"
        anio = 1994
        fecha_exp = "1994-03-05"
        organo = "Consejo Superior"
        nombre_corto = "Acuerdo Superior 1 de 1994 (Estatuto General)"
        titulo_completo = (
            "Acuerdo Superior 1 de 1994 (1994-03-05) — "
            "Por el cual se expide el Estatuto General de la Universidad de Antioquia"
        )
    else:
        m_as = re.match(r"^Acuerdo Superior\s+0*(\d+)\s*·\s*(\d{4}/\d{2}/\d{2})", raw_title, re.I)
        m_aa = re.match(
            r"^Acuerdo Acad[ée]mico\s+0*(\d+)\s*·\s*(\d{4}/\d{2}/\d{2})", raw_title, re.I
        )
        m_rr = re.match(r"^Rector[íi]a\s*·\s*Resoluci[óo]n\s+0*(\d+)", raw_title, re.I)

        if m_as:
            tipo_norma = "acuerdo_superior"
            numero_norma = str(int(m_as.group(1)))
            fecha_exp, anio = parse_spanish_date(m_as.group(2))
            organo = "Consejo Superior"
            label_tipo = "Acuerdo Superior"
        elif m_aa:
            tipo_norma = "acuerdo_academico"
            numero_norma = str(int(m_aa.group(1)))
            fecha_exp, anio = parse_spanish_date(m_aa.group(2))
            organo = "Consejo Académico"
            label_tipo = "Acuerdo Académico"
        elif m_rr:
            tipo_norma = "resolucion_rectoral"
            numero_norma = str(int(m_rr.group(1)))
            fecha_exp, anio = parse_spanish_date(p1[:600])
            organo = "Rectoría"
            label_tipo = "Resolución Rectoral"
        else:
            label_tipo = "Norma Institucional"
            fecha_exp, anio = parse_spanish_date(p1[:800])

        if not objeto:
            parts = raw_title.split(" · ")
            cand = parts[-1].strip() if len(parts) >= 3 else ""
            if cand and re.match(r"^por\s+", cand, re.I):
                objeto = cand.rstrip(".- ")

        date_part = f" ({fecha_exp})" if fecha_exp else ""
        if objeto:
            titulo_completo = f"{label_tipo} {numero_norma} de {anio}{date_part} — {objeto}"
        else:
            titulo_completo = f"{label_tipo} {numero_norma} de {anio}{date_part}"

        m_stat = re.search(
            r"\b((?:Estatuto|Reglamento|Sistema|Proyecto\s+Educativo|Pol[íi]tica)"
            r"\s+[A-ZÁÉÍÓÚÑa-záéíóúñ\s]{3,65}?)"
            r"(?=\s+(?:de\s+la\s+Universidad|para\s+los\s+estudiantes|y\s+se\s+|–|-|$)|$)",
            objeto or "",
            re.I,
        )
        if m_stat and not re.match(
            r"^por\s+(?:el|la|medio\s+del)\s+cual\s+se\s+"
            r"(?:modifica|deroga|adiciona|reglamenta\s+parcialmente)",
            objeto or "",
            re.I,
        ):
            alias = re.sub(r"\s+", " ", m_stat.group(1)).strip(" .,-")
            nombre_corto = f"{label_tipo} {numero_norma} de {anio} ({alias})"
        else:
            short_obj = (
                (objeto[:75].rsplit(" ", 1)[0] + "…")
                if objeto and len(objeto) > 80
                else (objeto or "")
            )
            nombre_corto = f"{label_tipo} {numero_norma} de {anio}" + (
                f" ({short_obj})" if short_obj else ""
            )

    eff_start = None
    eff_end = None
    p1_flat = re.sub(r"\s+", " ", p1[:2000])
    probe = f"{titulo_completo} {p1_flat}"
    if RE_BUDGET_TITLE.search(probe):
        m_fy = RE_BUDGET_FY.search(probe)
        fy = int(m_fy.group(1)) if m_fy else ((anio + 1) if anio else None)
        if fy and 1990 <= fy <= 2035:
            eff_start = f"{fy:04d}-01-01"
            eff_end = f"{fy:04d}-12-31"

    return {
        "categoria": categoria,
        "coleccion_origen": col,
        "tipo_norma": tipo_norma,
        "numero_norma": numero_norma,
        "anio": anio,
        "fecha_expedicion": fecha_exp,
        "organo_emisor": organo,
        "titulo_original_bd": raw_title_orig,
        "titulo_completo": titulo_completo,
        "nombre_corto": nombre_corto,
        "effective_period_start": eff_start,
        "effective_period_end": eff_end,
    }


def is_valid_heading_line(rest: str) -> bool:
    r = rest.strip()
    if len(r) > 160:
        return False
    if re.match(r"^(?:del\s+presente|de\s+este|anterior|citado|señalado|que\s+trata)\b", r, re.I):
        return False
    return True


def normalize_article_num(raw_num: str) -> str:
    s = re.sub(r"\s+", " ", raw_num.strip()).upper()
    s = re.sub(r"(\d+)\s*[Oº°]$", r"\1", s)
    if s in ORDINAL_MAP:
        return ORDINAL_MAP[s]
    return s.lower() if not s[0].isdigit() else s


def detect_article_status(unit_type: str, clean_text: str) -> tuple[str, str | None]:
    if unit_type != "articulo":
        return "no_aplica", None
    m = RE_ARTICLE_DEROGATED.search(clean_text[:300])
    if m:
        return "derogado_o_suprimido", m.group(1).strip()[:200]
    return "vigente", None


def materialize_segments(
    unit_id: str,
    source_id: str,
    coords: list[tuple[int, int]],
    pages_by_num: dict[int, dict],
) -> list[dict]:
    """Convierte coordenadas `(page_num, orig_line_1based)` en segmentos literales exactos."""
    if not coords:
        return []
    uniq_coords = sorted(set(coords))
    runs: list[tuple[int, int, int]] = []
    cur_p, cur_s, cur_e = uniq_coords[0][0], uniq_coords[0][1], uniq_coords[0][1]
    for pnum, lno in uniq_coords[1:]:
        if pnum == cur_p and lno == cur_e + 1:
            cur_e = lno
        else:
            runs.append((cur_p, cur_s, cur_e))
            cur_p, cur_s, cur_e = pnum, lno, lno
    runs.append((cur_p, cur_s, cur_e))

    segments = []
    seq = 0
    for pnum, ls, le in runs:
        pg = pages_by_num[pnum]
        literal = "".join(pg["orig_lines"][ls - 1 : le])
        if not literal.strip():
            continue
        seq += 1
        segments.append(
            {
                "unit_id": unit_id,
                "seq": seq,
                "source_id": source_id,
                "page": pnum,
                "line_start": ls,
                "line_end": le,
                "method": pg["method"],
                "needs_review": 1 if pg["needs_review"] else 0,
                "literal_text": literal,
            }
        )
    return segments


def split_tracked_coords_cleanly(
    tagged: list[tuple[int, int, str]],
    max_chars: int = 3400,
) -> list[tuple[int, int, str, list[tuple[int, int]]]]:
    """Subchunking por párrafos/líneas preservando coordenadas exactas `(page, orig_line)`."""
    full_text = "\n".join(x[2] for x in tagged).strip()
    if len(full_text) <= max_chars:
        return [(tagged[0][0], tagged[-1][0], full_text, [(x[0], x[1]) for x in tagged])]

    paras: list[list[tuple[int, int, str]]] = []
    cur: list[tuple[int, int, str]] = []
    for item in tagged:
        if not item[2].strip():
            if cur:
                paras.append(cur)
                cur = []
        else:
            cur.append(item)
    if cur:
        paras.append(cur)

    chunks: list[tuple[int, int, str, list[tuple[int, int]]]] = []
    buf: list[tuple[int, int, str]] = []
    buf_len = 0

    def flush_buf() -> None:
        nonlocal buf, buf_len
        if not buf:
            return
        txt = "\n".join(x[2] for x in buf).strip()
        if txt:
            chunks.append((buf[0][0], buf[-1][0], txt, [(x[0], x[1]) for x in buf]))
        buf = []
        buf_len = 0

    for para in paras:
        p_txt = "\n".join(x[2] for x in para)
        if buf_len + len(p_txt) + 2 > max_chars and buf:
            flush_buf()
        if len(p_txt) <= max_chars:
            if buf:
                buf.append((para[0][0], para[0][1], ""))
            buf.extend(para)
            buf_len += len(p_txt) + 2
        else:
            for ln in para:
                if buf_len + len(ln[2]) + 1 > max_chars and buf:
                    flush_buf()
                buf.append(ln)
                buf_len += len(ln[2]) + 1
    flush_buf()
    return chunks


def parse_document_structure_v2(
    doc_id: str, meta: dict, cleaned_pages: list[dict], *, id_prefix: str | None = None
) -> tuple[list[dict], list[dict], list[dict], int]:
    """Parser estructural jurídico v2 con trazabilidad exacta de segmentos literales."""
    prefix = id_prefix or doc_id
    nodes: list[dict] = []
    units: list[dict] = []
    all_segments: list[dict] = []
    node_seq = 0
    unit_seq = 0
    total_concordancias = 0

    pages_by_num = {pg["page_num"]: pg for pg in cleaned_pages}
    tagged_lines: list[tuple[int, int, str]] = []
    for pg in cleaned_pages:
        pnum = pg["page_num"]
        for orig_lno, _raw_ln, norm_ln in pg["tracked_lines"]:
            tagged_lines.append((pnum, orig_lno, norm_ln))

    if not tagged_lines:
        return nodes, units, all_segments, 0

    is_pei = (
        meta["tipo_norma"] == "acuerdo_academico"
        and meta["numero_norma"] == "589"
        and meta["anio"] == 2021
    )
    is_instructivo = meta["tipo_norma"] == "instructivo"
    active_stack: dict[int, tuple[str, str]] = {}

    def add_node(
        node_type: str, label: str, heading_title: str | None, depth: int, p_start: int, p_end: int
    ) -> str:
        nonlocal node_seq
        node_seq += 1
        nid = f"{prefix}:n{node_seq:04d}"
        parent_id = None
        for d in sorted(active_stack.keys(), reverse=True):
            if d < depth:
                parent_id = active_stack[d][0]
                break
        for d in list(active_stack.keys()):
            if d >= depth:
                del active_stack[d]
        disp = f"{label}: {heading_title}" if heading_title else label
        active_stack[depth] = (nid, disp)
        nodes.append(
            {
                "node_id": nid,
                "doc_id": doc_id,
                "parent_node_id": parent_id,
                "node_type": node_type,
                "label": label,
                "heading_title": heading_title,
                "depth": depth,
                "ordinal_index": node_seq,
                "page_start": p_start,
                "page_end": p_end,
            }
        )
        return nid

    def current_hierarchy_path() -> list[str]:
        return [active_stack[d][1] for d in sorted(active_stack.keys()) if d < 5]

    cur_lines: list[tuple[int, int, str]] = []
    cur_conc_blocks: list[str] = []
    cur_type = "encabezado_objeto"
    cur_label = "Encabezado y objeto"
    cur_art_num: str | None = None
    cur_node_id: str | None = None
    cur_hier_snapshot: list[str] = []

    def flush_unit() -> None:
        nonlocal cur_lines, cur_conc_blocks, unit_seq
        while cur_lines and not cur_lines[0][2].strip():
            cur_lines.pop(0)
        while cur_lines and not cur_lines[-1][2].strip():
            cur_lines.pop()
        if not cur_lines:
            cur_conc_blocks = []
            return

        subchunks = split_tracked_coords_cleanly(cur_lines, max_chars=3400)
        conc_joined = "\n\n".join(cur_conc_blocks).strip() or None
        parent_uid: str | None = None
        base_bc_parts = [meta["nombre_corto"]] + cur_hier_snapshot + [cur_label]
        base_bc = " > ".join(p for p in base_bc_parts if p)

        full_clean = "\n".join(x[2] for x in cur_lines).strip()
        art_status, art_ev = detect_article_status(cur_type, full_clean)

        for idx, (_sp1, _sp2, sub_clean, coords) in enumerate(subchunks):
            unit_seq += 1
            uid = f"{prefix}:u{unit_seq:04d}"
            is_sub = 1 if len(subchunks) > 1 else 0
            if idx == 0 and is_sub:
                parent_uid = uid
            label_use = f"{cur_label} (parte {idx + 1}/{len(subchunks)})" if is_sub else cur_label
            bc_use = f"{base_bc} (parte {idx + 1}/{len(subchunks)})" if is_sub else base_bc
            segs = materialize_segments(uid, doc_id, coords, pages_by_num)
            if not segs:
                unit_seq -= 1
                continue
            any_rev = 1 if any(s["needs_review"] for s in segs) else 0
            units.append(
                {
                    "unit_id": uid,
                    "doc_id": doc_id,
                    "node_id": cur_node_id,
                    "parent_unit_id": parent_uid if (is_sub and idx > 0) else None,
                    "unit_type": cur_type,
                    "article_number": cur_art_num,
                    "article_status": art_status,
                    "article_status_evidence": art_ev,
                    "citation_label": f"{meta['nombre_corto']} · {label_use}",
                    "breadcrumb": bc_use,
                    "page_start": segs[0]["page"],
                    "page_end": segs[-1]["page"],
                    "char_count": len(sub_clean),
                    "word_count": len(sub_clean.split()),
                    "clean_text": sub_clean,
                    "concordancias_text": conc_joined if idx == 0 else None,
                    "search_text": "",
                    "is_subchunk": is_sub,
                    "any_segment_needs_review": any_rev,
                }
            )
            all_segments.extend(segs)

        cur_lines = []
        cur_conc_blocks = []

    in_conc = False
    conc_buf: list[str] = []
    blank_streak = 0
    in_pei_body = False
    i = 0
    n_lines = len(tagged_lines)

    while i < n_lines:
        pnum, orig_lno, ln = tagged_lines[i]
        st = ln.strip()

        if is_pei and pnum >= 3 and not in_pei_body:
            flush_unit()
            in_pei_body = True
            active_stack.clear()
            cur_type = "seccion_narrativa"
            cur_label = "Portada y créditos PEI"
            cur_art_num = None
            cur_node_id = add_node(
                "anexo", "Documento PEI", "Proyecto Educativo Institucional", 1, pnum, pnum
            )
            cur_hier_snapshot = current_hierarchy_path()

        if in_conc:
            if not st:
                blank_streak += 1
                conc_buf.append("")
                i += 1
                continue
            breaks_conc = (
                bool(RE_ARTICULO.match(st))
                or bool(RE_CAPITULO.match(st))
                or bool(RE_TITULO.match(st))
                or bool(RE_LIBRO.match(st))
                or bool(RE_SECCION.match(st))
                or bool(RE_SIGNATURE_END.match(st))
                or (blank_streak >= 1 and bool(RE_LITERAL_OR_NUM.match(st)))
                or (
                    blank_streak >= 1
                    and not RE_CONCORDANCIA_CONT.match(st)
                    and not re.match(r"^[a-záéíóúñ]", st)
                )
            )
            if not breaks_conc:
                blank_streak = 0
                conc_buf.append(st)
                i += 1
                continue
            c_txt = "\n".join(conc_buf).strip()
            if c_txt:
                cur_conc_blocks.append(c_txt)
                total_concordancias += 1
            conc_buf = []
            in_conc = False
            blank_streak = 0

        if RE_CONCORDANCIA_START.match(st):
            in_conc = True
            conc_buf = [st]
            blank_streak = 0
            i += 1
            continue

        if in_pei_body:
            in_printed_toc = pnum in (8, 9)
            if not in_printed_toc and st:
                m_parte = RE_PARTE.match(st)
                m_named = RE_PEI_NAMED.match(st)
                m_num = RE_PEI_HEADING.match(st)
                if m_num:
                    first_num = int(m_num.group(1).rstrip(".").split(".")[0])
                    if first_num > 15 or len(m_num.group(2)) > 85 or m_num.group(2).endswith("."):
                        m_num = None
                if m_parte and len(st) <= 90:
                    flush_unit()
                    lbl = m_parte.group(1).strip().rstrip(":")
                    ht = m_parte.group(2).strip(" :.-") or None
                    cur_node_id = add_node("parte", lbl, ht, 1, pnum, pnum)
                    cur_type = "seccion_narrativa"
                    cur_label = f"{lbl}: {ht}" if ht else lbl
                    cur_art_num = None
                    cur_hier_snapshot = current_hierarchy_path()[:-1]
                    cur_lines.append((pnum, orig_lno, ln))
                    i += 1
                    continue
                if m_named:
                    flush_unit()
                    lbl = m_named.group(1).strip()
                    cur_node_id = add_node("subseccion", lbl, None, 2, pnum, pnum)
                    cur_type = "seccion_narrativa"
                    cur_label = lbl
                    cur_art_num = None
                    cur_hier_snapshot = current_hierarchy_path()[:-1]
                    cur_lines.append((pnum, orig_lno, ln))
                    i += 1
                    continue
                if m_num:
                    flush_unit()
                    num_tok = m_num.group(1).rstrip(".")
                    ht = m_num.group(2).strip()
                    depth = min(4, num_tok.count(".") + 2)
                    cur_node_id = add_node(
                        "subseccion", f"Sección {num_tok}", ht, depth, pnum, pnum
                    )
                    cur_type = "seccion_narrativa"
                    cur_label = f"{num_tok}. {ht}"
                    cur_art_num = None
                    cur_hier_snapshot = current_hierarchy_path()[:-1]
                    cur_lines.append((pnum, orig_lno, ln))
                    i += 1
                    continue
            if st or cur_lines:
                cur_lines.append((pnum, orig_lno, ln))
            i += 1
            continue

        if is_instructivo:
            is_ins_head = st in (
                "IMPORTANTE:",
                "PROCEDIMIENTO DE INSCRIPCIÓN",
                "SELECCIÓN DE ASPIRANTES",
                "FUNDAMENTACIÓN LEGAL",
                "CRONOGRAMA",
                "REQUISITOS",
            ) or bool(re.match(r"^(?:Definici[óo]n\s+de\s+\w+|Comunidad\s+Negra)\.", st))
            if is_ins_head:
                flush_unit()
                lbl = st.split(".")[0].rstrip(":")[:75]
                cur_node_id = add_node("subseccion", lbl, None, 2, pnum, pnum)
                cur_type = "seccion_narrativa"
                cur_label = lbl
                cur_art_num = None
                cur_hier_snapshot = current_hierarchy_path()[:-1]
            if st or cur_lines:
                cur_lines.append((pnum, orig_lno, ln))
            i += 1
            continue

        if st:
            matched_container = None
            for kind, regex, depth in (
                ("libro", RE_LIBRO, 1),
                ("parte", RE_PARTE, 1),
                ("titulo", RE_TITULO, 2),
                ("capitulo", RE_CAPITULO, 3),
                ("seccion", RE_SECCION, 4),
            ):
                m = regex.match(st)
                if m and is_valid_heading_line(m.group(2)):
                    matched_container = (
                        kind,
                        depth,
                        m.group(1).strip(),
                        m.group(2).strip(" .:-"),
                    )
                    break

            if matched_container and cur_type != "considerandos":
                kind, depth, lbl, rest_title = matched_container
                title_parts = [rest_title] if rest_title else []
                j = i + 1
                blank_gap = 0
                while j < n_lines and len(title_parts) < 3:
                    nxt_raw = tagged_lines[j][2].strip()
                    if not nxt_raw:
                        blank_gap += 1
                        if blank_gap > 1 or title_parts:
                            break
                        j += 1
                        continue
                    if (
                        len(nxt_raw) <= 100
                        and not RE_ARTICULO.match(nxt_raw)
                        and not RE_CAPITULO.match(nxt_raw)
                        and not RE_TITULO.match(nxt_raw)
                        and not RE_LIBRO.match(nxt_raw)
                        and not RE_SECCION.match(nxt_raw)
                        and not RE_CONCORDANCIA_START.match(nxt_raw)
                        and not RE_CONSIDERANDO.match(nxt_raw)
                        and not RE_RESUELVE_ACUERDA.match(nxt_raw)
                        and not re.match(
                            r"^(?:[a-z]\.|\d+\.|PAR[ÁA]GRAFO|NOTA:|<|\()", nxt_raw, re.I
                        )
                        and (not title_parts or nxt_raw.isupper() or len(nxt_raw) <= 65)
                    ):
                        title_parts.append(nxt_raw.strip(" .:-"))
                        i = j
                        j += 1
                    else:
                        break
                full_heading_title = " ".join(p for p in title_parts if p).strip() or None
                flush_unit()
                add_node(kind, lbl.upper(), full_heading_title, depth, pnum, pnum)
                cur_type = "encabezado_objeto"
                cur_label = lbl.upper() + (f" ({full_heading_title})" if full_heading_title else "")
                cur_art_num = None
                cur_node_id = active_stack[depth][0]
                cur_hier_snapshot = current_hierarchy_path()[:-1]
                i += 1
                continue

            if RE_CONSIDERANDO.match(st) and cur_type == "encabezado_objeto":
                flush_unit()
                cur_node_id = add_node("considerandos", "CONSIDERANDO", None, 2, pnum, pnum)
                cur_type = "considerandos"
                cur_label = "Considerandos"
                cur_art_num = None
                cur_hier_snapshot = []
                cur_lines.append((pnum, orig_lno, ln))
                i += 1
                continue

            if RE_RESUELVE_ACUERDA.match(st) and cur_type == "considerandos":
                cur_lines.append((pnum, orig_lno, ln))
                flush_unit()
                cur_type = "encabezado_objeto"
                cur_label = "Parte dispositiva"
                cur_art_num = None
                cur_node_id = None
                cur_hier_snapshot = current_hierarchy_path()
                i += 1
                continue

            m_art = RE_ARTICULO.match(st) if cur_type != "considerandos" else None
            if m_art:
                art_num = normalize_article_num(m_art.group(1))
                art_rest = m_art.group(2).strip()
                epigrafe = None
                m_ep = re.match(r"^([A-ZÁÉÍÓÚÑ][^.:\n]{2,85}?)[.:](?:\s|$)", art_rest)
                if m_ep and len(m_ep.group(1).split()) <= 12:
                    epigrafe = m_ep.group(1).strip()
                flush_unit()
                art_label = f"Artículo {art_num}"
                cur_node_id = add_node("articulo", art_label, epigrafe, 5, pnum, pnum)
                cur_type = "articulo"
                cur_label = f"{art_label} ({epigrafe})" if epigrafe else art_label
                cur_art_num = art_num
                cur_hier_snapshot = current_hierarchy_path()
                cur_lines.append((pnum, orig_lno, ln))
                i += 1
                continue

        if st or cur_lines:
            cur_lines.append((pnum, orig_lno, ln))
        i += 1

    if in_conc and conc_buf:
        c_txt = "\n".join(conc_buf).strip()
        if c_txt:
            cur_conc_blocks.append(c_txt)
            total_concordancias += 1
    flush_unit()

    node_map = {nd["node_id"]: nd for nd in nodes}
    for nd in reversed(nodes):
        pid = nd["parent_node_id"]
        if pid and pid in node_map:
            node_map[pid]["page_end"] = max(node_map[pid]["page_end"], nd["page_end"])

    return nodes, units, all_segments, total_concordancias


def extract_norm_references(doc_id: str, meta: dict, units: list[dict]) -> list[dict]:
    """Extrae relaciones normativas operativas desde título y artículos dispositivos."""
    refs: list[dict] = []
    seen: set[tuple] = set()

    candidate_texts: list[tuple[str, int | None, str]] = [("title", 1, meta["titulo_completo"])]
    for u in units:
        if u.get("unit_type") != "articulo":
            continue
        txt = u["clean_text"]
        if re.search(
            r"(?i)\b(derog\w+|sub?stitu\w+|modific\w+|adicion\w+|subrog\w+|vigencia|reglament\w+)\b",
            txt,
        ):
            candidate_texts.append(("articulo", u["page_start"], txt[:2200]))

    self_num = (meta["numero_norma"] or "").lstrip("0")
    self_anio = meta["anio"]
    self_tipo = meta["tipo_norma"]

    def norm_target_tipo(raw_t: str) -> str:
        t = raw_t.lower()
        if "acuerdo superior" in t:
            return "acuerdo_superior"
        if "acuerdo acad" in t:
            return "acuerdo_academico"
        if "rectoral" in t:
            return "resolucion_rectoral"
        if "resoluci" in t:
            return "resolucion_otra"
        if "decreto" in t:
            return "decreto"
        if "ley" in t:
            return "ley"
        return "otro"

    def norm_rel_type(raw_v: str) -> str:
        v = raw_v.lower()
        if "stitu" in v:
            return "sustituye"
        if "derog" in v:
            return "deroga"
        if "subrog" in v:
            return "subroga"
        if "modific" in v:
            return "modifica"
        if "adicion" in v:
            return "adiciona"
        return "reglamenta"

    for scope, pnum, text in candidate_texts:
        flat = re.sub(r"\s+", " ", text)
        for m in RE_NORM_REF.finditer(flat):
            raw_verb = m.group(1)
            rel = norm_rel_type(raw_verb)
            detail = m.group(2).strip(" ,;:-")
            t_tipo = norm_target_tipo(m.group(3))
            t_num = m.group(4).lstrip("0") or m.group(4)
            t_anio = int(m.group(5)) if m.group(5) else None

            if (
                t_tipo == self_tipo
                and t_num == self_num
                and (t_anio is None or t_anio == self_anio)
            ):
                continue

            prefix_ctx = flat[max(0, m.start() - 35) : m.start()].lower()
            if scope == "articulo" and re.search(
                r"por\s+(?:el|la|medio\s+del)\s+cual\s+se\s*$", prefix_ctx
            ):
                continue

            full_detail_probe = f"{raw_verb} {detail}"
            det_clean = (
                detail[:140]
                if detail
                and re.search(
                    r"(?i)art[íi]culo|cap[íi]tulo|t[íi]tulo|par[áa]grafo|literal|"
                    r"numeral|inciso|disposici[óo]n|integridad|totalidad",
                    full_detail_probe,
                )
                else (
                    "en su integridad"
                    if re.search(r"(?i)integridad|totalidad", raw_verb)
                    else None
                )
            )
            key = (rel, t_tipo, t_num, t_anio, det_clean)
            if key in seen:
                continue
            seen.add(key)
            evidence = flat[max(0, m.start() - 25) : min(len(flat), m.end() + 45)].strip()
            refs.append(
                {
                    "source_doc_id": doc_id,
                    "relation_type": rel,
                    "target_tipo": t_tipo,
                    "target_numero": t_num,
                    "target_anio": t_anio,
                    "target_doc_id": None,
                    "target_detalle": det_clean,
                    "evidence_text": evidence,
                    "source_page": pnum,
                    "source_scope": scope,
                }
            )
    return refs


def is_full_derogation_ref(ref: dict) -> bool:
    if ref.get("relation_type") not in ("deroga", "sustituye", "subroga"):
        return False
    if ref.get("source_scope") not in ("title", "articulo"):
        return False
    det = ref.get("target_detalle") or ""
    if det and RE_PARTIAL_SCOPE.search(det):
        return False
    return True


def resolve_vigencia_and_audit(docs_staged: list[dict], all_refs: list[dict]) -> list[dict]:
    """Enlaza referencias, propaga derogaciones totales sin límite de página y audita 0 fallos."""
    doc_by_id = {d["doc_id"]: d for d in docs_staged}
    lookup_by_key: dict[tuple, str] = {}
    for d in docs_staged:
        if d["numero_norma"]:
            num = (d["numero_norma"] or "").lstrip("0") or d["numero_norma"]
            lookup_by_key[(d["tipo_norma"], num, d["anio"])] = d["doc_id"]

    for r in all_refs:
        tgt_id = lookup_by_key.get((r["target_tipo"], r["target_numero"], r["target_anio"]))
        if tgt_id:
            r["target_doc_id"] = tgt_id

    for d in docs_staged:
        title_low = d["titulo_completo"].lower()
        is_mod = bool(
            re.search(
                r"—\s*por\s+(?:el|la|medio\s+del)\s+cual\s+se\s+"
                r"(?:modifica|adiciona|sub?stituye\s+el\s+cap[íi]tulo|deroga\s+el\s+acuerdo)",
                title_low,
            )
            and not re.search(
                r"sub?stituye\s+en\s+su\s+integridad|expide\s+el\s+estatuto|reglamenta\s+la\s+distinci",
                title_low,
            )
        )
        d["norm_role"] = "modificatoria" if is_mod else "principal"
        d["inferred_doc_status"] = "vigente_inferida"
        d["inferred_status_evidence"] = (
            "Norma modificatoria vigente (consulta conjunta con norma base)" if is_mod else None
        )

    full_internal_refs = [r for r in all_refs if r["target_doc_id"] and is_full_derogation_ref(r)]
    full_internal_refs.sort(
        key=lambda r: (
            -(doc_by_id[r["source_doc_id"]]["anio"] or 0),
            0 if r.get("source_scope") == "title" else 1,
            r.get("source_page") or 999,
        )
    )

    for _ in range(3):
        changed = False
        for r in full_internal_refs:
            src_doc = doc_by_id[r["source_doc_id"]]
            tgt_doc = doc_by_id[r["target_doc_id"]]
            if src_doc["inferred_doc_status"] == "derogada_o_sustituida":
                continue
            if src_doc["anio"] and tgt_doc["anio"] and src_doc["anio"] < tgt_doc["anio"]:
                continue
            if tgt_doc["inferred_doc_status"] != "derogada_o_sustituida":
                tgt_doc["inferred_doc_status"] = "derogada_o_sustituida"
                tgt_doc["inferred_status_evidence"] = (
                    f"{r['relation_type'].capitalize()} por {src_doc['nombre_corto']} "
                    f"({r['source_scope']}, pág. {r['source_page']})"
                )
                changed = True
        if not changed:
            break

    contradictions = []
    for r in full_internal_refs:
        src_doc = doc_by_id[r["source_doc_id"]]
        tgt_doc = doc_by_id[r["target_doc_id"]]
        if src_doc["inferred_doc_status"] == "derogada_o_sustituida":
            continue
        if src_doc["anio"] and tgt_doc["anio"] and src_doc["anio"] < tgt_doc["anio"]:
            continue
        if tgt_doc["inferred_doc_status"] != "derogada_o_sustituida":
            contradictions.append(
                {
                    "source": src_doc["nombre_corto"],
                    "target": tgt_doc["nombre_corto"],
                    "relation": r["relation_type"],
                    "page": r["source_page"],
                    "scope": r["source_scope"],
                }
            )
    return contradictions


def build_structural_summary(meta: dict, nodes: list[dict], refs: list[dict]) -> str:
    top_headings = [
        f"{nd['label']}" + (f": {nd['heading_title']}" if nd["heading_title"] else "")
        for nd in nodes
        if nd["node_type"] in ("libro", "parte", "titulo", "capitulo", "subseccion")
        and nd["depth"] <= 3
    ]
    toc_preview = " | ".join(top_headings[:18])
    if len(top_headings) > 18:
        toc_preview += f" | (+{len(top_headings) - 18} secciones)"
    rel_summary = ", ".join(
        f"{r['relation_type']} {r['target_tipo']} {r['target_numero']}/{r['target_anio'] or '?'}"
        for r in refs[:4]
    )
    parts = [meta["titulo_completo"]]
    if toc_preview:
        parts.append(f"Estructura: {toc_preview}")
    if rel_summary:
        parts.append(f"Relaciones: {rel_summary}")
    return " · ".join(parts)


def init_schema_v2(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA foreign_keys = ON;
        PRAGMA journal_mode = WAL;

        CREATE TABLE norm_build_meta (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            schema_version TEXT NOT NULL,
            builder_version TEXT NOT NULL,
            segmentation_version TEXT NOT NULL,
            manifest_sha256 TEXT NOT NULL,
            generation_digest TEXT NOT NULL,
            built_at_utc TEXT NOT NULL,
            source_db_fingerprint TEXT NOT NULL,
            total_docs INTEGER NOT NULL,
            total_docs_with_units INTEGER NOT NULL,
            total_editions INTEGER NOT NULL,
            total_units INTEGER NOT NULL,
            total_segments INTEGER NOT NULL,
            contradictions_count INTEGER NOT NULL,
            literal_verified_count INTEGER NOT NULL,
            audit_lines_stripped INTEGER NOT NULL,
            signature_lines_stripped INTEGER NOT NULL
        );

        CREATE TABLE norm_documents (
            doc_id TEXT PRIMARY KEY,
            source_id_origen TEXT NOT NULL UNIQUE,
            document_id TEXT,
            version INTEGER,
            sha256 TEXT,
            extraction_status TEXT,
            extraction_revision TEXT,
            catalog_validity TEXT NOT NULL,
            catalog_validity_from TEXT,
            catalog_validity_until TEXT,
            is_latest INTEGER,
            canonical_key TEXT NOT NULL,
            categoria TEXT NOT NULL,
            coleccion_origen TEXT NOT NULL,
            tipo_norma TEXT NOT NULL,
            numero_norma TEXT,
            anio INTEGER,
            fecha_expedicion TEXT,
            organo_emisor TEXT NOT NULL,
            titulo_original_bd TEXT NOT NULL,
            titulo_completo TEXT NOT NULL,
            nombre_corto TEXT NOT NULL,
            norm_role TEXT NOT NULL,
            inferred_doc_status TEXT NOT NULL,
            inferred_status_evidence TEXT,
            effective_period_start TEXT,
            effective_period_end TEXT,
            text_origin TEXT NOT NULL,
            ocr_quality_tier TEXT NOT NULL,
            ocr_score REAL NOT NULL,
            any_page_needs_review INTEGER NOT NULL,
            pending_reason TEXT,
            page_count INTEGER NOT NULL,
            article_count INTEGER NOT NULL,
            section_count INTEGER NOT NULL,
            unit_count INTEGER NOT NULL,
            segment_count INTEGER NOT NULL,
            concordancias_count INTEGER NOT NULL,
            raw_char_count INTEGER NOT NULL,
            clean_char_count INTEGER NOT NULL,
            resumen_estructural TEXT NOT NULL
        );

        CREATE TABLE norm_document_editions (
            edition_id INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical_doc_id TEXT NOT NULL REFERENCES norm_documents(doc_id),
            canonical_key TEXT NOT NULL,
            source_id_origen TEXT NOT NULL UNIQUE,
            document_id TEXT,
            version INTEGER,
            sha256 TEXT,
            catalog_validity TEXT,
            edition_role TEXT NOT NULL,
            collection_id TEXT NOT NULL,
            differs_collection_from_canonical INTEGER NOT NULL,
            text_origin TEXT NOT NULL,
            ocr_quality_tier TEXT NOT NULL,
            title_original TEXT NOT NULL,
            page_count INTEGER NOT NULL,
            char_count INTEGER NOT NULL,
            ocr_score REAL NOT NULL,
            mods_count INTEGER NOT NULL,
            concordancias_count INTEGER NOT NULL,
            max_year INTEGER NOT NULL,
            selection_reason TEXT NOT NULL
        );

        CREATE TABLE norm_references (
            ref_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_doc_id TEXT NOT NULL REFERENCES norm_documents(doc_id),
            relation_type TEXT NOT NULL,
            target_tipo TEXT NOT NULL,
            target_numero TEXT,
            target_anio INTEGER,
            target_doc_id TEXT REFERENCES norm_documents(doc_id),
            target_detalle TEXT,
            evidence_text TEXT NOT NULL,
            source_page INTEGER,
            source_scope TEXT NOT NULL
        );

        CREATE TABLE norm_structure_nodes (
            node_id TEXT PRIMARY KEY,
            doc_id TEXT NOT NULL REFERENCES norm_documents(doc_id),
            parent_node_id TEXT REFERENCES norm_structure_nodes(node_id),
            node_type TEXT NOT NULL,
            label TEXT NOT NULL,
            heading_title TEXT,
            depth INTEGER NOT NULL,
            ordinal_index INTEGER NOT NULL,
            page_start INTEGER NOT NULL,
            page_end INTEGER NOT NULL
        );

        CREATE TABLE norm_units (
            unit_id TEXT PRIMARY KEY,
            doc_id TEXT NOT NULL REFERENCES norm_documents(doc_id),
            node_id TEXT REFERENCES norm_structure_nodes(node_id),
            parent_unit_id TEXT REFERENCES norm_units(unit_id),
            unit_type TEXT NOT NULL,
            article_number TEXT,
            article_status TEXT NOT NULL,
            article_status_evidence TEXT,
            citation_label TEXT NOT NULL,
            breadcrumb TEXT NOT NULL,
            page_start INTEGER NOT NULL,
            page_end INTEGER NOT NULL,
            char_count INTEGER NOT NULL,
            word_count INTEGER NOT NULL,
            clean_text TEXT NOT NULL,
            concordancias_text TEXT,
            search_text TEXT NOT NULL,
            is_subchunk INTEGER NOT NULL,
            any_segment_needs_review INTEGER NOT NULL
        );

        CREATE TABLE norm_unit_segments (
            segment_id INTEGER PRIMARY KEY AUTOINCREMENT,
            unit_id TEXT NOT NULL REFERENCES norm_units(unit_id),
            seq INTEGER NOT NULL,
            source_id TEXT NOT NULL,
            page INTEGER NOT NULL,
            line_start INTEGER NOT NULL,
            line_end INTEGER NOT NULL,
            method TEXT NOT NULL,
            needs_review INTEGER NOT NULL,
            literal_text TEXT NOT NULL,
            UNIQUE (unit_id, seq)
        );

        CREATE INDEX idx_norm_units_doc ON norm_units(doc_id);
        CREATE INDEX idx_norm_segments_unit ON norm_unit_segments(unit_id);
        CREATE INDEX idx_norm_refs_target ON norm_references(target_doc_id);
        CREATE INDEX idx_norm_editions_canon ON norm_document_editions(canonical_doc_id);

        CREATE VIRTUAL TABLE norm_units_fts USING fts5(
            unit_id UNINDEXED,
            doc_id UNINDEXED,
            citation_label,
            breadcrumb,
            clean_text,
            concordancias_text,
            tokenize = 'unicode61 remove_diacritics 2'
        );
        """
    )


def _detect_petition_collections(src_conn: sqlite3.Connection) -> set[str]:
    rows = src_conn.execute(
        "SELECT DISTINCT json_extract(body, '$.collection_id') "
        "FROM sources "
        "WHERE json_extract(body, '$.category') = 'historical_petition' "
        "AND json_extract(body, '$.collection_id') IS NOT NULL"
    ).fetchall()
    return {str(r[0]) for r in rows if r[0]}


def _load_sector_issuers(src_conn: sqlite3.Connection) -> dict[str, str]:
    has_table = src_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_sector_labels'"
    ).fetchone()
    if not has_table:
        return {}
    return {
        str(r[0]): str(r[1])
        for r in src_conn.execute(
            "SELECT source_id, issuer FROM source_sector_labels WHERE issuer IS NOT NULL"
        ).fetchall()
    }


def select_normative_candidates(
    src_conn: sqlite3.Connection, config: BuildConfig
) -> tuple[list[dict], list[dict], dict]:
    """Selecciona y deduplica normas públicas limpias + Oleada 1 OCR desde `biblioteca.sqlite`."""
    petition_cols = (
        _detect_petition_collections(src_conn) if config.exclude_petition_collections else set()
    )
    excluded_cols = set(config.exclude_collections) | petition_cols
    included_cols = set(config.include_collections)
    manifest_ids = set(config.manifest_source_ids)

    # Solo el puente del corpus declara alias de colección. Dos ediciones de biblioteca
    # con igual document_id o prefijo siguen siendo fuentes distintas.
    aliases: dict[str, str] = {}
    if src_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='corpus_collection_aliases'"
    ).fetchone():
        aliases = dict(
            src_conn.execute("SELECT alias_id, physical_id FROM corpus_collection_aliases")
        )

    rows = src_conn.execute(
        "SELECT id, document_id, version, body, pages "
        "FROM sources "
        "WHERE json_extract(body, '$.category') IN ('institutional_norm', 'national_norm')"
    ).fetchall()

    native_cands: list[dict] = []
    ocr_cands: list[dict] = []
    skipped: Counter[str] = Counter()

    for row in rows:
        sid = str(row["id"])
        body = json.loads(row["body"] or "{}")
        pages = json.loads(row["pages"] or "[]")

        if manifest_ids and sid not in manifest_ids:
            continue
        if body.get("case_id"):
            skipped["case_scoped"] += 1
            continue
        col = str(body.get("collection_id") or "").strip()
        if not col:
            skipped["missing_collection"] += 1
            continue
        if col in excluded_cols:
            skipped["excluded_collection"] += 1
            continue
        if included_cols and col not in included_cols:
            skipped["outside_include_collections"] += 1
            continue
        if not pages:
            skipped["no_pages"] += 1
            continue

        n_pages = len(pages)
        ocr_pages = sum(1 for pg in pages if (pg.get("method") or "native") != "native")
        title = (body.get("title") or "").strip()
        p1 = (pages[0].get("text") or "") if pages else ""
        cat = str(body.get("category") or "")
        full_text = "\n".join((pg.get("text") or "") for pg in pages)
        ns = inspect_noise(full_text)
        ckey = canonical_key(aliases.get(sid, sid), title, p1, cat)

        if ocr_pages == 0:
            is_clean = (
                ns["ocr_score"] < config.native_max_ocr_score
                and ns["umlaut_rate"] < config.native_max_umlaut_rate
            )
            if not is_clean and not manifest_ids:
                skipped["native_noisy_ocr_embedded"] += 1
                continue
            mods_cnt, conc_cnt, max_yr = edition_richness_metrics(full_text)
            native_cands.append(
                {
                    "id": sid,
                    "document_id": row["document_id"] or body.get("document_id"),
                    "version": (
                        row["version"] if row["version"] is not None else body.get("version")
                    ),
                    "body": body,
                    "pages_raw": pages,
                    "collection_id": col,
                    "category": cat,
                    "is_official_collection": is_official_collection(col, cat),
                    "pages": n_pages,
                    "chars": len(full_text),
                    "ocr_score": ns["ocr_score"],
                    "mods_count": mods_cnt,
                    "concordancias_count": conc_cnt,
                    "max_year": max_yr,
                    "canonical_key": ckey,
                    "title": title,
                    "text_origin": "native",
                    "ocr_quality_tier": "native",
                }
            )
        elif config.include_ocr_wave1 or manifest_ids:
            yr = extract_year_hint(title, p1)
            ocr_tier = classify_ocr_quality(full_text, n_pages, ns)
            in_wave1 = (
                ((yr or 0) >= config.ocr_wave1_min_year or col == "drive-admisiones-udea-2027-1")
                and ns["ocr_score"] < config.ocr_wave1_max_score
                and ocr_tier != "auto_tier_c"
            )
            if not in_wave1 and not manifest_ids:
                skipped["ocr_outside_wave1"] += 1
                continue
            ocr_cands.append(
                {
                    "id": sid,
                    "document_id": row["document_id"] or body.get("document_id"),
                    "version": (
                        row["version"] if row["version"] is not None else body.get("version")
                    ),
                    "body": body,
                    "pages_raw": pages,
                    "collection_id": col,
                    "category": cat,
                    "is_official_collection": is_official_collection(col, cat),
                    "pages": n_pages,
                    "chars": len(full_text),
                    "ocr_score": ns["ocr_score"],
                    "mods_count": 0,
                    "concordancias_count": 0,
                    "max_year": yr or 0,
                    "canonical_key": ckey,
                    "title": title,
                    "text_origin": "ocr",
                    "ocr_quality_tier": ocr_tier,
                }
            )
        else:
            skipped["ocr_disabled"] += 1

    # Deduplicar nativas conservando todas las ediciones
    native_by_key: dict[str, list[dict]] = defaultdict(list)
    for c in native_cands:
        native_by_key[c["canonical_key"]].append(c)

    selected_docs: list[dict] = []
    editions_registry: list[dict] = []
    native_keys_seen: set[str] = set()

    for ckey in sorted(native_by_key.keys()):
        group = sorted(native_by_key[ckey], key=edition_sort_key)
        winner = group[0]
        runner_up = group[1] if len(group) > 1 else None
        win_reason = describe_edition_selection(winner, runner_up)
        selected_docs.append(winner)
        if not ckey.startswith("unique:"):
            native_keys_seen.add(ckey)

        editions_registry.append(
            _make_edition_record(winner, winner["id"], "canonical", win_reason)
        )
        for sec in group[1:]:
            editions_registry.append(
                _make_edition_record(
                    sec,
                    winner["id"],
                    "secondary_edition",
                    f"Edición secundaria superada por {winner['id'][:10]} ({win_reason})",
                )
            )

    # Deduplicar Oleada 1 OCR excluyendo solapamiento con nativas limpias
    ocr_by_key: dict[str, list[dict]] = defaultdict(list)
    for c in ocr_cands:
        if not manifest_ids and c["canonical_key"] in native_keys_seen:
            skipped["ocr_overlaps_native"] += 1
            continue
        ocr_by_key[c["canonical_key"]].append(c)

    for ckey in sorted(ocr_by_key.keys()):
        group = sorted(ocr_by_key[ckey], key=lambda x: (x["ocr_score"], -x["pages"], x["id"]))
        winner = group[0]
        selected_docs.append(winner)
        editions_registry.append(
            _make_edition_record(
                winner,
                winner["id"],
                "canonical_ocr_wave1",
                f"Oleada 1 OCR algorítmico ({winner['ocr_quality_tier']}, "
                f"ocr_score={winner['ocr_score']})",
            )
        )
        for sec in group[1:]:
            editions_registry.append(
                _make_edition_record(
                    sec,
                    winner["id"],
                    "secondary_ocr_edition",
                    f"Edición OCR secundaria superada por {winner['id'][:10]}",
                )
            )

    # La mejor colección puede ser un alias. Se conserva el registro de cada edición,
    # pero estructura, citas y segmentos siempre apuntan al ID físico del corpus.
    for doc in selected_docs:
        doc["id"] = aliases.get(doc["id"], doc["id"])
    for edition in editions_registry:
        winner_id = edition["canonical_doc_id"]
        edition["canonical_doc_id"] = aliases.get(winner_id, winner_id)
    selected_docs.sort(key=lambda x: (x["text_origin"] != "native", x["collection_id"], x["id"]))
    return selected_docs, editions_registry, {
        "skipped": dict(skipped),
        "excluded_petition_collections": sorted(petition_cols),
    }


def _make_edition_record(
    cand: dict, canonical_doc_id: str, edition_role: str, selection_reason: str
) -> dict:
    body = cand["body"]
    return {
        "canonical_doc_id": canonical_doc_id,
        "canonical_key": cand["canonical_key"],
        "source_id_origen": cand["id"],
        "document_id": cand["document_id"],
        "version": cand["version"],
        "sha256": body.get("sha256"),
        "catalog_validity": body.get("validity") or "unknown",
        "edition_role": edition_role,
        "collection_id": cand["collection_id"],
        "differs_collection_from_canonical": 0,  # se calcula tras conocer colección canónica
        "text_origin": cand["text_origin"],
        "ocr_quality_tier": cand["ocr_quality_tier"],
        "title_original": cand["title"],
        "page_count": cand["pages"],
        "char_count": cand["chars"],
        "ocr_score": float(cand["ocr_score"]),
        "mods_count": int(cand["mods_count"]),
        "concordancias_count": int(cand["concordancias_count"]),
        "max_year": int(cand["max_year"]),
        "selection_reason": selection_reason,
    }


def verify_normative_index(db_path: Path, src_db: Path | None = None) -> dict:
    """Verifica todos los invariantes PR-1 sobre una base normativa v2."""
    conn = _open_readonly(db_path)
    failures: list[str] = []
    checks: dict[str, object] = {}

    try:
        ic = conn.execute("PRAGMA integrity_check").fetchone()[0]
        checks["integrity_check"] = ic
        if ic != "ok":
            failures.append(f"integrity_check={ic}")

        meta_row = conn.execute("SELECT * FROM norm_build_meta WHERE id=1").fetchone()
        if meta_row is None:
            failures.append("norm_build_meta missing")
            return {"passed": False, "failures": failures, "checks": checks}
        meta = dict(meta_row)
        checks["meta"] = {
            k: meta[k]
            for k in (
                "schema_version",
                "builder_version",
                "segmentation_version",
                "generation_digest",
                "total_docs",
                "total_docs_with_units",
                "total_editions",
                "total_units",
                "total_segments",
            )
        }

        # 1. Cero contradicciones de vigencia (meta + recomprobación viva)
        if meta["contradictions_count"] != 0:
            failures.append(f"contradictions_count={meta['contradictions_count']}")
        live_contradictions = 0
        rows_ref = conn.execute(
            """
            SELECT r.relation_type, r.source_scope, r.target_detalle,
                   s.anio AS src_anio, s.inferred_doc_status AS src_status,
                   t.anio AS tgt_anio, t.inferred_doc_status AS tgt_status
            FROM norm_references r
            JOIN norm_documents s ON s.doc_id = r.source_doc_id
            JOIN norm_documents t ON t.doc_id = r.target_doc_id
            """
        ).fetchall()
        for r in rows_ref:
            if not is_full_derogation_ref(dict(r)):
                continue
            if r["src_status"] == "derogada_o_sustituida":
                continue
            if r["src_anio"] and r["tgt_anio"] and r["src_anio"] < r["tgt_anio"]:
                continue
            if r["tgt_status"] != "derogada_o_sustituida":
                live_contradictions += 1
        checks["live_vigencia_contradictions"] = live_contradictions
        if live_contradictions != 0:
            failures.append(f"live_vigencia_contradictions={live_contradictions}")

        # 2. Cero fugas de IP / Informe de auditoría final en unidades, segmentos y FTS5
        audit_hits_units = []
        for r in conn.execute("SELECT unit_id, clean_text, search_text FROM norm_units"):
            if RE_FORBIDDEN_AUDIT.search(r["clean_text"]) or RE_FORBIDDEN_AUDIT.search(
                r["search_text"]
            ):
                audit_hits_units.append(r["unit_id"])
        audit_hits_segs = []
        for r in conn.execute("SELECT unit_id, seq, literal_text FROM norm_unit_segments"):
            if RE_FORBIDDEN_AUDIT.search(r["literal_text"]):
                audit_hits_segs.append(f"{r['unit_id']}#{r['seq']}")
        checks["audit_or_ip_leaks_units"] = len(audit_hits_units)
        checks["audit_or_ip_leaks_segments"] = len(audit_hits_segs)
        if audit_hits_units or audit_hits_segs:
            failures.append(
                f"audit/IP leaks: units={audit_hits_units[:5]}, segs={audit_hits_segs[:5]}"
            )

        # 3. Cero ligaduras PDF residuales en clean_text / search_text
        lig_cnt = conn.execute(
            "SELECT COUNT(*) FROM norm_units "
            "WHERE clean_text LIKE '%ﬁ%' OR clean_text LIKE '%ﬂ%' "
            "OR search_text LIKE '%ﬁ%' OR search_text LIKE '%ﬂ%'"
        ).fetchone()[0]
        checks["residual_ligatures"] = lig_cnt
        if lig_cnt != 0:
            failures.append(f"residual_ligatures={lig_cnt}")

        # 4. Etiquetas OCR honestas (sin 'ocr_verificado' ni valores fuera de contrato)
        origin_rows = conn.execute(
            "SELECT text_origin, ocr_quality_tier, COUNT(*) FROM norm_documents GROUP BY 1, 2"
        ).fetchall()
        origin_tiers = {f"{r[0]}:{r[1]}": r[2] for r in origin_rows}
        checks["text_origin_tiers"] = origin_tiers
        for r in origin_rows:
            if r[0] not in ALLOWED_TEXT_ORIGINS or r[1] not in ALLOWED_OCR_TIERS:
                failures.append(f"invalid origin/tier: {r[0]}:{r[1]}")

        # 5. Documentos vacíos con pending_reason obligatorio
        empty_missing_pending = conn.execute(
            "SELECT doc_id FROM norm_documents "
            "WHERE unit_count = 0 AND (pending_reason IS NULL OR TRIM(pending_reason) = '')"
        ).fetchall()
        checks["empty_docs_without_pending"] = len(empty_missing_pending)
        if empty_missing_pending:
            failures.append(
                f"empty_docs_without_pending={[r[0] for r in empty_missing_pending[:5]]}"
            )

        # 6. Cada unidad tiene >= 1 segmento literal y FTS5 sincronizado
        orphan_units = conn.execute(
            "SELECT COUNT(*) FROM norm_units u "
            "LEFT JOIN norm_unit_segments s ON s.unit_id = u.unit_id "
            "WHERE s.segment_id IS NULL"
        ).fetchone()[0]
        checks["units_without_segments"] = orphan_units
        if orphan_units != 0:
            failures.append(f"units_without_segments={orphan_units}")

        fts_cnt = conn.execute("SELECT COUNT(*) FROM norm_units_fts").fetchone()[0]
        unit_cnt = conn.execute("SELECT COUNT(*) FROM norm_units").fetchone()[0]
        checks["fts_unit_count_delta"] = abs(fts_cnt - unit_cnt)
        if fts_cnt != unit_cnt:
            failures.append(f"fts_count_mismatch: fts={fts_cnt} units={unit_cnt}")

        # 7. Coherencia de differs_collection_from_canonical en norm_document_editions
        bad_col_flags = conn.execute(
            """
            SELECT COUNT(*)
            FROM norm_document_editions e
            JOIN norm_documents d ON d.doc_id = e.canonical_doc_id
            WHERE e.differs_collection_from_canonical != (
                CASE WHEN e.collection_id != d.coleccion_origen THEN 1 ELSE 0 END
            )
            """
        ).fetchone()[0]
        checks["bad_edition_collection_flags"] = bad_col_flags
        if bad_col_flags != 0:
            failures.append(f"bad_edition_collection_flags={bad_col_flags}")

        # 8. Resumen informativo de vigencias, artículos derogados y presupuestos
        checks["catalog_validity_counts"] = dict(
            conn.execute(
                "SELECT catalog_validity, COUNT(*) FROM norm_documents GROUP BY catalog_validity"
            ).fetchall()
        )
        checks["inferred_doc_status_counts"] = dict(
            conn.execute(
                "SELECT inferred_doc_status, COUNT(*) "
                "FROM norm_documents GROUP BY inferred_doc_status"
            ).fetchall()
        )
        checks["derogated_articles_count"] = conn.execute(
            "SELECT COUNT(*) FROM norm_units WHERE article_status='derogado_o_suprimido'"
        ).fetchone()[0]
        checks["annual_budgets_with_period"] = conn.execute(
            "SELECT COUNT(*) FROM norm_documents WHERE effective_period_start IS NOT NULL"
        ).fetchone()[0]
        checks["editions_different_collection"] = conn.execute(
            "SELECT COUNT(*) FROM norm_document_editions "
            "WHERE differs_collection_from_canonical = 1"
        ).fetchone()[0]

        # 9. Cotejo 100 % byte-a-byte contra biblioteca.sqlite si se suministra src_db
        if src_db is not None and src_db.exists():
            src = _open_readonly(src_db)
            try:
                pet_cols = _detect_petition_collections(src)
                val_mismatches = 0
                case_leaks = 0
                for r in conn.execute("SELECT doc_id, catalog_validity FROM norm_documents"):
                    srow = src.execute(
                        "SELECT json_extract(body, '$.validity'), "
                        "json_extract(body, '$.case_id'), "
                        "json_extract(body, '$.collection_id') "
                        "FROM sources WHERE id=?",
                        (r["doc_id"],),
                    ).fetchone()
                    if srow is None:
                        val_mismatches += 1
                        continue
                    orig_v = srow[0] or "unknown"
                    if orig_v != r["catalog_validity"]:
                        val_mismatches += 1
                    if srow[1] is not None or (srow[2] in pet_cols):
                        case_leaks += 1
                checks["catalog_validity_mismatches_vs_src"] = val_mismatches
                checks["private_or_case_leaks_vs_src"] = case_leaks
                if val_mismatches != 0:
                    failures.append(f"catalog_validity_mismatches_vs_src={val_mismatches}")
                if case_leaks != 0:
                    failures.append(f"private_or_case_leaks_vs_src={case_leaks}")

                pages_cache: dict[str, dict[int, list[str]]] = {}
                lit_mismatches = 0
                seg_total = 0
                for seg in conn.execute(
                    "SELECT source_id, page, line_start, line_end, literal_text "
                    "FROM norm_unit_segments"
                ):
                    seg_total += 1
                    sid = seg["source_id"]
                    if sid not in pages_cache:
                        praw = src.execute(
                            "SELECT pages FROM sources WHERE id=?", (sid,)
                        ).fetchone()[0]
                        pages_cache[sid] = {
                            int(p.get("number") or (i + 1)): (p.get("text") or "").splitlines(True)
                            for i, p in enumerate(json.loads(praw or "[]"))
                        }
                    expected = "".join(
                        pages_cache[sid][seg["page"]][seg["line_start"] - 1 : seg["line_end"]]
                    )
                    if seg["literal_text"] != expected:
                        lit_mismatches += 1
                checks["literal_segments_checked_vs_src"] = seg_total
                checks["literal_segments_mismatches_vs_src"] = lit_mismatches
                if lit_mismatches != 0:
                    failures.append(f"literal_segments_mismatches_vs_src={lit_mismatches}")
            finally:
                src.close()
    finally:
        conn.close()

    return {"passed": len(failures) == 0, "failures": failures, "checks": checks}


def build_normative_index(
    src_db: Path,
    out_db: Path,
    config: BuildConfig | None = None,
    *,
    verifier=verify_normative_index,
) -> dict:
    """Construye, audita y publica atómicamente la base normativa estructurada v2."""
    cfg = config or BuildConfig()
    t0 = time.perf_counter()

    src_conn = _open_readonly(src_db)
    try:
        issuers = _load_sector_issuers(src_conn)
        selected_docs, editions_staged, selection_stats = select_normative_candidates(src_conn, cfg)
        st_src = src_db.stat()
        source_fp = f"size={st_src.st_size}:mtime_ns={st_src.st_mtime_ns}"
    finally:
        src_conn.close()

    manifest_sha = hashlib.sha256(
        json.dumps(
            [(d["id"], d["canonical_key"], d["text_origin"]) for d in selected_docs],
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()

    canonical_collection_by_id = {d["id"]: d["collection_id"] for d in selected_docs}
    for ed in editions_staged:
        canon_col = canonical_collection_by_id.get(ed["canonical_doc_id"], "")
        ed["differs_collection_from_canonical"] = 1 if (ed["collection_id"] != canon_col) else 0

    docs_staged: list[dict] = []
    all_refs: list[dict] = []
    all_nodes: list[dict] = []
    all_units: list[dict] = []
    all_segments: list[dict] = []
    audit_cut_total = 0
    sig_cut_total = 0
    literal_verified = 0
    # Conserva las claves históricas no ambiguas. Para documentos distintos con
    # el mismo prefijo, el ID completo desambigua nodos, subunidades, segmentos y FTS.
    prefix_count = Counter(cand["id"][:10] for cand in selected_docs)

    for cand in selected_docs:
        sid = cand["id"]
        body = cand["body"]
        pages_raw = cand["pages_raw"]

        cleaned_pages, cut_stats = preprocess_pages_tracked(pages_raw)
        audit_cut_total += cut_stats["audit_lines_cut"]
        sig_cut_total += cut_stats["signature_lines_cut"]

        meta = extract_metadata_v2(sid, body, cleaned_pages, issuers.get(sid))
        prefix = sid[:10] if prefix_count[sid[:10]] == 1 else sid
        nodes, units, segments, conc_cnt = parse_document_structure_v2(
            sid, meta, cleaned_pages, id_prefix=prefix
        )

        orig_pages_map = {
            int(p.get("number") or (i + 1)): (p.get("text") or "").splitlines(True)
            for i, p in enumerate(pages_raw)
        }
        for seg in segments:
            expected_lit = "".join(
                orig_pages_map[seg["page"]][seg["line_start"] - 1 : seg["line_end"]]
            )
            if seg["literal_text"] != expected_lit:
                raise NormIndexVerificationError(
                    f"Mismatch literal en {seg['unit_id']} "
                    f"p{seg['page']}:{seg['line_start']}-{seg['line_end']}"
                )
            literal_verified += 1

        refs = extract_norm_references(sid, meta, units)
        art_cnt = sum(1 for nd in nodes if nd["node_type"] == "articulo")
        sec_cnt = sum(
            1
            for nd in nodes
            if nd["node_type"] in ("libro", "parte", "titulo", "capitulo", "seccion", "subseccion")
        )
        raw_chars = sum(len(pg["raw_text"]) for pg in cleaned_pages)
        clean_chars = sum(len(pg["clean_text"]) for pg in cleaned_pages)
        any_rev = 1 if any(pg["needs_review"] for pg in cleaned_pages) else 0
        pending_reason = "documento_sin_texto_en_origen" if clean_chars == 0 else None
        resumen = build_structural_summary(meta, nodes, refs)

        docs_staged.append(
            {
                "doc_id": sid,
                "source_id_origen": sid,
                "document_id": cand["document_id"],
                "version": cand["version"],
                "sha256": body.get("sha256"),
                "extraction_status": body.get("extraction_status"),
                "extraction_revision": body.get("extraction_revision"),
                "catalog_validity": body.get("validity") or "unknown",
                "catalog_validity_from": body.get("validity_from"),
                "catalog_validity_until": body.get("validity_until"),
                "is_latest": 1 if body.get("is_latest", True) else 0,
                "canonical_key": cand["canonical_key"],
                **meta,
                "norm_role": "principal",
                "inferred_doc_status": "vigente_inferida",
                "inferred_status_evidence": None,
                "text_origin": cand["text_origin"],
                "ocr_quality_tier": cand["ocr_quality_tier"],
                "ocr_score": float(cand["ocr_score"]),
                "any_page_needs_review": any_rev,
                "pending_reason": pending_reason,
                "page_count": len(cleaned_pages),
                "article_count": art_cnt,
                "section_count": sec_cnt,
                "unit_count": len(units),
                "segment_count": len(segments),
                "concordancias_count": conc_cnt,
                "raw_char_count": raw_chars,
                "clean_char_count": clean_chars,
                "resumen_estructural": resumen,
            }
        )
        all_refs.extend(refs)
        all_nodes.extend(nodes)
        all_units.extend(units)
        all_segments.extend(segments)

    contradictions = resolve_vigencia_and_audit(docs_staged, all_refs)
    if contradictions:
        raise NormIndexVerificationError(f"Contradicciones de vigencia: {contradictions}")

    doc_by_id = {d["doc_id"]: d for d in docs_staged}
    for u in all_units:
        d = doc_by_id[u["doc_id"]]
        p_span = (
            f"pág. {u['page_start']}"
            if u["page_start"] == u["page_end"]
            else f"págs. {u['page_start']}-{u['page_end']}"
        )
        status_tag = f"{d['inferred_doc_status']}/{d['norm_role']}"
        if u["article_status"] == "derogado_o_suprimido":
            status_tag += "/articulo_derogado"
        if d["effective_period_start"]:
            status_tag += f"/periodo:{d['effective_period_start'][:4]}"
        u["search_text"] = f"[{u['breadcrumb']} | {p_span} | {status_tag}]\n{u['clean_text']}"

    gen_digest = hashlib.sha256(
        json.dumps(
            {
                "schema": SCHEMA_VERSION,
                "builder": BUILDER_VERSION,
                "seg": SEGMENTATION_VERSION,
                "manifest": manifest_sha,
                "docs": len(docs_staged),
                "units": len(all_units),
                "segs": len(all_segments),
                "shas": sorted((d["doc_id"], d["sha256"] or "") for d in docs_staged),
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()

    meta_row = {
        "schema_version": SCHEMA_VERSION,
        "builder_version": BUILDER_VERSION,
        "segmentation_version": SEGMENTATION_VERSION,
        "manifest_sha256": manifest_sha,
        "generation_digest": gen_digest,
        "built_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "source_db_fingerprint": source_fp,
        "total_docs": len(docs_staged),
        "total_docs_with_units": sum(1 for d in docs_staged if d["unit_count"] > 0),
        "total_editions": len(editions_staged),
        "total_units": len(all_units),
        "total_segments": len(all_segments),
        "contradictions_count": len(contradictions),
        "literal_verified_count": literal_verified,
        "audit_lines_stripped": audit_cut_total,
        "signature_lines_stripped": sig_cut_total,
    }

    # --- Publicación atómica (.tmp -> verificación -> respaldo .prev -> os.replace) ---
    out_db.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = out_db.with_suffix(".sqlite.tmp")
    for p_clean in (tmp_db, Path(f"{tmp_db}-wal"), Path(f"{tmp_db}-shm")):
        if p_clean.exists():
            p_clean.unlink()

    conn = sqlite3.connect(tmp_db)
    try:
        init_schema_v2(conn)
        with conn:
            conn.execute(
                """
                INSERT INTO norm_build_meta (
                    id, schema_version, builder_version, segmentation_version, manifest_sha256,
                    generation_digest, built_at_utc, source_db_fingerprint, total_docs,
                    total_docs_with_units, total_editions, total_units, total_segments,
                    contradictions_count, literal_verified_count, audit_lines_stripped,
                    signature_lines_stripped
                ) VALUES (
                    1, :schema_version, :builder_version, :segmentation_version, :manifest_sha256,
                    :generation_digest, :built_at_utc, :source_db_fingerprint, :total_docs,
                    :total_docs_with_units, :total_editions, :total_units, :total_segments,
                    :contradictions_count, :literal_verified_count, :audit_lines_stripped,
                    :signature_lines_stripped
                )
                """,
                meta_row,
            )
            conn.executemany(
                """
                INSERT INTO norm_documents (
                    doc_id, source_id_origen, document_id, version, sha256, extraction_status,
                    extraction_revision, catalog_validity, catalog_validity_from,
                    catalog_validity_until, is_latest, canonical_key, categoria, coleccion_origen,
                    tipo_norma, numero_norma, anio, fecha_expedicion, organo_emisor,
                    titulo_original_bd, titulo_completo, nombre_corto, norm_role,
                    inferred_doc_status, inferred_status_evidence, effective_period_start,
                    effective_period_end, text_origin, ocr_quality_tier, ocr_score,
                    any_page_needs_review, pending_reason, page_count, article_count,
                    section_count, unit_count, segment_count, concordancias_count,
                    raw_char_count, clean_char_count, resumen_estructural
                ) VALUES (
                    :doc_id, :source_id_origen, :document_id, :version, :sha256, :extraction_status,
                    :extraction_revision, :catalog_validity, :catalog_validity_from,
                    :catalog_validity_until, :is_latest, :canonical_key, :categoria,
                    :coleccion_origen, :tipo_norma, :numero_norma, :anio, :fecha_expedicion,
                    :organo_emisor, :titulo_original_bd, :titulo_completo, :nombre_corto,
                    :norm_role, :inferred_doc_status, :inferred_status_evidence,
                    :effective_period_start, :effective_period_end, :text_origin, :ocr_quality_tier,
                    :ocr_score, :any_page_needs_review, :pending_reason, :page_count,
                    :article_count, :section_count, :unit_count, :segment_count,
                    :concordancias_count, :raw_char_count, :clean_char_count, :resumen_estructural
                )
                """,
                docs_staged,
            )
            conn.executemany(
                """
                INSERT INTO norm_document_editions (
                    canonical_doc_id, canonical_key, source_id_origen, document_id, version, sha256,
                    catalog_validity, edition_role, collection_id,
                    differs_collection_from_canonical, text_origin, ocr_quality_tier,
                    title_original, page_count, char_count, ocr_score, mods_count,
                    concordancias_count, max_year, selection_reason
                ) VALUES (
                    :canonical_doc_id, :canonical_key, :source_id_origen, :document_id, :version,
                    :sha256, :catalog_validity, :edition_role, :collection_id,
                    :differs_collection_from_canonical, :text_origin, :ocr_quality_tier,
                    :title_original, :page_count, :char_count, :ocr_score, :mods_count,
                    :concordancias_count, :max_year, :selection_reason
                )
                """,
                editions_staged,
            )
            conn.executemany(
                """
                INSERT INTO norm_references (
                    source_doc_id, relation_type, target_tipo, target_numero, target_anio,
                    target_doc_id, target_detalle, evidence_text, source_page, source_scope
                ) VALUES (
                    :source_doc_id, :relation_type, :target_tipo, :target_numero, :target_anio,
                    :target_doc_id, :target_detalle, :evidence_text, :source_page, :source_scope
                )
                """,
                all_refs,
            )
            conn.executemany(
                """
                INSERT INTO norm_structure_nodes (
                    node_id, doc_id, parent_node_id, node_type, label, heading_title,
                    depth, ordinal_index, page_start, page_end
                ) VALUES (
                    :node_id, :doc_id, :parent_node_id, :node_type, :label, :heading_title,
                    :depth, :ordinal_index, :page_start, :page_end
                )
                """,
                all_nodes,
            )
            conn.executemany(
                """
                INSERT INTO norm_units (
                    unit_id, doc_id, node_id, parent_unit_id, unit_type, article_number,
                    article_status, article_status_evidence, citation_label, breadcrumb,
                    page_start, page_end, char_count, word_count, clean_text, concordancias_text,
                    search_text, is_subchunk, any_segment_needs_review
                ) VALUES (
                    :unit_id, :doc_id, :node_id, :parent_unit_id, :unit_type, :article_number,
                    :article_status, :article_status_evidence, :citation_label, :breadcrumb,
                    :page_start, :page_end, :char_count, :word_count, :clean_text,
                    :concordancias_text, :search_text, :is_subchunk, :any_segment_needs_review
                )
                """,
                all_units,
            )
            conn.executemany(
                """
                INSERT INTO norm_unit_segments (
                    unit_id, seq, source_id, page, line_start, line_end, method, needs_review,
                    literal_text
                ) VALUES (
                    :unit_id, :seq, :source_id, :page, :line_start, :line_end, :method,
                    :needs_review, :literal_text
                )
                """,
                all_segments,
            )
            conn.executemany(
                """
                INSERT INTO norm_units_fts (
                    unit_id, doc_id, citation_label, breadcrumb, clean_text, concordancias_text
                ) VALUES (
                    :unit_id, :doc_id, :citation_label, :breadcrumb,
                    :clean_text, :concordancias_text
                )
                """,
                all_units,
            )
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode = DELETE")
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise NormIndexVerificationError(f"Integrity check failed: {integrity}")
    except Exception:
        conn.close()
        for p_clean in (tmp_db, Path(f"{tmp_db}-wal"), Path(f"{tmp_db}-shm")):
            if p_clean.exists():
                p_clean.unlink()
        raise
    else:
        conn.close()

    ver_res = verifier(tmp_db, src_db=src_db)
    if not ver_res.get("passed"):
        for p_clean in (tmp_db, Path(f"{tmp_db}-wal"), Path(f"{tmp_db}-shm")):
            if p_clean.exists():
                p_clean.unlink()
        raise NormIndexVerificationError(
            f"Verificación v2 falló; publicación abortada: {ver_res.get('failures')}"
        )

    if out_db.exists():
        prev_db = out_db.with_suffix(".prev.sqlite")
        os.replace(out_db, prev_db)
    os.replace(tmp_db, out_db)

    return {
        "db_path": str(out_db),
        "size_mb": round(out_db.stat().st_size / (1024 * 1024), 2),
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "selection": selection_stats,
        "meta": meta_row,
        "verification": ver_res,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description=(
            "Construye o verifica la base derivada normativa estructurada v2 (solo lectura)."
        )
    )
    ap.add_argument(
        "--src-db",
        type=Path,
        default=Path("data/biblioteca.sqlite"),
        help="Ruta a biblioteca.sqlite (abierta en ?mode=ro).",
    )
    ap.add_argument(
        "--out-db",
        type=Path,
        default=Path("data/normativa_estructurada.sqlite"),
        help="Ruta de salida para la proyección derivada atómica.",
    )
    ap.add_argument(
        "--verify-only",
        action="store_true",
        help="Solo audita --out-db (y coteja contra --src-db si existe) sin reconstruir.",
    )
    ap.add_argument(
        "--no-ocr-wave1",
        action="store_true",
        help="Incluye únicamente normas nativas limpias (sin Oleada 1 OCR 2015+).",
    )
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.verify_only:
        src = args.src_db if args.src_db and args.src_db.exists() else None
        res = verify_normative_index(args.out_db, src_db=src)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["passed"] else 1

    cfg = BuildConfig(include_ocr_wave1=not args.no_ocr_wave1)
    summary = build_normative_index(args.src_db, args.out_db, cfg)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
