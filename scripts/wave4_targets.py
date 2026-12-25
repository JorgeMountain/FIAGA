"""Reproduce las claves del piloto a partir de la medición y sus constancias locales."""

import argparse
import hashlib
import json
from pathlib import Path

from pqrs_claro.corpus_bridge import UnifiedCorpusBridge
from pqrs_claro.corpus_vectors import index_signature
from pqrs_claro.sap_review import _SAP, review
from pqrs_claro.tabular_report import build_report
from pqrs_claro.unified_retriever import UnifiedRetriever


def unique(entries):
    return sorted({value for value in entries if value})


def make_targets(corpus, baseline, previous):
    records = json.loads((baseline / "local.json").read_text(encoding="utf-8"))
    if records["vector"]["generation"] != index_signature(corpus)["generation"]:
        raise ValueError("El corpus no corresponde al ensayo de origen.")
    drafts = json.loads(
        (baseline / "privado/borradores-con-archivo.json").read_text(encoding="utf8")
    )
    scopes = records["scenarios"]["with_archive"]["points"]
    allowed = scopes[0]["scope"]
    if "archivo-z-general" not in allowed or any(p["scope"] != allowed for p in scopes):
        raise ValueError("El ensayo debe incluir el mismo alcance de Archivo general.")
    scope = dict(case_id="pilot_4", allowed_collection_ids=allowed, input_sha=None)
    inventories = {
        hashlib.sha256(path.read_bytes()).hexdigest(): path
        for path in (previous / "local/library").glob("*/secop-inventory.json")
    }
    plans = [
        next(s["tabular_query"]["plan"] for s in draft["sources"] if s.get("tabular_query"))
        for draft in drafts.values()
    ]
    rows = []
    for plan in plans:
        payload = inventories[plan["inventory_sha256"]].read_bytes()
        if hashlib.sha256(payload).hexdigest() != plan["inventory_sha256"]:
            raise ValueError("La constancia cambió durante la lectura.")
        rows.extend(json.loads(payload)["rows"])
    plan = plans[0]
    payload = inventories[plan["inventory_sha256"]].read_bytes()
    with UnifiedRetriever(corpus) as engine:
        report = build_report(engine, plan, scope, payload)
    audit = {}
    stats, _, proof = review(
        UnifiedCorpusBridge(corpus), scope, report, payload, plan["inventory_sha256"], audit=audit
    )
    if not stats or not audit.get("paths"):
        raise ValueError("No se verificó el cruce de proyectos.")
    return dict(
        payment=unique(
            v for _, e, _, _ in audit["entries"] for k, v in e.refs if k == "payment_doc"
        ),
        sap=unique(v for _, e, _, _ in audit["entries"] for k, v in e.refs if k in _SAP),
        receipt=unique(e.receipt for _, e, _, _ in proof),
        project=unique(link.ref[1] for link in audit["paths"]),
        contract=unique(entry.get("referencia_del_contrato") for entry in rows),
        secop=unique(entry.get("id_contrato") for entry in rows),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("corpus", "baseline", "previous", "output"):
        cli.add_argument("--" + arg, type=Path, required=True)
    opt = cli.parse_args()
    out = opt.output.resolve()
    if any(out.is_relative_to(p.resolve()) for p in [opt.corpus, opt.baseline, opt.previous]):
        cli.error("Guarde el resultado en una carpeta privada independiente.")
    result = make_targets(opt.corpus, opt.baseline, opt.previous)
    out.parent.mkdir(exist_ok=True, parents=True)
    with out.open("x", encoding="utf8") as f:
        json.dump(result, f)
    print({k: len(v) for k, v in result.items()})
