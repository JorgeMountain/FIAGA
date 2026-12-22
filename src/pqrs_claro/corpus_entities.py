"""Extracción determinística de entidades, expedientes (dossiers) y carriles del corpus.

Opera exclusivamente sobre rutas, nombres de archivo y metadatos ya catalogados,
sin realizar llamadas a modelos ni alterar los archivos de origen.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

SENSITIVITY_RANK: dict[str, int] = {
    "public_norm": 10,
    "institutional_general": 20,
    "contractual_general": 30,
    "control_matrix": 35,
    "case_private": 50,
    "restricted_pii": 100,
}

NATIVE_TEXT_EXTS = frozenset(
    {
        ".pdf",
        ".docx",
        ".txt",
        ".md",
        ".rtf",
        ".odt",
        ".pptx",
        ".json",
        ".jsonl",
        ".xml",
        ".eml",
        ".html",
        ".htm",
    }
)
LEGACY_CONVERSION_EXTS = frozenset({".doc", ".ppt"})
TABULAR_EXTS = frozenset({".xlsx", ".xlsm", ".xls", ".csv", ".tsv"})
EXCLUDED_EXTS = frozenset(
    {
        ".mp4",
        ".mov",
        ".avi",
        ".mkv",
        ".wmv",
        ".mp3",
        ".wav",
        ".m4a",
        ".webm",
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".bmp",
        ".webp",
        ".tif",
        ".tiff",
        ".svg",
        ".dwg",
        ".dxf",
        ".shp",
        ".shx",
        ".dbf",
        ".prj",
        ".cpg",
        ".nc",
        ".msh",
        ".rep",
        ".dat",
        ".lin",
        ".res",
        ".bgi",
        ".parquet",
        ".zip",
        ".7z",
        ".rar",
        ".gz",
        ".gzip",
        ".tar",
        ".bak",
        ".tmp",
        ".url",
        ".lnk",
        ".xps",
        ".exe",
        ".dll",
        ".msi",
        ".log",
        ".msg",
    }
)

JUNK_FILENAMES = frozenset({"thumbs.db", "desktop.ini", ".ds_store", ".url"})

_PII_SENSITIVITY_ALIASES = frozenset({"restringido_pii", "restricted_pii", "pii"})

_RE_PII_PATH = re.compile(
    r"(?:^|[\\/])(?:"
    r"05_z_faltantes_restringido_pii|"
    r"restringido_pii|"
    r"hojas?[\s_-]*(?:de[\s_-]*)?vida|"
    r"historias?[\s_-]*(?:clinicas?|medicas?|ocupacionales?|laborales?)|"
    r"examen(?:es)?[\s_-]*medic[oa]s?|"
    r"nominas?|prenominas?|desprendibles?|"
    r"cuentas?[\s_-]*de[\s_-]*cobro|"
    r"seguridad[\s_-]*social"
    r")(?:[\\/]|$)",
    re.I,
)

_RE_ASCON = re.compile(
    r"(?<![A-Za-z0-9])ASCON[\s_-]*(\d{2})[\s_-]*-[\s_-]*(\d{2,5})(?![A-Za-z0-9])", re.I
)
_RE_BUPPE = re.compile(
    r"(?<![A-Za-z0-9])BUPPE[\s_-]*(20\d{2})[\s_-]*-[\s_-]*(\d{3,6})(?![A-Za-z0-9])", re.I
)
_RE_ALF = re.compile(
    r"(?<![A-Za-z0-9])ALF[\s_-]*(\d{3,6})[\s_-]*-[\s_-]*(20\d{2})(?![A-Za-z0-9])", re.I
)
_RE_ORDER_SAP = re.compile(r"(?<!\d)((?:45|80)\d{8})(?!\d)")
_RE_UDEA_CONTRACT = re.compile(r"(?<!\d)(21\d{6}[-_]\d{3,5}(?:[-_]20\d{2})?)(?!\d)")
_RE_CONTRACT_SIMPLE = re.compile(
    r"(?<![A-Za-z0-9])(?:contrato|convenio|c\.?i\.?)[\s_#No°.-]{1,6}"
    r"(\d{3,7}(?:[-_/]\d{2,4})?)(?![A-Za-z0-9])",
    re.I,
)
_RE_ONBASE_CODE = re.compile(r"(?<!\d)(\d{5}-\d{2}-\d{2}-20\d{2}-\d{4,6})(?!\d)")
_RE_PQRS = re.compile(
    r"(?<![A-Za-z0-9])(?:PQRS|OTRS|TICKET)[\s_#:-]*(\d{6,12})(?![A-Za-z0-9])", re.I
)
_RE_AGREEMENT = re.compile(
    r"(?<![A-Za-z0-9])(?:acuerdo[\s_-]+(?:superior|academico|de[\s_-]+facultad)|as|aa)"
    r"[\s_No°.-]{1,5}(\d{1,5})(?:[\s_-]+de[\s_-]+|[-_/])((?:19|20)\d{2})(?![A-Za-z0-9])",
    re.I,
)
_RE_RESOLUTION = re.compile(
    r"(?<![A-Za-z0-9])resolucion"
    r"(?:[\s_-]+(?:rectoral|de[\s_-]+decanatura|de[\s_-]+facultad|superior|academica))?"
    r"[\s_No°.-]{1,5}(\d{1,6})(?:[\s_-]+de[\s_-]+|[-_/])((?:19|20)\d{2})(?![A-Za-z0-9])",
    re.I,
)
_RE_LAW = re.compile(
    r"(?<![A-Za-z0-9])(ley|decreto)[\s_No°.-]{1,5}(\d{1,5})"
    r"(?:[\s_-]+de[\s_-]+|[-_/])((?:19|20)\d{2})(?![A-Za-z0-9])",
    re.I,
)
_RE_ACT = re.compile(
    r"(?<![A-Za-z0-9])acta(?:[\s_-]+(?:de[\s_-]+)?(?:consejo|comite))?[\s_No°.-]{1,5}"
    r"(\d{1,5})(?:[\s_-]+de[\s_-]+|[-_/])((?:19|20)\d{2})(?![A-Za-z0-9])",
    re.I,
)
_RE_YEAR = re.compile(r"(?<!\d)((?:19[7-9]\d|20[0-3]\d))(?!\d)")

_W = r"(?<![A-Za-z0-9])"
_WE = r"(?![A-Za-z0-9])"

_RE_NORM_NAME = re.compile(
    rf"{_W}(?:acuerdo[\s_-]+(?:superior|academico|de[\s_-]+facultad)|estatuto|reglamento|"
    r"resolucion[\s_-]+rectoral|ley[\s_-]+\d+|decreto[\s_-]+\d+|politica[\s_-]+institucional|"
    r"manual[\s_-]+de[\s_-]+(?:contratacion|funciones|procedimientos|calidad)|"
    rf"circular[\s_-]+\d+|directriz|normativa){_WE}",
    re.I,
)
_RE_ACT_NAME = re.compile(rf"{_W}actas?{_WE}", re.I)
_RE_RESOLUTION_NAME = re.compile(rf"{_W}resolucion(?:es)?{_WE}", re.I)
_RE_LETTER_PQRS_NAME = re.compile(
    rf"{_W}(?:oficio|pqrs|derecho[\s_-]+de[\s_-]+peticion|peticion|respuesta[\s_-]+pqrs|"
    rf"radicado|comunicacion|memorando){_WE}",
    re.I,
)
_RE_CONTRACT_NAME = re.compile(
    rf"{_W}(?:contrato|convenio|minuta|prorroga|adicion|otrosi|liquidacion|"
    r"estudio[\s_-]+previo|orden[\s_-]+de[\s_-]+(?:compra|servicio|inicio)|"
    rf"crp|cdp|poliza|pedido|ascon|buppe|secop){_WE}",
    re.I,
)
_RE_REPORT_NAME = re.compile(
    rf"{_W}(?:informe|reporte|indicador|autoevaluacion|balance|seguimiento|plan){_WE}",
    re.I,
)

_ROLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("minuta", re.compile(rf"{_W}(?:minuta|contrato[\s_-]*marco|convenio){_WE}", re.I)),
    (
        "acta_inicio",
        re.compile(rf"{_W}(?:acta[\s_-]*de[\s_-]*inicio|orden[\s_-]*de[\s_-]*inicio){_WE}", re.I),
    ),
    ("prorroga", re.compile(rf"{_W}(?:prorroga|ampliacion[\s_-]*de[\s_-]*plazo){_WE}", re.I)),
    (
        "adicion_otrosi",
        re.compile(rf"{_W}(?:otrosi|otro[\s_-]*si|adicion|modificatorio){_WE}", re.I),
    ),
    ("liquidacion", re.compile(rf"{_W}liquidacion{_WE}", re.I)),
    ("suspension", re.compile(rf"{_W}(?:suspension|reinicio){_WE}", re.I)),
    ("estudio_previo", re.compile(rf"{_W}estudio[\s_-]*previo{_WE}", re.I)),
    (
        "crp_cdp",
        re.compile(rf"{_W}(?:crp|cdp|disponibilidad|registro[\s_-]*presupuestal){_WE}", re.I),
    ),
    ("poliza", re.compile(rf"{_W}(?:poliza|garantia|aprobacion[\s_-]*poliza){_WE}", re.I)),
    (
        "factura_pago",
        re.compile(rf"{_W}(?:factura|pago|giro|comprobante|desembolso|viatico){_WE}", re.I),
    ),
    (
        "matriz_control",
        re.compile(rf"{_W}(?:matriz|control[\s_-]*interno|consolidado|reparto){_WE}", re.I),
    ),
    (
        "peticion_pqrs",
        re.compile(rf"{_W}(?:derecho[\s_-]*de[\s_-]*peticion|pqrs|solicitud){_WE}", re.I),
    ),
    ("informe", re.compile(rf"{_W}(?:informe|autoevaluacion|avance|indicador){_WE}", re.I)),
    ("resolucion", re.compile(rf"{_W}resolucion{_WE}", re.I)),
    ("acta", re.compile(rf"{_W}acta{_WE}", re.I)),
    ("oficio_comunicacion", re.compile(rf"{_W}(?:oficio|comunicacion|carta|respuesta){_WE}", re.I)),
    ("norma", _RE_NORM_NAME),
)


@dataclass(frozen=True)
class ExtractedEntity:
    entity_type: str
    value_norm: str
    raw_value: str
    evidence_source: str = "path"


@dataclass(frozen=True)
class ExtractedDossier:
    dossier_type: str
    dossier_key: str
    title: str
    year: int | None
    unit: str | None
    role_in_dossier: str


@dataclass(frozen=True)
class DocumentClassification:
    sensitivity: str
    doc_family: str
    lane: str
    extract_status: str


_NON_ASCII = re.compile(r"[^\x00-\x7f]+")


def _without_marks(match: re.Match[str]) -> str:
    return "".join(ch for ch in match[0] if not unicodedata.combining(ch))


def fold_ascii(text: str) -> str:
    """Elimina tildes para matching determinístico sin alterar el texto original."""
    nfkd = unicodedata.normalize("NFKD", text or "")
    # Evitar recorrer en Python cada carácter de las filas extensas de Excel.
    return nfkd if nfkd.isascii() else _NON_ASCII.sub(_without_marks, nfkd)


def normalize_ext(ext: str | None, filename: str = "") -> str:
    raw = (ext or "").strip().lower()
    if not raw and filename:
        raw = Path(filename).suffix.lower()
    if raw and not raw.startswith("."):
        raw = "." + raw
    return raw


def normalize_sensitivity(raw_sensitivity: str | None, logical_path: str = "") -> str:
    """Normaliza etiquetas heterogéneas y aplica bloqueo duro para rutas PII."""
    raw = fold_ascii((raw_sensitivity or "").strip().lower())
    if raw in _PII_SENSITIVITY_ALIASES or _RE_PII_PATH.search(fold_ascii(logical_path)):
        return "restricted_pii"
    mapping = {
        "public_norm": "public_norm",
        "normativa": "public_norm",
        "institutional_general": "institutional_general",
        "contractual_y_general": "contractual_general",
        "contractual_general": "contractual_general",
        "control_y_matriz": "control_matrix",
        "control_matrix": "control_matrix",
        "case_private": "case_private",
        "multimedia_reunion": "institutional_general",
    }
    return mapping.get(raw, "institutional_general")


def most_restrictive_sensitivity(current: str, incoming: str) -> str:
    """Política fail-closed: la clasificación más restrictiva siempre prevalece."""
    cur = normalize_sensitivity(current)
    inc = normalize_sensitivity(incoming)
    return inc if SENSITIVITY_RANK.get(inc, 20) >= SENSITIVITY_RANK.get(cur, 20) else cur


def infer_year(text: str) -> int | None:
    years = [int(m.group(1)) for m in _RE_YEAR.finditer(text or "")]
    if not years:
        return None
    # Prefiere el año más reciente plausible encontrado en ruta o nombre.
    return max(years)


def infer_unit(logical_path: str, explicit_unit: str | None = None) -> str | None:
    if explicit_unit and explicit_unit.strip():
        return explicit_unit.strip()
    folded = fold_ascii(logical_path).lower()
    unit_hints = (
        ("ascon", "ASCON"),
        ("ceset", "CESET"),
        ("ceder", "CEDER"),
        ("buppe", "BUPPE"),
        ("gestion_ealv", "GESTION EALV"),
        ("apoyo_bienes_servicios", "Apoyo Bienes y Servicios"),
        ("viaticos", "Viáticos y Legalizaciones"),
        ("onbase", "OnBase Ingeniería"),
        ("secop", "SECOP"),
        ("secretaria", "Secretaría"),
        ("contratacion", "Contratación"),
        ("contable", "Contable"),
        ("facturacion", "Facturación"),
        ("compras", "Compras y Servicios"),
        ("otrs", "OTRS PQRS"),
    )
    for token, label in unit_hints:
        if token in folded:
            return label
    return None


def detect_role_in_dossier(
    logical_path: str,
    filename: str,
    hint: str | None = None,
) -> str:
    if hint and hint.strip():
        raw = fold_ascii(hint.strip().lower())
        onbase_map = {
            "estudio": "estudio_previo",
            "aprobacion": "poliza",
            "crp": "crp_cdp",
            "cdp": "crp_cdp",
            "minuta": "minuta",
            "contrato": "minuta",
            "factura": "factura_pago",
            "liquidacion": "liquidacion",
            "acta": "acta",
            "poliza": "poliza",
            "prorroga": "prorroga",
            "otrosi": "adicion_otrosi",
            "ticket_article": "peticion_pqrs",
            "ticket_attachment": "soporte",
        }
        for key, role in onbase_map.items():
            if key in raw:
                return role
    probe = fold_ascii(f"{filename} {logical_path}")
    for role, pattern in _ROLE_PATTERNS:
        if pattern.search(probe):
            return role
    return "soporte"


def classify_document(
    *,
    ext: str,
    size_bytes: int,
    logical_path: str,
    filename: str,
    sensitivity: str | None = None,
    collection_id: str | None = None,
    lane_hint: str | None = None,
    doc_family_hint: str | None = None,
    is_inline_text: bool = False,
) -> DocumentClassification:
    """Clasifica sensibilidad, familia documental, carril y estado inicial de extracción."""
    norm_ext = normalize_ext(ext, filename)
    norm_sens = normalize_sensitivity(sensitivity, f"{logical_path}/{filename}")
    fname_lower = (filename or "").strip().lower()

    if norm_sens == "restricted_pii":
        return DocumentClassification(
            sensitivity="restricted_pii",
            doc_family="restricted_pii",
            lane="excluded",
            extract_status="excluded_pii",
        )

    if not is_inline_text:
        if fname_lower in JUNK_FILENAMES or fname_lower.startswith("~$"):
            return DocumentClassification(
                sensitivity=norm_sens,
                doc_family="junk",
                lane="excluded",
                extract_status="excluded_junk",
            )
        if size_bytes <= 0:
            return DocumentClassification(
                sensitivity=norm_sens,
                doc_family="empty",
                lane="excluded",
                extract_status="empty_file",
            )
        if norm_ext in EXCLUDED_EXTS:
            return DocumentClassification(
                sensitivity=norm_sens,
                doc_family="binary_excluded",
                lane="excluded",
                extract_status="excluded_format",
            )

    if norm_ext in TABULAR_EXTS and not is_inline_text:
        return DocumentClassification(
            sensitivity=norm_sens,
            doc_family=doc_family_hint or "spreadsheet",
            lane="tabular",
            extract_status="pending",
        )

    if is_inline_text or norm_ext in NATIVE_TEXT_EXTS:
        extract_status = "pending"
    elif norm_ext in LEGACY_CONVERSION_EXTS:
        extract_status = "pending_conversion"
    else:
        return DocumentClassification(
            sensitivity=norm_sens,
            doc_family=doc_family_hint or "other",
            lane="excluded",
            extract_status="unsupported",
        )

    probe = fold_ascii(f"{collection_id or ''} {logical_path} {filename}")
    doc_family = doc_family_hint or _infer_doc_family(probe, collection_id, lane_hint)

    if lane_hint in {"normative", "documental", "tabular", "excluded"}:
        lane = lane_hint
    elif doc_family == "norm":
        lane = "normative"
    else:
        lane = "documental"

    return DocumentClassification(
        sensitivity=norm_sens,
        doc_family=doc_family,
        lane=lane,
        extract_status=extract_status,
    )


def _infer_doc_family(probe: str, collection_id: str | None, lane_hint: str | None) -> str:
    col = (collection_id or "").lower()
    if lane_hint == "normative" or col.startswith("normativa") or "p1" == col:
        return "norm"
    if _RE_NORM_NAME.search(probe):
        return "norm"
    if _RE_CONTRACT_NAME.search(probe) or any(
        k in col for k in ("onbase", "secop", "ascon", "buppe", "contractual")
    ):
        return "contract_record"
    if _RE_LETTER_PQRS_NAME.search(probe) or "pqrs" in col or "oficios" in col or "otrs" in col:
        return "letter_pqrs"
    if _RE_ACT_NAME.search(probe) or "actas" in col:
        return "act"
    if _RE_RESOLUTION_NAME.search(probe):
        return "resolution"
    if _RE_REPORT_NAME.search(probe):
        return "report_memo"
    return "other"


def extract_entities_and_dossiers(
    *,
    logical_path: str,
    filename: str,
    title: str | None = None,
    reference: str | None = None,
    unit: str | None = None,
    role_hint: str | None = None,
    evidence_source: str = "path",
) -> tuple[list[ExtractedEntity], list[ExtractedDossier]]:
    """Extrae entidades exactas y dossiers de expediente desde rutas y metadatos."""
    combined = " / ".join(p for p in (logical_path, filename, title or "", reference or "") if p)
    folded = fold_ascii(combined)
    year = infer_year(folded)
    resolved_unit = infer_unit(logical_path, unit)
    role = detect_role_in_dossier(logical_path, filename, hint=role_hint)

    entities: dict[tuple[str, str], ExtractedEntity] = {}
    dossiers: dict[tuple[str, str], ExtractedDossier] = {}

    def add_entity(etype: str, norm: str, raw: str) -> None:
        key = (etype, norm)
        if key not in entities:
            entities[key] = ExtractedEntity(
                entity_type=etype,
                value_norm=norm,
                raw_value=raw.strip(),
                evidence_source=evidence_source,
            )

    def add_dossier(dtype: str, dkey: str, dtitle: str, dyear: int | None = None) -> None:
        key = (dtype, dkey)
        if key not in dossiers:
            dossiers[key] = ExtractedDossier(
                dossier_type=dtype,
                dossier_key=dkey,
                title=dtitle.strip()[:240],
                year=dyear or year,
                unit=resolved_unit,
                role_in_dossier=role,
            )

    for m in _RE_ASCON.finditer(folded):
        yy, num = m.group(1), m.group(2)
        code = f"ASCON-{yy}-{num}"
        add_entity("project_code", code, m.group(0))
        dtitle = _extract_folder_title_for_token(logical_path, m.group(0)) or code
        add_dossier("project_ascon", code, dtitle, dyear=2000 + int(yy))

    for m in _RE_BUPPE.finditer(folded):
        yyyy, num = m.group(1), m.group(2)
        code = f"BUPPE-{yyyy}-{num}"
        add_entity("project_code", code, m.group(0))
        dtitle = _extract_folder_title_for_token(logical_path, m.group(0)) or code
        add_dossier("project_buppe", code, dtitle, dyear=int(yyyy))

    for m in _RE_ALF.finditer(folded):
        num, yyyy = m.group(1), m.group(2)
        code = f"ALF-{num}-{yyyy}"
        add_entity("project_code", code, m.group(0))

    for m in _RE_ORDER_SAP.finditer(folded):
        order_no = m.group(1)
        add_entity("order_no", order_no, order_no)
        add_dossier("contract_order", order_no, f"Pedido/Orden {order_no}")

    for m in _RE_UDEA_CONTRACT.finditer(folded):
        cno = m.group(1).replace("_", "-")
        add_entity("contract_no", cno, m.group(0))
        add_dossier("contract", cno, f"Contrato {cno}")

    for m in _RE_CONTRACT_SIMPLE.finditer(folded):
        cno = m.group(1).replace("_", "-").replace("/", "-")
        if len(cno) >= 4:
            add_entity("contract_no", cno, m.group(0))

    for m in _RE_ONBASE_CODE.finditer(folded):
        add_entity("onbase_code", m.group(1), m.group(1))

    for m in _RE_PQRS.finditer(folded):
        ticket_num = m.group(1)
        key = f"PQRS-{ticket_num}"
        add_entity("pqrs_ticket", ticket_num, m.group(0))
        add_dossier("pqrs_case", key, f"PQRS {ticket_num}")

    for m in _RE_AGREEMENT.finditer(folded):
        num, yyyy = str(int(m.group(1))), m.group(2)
        key = f"ACUERDO-{num}-{yyyy}"
        add_entity("agreement_no", key, m.group(0))
        add_dossier("norm_canonical", key, title or filename, dyear=int(yyyy))

    for m in _RE_LAW.finditer(folded):
        kind, num, yyyy = m.group(1).upper(), str(int(m.group(2))), m.group(3)
        key = f"{kind}-{num}-{yyyy}"
        add_entity("law_no", key, m.group(0))
        add_dossier("norm_canonical", key, title or filename, dyear=int(yyyy))

    for m in _RE_RESOLUTION.finditer(folded):
        num, yyyy = str(int(m.group(1))), m.group(2)
        key = f"RES-{num}-{yyyy}"
        add_entity("resolution_no", key, m.group(0))

    for m in _RE_ACT.finditer(folded):
        num, yyyy = str(int(m.group(1))), m.group(2)
        key = f"ACTA-{num}-{yyyy}"
        add_entity("act_no", key, m.group(0))

    return list(entities.values()), list(dossiers.values())


def _extract_folder_title_for_token(logical_path: str, token: str) -> str | None:
    """Si un segmento de carpeta contiene el código del proyecto, úsalo como título legible."""
    token_folded = fold_ascii(token).lower()
    for part in re.split(r"[\\/]+", logical_path or ""):
        if token_folded in fold_ascii(part).lower() and not Path(part).suffix:
            cleaned = re.sub(r"_[0-9a-f]{6}$", "", part.strip())
            if len(cleaned) >= len(token):
                return cleaned
    return None
