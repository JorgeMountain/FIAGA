"""Vínculos de expediente con cita literal, derivados de una copia del corpus."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from .corpus_entities import _RE_UDEA_CONTRACT, fold_ascii
from .retrieval_local import _EFFECTIVE, _SIGNED, _identifiers, _iso, _labelled_date, _role

# Nombre físico conservado para los catálogos ya construidos.
LINK_TABLE = "wave3_links"
_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {LINK_TABLE} (
    doc_id TEXT NOT NULL REFERENCES documents(doc_id) ON DELETE CASCADE,
    sha256 TEXT NOT NULL,
    kind TEXT NOT NULL,
    ref TEXT NOT NULL,
    block_id TEXT NOT NULL,
    literal_sha256 TEXT NOT NULL,
    role TEXT NOT NULL,
    trusted INTEGER NOT NULL,
    event_date TEXT,
    PRIMARY KEY (doc_id,kind,ref)
);
CREATE INDEX IF NOT EXISTS {LINK_TABLE}_lookup ON {LINK_TABLE}(kind,ref);
"""
# El índice apunta al bloque original, nunca a una cifra ni a una respuesta generada.
_CANDIDATE = re.compile(
    r"CO1(?:\.PCCNTR\.|_PCCNTR_)|ascon|buppe|ednof|(?:45|80)\d{8}|21\d{6}[-_]|(?:contrato|convenio)[\s_#No°.-]{1,6}\d",
    re.I,
)
_SAP = re.compile(
    r"\b(?:pedido|orden(?: de (?:compra|servicio))?|sap|contrato)(?: sap)?"
    r"[\s_#.:°º-]*(?:(?:n(?:umero|ro|o)?)[\s_#.:°º-]*)?((?:45|80)\d{8})(?!\d)",
    re.I,
)
_ELIGIBLE = """
    d.lane='documental' AND d.case_id IS NULL AND d.is_latest=1
    AND d.catalog_validity!='superseded' AND d.extract_status IN ('ready','partial')
    AND d.sensitivity NOT IN ('restricted_pii','case_private')
    AND d.doc_family NOT IN ('historical_reply','ticket_article','letter_pqrs')
"""


def _eligible_location():
    return """EXISTS (SELECT 1 FROM document_locations l INDEXED BY idx_locations_doc_id
        JOIN collections c USING(collection_id)
        WHERE l.doc_id=d.doc_id AND l.is_active=1
          AND l.collection_id!='restringido-pii'
          AND l.sensitivity_override NOT IN ('restricted_pii','case_private')
          AND c.default_sensitivity NOT IN ('restricted_pii','case_private'))"""


def _literal(row):
    lines = row["literal_text"].splitlines()
    a, b = row["line_start"] - 1, row["line_end"]
    if not 0 <= a < b <= len(lines):
        return ""
    quote = "\n".join(lines[a:b])
    return quote if hashlib.sha256(quote.encode()).hexdigest() == row["literal_sha256"] else ""


def _read_block(text, bid, did, sha):
    return text.execute(
        """
        SELECT b.doc_id,b.page_no,b.line_start,b.line_end,b.literal_sha256,p.literal_text,
               p.needs_review,p.method
        FROM document_blocks b JOIN document_pages p USING(doc_id,page_no)
        JOIN document_text_meta m USING(doc_id)
        WHERE b.block_id=? AND b.doc_id=? AND m.sha256=?""",
        (bid, did, sha),
    ).fetchone()


def _labelled_ids(text):
    ids = _identifiers(text)
    if "order_no" in ids:
        ids["order_no"].intersection_update(_SAP.findall(fold_ascii(text)))
    if "contract_no" in ids:
        # Años, folios y números locales sin contexto no se expanden globalmente.
        ids["contract_no"] = {s for s in ids["contract_no"] if "-" in s}
    return {(kind, v) for kind, values in ids.items() for v in values}


def _event_date(raw):
    s = fold_ascii(raw).lower()
    return max((_labelled_date(p, s) or "" for p in (_SIGNED, _EFFECTIVE)), default="") or None


def _paired(quote, source, target):
    """Exige dos referencias contiguas en una sola línea de identificación."""
    allowed = re.compile(
        r"(?:\b(?:secop|ii|contrato|convenio|pedido|sap|orden|compra|servicio|"
        r"numero|nro|no|n|id|codigo|corresponde|asociado|al|a|del|de|y)\b|[\W_])+"
    )
    for line in quote.splitlines():
        normalized = fold_ascii(line).lower().replace("_", "-")
        if re.search(
            r"\b(?:otro|otra|no corresponde|sin relacion|ajeno|comparado|excluido)\b", normalized
        ):
            continue
        left, right = sorted((normalized.find(value.lower()), value) for value in (source, target))
        if left[0] < 0:
            continue
        sep = normalized[left[0] + len(left[1]) : right[0]]
        if len(sep) <= 80 and allowed.fullmatch(sep):
            return True
    return False


def _doc_links(text, doc):
    did, sha, ext_review, doc_date = doc
    anchors = {}
    seen = defaultdict(set)
    role = "soporte"
    by_date = _iso(doc_date)
    for bid, seq, clean in text.execute(
        "SELECT block_id,seq,clean_text FROM document_blocks WHERE doc_id=? ORDER BY seq", (did,)
    ):
        if seq == 1:
            role = _role(clean[:180])
            by_date = max(by_date or "", _event_date(clean[:1600]) or "") or None
        if not _CANDIDATE.search(clean):
            continue
        block = _read_block(text, bid, did, sha)
        quote = _literal(block) if block else ""
        if not quote:
            continue
        ids = _labelled_ids(quote)
        if not ids:
            continue
        by_date = max(by_date or "", _event_date(quote) or "") or None
        native = not (ext_review or block["needs_review"] or block["method"] != "native")
        for key in ids:
            kind, ref = key
            seen[kind].add(ref)
            # Anteponer un bloque nativo que muestre ambos códigos en la misma cita.
            rank = (native, any(k == "secop_id" for k, _ in ids) and len(ids) > 1, -seq)
            if key not in anchors or rank > anchors[key][0]:
                anchors[key] = (rank, bid, block["literal_sha256"])
    # Un documento multicontrato no genera asociaciones globales. Cada pasaje sigue
    # disponible por FTS y vectores, sujeto a la validación de cada fila y fragmento.
    if any(len(values) > 1 for values in seen.values()):
        return []
    return [
        (did, sha, kind, ref, bid, h, role, int(rank[0]), by_date)
        for (kind, ref), (rank, bid, h) in sorted(anchors.items())
    ]


def rebuild_links(folder: Path) -> dict:
    """Reconstrucción atómica. Solo sobre una generación de preparación independiente."""
    import json

    from .config import Settings

    folder = Path(folder).resolve()
    origin = json.loads((folder / "origen.json").read_text(encoding="utf-8"))
    for path in (Settings.load().resolved_corpus_dir, Path(origin["source"])):
        if folder == path.resolve() or (
            (path / "corpus_master.sqlite").is_file()
            and (folder / "corpus_master.sqlite").samefile(path / "corpus_master.sqlite")
        ):
            raise ValueError("Se exige una copia inactiva para construir los vínculos.")
    with (
        closing(
            sqlite3.connect((folder / "corpus_master.sqlite").as_uri() + "?mode=rw", uri=True)
        ) as m,
        closing(
            sqlite3.connect((folder / "corpus_text.sqlite").as_uri() + "?mode=ro", uri=True)
        ) as t,
    ):
        t.row_factory = sqlite3.Row
        m.execute("PRAGMA foreign_keys = ON")
        m.executescript(_SCHEMA)
        m.execute("BEGIN IMMEDIATE")
        t.execute("BEGIN")
        m.execute(f"DELETE FROM {LINK_TABLE}")
        n = 0
        for doc in m.execute(f"""
            SELECT d.doc_id,d.sha256,d.needs_review,d.doc_date FROM documents d
            WHERE {_ELIGIBLE} AND {_eligible_location()} ORDER BY d.doc_id"""):
            n += 1
            rows = _doc_links(t, doc)
            if rows:
                m.executemany(f"INSERT INTO {LINK_TABLE} VALUES (?,?,?,?,?,?,?,?,?)", rows)
            if n % 5000 == 0:
                print("Documentos comprobados", n, flush=True)
        if m.execute(f"PRAGMA foreign_key_check({LINK_TABLE})").fetchone():
            raise ValueError("Hay relaciones sin fuente.")
        result = {
            "documents_checked": n,
            "documents_with_references": m.execute(
                f"SELECT count(DISTINCT doc_id) FROM {LINK_TABLE}"
            ).fetchone()[0],
            "by_identifier": dict(
                m.execute(f"SELECT kind,count(*) FROM {LINK_TABLE} GROUP BY kind")
            ),
            "candidate_roles": dict(
                m.execute(f"SELECT role,count(DISTINCT doc_id) FROM {LINK_TABLE} GROUP BY role")
            ),
            "review": m.execute(f"SELECT count(*) FROM {LINK_TABLE} WHERE trusted=0").fetchone()[0],
        }
        m.commit()
        return result


def _contradicts(row, ids):
    path_ids = _identifiers(
        " ".join(row[k] or "" for k in ("title", "logical_path", "original_filename"))
    )
    return any(kind in path_ids and path_ids[kind] != {ref} for kind, ref in ids)


def _links(master, text, dossier, keys, collections, input_sha):
    """Verifica permisos y vuelve a leer el bloque antes de aceptar una asociación."""
    if not keys or len(keys) > 24 or not collections:
        return {}
    marks = ",".join("?" for _ in collections)
    refs = ",".join("(?,?)" for _ in keys)
    rows = master.execute(
        f"""
        SELECT x.*,d.title,d.doc_date,d.needs_review,d.extract_status,
               l.original_filename,l.logical_path
        FROM {LINK_TABLE} x INDEXED BY {LINK_TABLE}_lookup
        CROSS JOIN documents d ON x.doc_id=d.doc_id AND x.sha256=d.sha256
        JOIN document_locations l INDEXED BY idx_locations_doc_id ON l.doc_id=d.doc_id
        JOIN collections c USING(collection_id)
        WHERE (x.kind,x.ref) IN (VALUES {refs})
          AND {_ELIGIBLE} AND l.collection_id IN ({marks}) AND l.is_active=1
          AND l.collection_id!='restringido-pii'
          AND l.sensitivity_override NOT IN ('restricted_pii','case_private')
          AND c.default_sensitivity NOT IN ('restricted_pii','case_private')
          AND (? IS NULL OR x.sha256!=?)
          AND (? IS NULL OR x.event_date IS NULL OR x.event_date<=?)
        ORDER BY x.trusted DESC, x.doc_id, x.kind, l.loc_id
        LIMIT 401""",
        [
            *(v for pair in keys for v in pair),
            *collections,
            input_sha,
            input_sha,
            dossier.cutoff,
            dossier.cutoff,
        ],
    ).fetchall()
    # Ante una asociación demasiado extensa no fabricar una relación unívoca a
    # partir de una muestra truncada. La búsqueda léxica sigue operativa.
    if len(rows) > 400:
        return {}
    found = {}
    for row in rows:
        did, bid = row["doc_id"], row["block_id"]
        if did in found:
            # Un mismo archivo puede tener varias rutas. Una ubicación autorizada
            # contradictoria invalida el cruce, aunque la primera sea consistente.
            if _contradicts(row, found[did]["ids"]):
                found[did]["verified"] = False
            continue
        block = _read_block(text, bid, did, row["sha256"])
        if not block or block["literal_sha256"] != row["literal_sha256"]:
            continue
        quote = _literal(block)
        ids = _labelled_ids(quote)
        if (row["kind"], row["ref"]) not in ids:
            continue
        match = dossier.inspect(
            dict(row), quote, fallback_role=row["role"], date_context=block["literal_text"]
        )
        # También el identificador de destino del cruce debe concordar con la
        # ubicación autorizada, aunque ese segundo código no figure en la pregunta.
        contradictory = _contradicts(row, ids)
        # También contar las contradicciones para la prueba de unicidad inversa.
        verified = bool(match) and bool(
            row["trusted"]
            and not contradictory
            and row["role"] != "peticion_pqrs"
            and match["dossier_role"] != "peticion_pqrs"
            and row["extract_status"] == "ready"
            and not row["needs_review"]
            and not block["needs_review"]
            and block["method"] == "native"
        )
        found.setdefault(
            did,
            dict(
                block=bid,
                ids=ids,
                pairs={
                    other
                    for other in _neighbors(ids, row["kind"])
                    if _paired(quote, row["ref"], other[1])
                },
                verified=verified,
                date=row["event_date"],
                match=match,
                chunk=f"{did}:{block['page_no']}:{block['line_start']}:{block['line_end']}",
            ),
        )
    return found


def _neighbors(values, kind):
    if kind == "secop_id":
        return {
            pair
            for pair in values
            if pair[0] == "order_no"
            or (pair[0] == "contract_no" and _RE_UDEA_CONTRACT.fullmatch(pair[1]))
        }
    return {pair for pair in values if pair[0] == "secop_id"}


def find_related(master, text, dossier, collections, input_sha):
    """Un salto máximo y en ambos sentidos. Un proyecto por sí solo nunca une dos pedidos."""
    if not master.execute(
        f"SELECT 1 FROM sqlite_master WHERE type='table' AND name='{LINK_TABLE}'"
    ).fetchone():
        return {}
    keys = {(kind, ref) for kind, refs in dossier.ids.items() for ref in refs}
    strong = {
        (k, r)
        for k, r in keys
        if k in {"secop_id", "order_no"} or (k == "contract_no" and _RE_UDEA_CONTRACT.fullmatch(r))
    }
    # Un número corto de contrato puede reutilizarse en más de una entidad.
    # No se expande fuera de su proyecto ni se usa para cruzar identificadores.
    search = strong or {pair for pair in keys if pair[0] == "project_code"}
    matches = _links(master, text, dossier, sorted(search), collections, input_sha)
    if len(strong) == 1 and len(keys) == 1:
        kind, _ = next(iter(strong))
        destinations = defaultdict(list)
        for did, hit in matches.items():
            for other in _neighbors(hit["ids"], kind):
                destinations[other].append(did)
        for dest, sources in destinations.items():
            if sum(k == dest[0] for k, _ in destinations) != 1:
                continue
            bridge = next(
                (
                    s
                    for s in sources
                    if matches[s]["verified"]
                    and dest in matches[s]["pairs"]
                    and (not dossier.cutoff or matches[s]["date"])
                ),
                None,
            )
            if not bridge:
                continue
            indirect = _links(master, text, dossier, [dest], collections, input_sha)
            # Verificar unicidad inversa antes de añadir documentos hermanos.
            # Una clave con varias identidades oficiales no se usa para atribuir hechos.
            reverse = {
                pair
                for hit in indirect.values()
                for pair in _neighbors(hit["ids"], dest[0])
                if pair[0] == kind
            }
            if reverse != strong or bridge not in indirect:
                continue
            for did, hit in indirect.items():
                if did in matches or not hit["match"]:
                    continue
                if not hit["verified"] or (dossier.cutoff and not hit["date"]):
                    continue
                hit["match"].update(
                    contract_match="linked",
                    link_reference=dest[1],
                    link_source=matches[bridge]["chunk"],
                )
                matches[did] = hit
    selected = dossier.diversify(
        {
            did: hit["match"]
            for did, hit in matches.items()
            if hit["match"] and hit["match"]["contract_match"] != "unverified"
        }
    )[:8]
    return {did: matches[did] for did in selected}
