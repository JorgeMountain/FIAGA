"""Regression tests for the PR-wide test selection."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.check_docs import check_file
from scripts.ci_scope import changed_paths, groups, main, plan, pr_scope, scope_for


@pytest.mark.parametrize(("paths", "expected"), [
    (["README.md", "docs/ENTREGA.md", "docs/medicion-ola8.json"], "docs"),
    (["docs/evaluaciones/corpus/medicion-ola8.json", "docs/medicion-ola8.json"], "docs"),
    ([".github/ISSUE_TEMPLATE/error.md", ".github/pull_request_template.md"], "docs"),
    ([".github/ISSUE_TEMPLATE/config.yml", "docs/README.md"], "full"),
    (["docs/evaluaciones/config.json"], "full"),
    (["docs/diagramas/fiaga-flujos.html", "docs/README.md"], "diagrams"),
    (["docs/diagramas/fiaga-pseudocodigo.txt"], "diagrams"),
    (["docs/diagramas/mapa nuevo.png"], "diagrams"),
    (["docs/README.md", "src/pqrs_claro/static/recorrido/fiaga.js"], "frontend"),
    (["docs/diagramas/mapa.html", "tests/check_diagram_pages_browser.py"], "frontend"),
    (["tests/browser/fixture.html", "tests/test_inbox.mjs"], "frontend"),
    (["src/pqrs_claro/source_graph.py", "docs/guia.md"], "rag"),
    (["src/pqrs_claro/preanalysis_engine.py", "tests/test_preanalysis.py"], "python"),
    (["src/pqrs_claro/config.py"], "full"),
    (["src/pqrs_claro/source_scope.py"], "full"),
    (["src/pqrs_claro/storage.py"], "full"),
    (["src/pqrs_claro/unknown.py"], "full"),
    (["src/pqrs_claro/preanalysis.py", "src/pqrs_claro/static/style.css"], "full"),
    (["scripts/ci_scope.py"], "full"),
    (["tests/conftest.py"], "full"),
    (["tests/test_ci_reuse.py"], "full"),
    ([".github/workflows/fiaga.yml"], "full"),
    (["docs/generate.py"], "full"),
    (["uv.lock"], "full"),
    (["desconocido"], "full"),
    ([], "full"),
])
def test_scope_for(paths, expected):
    assert scope_for(paths) == expected


def test_selective_runs_also_cover_the_isolated_profiles():
    rag = plan(["src/pqrs_claro/source_assessment.py"])["tests"]
    reading = plan(["src/pqrs_claro/preanalysis_engine.py"])["tests"]
    assert "tests/test_assessment_lab.py" in rag
    assert "tests/test_adaptive_assessment.py" in rag
    assert "tests/test_assessment_guard.py" in rag
    assert "tests/test_evidence_selection.py" in rag
    assert "tests/test_claim_grounding.py" in rag
    assert "tests/test_claim_attribution.py" in rag
    assert "tests/test_adaptive_preanalysis.py" in reading
    assert "tests/test_compare_ia_latency.py" in set(rag) & set(reading)


def test_full_includes_every_default_pytest_module_once_across_groups():
    suite = plan([])
    files = sorted(f.as_posix() for f in Path("tests").rglob("*.py")
                   if f.stem.startswith("test_") or f.stem.endswith("_test"))
    assert suite["tests"] == files and suite["frontend"]
    matrix = groups(files)
    assert len(matrix) == 4 and matrix == groups(list(reversed(files)))
    assert sorted(f for part in matrix for f in part["files"]) == files
    assert all(part["files"] for part in matrix)
    assert sum(part["semantic"] for part in matrix) == 1
    assert sum(part["ocr"] for part in matrix) == 1
    for part in matrix:
        assert part["ocr"] == ("tests/test_local_ocr.py" in part["files"])
        assert part["semantic"] == ("tests/test_source_semantic.py" in part["files"])
    assert len(groups(["tests/test_example.py"])) == 1
    assert not groups([])
    with pytest.raises(ValueError):
        groups(["tests/test_example.py"] * 2)


def test_rag_includes_citations_scope_direct_consumers_and_mixed_changes():
    result = plan(["src/pqrs_claro/source_graph.py", "src/pqrs_claro/management_times.py"])
    assert result["scope"] == "rag"
    assert set(result["tests"]) >= {
        "tests/test_source_passages.py", "tests/test_source_scope_revocation.py",
        "tests/test_evidence_contract.py", "tests/test_automatic_provenance.py",
        "tests/test_wave3_fields.py", "tests/test_wave8_links.py",
        "tests/test_management_times.py",
    }
    assert "tests/test_office_service_api.py" not in result["tests"]


def test_targeted_and_combined_checks_keep_the_other_lanes():
    docs = plan(["README.md"])
    assert not docs["frontend"] and not docs["diagrams"] and not docs["tests"]
    ui = plan(["src/pqrs_claro/static/recorrido/fiaga.js"])
    assert ui["frontend"] and not ui["diagrams"]
    assert "tests/test_recorrido_clean_checkout.py" in ui["tests"]
    assert "tests/test_unified_app.py" in ui["tests"]
    assert "tests/test_office_service_api.py" not in ui["tests"]
    py = plan(["src/pqrs_claro/gmail_content.py", "docs/diagramas/visor.html"])
    assert py["scope"] == "python" and py["diagrams"] and not py["frontend"]
    assert "tests/test_gmail.py" in py["tests"]
    assert "tests/test_office_service_api.py" not in py["tests"]


def test_removed_tests_and_shared_helpers_require_full_coverage():
    assert plan(["tests/test_removed_fixture.py"])["scope"] == "full"
    assert plan(["tests/test_draft_service_api.py"])["scope"] == "full"


def test_forced_full_does_not_require_pr_or_git(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["ci_scope.py", "--outputs", "--full"])
    monkeypatch.setattr(subprocess, "check_output", lambda *_: pytest.fail("Unexpected Git call"))
    main()
    outputs = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    assert outputs["scope"] == "full" and outputs["frontend"] == outputs["python"] == "true"
    assert len(json.loads(outputs["matrix"])["include"]) == 4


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
    (tmp_path / "README.md").write_text("staged")
    git("add", "README.md")
    (tmp_path / "docs" / "Guía nueva.md").write_text("otra")
    (tmp_path / "new.py").write_text("untracked")
    assert changed_paths("HEAD", "HEAD", local=True) == {
        "README.md", "docs/Guía nueva.md", "new.py",
    }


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
