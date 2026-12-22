"""Reglas locales y trazables de expansión léxica y selección de documentos contractuales."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from .corpus_entities import (
    _RE_ALF,
    _RE_ASCON,
    _RE_BUPPE,
    _RE_CONTRACT_SIMPLE,
    _RE_ORDER_SAP,
    _RE_UDEA_CONTRACT,
    detect_role_in_dossier,
    fold_ascii,
)
from .source_validity import parse_date_text

_EXTENSION = re.compile(
    r"\b(?:prorrog\w*|extension|(?:ampli\w*|exten\w*|prolong\w*)\s+(?:(?:del?|el|la)\s+)*"
    r"(?:plazo|termino|contrato|convenio|vigencia)|nuevo plazo|nueva fecha de entrega)\b"
)
_CHANGE = re.compile(r"\b(?:otrosi\w*|otro si|adici\w*|modifica\w*|aumento del valor)\b")
_RESUME = re.compile(r"\b(?:reinici\w*|reanud\w*)\b")
_SYNONYMS = (
    (_EXTENSION, "prórroga prórrogas ampliación plazo"),
    (_CHANGE, "otrosí adición modificación"),
    (_RESUME, "reinicio reanudación"),
    (
        re.compile(r"\b(?:supervision|interventoria|seguimiento)\b"),
        "informe supervisión interventoría",
    ),
)


def synonym_query(text: str) -> str:
    """Una consulta FTS adicional y acotada, sin generar códigos ni modificar la pregunta."""
    folded = fold_ascii(text).lower()
    terms = [words for pattern, words in _SYNONYMS if pattern.search(folded)]
    return " ".join(" ".join(terms).split()[:10])


_DATE = (
    r"(?:\d{4}[./-]\d{1,2}[./-]\d{1,2}|\d{1,2}[./-]\d{1,2}[./-]\d{4}|"
    r"\d{1,2}\s+de\s+[a-z]+\s+del?\s+\d{4})\b"
)
_CUTOFF = re.compile(r"\b(?:corte(?:\s+al?)?|al|hasta(?:\s+el)?)\s*:?\s*(" + _DATE + ")")
_SIGNED = re.compile(
    r"\b(?:fecha de firma|firmad[oa]|suscrit[oa]|fecha de suscripcion)"
    r"\s*:?\s*(?:el\s+)?(" + _DATE + ")"
)
_EFFECTIVE = re.compile(
    r"\b(?:fecha de efectos?|fecha efectiva|(?:surte )?efectos? desde|rige desde|vigente desde|"
    r"entra en (?:vigencia|vigor)|(?:rige|efectos?) a partir del?)\s*:?\s*(?:el\s+)?(" + _DATE + ")"
)
_SECOP = re.compile(r"(?<![a-z0-9])CO1(?:\.PCCNTR\.|_PCCNTR_)\d+(?![a-z0-9]|[._]\d)", re.I)
_ID_TYPES = {"order_no", "contract_no", "project_code"}
_PAYMENTS = re.compile(
    r"\b(?:pago\w*|pagad\w*|giro\w*|girad\w*|egreso\w*|desembolso\w*|"
    r"transferencia\w*|ejecucion financiera)\b"
)
_FINANCIAL = (
    ("orden_pago", re.compile(r"\b(?:orden|solicitud|autorizacion) (?:de )?pago\b")),
    (
        "comprobante_egreso",
        re.compile(
            r"\b(?:comprobante|soporte|constancia) (?:de )?(?:egreso|pago|giro|transferencia|"
            r"desembolso)\b|\begreso (?:n\w* )?\d+"
        ),
    ),
    ("factura", re.compile(r"\b(?:factura\w*|cuenta de cobro)\b")),
    ("crp_cdp", re.compile(r"\b(?:crp|cdp|disponibilidad presupuestal|registro presupuestal)\b")),
    (
        "ejecucion_financiera",
        re.compile(r"\b(?:ejecucion (?:financiera|presupuestal)|informe financiero)\b"),
    ),
)


def _iso(value: str | None) -> str | None:
    parsed = parse_date_text(value)
    return parsed[0].isoformat() if parsed and parsed[0] == parsed[1] else None


def _labelled_date(pattern: re.Pattern[str], folded: str) -> str | None:
    match = pattern.search(folded)
    return _iso(match.group(1)) if match else None


def _secop_ids(text: str) -> set[str]:
    """Extraer únicamente los códigos oficiales en los cotejos de expedientes."""
    if "CO1" not in text.upper():
        return set()
    return {m.group().upper().replace("_", ".") for m in _SECOP.finditer(text)}


def _identifiers(text: str) -> dict[str, set[str]]:
    """Reutiliza los patrones del catálogo sin construir dossiers por cada pasaje."""
    out: dict[str, set[str]] = defaultdict(set)
    if official := _secop_ids(text):
        out["secop_id"] = official
        # El sufijo del identificador oficial nunca es por sí solo un pedido SAP.
        text = _SECOP.sub(" ", text)
    for prefix, pattern in (("ASCON", _RE_ASCON), ("BUPPE", _RE_BUPPE), ("ALF", _RE_ALF)):
        for a, b in pattern.findall(text):
            out["project_code"].add(f"{prefix}-{a}-{b}")
    for year, number in re.findall(
        r"(?<![a-z0-9])EDNOF[ _-]?(\d{2,4})[ _-](\d{2,7})(?![a-z0-9]|[._-]\d)", text, re.I
    ):
        out["project_code"].add(f"EDNOF{year}-{number}")
    for order in _RE_ORDER_SAP.findall(text):
        out["order_no"].add(order)
    for pattern in (_RE_UDEA_CONTRACT, _RE_CONTRACT_SIMPLE):
        for number in pattern.findall(text):
            if len(number) >= 4:
                out["contract_no"].add(number.replace("_", "-").replace("/", "-"))
    return dict(out)


def tabular_identifiers(dossier):
    """Las partes de un código no son búsquedas independientes de contratos."""
    if not dossier:
        return []
    terms = []
    for kind in ("secop_id", "order_no", "contract_no", "project_code"):
        for code in sorted(dossier.ids.get(kind, ())):
            terms.append(code)
            if kind == "project_code":
                compact = re.sub(r"^([A-Z]+)-(?=\d)", r"\1", code)
                if compact != code:
                    terms.append(compact)
    return list(dict.fromkeys(terms))[:12]


def _roles(query: str) -> tuple[str, ...]:
    roles: list[str] = []
    if _PAYMENTS.search(query):
        roles.extend(("comprobante_egreso", "ejecucion_financiera", "liquidacion"))
    if re.search(r"\b(?:facturas?|cuentas? de cobro)\b", query):
        roles.append("factura")
    if "orden de pago" in query:
        roles.append("orden_pago")
    if re.search(r"\b(?:inicio|iniciacion)\b", query):
        roles.append("acta_inicio")
    if _EXTENSION.search(query) or re.search(r"\b(?:plazo|vencimiento|terminacion)\b", query):
        roles.extend(("prorroga", "acta_inicio", "suspension", "reinicio", "adicion_otrosi"))
    if _CHANGE.search(query) or re.search(r"\b(?:valor|monto|importe|cuantia)\b", query):
        roles.extend(("adicion_otrosi", "minuta"))
    if re.search(r"\b(?:liquida\w*|recibo|terminacion|ejecucion|informe\w*|supervision)\b", query):
        roles.extend(("liquidacion", "informe", "acta_recibo", "acta_terminacion"))
    if not roles:
        roles.extend(
            (
                "minuta",
                "acta_inicio",
                "adicion_otrosi",
                "prorroga",
                "informe",
                "comprobante_egreso",
                "factura",
                "liquidacion",
            )
        )
    return tuple(dict.fromkeys([*roles, "minuta"]))


def _role(filename: str, fallback: str = "") -> str:
    folded = re.sub(r"[^a-z0-9]+", " ", fold_ascii(filename).lower())
    for role, pattern in _FINANCIAL:
        if pattern.search(folded):
            return role
    if re.search(r"\b(?:orden|acta) (?:de )?(?:inicio|iniciacion)\b", folded):
        return "acta_inicio"
    if re.search(r"\b(?:acta (?:de )?)?liquidacion\b", folded):
        return "liquidacion"
    if _RESUME.search(folded):
        return "reinicio"
    if re.search(r"\b(?:recibo|recepcion)\b", folded):
        return "acta_recibo"
    if "terminacion" in folded:
        return "acta_terminacion"
    if _EXTENSION.search(folded):
        return "prorroga"
    if _CHANGE.search(folded):
        return "adicion_otrosi"
    detected = detect_role_in_dossier("", filename)
    if detected in {"factura_pago", "acta", "soporte"} and fallback not in {
        "",
        "soporte",
        "factura_pago",
        "acta",
    }:
        return fallback
    if detected != "soporte":
        return detected
    if fallback and fallback != "soporte":
        return fallback
    return "minuta" if re.search(r"\bcontrato\b", folded) else "soporte"


@dataclass(frozen=True)
class DossierQuery:
    ids: dict[str, set[str]]
    roles: tuple[str, ...]
    cutoff: str | None

    @classmethod
    def from_query(
        cls,
        query: str,
        reference_date: str | None = None,
        *,
        exact_entities: tuple[tuple[str, str], ...] | None = None,
    ) -> DossierQuery | None:
        # Los identificadores propuestos por el planificador IA no acreditan el vínculo.
        if exact_entities is None:
            ids = _identifiers(query)
        else:
            ids = defaultdict(set)
            lexical = _identifiers(query)
            for kind, value in exact_entities:
                if kind in _ID_TYPES:
                    if kind == "order_no" and value not in lexical.get(kind, ()):
                        continue
                    ids[kind].add(value)
            if lexical.get("secop_id"):
                ids["secop_id"] = lexical["secop_id"]
        if not ids:
            return None
        folded = fold_ascii(query).lower()
        cutoff = _labelled_date(_CUTOFF, folded) or _iso(reference_date)
        return cls(ids, _roles(folded), cutoff)

    def inspect(
        self,
        meta: dict[str, Any],
        quote: str = "",
        *,
        fallback_role: str = "",
        date_context: str = "",
    ) -> dict[str, Any] | None:
        """Descarta contradicciones de identidad y actuaciones posteriores al corte."""
        filename = meta.get("original_filename") or meta["title"]
        path = meta.get("logical_path") or ""
        matches: set[str] = set()
        references: set[str] = set()
        # Validar por separado impide que la mención incidental del pedido correcto
        # rehabilite un archivo o una fila identificada con otro contrato.
        identity = path if filename in path else f"{path} {filename}"
        if meta["title"] not in identity:
            identity += f" {meta['title']}"
        for text in (identity, quote):
            if not text:
                continue
            for kind, values in _identifiers(text).items():
                if kind != "project_code":
                    references.update(values)
                if kind in self.ids:
                    if not values.issubset(self.ids[kind]):
                        return None
                    matches.add(kind)
        if matches - {"project_code"}:
            link = "exact"
        elif "project_code" in matches:
            if references and set(self.ids) != {"project_code"}:
                # El proyecto compartido no prueba que un código de otro sistema
                # sea la identidad contractual consultada.
                return None
            link = "project_only"
        else:
            link = "unverified"

        folded = fold_ascii(date_context or quote).lower()
        signed = _labelled_date(_SIGNED, folded)
        effective = _labelled_date(_EFFECTIVE, folded)
        registered = _iso(meta.get("doc_date"))
        dates = [d for d in (signed or registered, effective) if d]
        if self.cutoff and any(d > self.cutoff for d in dates):
            return None
        return {
            "contract_match": link,
            "contract_refs": sorted(references),
            "dossier_role": _role(filename, fallback_role or meta.get("role_in_dossier", "")),
            "reference_date": self.cutoff,
            "document_date": registered,
            "signed_date": signed,
            "effective_date": effective,
        }

    def priority(self, details: dict[str, Any]) -> tuple[int, int, int]:
        """Mejor vínculo, tipo solicitado y fecha de efecto más reciente admisible."""
        link = {"exact": 0, "linked": 1, "project_only": 2, "unverified": 3}[
            details["contract_match"]
        ]
        role = details["dossier_role"]
        rank = self.roles.index(role) if role in self.roles else len(self.roles)
        when = details["effective_date"] or details["signed_date"] or details["document_date"]
        return link, rank, -int(when.replace("-", "")) if when else 0

    def diversify(self, docs: dict[str, dict[str, Any]]) -> list[str]:
        """Da una oportunidad a cada tipo antes de repetir informes del mismo contrato."""
        ordered = sorted(docs, key=lambda did: self.priority(docs[did]))
        seen: set[tuple[str, str, tuple[str, ...]]] = set()
        first, rest = [], []
        for did in ordered:
            item = docs[did]
            key = item["contract_match"], item["dossier_role"], tuple(item["contract_refs"])
            (rest if key in seen else first).append(did)
            seen.add(key)
        # Un soporte con vínculo literal indirecto complementa al contrato antes de
        # repetir diez informes idénticos del mismo expediente.
        return sorted(
            first + rest,
            key=lambda did: max(1, self.priority(docs[did])[0]),
        )
