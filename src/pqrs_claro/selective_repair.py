"""Ayudas para el ajuste único de citas y control de pérdidas tras el cotejo."""

from __future__ import annotations

import re
import unicodedata

from .claim_grounding import _parts
from .numeric_guide import NUMERIC_GUIDE_VERSION

REVIEW_POLICY = NUMERIC_GUIDE_VERSION + "/bounded-plan-selective-repair-v1"
_STATEMENT = re.compile(r"^Párrafo (\d+), enunciado (T[1-9]\d*)\. ")
_INSTRUCTION = (
    "Corrige las incidencias indicadas dentro de los párrafos permitidos. "
    "Los identificadores T localizan enunciados, numerados desde el inicio del borrador. "
    "Mantén literalmente el resto si está respaldado. Revisa también los problemas "
    "sin localización. Los detalles coincidentes orientan la revisión, pero no prueban "
    "la atribución, el plazo ni las condiciones. Contrasta siempre los pasajes originales. "
    "No imprimas identificadores internos ni cierres pendientes."
)


def _plain(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _details(context, paragraph):
    cited = set(paragraph["cited_chunk_ids"])
    passages = [
        (pid, row["source"], _plain(row["text"]))
        for pid, row in context.get("authorized_passages", {}).items()
        if row["source"] in cited and "start" in row
    ]
    text = _plain(paragraph["text"])
    for unit in context["plan"].get("coverage_units", []):
        if not unit["required"]:
            continue
        for detail in unit.get("details", []):
            for n, member in enumerate(detail["members"], 1):
                quote = _plain(member["quote"])
                if not quote or quote not in text:
                    continue
                pattern = re.compile(r"(?<!\w)" + re.escape(quote) + r"(?!\w)")
                if pattern.search(text):
                    ids = [pid for pid, source, content in passages
                           if source == member["chunk_id"] and pattern.search(content)]
                    if ids:
                        yield {"detail_id": detail["id"], "member_index": n, "passage_ids": ids}


def with_repair_guide(context):
    """Mantener los objetivos nativos y señalar únicamente incidencias localizables."""
    targets = set(context["repair_targets"]) - set(context["removable_request_scope_indices"])
    rows = []
    offset = 0
    for i, paragraph in enumerate(context["draft"]["paragraphs"]):
        parts = list(_parts(paragraph["text"]))
        ids = [f"T{offset + j}" for j in range(1, len(parts) + 1)]
        offset += len(parts)
        if i not in targets:
            continue
        flagged, other = set(), False
        for issue in context["repair_issues"]:
            if issue.get("paragraph_index") != i:
                continue
            match = _STATEMENT.match(issue["description"])
            if match and int(match[1]) == i + 1 and match[2] in ids:
                flagged.add(match[2])
            else:
                other = True
        details = list(_details(context, paragraph))
        if not flagged and not details:
            continue
        rows.append({
            "paragraph_index": i,
            "statements": [
                {"id": sid, "start": part[:44], "flagged": sid in flagged}
                for sid, part in zip(ids, parts, strict=True)
            ],
            "other_issues": other,
            "matching_details": details,
        })
    if not rows:
        return context
    return {**context, "selective_repair": {"guide": _INSTRUCTION, "paragraphs": rows}}


def coverage_losses(before, after):
    """No sustituir una respuesta cotejada por una omisión o un control ausente."""
    losses = []
    for kind in ("requirement", "unit", "detail"):
        key = kind + "_id"
        field = kind + "_checks"
        retained = {
            row[key] for row in after.get(field, []) if row["status"] in {"answered", "pending"}
        }
        losses.extend(
            row[key] for row in before.get(field, [])
            if row["status"] == "answered" and row[key] not in retained
        )
    return losses
