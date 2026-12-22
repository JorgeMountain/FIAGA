"""Ensayo opcional de redacción sobre normativa pública previamente revisada.

El ensayo local selecciona candidatos normativos recuperados, sin ofrecer al
modelo la rúbrica ni la atribución esperada. Las pruebas de latencia del RAG
se ejecutan por separado. Solo --generate invoca los motores configurados.
"""

import argparse
import json
import time
from pathlib import Path

from pqrs_claro.config import Settings
from pqrs_claro.draft_engine import OpenAIDraftEngine
from pqrs_claro.source_assessment import OpenAISourceAssessor
from scripts.check_retrieval_benchmark import digest, normalized


def public_packet(request, sources):
    # Eliminar contexto ajeno, metadatos de recuperación y rutas de procedencia.
    fields = (
        "id",
        "title",
        "label",
        "description",
        "case_id",
        "allowed_collection_ids",
        "request_requirements",
        "reference_date",
    )
    short = {k: request[k] for k in fields}
    chosen = []
    for row in sources:
        if (
            row["category"] not in {"institutional_norm", "national_norm"}
            or row["collection_id"] not in short["allowed_collection_ids"]
            or row.get("case_id")
            or row.get("origin_case_id")
            or row["validity"] == "superseded"
        ):
            continue
        chosen.append(
            {
                k: row.get(k)
                for k in (
                    "source_id",
                    "sha256",
                    "chunk_id",
                    "title",
                    "filename",
                    "category",
                    "collection_id",
                    "case_id",
                    "origin_case_id",
                    "validity",
                    "page",
                    "line_start",
                    "line_end",
                    "quote",
                    "location_kind",
                    "method",
                    "needs_review",
                    "version",
                )
            }
        )
    return short, chosen


def assess(req, candidates, config):
    assessor = OpenAISourceAssessor(config.api_key, config.model)
    draft = OpenAIDraftEngine(config.api_key, config.model)
    try:
        start = time.monotonic()
        finding = assessor.assess(req, candidates)
        if not finding["supports"]:
            return {
                "status": "no_supports",
                "finding": finding,
                "seconds": time.monotonic() - start,
            }
        plan = draft.plan(req, finding)
        text = draft.write(req, finding, plan)
        review = draft.check(req, finding, plan, text)
        return dict(
            finding=finding, plan=plan, draft=text, review=review, seconds=time.monotonic() - start
        )
    finally:
        assessor.close()
        draft.close()


def grounded(record, check):
    matches = set()
    for item in record["finding"]["supports"]:
        if (
            item["source_id"] in check["accepted_source_ids"]
            and normalized(check["quote"]) in normalized(item["quote"])
            and any(
                item["sha256"] == loc["sha256"]
                and item["page"] == loc["page"]
                and item["source_id"] == loc["source_id"]
                for loc in check["editions"]
            )
        ):
            matches.add(item["chunk_id"])
    return any(
        matches.intersection(p["cited_chunk_ids"])
        for p in record.get("draft", {}).get("paragraphs", [])
    )


def verify_record(record, request, candidates, check):
    """Comprobar también las citas secundarias y los borradores recuperados de disco."""
    if (
        record["point"] != request["id"]
        or check["request_id"] != request["id"]
        or record["inputs"] != digest([request, candidates])
        or record["source_match"] != grounded(record, check)
    ):
        raise ValueError("El borrador no corresponde al paquete y la referencia de prueba.")
    fields = ("source_id", "sha256", "collection_id", "page", "line_start", "line_end", "quote")
    by_id = {c["chunk_id"]: c for c in candidates}
    if len(by_id) != len(candidates):
        raise ValueError("Un pasaje está repetido en el paquete de prueba.")
    cited = set()
    for support in record["finding"]["supports"]:
        key = support["chunk_id"]
        if key not in by_id or any(support[f] != by_id[key][f] for f in fields):
            raise ValueError("La cita no coincide con el pasaje recuperado.")
        cited.add(key)
    for paragraph in record.get("draft", {}).get("paragraphs", []):
        if not set(paragraph["cited_chunk_ids"]) <= cited:
            raise ValueError("El párrafo incluye una cita ajena a los respaldos.")


def retrieve_norms(corpus, reference, output):
    """Mantener la lista de ediciones del ensayo independiente del artículo solicitado."""
    from pqrs_claro.corpus_vectors import preload_index
    from scripts.wave3_eval import packets

    samples = packets(reference.parent.parent)
    packet = next(p for p in samples if p.case["id"] == reference.name.split("-")[0])
    if packet.reference != json.loads(reference.read_text(encoding="utf-8-sig")):
        raise ValueError("El patrón no coincide con el del expediente de prueba.")
    allowed = {key for c in packet.reference["checks"] for key in c["accepted_source_ids"]}
    if preload_index(corpus, None) != "ready":
        raise ValueError("El índice de vectores no está listo.")
    results = []
    with packet.open(corpus) as index:
        for req in packet.requests:
            found = index.retrieve(req, limit=24)
            if index.diagnostics["vector_search"][req["id"]]["status"] != "ready":
                raise ValueError("Faltó el recorrido vectorial.")
            rows = [c for c in found if c["source_id"] in allowed]
            results.append(public_packet(req, rows))
    with output.open("x", encoding="utf8") as stream:
        json.dump(results, stream, ensure_ascii=False)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("candidates", type=Path)
    cli.add_argument("reference", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--generate", type=Path, help="Huellas de entradas públicas revisadas.")
    cli.add_argument("--point")
    cli.add_argument("--retrieve", type=Path, help="Generar el paquete local desde este corpus.")
    args = cli.parse_args()
    if args.retrieve:
        if args.generate:
            cli.error("Primero hay que revisar los fragmentos para la prueba con el modelo.")
        retrieve_norms(args.retrieve, args.reference, args.candidates)
    checks = {
        c["request_id"]: c
        for c in json.loads(args.reference.read_text(encoding="utf-8-sig"))["checks"]
    }
    approvals = (
        set(json.loads(args.generate.read_text(encoding="utf8"))) if args.generate else set()
    )
    for pair in json.loads(args.candidates.read_text(encoding="utf8")):
        req, rows = public_packet(*pair)
        point = req["id"]
        if args.point and point != args.point:
            continue
        key = digest([req, rows])
        print(point, len(rows), key, flush=True)
        if not args.generate:
            continue
        if not rows or key not in approvals:
            raise ValueError("Falta revisar el contenido público del ensayo.")
        config = Settings.load()
        args.output.mkdir(parents=True, exist_ok=True)
        path = args.output / (key + ".json")
        if not path.exists():
            record = assess(req, rows, config)
            record.update(
                point=point,
                inputs=key,
                model=config.model,
                source_match=grounded(record, checks[point]),
            )
            verify_record(record, req, rows, checks[point])
            with path.open("x", encoding="utf8") as file:
                json.dump(record, file, ensure_ascii=False)
        else:
            record = json.loads(path.read_text(encoding="utf8"))
            if record["model"] != config.model:
                raise ValueError("El borrador existente se preparó con otro modelo.")
            verify_record(record, req, rows, checks[point])
        print("Guardado", point, flush=True)


if __name__ == "__main__":
    main()
