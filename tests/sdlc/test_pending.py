from __future__ import annotations

import subprocess

import pytest

from whyline.sdlc import backlog, docset, evidence, pending

ROLES = {"writer": "claude"}


def _git(root, *args):
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "T")
    (tmp_path / "app.py").write_text("v1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def _dirty(root):
    return _git(root, "status", "--porcelain", "--untracked-files=all").split("\n")[:-1]


def test_backlog_is_committed_and_nothing_else(repo):
    assert pending.commit(repo) is False
    backlog.add(repo, title="Export", outcome="CSV")
    (repo / "app.py").write_text("mine\n", encoding="utf-8")
    assert pending.commit(repo) is True
    assert _dirty(repo) == [" M app.py"]
    assert pending.commit(repo) is False


def test_a_set_being_written_keeps_its_drafts_uncommitted(repo):
    made = docset.create(repo, "Login", "small", "human", roles=ROLES)
    folder = evidence.folder(repo, made.slug)
    folder.mkdir(parents=True)
    (folder / "results.json").write_text("{}\n", encoding="utf-8")
    assert pending.commit(repo) is True
    left = _dirty(repo)
    assert left and not any("evidence" in line for line in left)


def test_a_built_set_is_committed_with_its_reopened_plan(repo):
    made = docset.create(repo, "Login", "small", "human", roles=ROLES)
    (repo / "plans").mkdir(exist_ok=True)
    plan = repo / "plans" / f"{made.slug}.plan.md"
    plan.write_text("- [x] T-1: a\n", encoding="utf-8")
    docset.add_version(repo, made, "build-record", "# Build record\n", author="claude", note="v1")
    docset.approve(repo, made, "build-record", approver="me")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "built")
    plan.write_text("- [ ] T-1: a\n", encoding="utf-8")
    assert pending.commit(repo) is True
    assert _dirty(repo) == []


def test_not_a_repository_is_left_alone(tmp_path):
    backlog.add(tmp_path, title="Export", outcome="CSV")
    assert pending.commit(tmp_path) is False
