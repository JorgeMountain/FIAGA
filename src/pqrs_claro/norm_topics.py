"""Expansión local por conceptos. Las pistas nunca sustituyen la cita de la edición."""

import re
from dataclasses import dataclass

from .field_routing import flat


@dataclass(frozen=True)
class Topic:
    label: str
    intent: str
    # Cada grupo aporta una dimensión obligatoria de la búsqueda por prefijo.
    prefixes: tuple[tuple[str, ...], ...]

    def fts(self):
        return " AND ".join(
            "(" + " OR ".join('"' + t + '"*' for t in group) + ")" for group in self.prefixes
        )


_TOPICS = (
    Topic(
        "plan de trabajo docente, dedicación y programación académica institucional",
        r"plan(?:es)? de trabajo|carga (?:del )?(?:profesor|docente|academica)|"
        r"(?:programaci\w*|distribuci\w*|asignaci\w*|dedicacion|horas)\b.{0,70}\b(?:docent\w*|profesor\w*|academic\w*|laboral\w*)",
        (
            ("plan", "programac"),
            ("trabaj", "dedicacion"),
            ("program", "instituc", "facultad", "profesor"),
        ),
    ),
    Topic(
        "tutoría, asesoría y orientación de estudiantes de pregrado y posgrado",
        r"tutor\w*|(?:acompan\w*|asesor\w*|orienta\w*)\b.{0,50}\b(?:estudiant\w*|alumn\w*|pregrado|posgrado)",
        (("tutor", "asesor", "orientac"), ("estudiant", "pregrado", "posgrado", "alumn")),
    ),
    Topic(
        "conservación y custodia de archivos, documentos y actas",
        r"(?:preserv\w*|custodi\w*|conserv\w*|resguard\w*)\b.{0,65}\b(?:archiv\w*|document\w*|actas?)|"
        r"(?:archiv\w*|document\w*|actas?)\b.{0,65}\b(?:custodi\w*|conserv\w*|resguard\w*|preserv\w*)",
        (("custod", "conserv", "preserv", "resguard"), ("archiv", "document", "acta")),
    ),
    Topic(
        "evaluación del desempeño del profesorado",
        r"evaluac\w*\b.{0,55}\b(?:docent\w*|profesor\w*|desempeno)",
        (("evaluac", "calificac"), ("profesor", "docent", "desempen")),
    ),
    Topic(
        "comisión de estudios y formación de profesores",
        r"(?:comision\w*|permisos?|licencias?)\b.{0,60}\b(?:estudi\w*|posgrado|doctorado)",
        (("comision", "licencia", "permiso"), ("estudi", "posgrado", "doctorad")),
    ),
    Topic(
        "admisión, matrícula y requisitos de ingreso de estudiantes",
        r"(?:matricul\w*|admision|ingres\w*)\b.{0,50}\b(?:estudi\w*|universi\w*|pregrado|posgrado)",
        (("matricul", "admisi", "ingres"), ("estudiant", "aspirant", "requisit")),
    ),
    Topic(
        "cancelación de cursos, asignaturas y semestres",
        r"(?:cancel\w*|retir\w*)\b.{0,55}\b(?:curso\w*|materia\w*|asignatura\w*|semestre\w*)",
        (("cancel", "retir"), ("asignatur", "curso", "semestr")),
    ),
    Topic(
        "funciones y atribuciones de los consejos de facultad",
        r"(?:competenc\w*|funcion\w*|atribuc\w*)\b.{0,60}\bconsejo\w* de (?:la )?facultad",
        (("consejo",), ("facultad",), ("funcion", "atribuc", "competen")),
    ),
)


def topics(query):
    text = flat(query)
    if re.search(r"\b(?:articulos?|art)\s+\d+", text):
        return ()
    if not re.search(
        r"\b(?:universitari\w*|estatuto\w*|reglamento\w*|profesor\w*|docent\w*|"
        r"academic\w*|norma\w*|acuerdo superior|consejo\w* de facultad|estudiant\w*|"
        r"pregrado|posgrado|semestre\w*)\b",
        text,
    ):
        return ()
    return tuple(t for t in _TOPICS if re.search(r"\b(?:" + t.intent + r")\b", text))[:2]


def rank(query, title, body, topic):
    """Premiar la materia, la denominación y los conceptos que aparecen juntos."""
    text, question, name = flat(body), flat(query), flat(title)
    if re.search(r"\b(?:derogase|derogad[oa] por)\b", text):
        return 0
    for descriptor in ("estatuto general", "estatuto profesoral", "reglamento estudiantil"):
        if descriptor in question and descriptor not in name and descriptor not in text:
            return 0
    words = set(text.split())
    counts = [sum(any(word.startswith(p) for word in words) for p in g) for g in topic.prefixes]
    if not all(counts):
        return 0
    other = {t[:6] for t in question.split() if len(t) > 4}
    overlap = {w[:6] for w in words if len(w) > 4} & other
    score = sum(counts) + 0.6 * len(overlap)
    if "estatuto" in name or "reglamento" in name:
        score += 1
    if "profesor" in question or "docente" in question:
        score += 1.5 * ("profesoral" in name)
    if "articulo" in text and "articulo" in text[:80]:
        score += 0.6
    return score


def topic_passages(engine, master, query, scope, case_id, input_sha, cutoff):
    """Buscar en bloques de normas, incluso si no tienen una unidad estructurada."""
    import json
    from contextlib import closing

    from .corpus_text import open_corpus_text
    from .unified_vector_candidates import _allowed_ids

    wanted = topics(query)
    if not wanted:
        return []
    permitted = _allowed_ids(master, scope, case_id, input_sha, ("normative",), allow_norms=True)
    if not permitted:
        return []
    ids = json.dumps(sorted(permitted))
    with closing(open_corpus_text(engine.text_db, readonly=True)) as text:
        scores = {}
        by_topic = {}
        for topic in wanted:
            rows = text.execute(
                """
                SELECT block_id,doc_id FROM blocks_fts
                WHERE blocks_fts MATCH ? AND doc_id IN (SELECT value FROM json_each(?))
                ORDER BY rank LIMIT 60""",
                (topic.fts(), ids),
            )
            for i, (bid, did) in enumerate(rows):
                scores[bid] = (did, 1 / (i + 1))
                by_topic.setdefault(bid, set()).add(topic)
        if not scores:
            return []
        docs = engine._authorize_doc_ids(
            master,
            {v[0] for v in scores.values()},
            allowed_collections=scope,
            case_id=case_id,
            input_sha=input_sha,
        )
        docs = {
            k: d
            for k, d in docs.items()
            if d["lane"] == "normative"
            and not d["case_id"]
            and (not cutoff or not d.get("doc_date") or str(d["doc_date"])[:10] <= cutoff)
        }
        if not docs:
            return []
        positions = {}
        for bid, did, page, start, end, sha in text.execute(
            """
            SELECT b.block_id,b.doc_id,b.page_no,b.line_start,b.line_end,m.sha256
            FROM document_blocks b JOIN document_text_meta m ON m.doc_id=b.doc_id
            WHERE b.block_id IN (SELECT value FROM json_each(?))""",
            (json.dumps(list(scores)),),
        ):
            if did in docs and scores[bid][0] == did and docs[did]["sha256"] == sha:
                positions[f"{did}:{page}:{start}:{end}"] = bid
        if not positions:
            return []
        picked = engine._materialize_blocks(
            text,
            list(positions.values()),
            docs,
            {k: s[1] for k, s in scores.items()},
            None,
            case_id,
        )
    result = []
    used = set()
    for topic in wanted:
        ranked = []
        for row in picked:
            bid = positions[row["chunk_id"]]
            if topic not in by_topic[bid] or row["chunk_id"] in used:
                continue
            score = rank(query, row["title"], row["quote"], topic)
            if score > 0:
                ranked.append((score + 0.25 * row["retrieval_score"], row))
        for _, row in sorted(ranked, key=lambda x: (-x[0], x[1]["chunk_id"]))[:2]:
            row["retrieval_metadata"]["topic_support"] = True
            row["retrieval_metadata"]["topic_label"] = topic.label
            used.add(row["chunk_id"])
            result.append(row)
    return result
