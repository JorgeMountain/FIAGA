"""Eventos, árbol de Git y API de Actions simulados. Sin red ni datos privados."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import ci_reuse as ci

REPO = "owner/fiaga"
BASE, HEAD, MERGE, OLD = (digit * 40 for digit in "abcd")
TREE = b"100644 blob f\tapp.py\x00100644 blob a\tdocs/Guia.md\x00"


@pytest.fixture
def sample(monkeypatch):
    event = dict(number=9, action="synchronize", pull_request={
        "base": {"repo": {"full_name": REPO}, "sha": BASE},
        "head": {"repo": {"full_name": REPO}, "sha": HEAD},
    })
    for key, value in {"EVENT_PATH": "event.json", "SHA": MERGE, "RUN_ID": "52",
                       "REPOSITORY": REPO, "TOKEN": "test-only"}.items():
        monkeypatch.setenv("GITHUB_" + key, value)
    path = SimpleNamespace(read_text=lambda **k: json.dumps(event))
    monkeypatch.setattr(ci, "Path", lambda _: path)
    git = dict(show=f"{BASE} {HEAD}".encode(), **{"ls-tree": TREE},
               diff=b"docs/Guia.md\x00")
    monkeypatch.setattr(ci, "_git", lambda command, *args: git[command])
    previous = dict(id=51, event="pull_request", path=".github/workflows/fiaga.yml",
                    status="completed", conclusion="success", head_sha=OLD,
                    repository={"full_name": REPO}, head_repository={"full_name": REPO},
                    pull_requests=[{"number": 9, "base": {"sha": BASE}}])
    key = ci.fingerprint(REPO, 9, BASE, HEAD, MERGE)
    job = dict(status="completed", conclusion="success", name=f"FIAGA verificada {key}")
    get = Mock(side_effect=[{"workflow_runs": [previous]}, {"jobs": [job]}])
    monkeypatch.setattr(ci, "_get", get)
    return event, git, previous, job, get


def output(capsys):
    ci.main()
    captured = capsys.readouterr()
    assert "test-only" not in captured.out + captured.err
    return dict(line.split("=", 1) for line in captured.out.splitlines())


def test_reuses_proof_for_internal_pr_only_after_markdown_change(sample, capsys):
    _, git, _, job, api = sample
    git["ls-tree"] = TREE.replace(b"blob a", b"blob b")
    assert output(capsys) == {"fingerprint": job["name"].split()[-1], "reused": "true"}
    assert api.call_count == 2


@pytest.mark.parametrize("target,changes", [
    ("git", {"show": b"unexpected parents"}),
    ("git", {"ls-tree": b""}),
    ("git", {"ls-tree": TREE.replace(b"blob f", b"blob c")}),
    ("git", {"ls-tree": TREE.replace(b"100644 blob a", b"120000 blob a")}),
    ("git", {"diff": b""}),
    ("git", {"diff": b"app.py\x00README.md\x00"}),
    ("git", {"diff": b"tests/fixtures/input.md\x00"}),
    ("run", {"pull_requests": [{"number": 9, "base": {"sha": OLD}}]}),
    ("run", {"pull_requests": [{"number": 8, "base": {"sha": BASE}}]}),
    ("run", {"path": ".github/workflows/other.yml"}),
    ("run", {"event": "schedule"}),
    ("run", {"id": 52}),
    ("run", {"head_repository": {"full_name": "other/fiaga"}}),
    ("run", {"conclusion": "failure"}),
    ("run", {"conclusion": "cancelled"}),
    ("job", {"name": "FIAGA verificada 123"}),
    ("job", {"conclusion": "skipped"}),
])
def test_never_reuse_without_evidence(sample, target, changes, capsys):
    _, git, previous, job, _ = sample
    {"git": git, "run": previous, "job": job}[target].update(changes)
    assert output(capsys)["reused"] == "false"


def test_fork_never_uses_token(sample, capsys):
    event, _, _, _, api = sample
    event["pull_request"]["head"]["repo"]["full_name"] = "other/fiaga"
    assert output(capsys) == {"reused": "false", "fingerprint": ""}
    api.assert_not_called()


def test_unavailable_api_or_missing_token_falls_back_safely(sample, capsys, monkeypatch):
    *_, api = sample
    api.side_effect = OSError("test-only")
    assert output(capsys)["reused"] == "false"
    monkeypatch.delenv("GITHUB_TOKEN")
    assert output(capsys)["reused"] == "false"
    assert api.call_count == 1


def test_second_markdown_update_requires_original_marker(sample, capsys):
    _, _, previous, job, api = sample
    original = dict(previous, id=50, head_sha="e" * 40)
    api.side_effect = [
        {"workflow_runs": [previous, original]},
        {"jobs": [dict(job, conclusion="skipped")]},
        {"jobs": [job]},
    ]
    assert output(capsys)["reused"] == "true"
    assert api.call_count == 3


def test_initial_run_records_key_without_lookup(sample, capsys):
    event, _, _, job, get = sample
    event["action"] = "opened"
    assert output(capsys) == {"fingerprint": job["name"].split()[-1], "reused": "false"}
    get.assert_not_called()
