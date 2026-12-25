"""Puente de solo lectura entre corpus_master/corpus_text y norm_index_builder (norm_v2).

Construye `normativa_estructurada.sqlite` reutilizando íntegro el constructor atómico
y verificador byte a byte de `norm_index_builder.py` (PR 1), alimentado desde el carril
`normative` del corpus unificado sin duplicar lógica ni exponer documentos PII.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import tempfile
from pathlib import Path

from .corpus_master import open_corpus_master
from .corpus_text import open_corpus_text
from .norm_index_builder import BuildConfig, build_normative_index

_RE_NATIONAL_NORM = re.compile(
    r"\b(?:ley\s+\d+|decreto(?:\s+ley|\s+unico|\s+reglamentario)?\s+\d+|"
    r"constituci[oó]n\s+pol[ií]tica|c[oó]digo\s+(?:civil|general|penal|laboral|sustantivo)|"
    r"sentencia\s+[ctsu]-\d+)\b",
    re.I,
)
_UNIVERSITY_ACT = re.compile(
    r"^\s*(?:\d{1,4}[ \t]*\r?\n\s*)?"
    r"(?:versi[oó]n actualizada por la secretar[ií]a general[^\n]{0,65}\n\s*)?"
    r"(?:universidad\s+de\s+antioquia\s+)?"
    r"(?:consejo\s+superior\s+universitario\s+)?"
    r"(?:acuerdo\s+(?:superior|acad[ée]mico)|resoluci[oó]n\s+rectoral)\s+\d+\b",
    re.I,
)


def _infer_norm_category(title: str, logical_path: str, page1_text: str) -> str:
    # Un glosario o una concordancia nacional en portada no cambia la naturaleza
    # de un acto universitario identificado de forma explícita en el título.
    if _UNIVERSITY_ACT.match(title) or _UNIVERSITY_ACT.match(page1_text[:500]):
        return "institutional_norm"
    probe = f"{title} {logical_path} {page1_text[:500]}"
    if _RE_NATIONAL_NORM.search(probe):
        return "national_norm"
    return "institutional_norm"


def export_normative_staging_db(
    master_db: Path,
    text_db: Path,
    staging_db: Path,
    *,
    collection_ids: tuple[str, ...] | None = None,
) -> dict:
    """Materializa una vista staging compatible con `norm_index_builder.py` (solo no-PII)."""
    master_conn = open_corpus_master(master_db, readonly=True)
    text_conn = open_corpus_text(text_db, readonly=True)
    if staging_db.exists():
        staging_db.unlink()
    stage_conn = sqlite3.connect(staging_db)
    try:
        stage_conn.executescript(
            """
            CREATE TABLE sources (
                id TEXT PRIMARY KEY,
                document_id TEXT,
                version INTEGER,
                body TEXT NOT NULL,
                pages TEXT NOT NULL
            );
            CREATE TABLE source_sector_labels (
                source_id TEXT PRIMARY KEY,
                issuer TEXT
            );
            CREATE TABLE corpus_collection_aliases (
                alias_id TEXT PRIMARY KEY REFERENCES sources(id),
                physical_id TEXT NOT NULL REFERENCES sources(id)
            );
            """
        )

        params: list = []
        col_filter = ""
        if collection_ids:
            ph = ",".join("?" for _ in collection_ids)
            col_filter = f"AND l.collection_id IN ({ph})"
            params.extend(collection_ids)

        rows = master_conn.execute(
            f"""
            SELECT d.doc_id, d.sha256, d.title, d.unit_or_issuer, d.catalog_validity,
                   d.is_latest, d.extract_status, d.extractor_version,
                   l.loc_id, l.collection_id, l.logical_path, l.original_filename
            FROM documents d
            JOIN document_locations l ON l.doc_id = d.doc_id AND l.is_active = 1
            WHERE d.lane = 'normative'
              AND d.sensitivity != 'restricted_pii'
              AND d.case_id IS NULL
              AND d.extract_status IN ('ready', 'partial')
              {col_filter}
            ORDER BY d.doc_id, l.loc_id
            """,
            params,
        ).fetchall()

        pages_cache: dict[str, list[dict]] = {}
        categories: dict[str, str] = {}
        seen_doc_col: set[tuple[str, str]] = set()
        seen_doc_count: dict[str, int] = {}
        exported_sources = 0
        unique_docs: set[str] = set()

        for row in rows:
            doc_id = row["doc_id"]
            col_id = row["collection_id"]
            # Evita duplicar el mismo (doc_id, collection_id) en el staging.
            if (doc_id, col_id) in seen_doc_col:
                continue
            seen_doc_col.add((doc_id, col_id))

            if doc_id not in pages_cache:
                p_rows = text_conn.execute(
                    """
                    SELECT page_no, method, needs_review, literal_text
                    FROM document_pages
                    WHERE doc_id = ?
                    ORDER BY page_no
                    """,
                    (doc_id,),
                ).fetchall()
                pages_cache[doc_id] = [
                    {
                        "number": int(p["page_no"]),
                        "method": p["method"] if p["method"] in {"native", "ocr"} else "native",
                        "needs_review": bool(p["needs_review"]),
                        "text": p["literal_text"],
                    }
                    for p in p_rows
                ]
            pages = pages_cache[doc_id]
            if not pages:
                continue

            occurrence = seen_doc_count.get(doc_id, 0) + 1
            seen_doc_count[doc_id] = occurrence
            sid = doc_id if occurrence == 1 else f"{doc_id}__col_{occurrence}"
            p1_text = pages[0]["text"]
            # Una ruta secundaria no puede cambiar la identidad jurídica del mismo archivo.
            if doc_id not in categories:
                categories[doc_id] = _infer_norm_category(
                    row["title"], row["logical_path"], p1_text
                )
            category = categories[doc_id]

            body = {
                "id": sid,
                "document_id": doc_id,
                "version": 1,
                "sha256": row["sha256"],
                "title": row["title"],
                "filename": row["original_filename"],
                "category": category,
                "collection_id": col_id,
                "case_id": None,
                "validity": row["catalog_validity"] or "unknown",
                "extraction_status": row["extract_status"],
                "extraction_revision": row["extractor_version"] or "corpus_text_v1.0",
                "is_latest": bool(row["is_latest"]),
            }
            stage_conn.execute(
                "INSERT INTO sources (id, document_id, version, body, pages) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    sid,
                    doc_id,
                    1,
                    json.dumps(body, ensure_ascii=False),
                    json.dumps(pages, ensure_ascii=False),
                ),
            )
            if sid != doc_id:
                stage_conn.execute(
                    "INSERT INTO corpus_collection_aliases VALUES (?, ?)", (sid, doc_id)
                )
            if row["unit_or_issuer"]:
                stage_conn.execute(
                    "INSERT OR REPLACE INTO source_sector_labels (source_id, issuer) VALUES (?, ?)",
                    (sid, row["unit_or_issuer"]),
                )
            exported_sources += 1
            unique_docs.add(doc_id)

        stage_conn.commit()
        return {
            "exported_sources": exported_sources,
            "unique_normative_docs": len(unique_docs),
        }
    finally:
        stage_conn.close()
        text_conn.close()
        master_conn.close()


def build_normative_index_from_corpus(
    master_db: Path,
    text_db: Path,
    out_db: Path,
    *,
    collection_ids: tuple[str, ...] | None = None,
    config: BuildConfig | None = None,
) -> dict:
    """Construye y verifica atómicamente `normativa_estructurada.sqlite` desde el corpus maestro."""
    out_path = Path(out_db)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fiaga_norm_stage_") as tmp_dir:
        staging_db = Path(tmp_dir) / "norm_staging.sqlite"
        export_stats = export_normative_staging_db(
            master_db,
            text_db,
            staging_db,
            collection_ids=collection_ids,
        )
        if export_stats["exported_sources"] == 0:
            raise ValueError(
                "No hay documentos normativos extraídos (`ready`/`partial`) para construir norm_v2."
            )
        build_cfg = config or BuildConfig(exclude_petition_collections=False)
        report = build_normative_index(staging_db, out_path, config=build_cfg)
        return {
            "staging_export": export_stats,
            "norm_v2_report": report,
        }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Construye normativa_estructurada.sqlite desde corpus_master + corpus_text."
    )
    parser.add_argument(
        "--master-db",
        type=Path,
        default=Path(r"D:\fiaga_corpus\corpus_master.sqlite"),
    )
    parser.add_argument(
        "--text-db",
        type=Path,
        default=Path(r"D:\fiaga_corpus\corpus_text.sqlite"),
    )
    parser.add_argument(
        "--out-db",
        type=Path,
        default=Path(r"D:\fiaga_corpus\normativa_estructurada.sqlite"),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    res = build_normative_index_from_corpus(args.master_db, args.text_db, args.out_db)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
