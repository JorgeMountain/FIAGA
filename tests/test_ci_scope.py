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


def test_missing_git_selects_full_suite(monkeypatch):
    def unavailable(*args):
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "check_output", unavailable)
    assert pr_scope("base", "head") == "full"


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


def test_markdown_fragments_and_repeated_headings(tmp_path):
    guide = tmp_path / "README.md"
    guide.write_text(
        "# Guía de uso\n## Guía de uso\n[Otra](#gu%C3%ADa-de-uso-1)\n"
        "[Destino](otra.md#1-cómo-empezar)\n", encoding="utf-8",
    )
    dest = tmp_path / "otra.md"
    dest.write_text("## 1. ¿Cómo empezar?", encoding="utf-8")
    check_file(guide, tmp_path)
    dest.write_text("~~~text\n## 1. ¿Cómo empezar?\n~~~\n", encoding="utf-8")
    with pytest.raises(ValueError, match="ancla"):
        check_file(guide, tmp_path)


def test_only_versioned_targets_with_exact_spelling(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    guide = folder / "README.md"
    (tmp_path / "Guia.md").write_text("# Inicio")
    tracked = {"docs", "docs/README.md", "Guia.md"}
    guide.write_text("[Inicio](../Guia.md) [Carpeta](/docs/)")
    check_file(guide, tmp_path / "docs" / "..", tracked)
    guide.write_text("[Inicio](../guia.md)")
    with pytest.raises(ValueError, match="enlace local"):
        check_file(guide, tmp_path, tracked)
    guide.write_text("[Local](../Guia.md)")
    with pytest.raises(ValueError, match="enlace local"):
        check_file(guide, tmp_path, tracked - {"Guia.md"})


def test_viewer_markdown_paths(tmp_path):
    viewer = tmp_path / "viewer.html"
    viewer.write_text("<script>const files = 'a.py @README.md @docs/rag/guia.md'</script>")
    (tmp_path / "README.md").write_text("# FIAGA")
    with pytest.raises(ValueError, match="guia.md"):
        check_file(viewer, tmp_path)
    (tmp_path / "docs/rag").mkdir(parents=True)
    (tmp_path / "docs/rag/guia.md").write_text("# RAG")
    check_file(viewer, tmp_path)
