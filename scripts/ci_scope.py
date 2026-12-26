"""Choose the smallest safe test suite from every path in the PR diff."""

import os
import subprocess
import sys
from pathlib import PurePosixPath


def file_scope(name):
    path = PurePosixPath(name)
    suffix = path.suffix.lower()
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
    return "full"


def scope_for(paths):
    scopes = {file_scope(name) for name in paths}
    if not scopes or "full" in scopes:
        return "full"
    return "diagrams" if "diagrams" in scopes else "docs"


def pr_scope(base, head):
    # Use the common ancestor, not the latest commit. Keep both sides of renames.
    try:
        output = subprocess.check_output([
            "git", "diff", "--name-only", "--no-renames", "-z", f"{base}...{head}", "--",
        ])
    except (subprocess.CalledProcessError, OSError):
        print("No se pudo comparar el PR. Se ejecutarán todas las pruebas.", file=sys.stderr)
        return "full"
    return scope_for([os.fsdecode(name) for name in output.split(b"\0") if name])


if __name__ == "__main__":
    print(f"scope={pr_scope(sys.argv[1], sys.argv[2])}")
