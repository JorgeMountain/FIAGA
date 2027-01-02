"""Seleccionar comprobaciones a partir de la diferencia completa del PR."""

import argparse
import json
import os
import re
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

# Pesos relativos estimados en una ejecución de Windows. Mantener cada módulo
# en un solo proceso y distribuir primero los más caros. No son plazos límite.
WEIGHTS = {
    "office_service_api": 481, "source_service_api": 223, "review_service_api": 139,
    "draft_service_api": 92, "preparation": 68, "office_annexes": 66,
    "initial_review": 57, "fiaga_flow": 54, "external_connectors": 49,
    "source_index_reuse": 49, "approval_reuse": 48, "office_workspace": 40,
    "information_requests": 39, "source_scope_revocation": 37, "failed_source_retry": 37,
    "review_answer_coverage": 36, "review_answer_details": 33, "unified_fiaga_integration": 33,
    "evidence_upload": 33, "verification_reuse_service": 27, "predraft_preparation": 26,
    "gmail": 25, "local_ocr": 25, "live_pqrs": 24, "incremental_checkpoints": 21,
}


def groups(files):
    """Hasta cuatro equipos independientes. Cada ruta se ejecuta una sola vez."""
    if not files:
        return []
    weights = {p: WEIGHTS.get(Path(p).stem.removeprefix("test_"), 3) for p in files}
    count = min(4, len(weights), 1 + (sum(weights.values()) - 1) // 180)
    buckets = [[] for _ in range(count)]
    load = [0] * count
    for path in sorted(weights, key=lambda p: (-weights[p], p)):
        index = load.index(min(load))
        load[index] += weights[path]
        buckets[index].append(path)
    if sorted(p for bucket in buckets for p in bucket) != sorted(files):
        raise ValueError("El reparto debe cubrir exactamente las pruebas elegidas.")
    return [dict(id=i, files=sorted(bucket),
                 semantic="tests/test_source_semantic.py" in bucket,
                 ocr="tests/test_local_ocr.py" in bucket)
            for i, bucket in enumerate(buckets, 1)]


# Solo se acotan módulos con controles de integración identificados. Las rutas
# compartidas de permisos, almacenamiento, modelos y API quedan en la suite completa.
RAG = set("""
administrative_search article_context assessment_guard directed_search document_links
field_review field_routing initial_coverage
independent_support evidence_selection claim_grounding claim_attribution claim_origins dossier_map
dossier_conflicts
reading_budget retrieval_documental retrieval_generation retrieval_local retrieval_normative
retrieval_query retrieval_tabular semantic_preparation source_assessment source_context
source_documents source_graph source_passages source_retrieval source_search source_search_audit
source_semantic source_sufficiency source_uncertainties unified_retriever unified_vector_candidates
""".split())
RAG_TESTS = """
*retrieval* rag_* source_* semantic_* unified_* *citation* *coverage* *scope*
administrative_search directed_* reading_continuity
*provenance* *validity* *requirement* independent_support compact_assessment evidence_*
automatic_secop secop_lookup tabular_* document_* application_scope_regressions
request_trace* request_intent* specific_pending wave8_budget live_trace
assessment_* adaptive_assessment
compare_ia_latency latency_evidence claim_grounding claim_attribution claim_origins
draft_engine review_engine review_service_api dossier_*
"""
UI_TESTS = "recorrido_* unified_app unified_startup workspace_routes"
AREAS = {
    "preanalysis preanalysis_engine":
        "preanalysis* adaptive_preanalysis initial_review identification_response_form "
        "fiaga_flow compare_ia_latency latency_evidence",
    "annex_formats annex_intent":
        "*annex* office_clean_output evidence_upload pool_drafts",
    "management_times periods": "management* *period* *temporal*",
    "draft_claim_checks draft_repair":
        "draft_* review_engine requirement_check_repair claim_grounding claim_attribution "
        "claim_origins",
    "answer_coverage": "*answer* *coverage* review_engine draft_engine",
    "office_renderer office_structure office_templates":
        "office_* signature_delivery_separation recorrido_office",
    "gmail_content": "gmail",
    "petition_classification classification_questions":
        "*classification* initial_review intake_* jev_*",
    "sap_text sap_tables sap_citations sap_review sap_treasury":
        "sap_* *financial* *provenance* tabular_*",
    "secop_context secop_classifier secop_export secop_listing secop_partial secop_review":
        "*secop* external_connectors *annex* evidence_partial",
    "tabular_answers tabular_engine tabular_export tabular_report":
        "*tabular* *annex* unified_retriever *provenance*",
}
MODULE_TESTS = {module: tests for names, tests in AREAS.items() for module in names.split()}


def file_scope(name):
    path = PurePosixPath(name)
    suffix = path.suffix.lower()
    if not path.parts or path.is_absolute() or ".." in path.parts:
        return "full"
    if path.parts[0] == "docs":
        if suffix in {".html", ".png", ".svg", ".jpg", ".jpeg", ".webp"}:
            return "diagrams"
        if suffix == ".txt":
            return "diagrams" if path.parts[:2] == ("docs", "diagramas") else "docs"
        if suffix in {".md", ".rst"} or path.match("medicion-*.json"):
            return "docs"
    if suffix in {".md", ".rst"} and (
        len(path.parts) == 1
        or path.name == "README.md"
        or path.parent.as_posix() == "tests/browser"
        or path.parent.as_posix() == ".github/ISSUE_TEMPLATE"
        or name == ".github/pull_request_template.md"
    ):
        return "docs"
    if (path.parts[:3] == ("src", "pqrs_claro", "static")
            and suffix in {".js", ".mjs", ".css", ".html", ".json", ".svg", ".png",
                           ".jpg", ".jpeg", ".woff2", ".webp", ".ico"}):
        return "frontend"
    if (name == "scripts/check_review_approval.mjs"
            or (path.parent.as_posix() == "tests" and (
                suffix == ".mjs" or path.match("check_*_browser.py")))
            or path.parts[:2] == ("tests", "browser")):
        return "frontend"
    if path.parent.as_posix() == "src/pqrs_claro" and suffix == ".py":
        if path.stem in RAG:
            return "rag"
        if path.stem in MODULE_TESTS:
            return "python"
    if (path.parent.as_posix() == "tests" and path.match("test_*.py")
            and not path.name.startswith("test_ci_")):
        return "python"
    return "full"


def scope_for(paths):
    scopes = {file_scope(name) for name in paths}
    if not scopes or "full" in scopes:
        return "full"
    if "frontend" in scopes:
        return "full" if scopes & {"rag", "python"} else "frontend"
    for kind in ("rag", "python", "diagrams"):
        if kind in scopes:
            return kind
    return "docs"


def _paths(*args):
    return [os.fsdecode(p) for p in subprocess.check_output(["git", *args]).split(b"\0") if p]


def changed_paths(base, head, *, local=False):
    try:
        diff = ("diff", "--name-only", "--no-renames", "-z")
        paths = set(_paths(*diff, f"{base}...{head}", "--"))
        if local:
            paths.update(_paths(*diff, "HEAD", "--"))
            paths.update(_paths("ls-files", "--others", "--exclude-standard", "-z"))
        return paths
    except (subprocess.CalledProcessError, OSError):
        print("No se pudo comparar el PR. Se ejecutarán todas las pruebas.", file=sys.stderr)
        return set()


def pr_scope(base, head):
    return scope_for(changed_paths(base, head))


def _suite():
    return sorted(p.as_posix() for p in Path("tests").rglob("*.py")
                  if p.is_file() and (p.match("test_*.py") or p.match("*_test.py")))


def _selection(paths, scope, suite):
    if scope == "full":
        return suite, True
    browser = scope == "frontend"
    patterns = set()
    explicit = set()
    modules = set()
    for name in paths:
        kind = file_scope(name)
        if kind == "frontend":
            patterns.update(UI_TESTS.split())
        if kind not in {"rag", "python"}:
            continue
        if not Path(name).is_file():
            return suite, True  # baja o cambio de nombre, incluidas pruebas retiradas
        if name.startswith("tests/"):
            explicit.add(name)
        else:
            module = Path(name).stem
            modules.add(module)
            patterns.update((RAG_TESTS if kind == "rag" else MODULE_TESTS[module]).split())
    if explicit or modules:
        # Las pruebas también proveen fixtures y dobles a otras suites y a Chrome.
        shared = {Path(name).stem for name in explicit}
        references = re.compile(r"\b(?:" + "|".join(map(re.escape, shared | modules)) + r")\b")
        for path in Path("tests").rglob("*.py"):
            text = path.read_text(encoding="utf-8-sig")
            hits = set(references.findall(text))
            if hits & (shared - {path.stem}):
                return suite, True
            # Incluye importaciones, monkeypatch y nombres en cadenas de pruebas.
            if hits & modules:
                if path.match("check_*_browser.py"):
                    browser = True
                explicit.add(path.as_posix())
    selected = [name for name in suite if name in explicit or any(
        fnmatchcase(Path(name).stem.removeprefix("test_"), pat) for pat in patterns)]
    return selected, browser


def plan(paths):
    paths = set(paths)
    scope = scope_for(paths)
    suite = _suite()
    if not suite:
        raise ValueError("No se encontraron pruebas Python.")
    selected, frontend = _selection(paths, scope, suite)
    if scope not in {"docs", "diagrams"} and (not selected or selected == suite):
        scope, selected, frontend = "full", suite, True
    return dict(scope=scope, tests=selected, frontend=frontend,
                diagrams=not frontend and any(file_scope(n) == "diagrams" for n in paths))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", nargs="?")
    parser.add_argument("head", nargs="?")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--outputs", action="store_true")
    args = parser.parse_args()
    if not args.full and (not args.base or (not args.head and not args.local)):
        parser.error("Indica la base y la revisión, o usa --full.")
    paths = set() if args.full else changed_paths(args.base, args.head or "HEAD", local=args.local)
    result = plan(paths)
    if args.local:
        print(json.dumps(result))
        return
    print("scope=" + result["scope"])
    if args.outputs:
        for key in ("frontend", "diagrams"):
            print(f"{key}={str(result[key]).lower()}")
        matrix = groups(result["tests"])
        print("python=" + str(bool(matrix)).lower())
        print("matrix=" + json.dumps({"include": matrix}, ensure_ascii=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
