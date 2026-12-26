"""Reutilizar una verificación real del mismo PR tras cambios exclusivamente de Markdown."""

import hashlib
import json
import os
import re
import subprocess
import sys
from http.client import HTTPException, HTTPSConnection
from pathlib import Path

from scripts.ci_scope import file_scope


def _get(path, token):
    # Host fijo. No seguir redirecciones ni registrar token o respuesta.
    connection = HTTPSConnection("api.github.com", timeout=5)
    try:
        connection.request("GET", path, headers={
            "User-Agent": "fiaga-ci", "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        })
        response = connection.getresponse()
        if response.status != 200:
            raise OSError("No se pudo consultar Actions.")
        return json.load(response)
    finally:
        connection.close()


def _markdown(name):
    return name.lower().endswith(".md") and file_scope(name) == "docs"


def _git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def fingerprint(repo, number, base, head, merge):
    """Incluir rutas, modos, objetos y la base del árbol de integración de Actions."""
    if not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (base, head, merge)):
        raise ValueError("Revisión inválida.")
    if _git("show", "-s", "--format=%P", merge).decode().split() != [base, head]:
        raise ValueError("El árbol de integración no corresponde al evento.")
    digest = hashlib.sha256(f"fiaga-v1:{repo}:{number}:{base}\0".encode())
    tree = _git("ls-tree", "-rz", merge)
    if not tree.endswith(b"\0"):
        raise ValueError("Árbol incompleto.")
    for record in tree[:-1].split(b"\0"):
        meta, path = record.split(b"\t", 1)
        if meta.startswith(b"100644 blob ") and _markdown(os.fsdecode(path)):
            continue
        digest.update(record + b"\0")
    return digest.hexdigest()


def verified(repo, number, base, head, run_id, key, token):
    api = f"/repos/{repo}/actions"
    runs = _get(f"{api}/workflows/fiaga.yml/runs?event=pull_request&per_page=30", token)
    remaining = 3
    for run in runs["workflow_runs"]:
        if (run["id"] >= run_id or run["event"] != "pull_request"
                or run["path"] != ".github/workflows/fiaga.yml"
                or run["repository"]["full_name"] != repo
                or not run["head_repository"] or run["head_repository"]["full_name"] != repo
                or not any(pr["number"] == number and pr["base"]["sha"] == base
                           for pr in run["pull_requests"])):
            continue
        previous = run["head_sha"]
        if not re.fullmatch("[0-9a-f]{40}", previous):
            return False
        diff = _git("diff", "--name-only", "--no-renames", "-z", previous, head, "--")
        if not diff.endswith(b"\0") or not all(
                _markdown(os.fsdecode(name)) for name in diff[:-1].split(b"\0")):
            return False
        if run["status"] != "completed" or run["conclusion"] != "success":
            return False
        jobs = _get(f"{api}/runs/{run['id']}/jobs?filter=latest&per_page=100", token)
        if any(job["name"] == f"FIAGA verificada {key}" and job["status"] == "completed"
               and job["conclusion"] == "success" for job in jobs["jobs"]):
            return True
        # Una ejecución que reutilizó resultados no tiene una constancia propia.
        remaining -= 1
        if not remaining:
            break
    return False


def main():
    key, reused = "", False
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf8"))
        repo = os.environ["GITHUB_REPOSITORY"]
        number, pr = event["number"], event["pull_request"]
        if (event["action"] in {"opened", "synchronize", "reopened"}
                and pr["base"]["repo"]["full_name"] == pr["head"]["repo"]["full_name"] == repo):
            base, head = pr["base"]["sha"], pr["head"]["sha"]
            key = fingerprint(repo, number, base, head, os.environ["GITHUB_SHA"])
            if event["action"] == "synchronize" and os.environ.get("GITHUB_TOKEN"):
                reused = verified(repo, number, base, head, int(os.environ["GITHUB_RUN_ID"]),
                                  key, os.environ["GITHUB_TOKEN"])
    except (OSError, HTTPException, subprocess.SubprocessError, LookupError, TypeError, ValueError):
        print("No hay evidencia verificable. Se ejecutará el plan del PR.", file=sys.stderr)
    print(f"fingerprint={key}")
    print(f"reused={str(reused).lower()}")


if __name__ == "__main__":
    main()
