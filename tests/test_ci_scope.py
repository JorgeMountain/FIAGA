"""Regression tests for the PR-wide test selection."""

import subprocess

import pytest

from scripts.check_docs import check_file
from scripts.ci_scope import pr_scope, scope_for


@pytest.mark.parametrize(("paths", "expected"), [
    (["README.md", "docs/ENTREGA.md", "docs/medicion-ola8.json"], "docs"),
    (["docs/evaluaciones/corpus/medicion-ola8.json", "docs/medicion-ola8.json"], "docs"),
    ([".github/ISSUE_TEMPLATE/error.md", ".github/pull_request_template.md"], "docs"),
    ([".github/ISSUE_TEMPLATE/config.yml", "docs/README.md"], "full"),
    (["docs/evaluaciones/config.json"], "full"),
    (["docs/diagramas/fiaga-flujos.html", "docs/README.md"], "diagrams"),
    (["docs/diagramas/fiaga-pseudocodigo.txt"], "diagrams"),
    (["docs/diagramas/mapa nuevo.png"], "diagrams"),
    (["docs/README.md", "src/pqrs_claro/static/recorrido/fiaga.js"], "full"),
    (["docs/diagramas/mapa.html", "tests/check_diagram_pages_browser.py"], "full"),
    ([".github/workflows/fiaga.yml"], "full"),
    (["docs/generate.py"], "full"),
    (["uv.lock"], "full"),
    (["desconocido"], "full"),
    ([], "full"),
])
def test_scope_for(paths, expected):
    assert scope_for(paths) == expected


def test_pr_scope_uses_whole_branch_and_includes_removed_code(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            text=True,
        ).strip()

    git("init", "-q")
    (tmp_path / "app.py").write_text("print(1)")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    git("mv", "app.py", "README.md")
    git("commit", "-qm", "rename")
    renamed = git("rev-parse", "HEAD")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "Guía nueva.md").write_text("texto")
    git("add", ".")
    git("commit", "-qm", "docs")
    assert pr_scope(renamed, "HEAD") == "docs"
    assert pr_scope(base, "HEAD") == "full"
    assert pr_scope("nonexistent", "HEAD") == "full"


def test_markdown_local_links(tmp_path):
    guide = tmp_path / "README.md"
    guide.write_text("[Guía](guia.md#inicio)\n[Web](https://example.org/)", encoding="utf-8")
    with pytest.raises(ValueError, match="enlace local"):
        check_file(guide, tmp_path.resolve())
    (tmp_path / "guia.md").write_text("# Inicio")
    check_file(guide, tmp_path.resolve())
