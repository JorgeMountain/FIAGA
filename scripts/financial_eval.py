"""Repite localmente los puntos 33 y 34 de R01 antes y después de recuperar soportes.

Ejecutar con python -m scripts.financial_eval primero con --stage initial y en otro
proceso con --stage local, usando los mismos argumentos. Comparar con --baseline
en la segunda etapa. Ambas corridas usan el modelo ya descargado. En la carpeta
privado se conservan las respuestas, las fuentes y los anexos con datos reales.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from statistics import median
from unittest.mock import patch

from pqrs_claro.matrix_fields import additional_breakdown, coverage, paragraphs_from_coverage
from scripts import replay_contract_tables as replay
from scripts import wave3_eval as wave

PROTOCOL = "fiaga-financiero-p33-p34-v1"
POINTS = ("33", "34")
REPEATS = 3


def write(path, obj):
    with path.open("x", encoding="utf-8") as target:
        json.dump(obj, target, indent=2, ensure_ascii=False)


def _version():
    src = Path(inspect.getfile(wave.UnifiedRetriever)).parent
    hashes = {
        m.relative_to(src).as_posix(): hashlib.sha256(m.read_bytes()).hexdigest()
        for m in src.rglob("*.py")
    }
    for m in (Path(replay.__file__), Path(wave.__file__)):
        hashes[m.name] = hashlib.sha256(m.read_bytes()).hexdigest()
    return hashes


def sample(pilot):
    (packet,) = (p for p in wave.packets(pilot) if p.group == "piloto" and p.case["id"] == "R01")
    points = {r["id"]: r for r in packet.requests}
    if len(set(packet.scope)) != 14 or any("P" + k not in points for k in POINTS):
        raise ValueError("Se necesitan las 14 colecciones del piloto y los dos puntos de R01.")
    return packet, points


def _financial_ids(corpus):
    uri = (corpus / "corpus_master.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        query = "SELECT doc_id FROM documents WHERE doc_family='financial_extract'"
        return frozenset(row[0] for row in db.execute(query))


def _extracts(found, ids):
    rows = [item for item in found if item["source_id"] in ids]
    if any(not c.get("needs_review") or c["collection_id"] != "archivo-z-general" for c in rows):
        raise ValueError("El extracto necesita revisión y su colección financiera autorizada.")
    return {"passages": len(rows), "documents": len({c["source_id"] for c in rows})}


def _sap_generation(corpus):
    path = corpus / "sap_links.sqlite"
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns


def _sap_signature(corpus, generation):
    # El índice auxiliar no altera la generación vectorial. Leerlo al final evita
    # calentar su caché antes de medir el cruce con el inventario.
    _control(generation, _sap_generation(corpus))
    if generation is None:
        return None
    with (corpus / "sap_links.sqlite").open("rb") as handle:
        sha = hashlib.file_digest(handle, "sha256").hexdigest()
    _control(generation, _sap_generation(corpus))
    return {"sha256": sha, "bytes": generation[1]}


def _first(packet, engine, req, ids):
    start = time.perf_counter()
    found = engine.retrieve(req, limit=24)
    elapsed = replay._elapsed(start)
    vec = engine.diagnostics.get("vector_search", {}).get(req["id"], {})
    if vec.get("status") != "ready":
        raise ValueError("Falta el índice vectorial en la recuperación inicial.")
    return dict(
        **wave._score(packet, req, found),
        elapsed=elapsed,
        vec_ms=vec["ms"],
        scored=vec["scored"],
        extracts=_extracts(found, ids),
    )


def initial(corpus, pilot):
    packet, points = sample(pilot)
    signature = wave.index_signature(corpus)
    ids = _financial_ids(corpus)
    output = dict(
        protocol=PROTOCOL,
        started=datetime.now().isoformat(),
        code=_version(),
        financial_documents=len(ids),
        vector=signature,
        cutoff=packet.reference["cutoff"],
        scope=packet.scope,
        case_hash=wave.digest(packet.case["sha256"]),
        points={},
    )
    t = time.perf_counter()
    if signature["status"] != "ready" or wave.preload_index(corpus, None) != "ready":
        raise ValueError("La evaluación requiere el índice vectorial vigente.")
    output["preload_ms"] = replay._elapsed(t)
    rows = {k: [] for k in POINTS}
    for _ in range(REPEATS):
        with packet.open(corpus) as engine:
            for k in POINTS:
                row = _first(packet, engine, points["P" + k], ids)
                rows[k].append(row)
                print("R01", k, row["ranks"], row["elapsed"], flush=True)
    for k, runs in rows.items():
        output["points"][k] = dict(
            median_ms=median(row["elapsed"] for row in runs),
            stable=len({row["result_hash"] for row in runs}) == 1,
            runs=runs,
        )
    if wave.index_signature(corpus) != signature:
        raise ValueError("El índice cambió durante la medición.")
    output["finished"] = datetime.now().isoformat()
    return output


def _search(engine, query, req, original):
    result = engine.retrieve(
        query,
        limit=24,
        case_id=req["case_id"],
        allowed_collection_ids=req["allowed_collection_ids"],
        reference_date=req["reference_date"],
        input_sha=original,
        use_ai_planner=False,
        use_ai_reranker=False,
    )
    if result.diagnostics.get("vector_search", {}).get("status") != "ready":
        raise ValueError("Se necesita búsqueda híbrida en los dos recorridos.")
    return list(result.candidates)


def _summary(rows, request, omitted, ids):
    return {
        **replay._diagnose(rows, request, omitted),
        "extracts": _extracts(rows, ids),
        "hash": wave.digest([c["chunk_id"] for c in rows]),
    }


def _same_source(before, after):
    if before == after:
        return True
    prior = before.get("tabular_query") or {}
    current = (after or {}).get("tabular_query") or {}
    if (
        prior.get("purpose") != "detail"
        or "coverage_3b" in prior
        or "coverage_3b" not in current
        or not isinstance(current["coverage_3b"], dict)
    ):
        return False
    unchanged = {k: v for k, v in current.items() if k != "coverage_3b"}
    return (
        current["coverage_3b"].get("period_rows") == prior["summary"]["totals"]["count"]
        and dict(after, tabular_query=unchanged) == before
    )


def _preserved(before, after):
    """Conservar también el orden y las citas de cada párrafo previo."""
    old = {s["chunk_id"]: s for s in before["sources"]}
    new = {s["chunk_id"]: s for s in after["sources"]}
    if (
        len(new) != len(after["sources"])
        or [cid for cid in new if cid in old] != list(old)
        or any(not _same_source(row, new.get(cid)) for cid, row in old.items())
        or before["gaps"] != after["gaps"]
    ):
        raise ValueError("Se modificó una fuente o un pendiente del control.")
    previous = before["paragraphs"]
    matched = 0
    additions = set()
    matrix_texts = {
        (cid, text)
        for cid, source in new.items()
        if (trace := source.get("tabular_query")) and trace.get("purpose") == "detail"
        for text in paragraphs_from_coverage(trace.get("coverage_3b"))
    }
    matrix_texts.update(
        (cid, text)
        for cid, source in new.items()
        if (trace := source.get("tabular_query")) and (text := additional_breakdown(trace))
    )
    for p in after["paragraphs"]:
        if matched < len(previous) and previous[matched] == p:
            matched += 1
            continue
        ids = p["cited_chunk_ids"]
        if len(ids) == 1 and (ids[0], p["text"]) in matrix_texts:
            matrix_texts.remove((ids[0], p["text"]))
            continue
        if (
            not p["text"].strip()
            or len(ids) != len(set(ids))
            or not set(ids) <= new.keys()
            or not set(ids) - old.keys()
        ):
            raise ValueError("El párrafo adicional necesita una cita nueva y verificable.")
        additions.update(set(ids) - old.keys())
    if (
        matched != len(previous)
        or additions != new.keys() - old.keys()
        or after["answer"] != "\n\n".join(p["text"] for p in after["paragraphs"]).strip()
    ):
        raise ValueError("El borrador no conserva los párrafos y las citas previas.")
    return dict(
        paragraphs_preserved=matched,
        paragraphs_added=len(after["paragraphs"]) - matched,
        citations_preserved=len(old),
        citations_added=len(additions),
    )


def _verify_matrix(library, case_id, drafts):
    for draft in drafts.values():
        for source in draft["sources"]:
            trace = source.get("tabular_query") or {}
            if "coverage_3b" not in trace:
                continue
            report = replay.report_for_attachment(library, case_id, source)
            expected = coverage(report)
            if expected != trace["coverage_3b"]:
                raise ValueError("Los recuentos no corresponden a las filas admitidas.")
            cited = [
                p["text"]
                for p in draft["paragraphs"]
                if p["cited_chunk_ids"] == [source["chunk_id"]]
            ]
            if any(cited.count(text) != 1 for text in paragraphs_from_coverage(expected)):
                raise ValueError("Falta una cita de los recuentos o se ha repetido.")


def _between_scopes(before, after):
    """El límite de soportes puede cambiar la selección de expedientes al ampliar permisos.

    No se usa para comparar versiones. Cada alcance conserva su propio control anterior.
    """
    current = {s["chunk_id"] for s in after["sources"]}
    omitted = {
        s["chunk_id"]
        for s in before["sources"]
        if s.get("dossier_citation") and s["chunk_id"] not in current
    }
    if omitted:
        before = {
            **before,
            "sources": [s for s in before["sources"] if s["chunk_id"] not in omitted],
            "paragraphs": [
                p for p in before["paragraphs"] if omitted.isdisjoint(p["cited_chunk_ids"])
            ],
        }
    return {**_preserved(before, after), "omitted_dossier_citations": len(omitted)}


def _run(library, engine, req, raw, control, original, copy, receipt, ids):
    start = time.perf_counter()
    first = _search(engine, req["description"], req, original)
    first_ms = replay._elapsed(start)
    prepared = replay.FieldPreparation(library, replay._FrozenSecop(), receipt, original)
    feedback = prepared.preview(req, raw)
    query = replay.followup_query(req, raw, feedback=feedback)
    if not feedback.get("matrix") or not feedback.get("verified_secop") or not query:
        raise ValueError("Falta el análisis tabular, SECOP congelado o la consulta dirigida.")
    next_start = time.perf_counter()
    second = _search(engine, query, req, original)
    directed_ms = replay._elapsed(next_start)
    admitted = prepared.filter_followup(req, feedback, second)
    # Los candidatos no se usan para declarar pagos. Se reservan para lectura posterior.
    finished = prepared.finish(req, raw)
    elapsed_ms = replay._elapsed(start)
    if any(c not in second for c in admitted):
        raise ValueError("El filtro agregó candidatos ajenos a la recuperación.")
    replay._supports(req, finished)
    data = replay._source_result(finished)
    base = replay._source_result({**control, "field_review": feedback})
    if (
        finished.get("field_review") != feedback
        or finished.get("tabular_result") != control["tabular_result"]
        or {**data, "sources": base["sources"]} != base
    ):
        raise ValueError("El recorrido cambió las fuentes o el resultado tabular de control.")
    draft = replay._draft_result(req, finished, replay._secop_partial_state(req, finished))
    private = {"sources": data["sources"], **draft}
    prior = replay._draft_result(req, control, replay._secop_partial_state(req, control))
    check = _between_scopes if "archivo-z-general" in req["allowed_collection_ids"] else _preserved
    check({"sources": base["sources"], **prior}, private)
    omitted = {original, copy}
    timing = {
        "first_ms": first_ms,
        "directed_ms": directed_ms,
        "local_ms": elapsed_ms,
        "first": _summary(first, req, omitted, ids),
        "directed": _summary(second, req, omitted, ids),
        "admitted": _summary(admitted, req, omitted, ids),
        "inputs": wave.digest([req, original, copy, receipt, raw, query]),
        "review_hash": wave.digest(feedback),
        "sap_review": feedback["matrix"].get("sap_review"),
    }
    return timing, private, feedback


def _probe(
    drafts, ids, library, engine, request, raw_finding, control, input_sha, copy_sha, receipt
):
    n = len(request["allowed_collection_ids"])
    if n not in (6, 7) or ("archivo-z-general" in request["allowed_collection_ids"]) != (n == 7):
        raise ValueError("Ámbito de ensayo inesperado.")
    label = request["label"]
    runs = []
    for _ in range(REPEATS):
        row, draft, feedback = _run(
            library, engine, request, raw_finding, control, input_sha, copy_sha, receipt, ids
        )
        if draft != drafts.setdefault(n, {}).setdefault(label, draft):
            raise ValueError("Las citas o el borrador cambiaron entre repeticiones.")
        runs.append(row)
    if len({r["inputs"] for r in runs}) != 1:
        raise ValueError("Las consultas difieren entre repeticiones.")
    values = {k: median(r[k] for r in runs) for k in ("first_ms", "directed_ms", "local_ms")}
    print("Local", n, label, values, flush=True)
    return dict(
        point=label,
        inputs=runs[0]["inputs"],
        runs=runs,
        summary=values,
        scope=sorted(request["allowed_collection_ids"]),
        matrix=feedback["matrix"],
        fields=feedback["fields"],
        verified_secop=feedback["verified_secop"],
        citations=len(draft["sources"]),
        gaps=len(draft["gaps"]),
        answer_hash=wave.digest(draft["answer"]),
        gaps_hash=wave.digest(draft["gaps"]),
        sources_hash=wave.digest(draft["sources"]),
        draft_hash=wave.digest(draft),
        stable=all(
            len({r[k]["hash"] for r in runs}) == 1 for k in ("first", "directed", "admitted")
        ),
        review_stable=len({r["review_hash"] for r in runs}) == 1,
    )


def _verify_extra(bridge, request, draft):
    extra = [
        s
        for s in draft["sources"]
        if s["source_id"].startswith("doc_") and not s.get("tabular_query")
    ]
    if not extra:
        return 0
    _, chunks = bridge.resolve_selected(
        [s["source_id"] for s in extra],
        request["case_id"],
        request["allowed_collection_ids"],
        chunk_ids=[s["chunk_id"] for s in extra],
        verify_sha=True,
    )
    verified = {c["chunk_id"]: c for c in chunks}
    for source in extra:
        resolved = verified.get(source["chunk_id"], {})
        if any(
            not source.get(k) or source[k] != resolved.get(k)
            for k in ("sha256", "quote", "source_id")
        ):
            raise ValueError("La cita adicional no coincide con la fuente autorizada.")
        detail = source.get("sap_citation")
        if detail is not None and (
            source.get("needs_review")
            or resolved.get("needs_review")
            or hashlib.sha256(resolved["quote"].encode()).hexdigest() != detail.get("literal")
        ):
            raise ValueError("La cita SAP no es apta o no conserva su pasaje literal.")
        dossier = source.get("dossier_citation")
        if dossier is not None and (
            not dossier.get("field")
            or not dossier.get("kind")
            or source.get("needs_review")
            or resolved.get("needs_review")
            or hashlib.sha256(resolved["quote"].encode()).hexdigest() != dossier.get("literal")
            or any(
                source.get(k) is None or source[k] != resolved.get(k)
                for k in ("page", "line_start", "line_end")
            )
        ):
            raise ValueError("La cita de expediente perdió su ubicación o su literal.")
    return len(extra)


def _archive_artifacts(library, case_id, previous, drafts):
    rows = [
        {**r, **drafts[r["label"]]}
        for r in replay.read(previous / "result.json")["requests"]
        if r["label"] in POINTS
    ]
    _control(len(rows), len(POINTS))
    plan = replay.plan_annexes(library, case_id, rows, flow="pool")
    hashes = {}
    for entry in plan.select(plan.defaults):
        payload = plan.read(entry["source_id"])
        sha = hashlib.sha256(payload).hexdigest()
        _control(sha, entry["sha256"])
        hashes[wave.digest(entry["filename"])] = sha
    return hashes


def local(corpus, pilot, previous, output):

    if replay.Settings.load().resolved_corpus_dir.resolve() != corpus.resolve():
        raise ValueError("El corpus efectivo y el solicitado son distintos.")
    dest = output / "privado"
    drafts = {}
    code = _version()
    signature = wave.index_signature(corpus)
    ids = _financial_ids(corpus)
    sap_generation = _sap_generation(corpus)
    started = datetime.now().isoformat()
    archive = {}
    requests = {}

    def probe(library, engine, request, *args):
        point = _probe(drafts, ids, library, engine, request, *args)
        n = len(request["allowed_collection_ids"])
        label = request["label"]
        draft = drafts[n][label]
        requests[n, label] = request
        if n == 7:
            point["scope_check"] = _between_scopes(drafts[6][label], draft)
            if label == POINTS[-1]:
                for variant in drafts.values():
                    _verify_matrix(library, request["case_id"], variant)
                archive.update(_archive_artifacts(library, request["case_id"], previous, drafts[7]))
        return point

    # Se conserva la copia temporal, el cotejo de SECOP y la emisión real de anexos.
    with (
        patch.object(replay, "_field_probe", probe),
        patch.object(replay, "print", lambda *args, **kwargs: None, create=True),
    ):
        replay.replay(previous, pilot / "piloto", dest, review_archive=True)
    if signature != wave.index_signature(corpus):
        raise ValueError("El índice cambió durante la medición.")
    local_result = replay.read(dest / "revision-campos.json")
    result = replay.read(dest / "resultado.json")
    # Reabrir los originales tras todas las consultas para no calentar las siguientes.
    bridge = replay.UnifiedCorpusBridge(corpus)
    for scenario in local_result["scenarios"].values():
        n = scenario["collections"]
        for point in scenario["points"]:
            label = point["point"]
            point["extra_verified"] = _verify_extra(bridge, requests[n, label], drafts[n][label])
    if any(tuple(drafts[n]) != POINTS for n in (6, 7)) or any(
        drafts[6][r["point"]][k] != r[k] for r in result["results"] for k in ("answer", "gaps")
    ):
        raise ValueError("La salida de control no coincide.")
    write(dest / "borradores.json", drafts[6])
    write(dest / "borradores-con-archivo.json", drafts[7])
    return dict(
        protocol=PROTOCOL,
        started=started,
        finished=datetime.now().isoformat(),
        vector=signature,
        financial_documents=len(ids),
        code=code,
        artifacts=_artifacts(dest, result),
        archive_artifacts=archive,
        sap_index=_sap_signature(corpus, sap_generation),
        **local_result,
    )


def _artifacts(dest, result):
    artifacts = {}
    for name, expected in result["artifacts"].items():
        path = dest / Path(name).name
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("El anexo emitido no coincide con su huella.")
        artifacts[wave.digest(name)] = expected
    return artifacts


def _delta(old, new):
    return dict(before_ms=old, after_ms=new, change_pct=round(100 * (new / old - 1), 2))


def _control(previous, current):
    if previous != current:
        raise ValueError("Cambió el piloto, la consulta, el ámbito, las constancias o el modelo.")


def _verify_draft(draft, point):
    sources = {row["chunk_id"] for row in draft["sources"]}
    paragraphs = draft["paragraphs"]
    if (
        not sources
        or not paragraphs
        or not all(
            p["cited_chunk_ids"] and set(p["cited_chunk_ids"]) <= sources for p in paragraphs
        )
    ):
        raise ValueError("Algún párrafo no tiene citas rastreables.")
    if wave.digest(draft) != point["draft_hash"]:
        raise ValueError("Cambió el borrador o su evidencia.")


def _load(folder):
    first = replay.read(folder / "inicial.json")
    full = replay.read(folder / "local.json")
    _control(first["vector"], full["vector"])
    _control(first.get("financial_documents"), full.get("financial_documents"))
    for measurement in first, full:
        _control(PROTOCOL, measurement["protocol"])
    _control(set(first["points"]), set(POINTS))
    _control(set(full["scenarios"]), {"linked", "with_archive"})
    private = folder / "privado"
    drafts = replay.read(private / "borradores.json")
    result = replay.read(private / "resultado.json")
    _control(_artifacts(private, result), full["artifacts"])
    _control(tuple(r["point"] for r in result["results"]), POINTS)
    full["control"] = {}
    for row in result["results"]:
        label = row["point"]
        for key in ("answer", "gaps"):
            _control(drafts[label][key], row[key])
        full["control"][label] = {key: wave.digest(value) for key, value in row.items()}
    # La versión previa guardaba un solo archivo y exigía la misma huella en los
    # dos alcances. También se verifica esa igualdad al cargar mediciones antiguas.
    archive = (
        replay.read(private / "borradores-con-archivo.json")
        if "archive_artifacts" in full
        else drafts
    )
    full["drafts"] = {"linked": drafts, "with_archive": archive}
    for name, scenario in full["scenarios"].items():
        for point in scenario["points"]:
            draft = full["drafts"][name][point["point"]]
            _verify_draft(draft, point)
            for key in ("answer", "sources", "gaps"):
                _control(wave.digest(draft[key]), point[key + "_hash"])
    return first, full


def _changed(a, b):
    return sorted(k for k in a.keys() | b.keys() if k not in a or k not in b or a[k] != b[k])


def _ranked(a, b):
    for runs in a["runs"], b["runs"]:
        _control(len(runs), REPEATS)
        _control(len({r["signature"] for r in runs}), 1)
    _control(a["runs"][0]["signature"], b["runs"][0]["signature"])
    return {
        **_delta(a["median_ms"], b["median_ms"]),
        "ranks_before": [r["ranks"] for r in a["runs"]],
        "ranks_after": [r["ranks"] for r in b["runs"]],
        "extracts_before": [r.get("extracts") for r in a["runs"]],
        "extracts_after": [r.get("extracts") for r in b["runs"]],
        "lists_changed": sum(
            x["result_hash"] != y["result_hash"] for x, y in zip(a["runs"], b["runs"], strict=True)
        ),
        "stable": a["stable"] and b["stable"],
    }


def _field_changes(a, b):
    """Separar presencia en la matriz, candidatos de búsqueda y estado de revisión."""
    keys = ("state", "reported_rows", "rows", "columns", "candidate_passages")

    def measures(entry):
        return {k: entry[k] for k in keys if k in entry}

    return {
        field: {
            "before": measures(a.get(field, {})),
            "after": measures(b.get(field, {})),
            "changed": _changed(a.get(field, {}), b.get(field, {})),
        }
        for field in sorted(a.keys() | b.keys())
    }


def _field_evidence(draft):
    """Contar solo soportes vinculados a un campo y citados en algún párrafo."""
    cited = {cid for p in draft["paragraphs"] for cid in p["cited_chunk_ids"]}
    matrix = {}
    fields = {}
    for source in draft["sources"]:
        if source["chunk_id"] not in cited:
            continue
        counts = (source.get("tabular_query") or {}).get("coverage_3b")
        if counts is not None:
            matrix = counts
        evidence = source.get("dossier_citation")
        if not evidence:
            continue
        if not source.get("source_id", "").startswith("doc_") or source.get("tabular_query"):
            raise ValueError("La cita por campo no pertenece a un documento verificado.")
        row = fields.setdefault(
            evidence["field"], dict(documents=set(), passages=set(), kinds=set())
        )
        row["documents"].add(source["sha256"])
        row["passages"].add(source["chunk_id"])
        row["kinds"].add(evidence["kind"])
    return dict(
        coverage_3b=matrix,
        dossier={
            name: dict(
                documents=len(row["documents"]),
                passages=len(row["passages"]),
                kinds=sorted(row["kinds"]),
            )
            for name, row in fields.items()
        },
    )


def _paired(a, b):
    for point in a, b:
        _control(len(point["runs"]), REPEATS)
        _control({r["inputs"] for r in point["runs"]}, {point["inputs"]})
    for key in ("point", "scope", "inputs"):
        _control(a[key], b[key])
    values = ("answer_hash", "sources_hash", "draft_hash", "gaps_hash", "fields", "matrix")
    before, after = a["matrix"], b["matrix"]
    return dict(
        point=a["point"],
        changes=[k for k in values if a[k] != b[k]],
        fields=_field_changes(a["fields"], b["fields"]),
        matrix_changes={
            k: {"before": before.get(k), "after": after.get(k)} for k in _changed(before, after)
        },
        sap_before=before.get("sap_review"),
        sap_after=after.get("sap_review"),
        review_stable_before=a.get("review_stable"),
        review_stable_after=b.get("review_stable"),
        stable=a["stable"] and b["stable"],
        timing={k: _delta(a["summary"][k], b["summary"][k]) for k in a["summary"]},
        passages={
            k: {
                "counts_before": [r[k]["passages"] for r in a["runs"]],
                "counts_after": [r[k]["passages"] for r in b["runs"]],
                "extracts_before": [r[k].get("extracts") for r in a["runs"]],
                "extracts_after": [r[k].get("extracts") for r in b["runs"]],
                "lists_changed": sum(
                    x[k]["hash"] != y[k]["hash"] for x, y in zip(a["runs"], b["runs"], strict=True)
                ),
            }
            for k in ("first", "directed", "admitted")
        },
    )


def compare(previous, current):
    a, old = _load(previous)
    b, new = _load(current)
    _control(a["vector"]["model"], b["vector"]["model"])
    for key in ("scope", "case_hash", "cutoff"):
        _control(a[key], b[key])
    result = dict(
        protocol=PROTOCOL,
        index_before=a["vector"],
        index_after=b["vector"],
        same_index=a["vector"] == b["vector"],
        sap_index_before=old.get("sap_index"),
        sap_index_after=new.get("sap_index"),
        financial_documents_before=a.get("financial_documents"),
        financial_documents_after=b.get("financial_documents"),
        code_changed=sorted(
            set(_changed(a["code"], b["code"]) + _changed(old["code"], new["code"]))
        ),
        artifacts_changed=_changed(old["artifacts"], new["artifacts"]),
        archive_artifacts_changed=_changed(
            old.get("archive_artifacts", old["artifacts"]),
            new.get("archive_artifacts", new["artifacts"]),
        ),
        control_changed={k: _changed(old["control"][k], new["control"][k]) for k in POINTS},
        initial={k: _ranked(a["points"][k], b["points"][k]) for k in POINTS},
        scenarios={},
    )
    for scope, expected in (("linked", 6), ("with_archive", 7)):
        before, after = (v["scenarios"][scope] for v in (old, new))
        for item in before, after:
            _control(item["collections"], expected)
            _control(tuple(p["point"] for p in item["points"]), POINTS)
        comparisons = []
        for x, y in zip(before["points"], after["points"], strict=True):
            label = x["point"]
            change = _paired(x, y)
            change["draft_control"] = _preserved(
                old["drafts"][scope][label], new["drafts"][scope][label]
            )
            change["field_evidence_before"] = _field_evidence(old["drafts"][scope][label])
            change["field_evidence_after"] = _field_evidence(new["drafts"][scope][label])
            comparisons.append(change)
        result["scenarios"][scope] = comparisons
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--pilot", type=Path, default=Path("output/qa/rag-vectorial"))
    cli.add_argument("--previous", type=Path, required=True, help="Copia del ensayo SECOP de R01")
    cli.add_argument("--corpus", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True, help="Directorio privado nuevo")
    cli.add_argument("--baseline", type=Path, help="Directorio de una ejecución anterior")
    cli.add_argument("--stage", choices=("initial", "local"), required=True)
    args = cli.parse_args()
    if any(
        args.output.resolve().is_relative_to(source.resolve())
        for source in (args.corpus, args.previous, args.pilot)
    ):
        cli.error("Elige un directorio nuevo fuera de los insumos y del índice.")
    os.environ["PQRS_CLARO_CORPUS_DIR"] = str(args.corpus.resolve())
    os.environ["HF_HUB_OFFLINE"] = "1"
    if args.stage == "initial":
        args.output.mkdir(parents=True)
        write(args.output / "inicial.json", initial(args.corpus, args.pilot))
        return
    first = replay.read(args.output / "inicial.json")
    _control(first["vector"], wave.index_signature(args.corpus))
    packet, points = sample(args.pilot)
    for label in POINTS:
        _control(
            packet.signature(points["P" + label]), first["points"][label]["runs"][0]["signature"]
        )
    write(args.output / "local.json", local(args.corpus, args.pilot, args.previous, args.output))
    _load(args.output)
    if args.baseline:
        write(args.output / "comparacion.json", compare(args.baseline, args.output))


if __name__ == "__main__":
    main()
