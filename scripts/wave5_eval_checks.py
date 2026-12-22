"""Contraste independiente de las citas recuperadas con la página o la fila local."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from contextlib import ExitStack, closing

from scripts.check_retrieval_benchmark import digest, normalized
from scripts.wave3_eval import _score
from scripts.wave5_eval_sample import ABSENT


def _compact(value):
    folded = unicodedata.normalize("NFKD", value.casefold())
    return re.sub("[^a-z0-9]", "", folded)


def echoed(item, questions):
    """Conservar la posición de copias y repartos para no promocionar otros resultados."""
    name = _compact(item.get("filename", ""))
    quote = _compact(item["quote"])
    if "repartoresponsabilidades" in name or "repartoderesponsabilidades" in name:
        return True
    return any(len(q) >= 90 and q[:90] in quote for q in questions)


def hit_reason(check, row):
    if row["source_id"] not in check["accepted_source_ids"]:
        return "fuente"
    if any(row.get(k) != check[k] for k in ("sha256", "page", "chunk_id") if k in check):
        return "ubicacion"
    if "editions" in check and not any(
        all(row.get(k) == edition[k] for k in ("source_id", "sha256", "page"))
        for edition in check["editions"]
    ):
        return "ubicacion"
    if normalized(check["quote"]) not in normalized(row["quote"]):
        return "pasaje"
    if "sheet_name" in check:
        meta = row["retrieval_metadata"]
        key, _, expected = check["quote"].partition(":")
        cell = meta.get("row_data", {}).get(key)
        if meta.get("sheet_name") != check["sheet_name"] or cell is None:
            return "celda"
        value = str(cell).strip()
        if not value or (expected.strip() and normalized(value) != normalized(expected)):
            return "celda"
    return "acierto"


class Verifier(ExitStack):
    def __init__(self, corpus, samples):
        super().__init__()
        self.questions = {}
        for sample in samples:
            for req in sample.requests:
                self.questions.setdefault(sample.case["id"], []).append(
                    _compact(req["description"])
                )

        def db(name):
            uri = (corpus / f"{name}.sqlite").resolve().as_uri() + "?mode=ro"
            return self.enter_context(closing(sqlite3.connect(uri, uri=True)))

        self.master = db("corpus_master")
        self.text = db("corpus_text")
        self.tabs = db("tabular_store")

    def validate_negatives(self):
        for identifier, _ in ABSENT:
            token = identifier.split(".")[-1]
            if self.master.execute(
                "SELECT 1 FROM document_entities WHERE entity_value_norm=? LIMIT 1",
                (identifier,),
            ).fetchone() or any(
                db.execute(
                    f"SELECT 1 FROM {name} WHERE {name} MATCH ? LIMIT 1", (f'"{token}"',)
                ).fetchone()
                for db, name in (
                    (self.text, "docs_fts"),
                    (self.text, "blocks_fts"),
                    (self.tabs, "rows_fts"),
                )
            ):
                raise ValueError("Un control negativo adquirió soporte y requiere revisión.")

    def _literal(self, row):
        source = row["source_id"], row["sha256"], row["page"]
        start, end = row["line_start"], row["line_end"]
        if row["retrieval_metadata"].get("lane") == "tabular":
            raw = self.tabs.execute(
                """SELECT s.sheet_name,s.sheet_id,r.row_text,r.row_json
                   FROM workbooks w JOIN workbook_sheets s USING(doc_id)
                   JOIN sheet_rows r USING(sheet_id) WHERE w.doc_id=? AND w.sha256=?
                   AND s.sheet_index=? AND r.excel_row_num=?""",
                (*source, start),
            ).fetchone()
            if not raw or start != end:
                return False
            name, sid, text, cells = raw
            meta = row["retrieval_metadata"]
            return (
                sid == meta["sheet_id"]
                and name == meta["sheet_name"]
                and start == meta["excel_row_num"]
                and json.loads(cells) == meta["row_data"]
                and row["quote"] == f"Hoja: {name} (fila Excel {start})\n{text}"
            )
        page = self.text.execute(
            "SELECT literal_text FROM document_pages JOIN document_text_meta USING(doc_id) "
            "WHERE doc_id=? AND sha256=? AND page_no=?",
            source,
        ).fetchone()
        lines = page[0].splitlines() if page else ()
        return 1 <= start <= end <= len(lines) and "\n".join(lines[start - 1 : end]) == row["quote"]

    def audit(self, sample, row):
        doc = self.master.execute(
            """SELECT d.doc_date FROM documents d JOIN document_locations l USING(doc_id)
               JOIN collections c USING(collection_id) WHERE d.doc_id=? AND d.sha256=?
               AND l.collection_id=? AND l.is_active=1 AND d.is_latest=1
               AND d.case_id IS NULL AND d.catalog_validity!='superseded'
               AND d.extract_status IN ('ready','partial')
               AND d.sensitivity NOT IN ('case_private','restricted_pii')
               AND l.sensitivity_override NOT IN ('case_private','restricted_pii')
               AND c.default_sensitivity NOT IN ('case_private','restricted_pii')
               AND c.collection_id!='restringido-pii' LIMIT 1""",
            (row["source_id"], row["sha256"], row["collection_id"]),
        ).fetchone()
        if not doc:
            raise ValueError("La versión o el permiso del candidato no se acreditaron.")
        if not self._literal(row):
            raise ValueError("La cita difiere del contenido exacto de la página o la fila.")
        return dict(
            echo=echoed(row, self.questions[sample.case["id"]]),
            review=bool(row.get("needs_review")),
            posterior=bool(doc[0] and str(doc[0])[:10] > sample.reference["cutoff"]),
        )

    def score(self, sample, req, found):
        # La rúbrica anterior permite aislar efectos del mayor rigor en los controles.
        prior = _score(sample, req, found)
        if len(found) > 24 or len({c["chunk_id"] for c in found}) != len(found):
            raise ValueError("Resultados repetidos o por encima del límite.")
        checks = [c for c in sample.reference["checks"] if c["request_id"] == req["id"]]
        audit = [self.audit(sample, row) for row in found]
        topic = sample.reference["types"][req["id"]]
        if bool(checks) == (topic == "sin_soporte"):
            raise ValueError("Control sin objetivo o negativo con referencia positiva.")
        ranks, reasons = [], []
        steps = ("fuente", "ubicacion", "pasaje", "celda", "eco", "acierto")
        for check in checks:
            statuses = []
            for row, flags in zip(found, audit, strict=True):
                reason = hit_reason(check, row)
                if reason == "acierto" and flags["echo"]:
                    reason = "eco"
                statuses.append(reason)
            ranks.append(statuses.index("acierto") + 1 if "acierto" in statuses else 0)
            reasons.append(max(statuses, key=steps.index, default="fuente"))
        negative = not checks
        return dict(
            prior,
            topic=topic,
            ranks=ranks,
            legacy=prior["ranks"],
            reasons=reasons,
            echoes=sum(r["echo"] for r in audit),
            posterior=sum(r["posterior"] for r in audit),
            count=len(found),
            review=sum(r["review"] for r in audit),
            literal_hash=digest([(c["chunk_id"], c["quote"]) for c in found]),
            false_link=sum(
                c["retrieval_metadata"].get("contract_match") in {"exact", "linked"} for c in found
            )
            if negative
            else 0,
        )
