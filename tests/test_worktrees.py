from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from whyline import worktrees


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    (root / "a.txt").write_text("a")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-m", "init")
    return root


def test_make_creates_worktree_on_new_branch(repo, tmp_path):
    path = worktrees.make(repo, "brainstorm", "My Idea!! ")
    assert path == tmp_path / "home" / ".whyline" / "worktrees" / "proj" / "brainstorm-my-idea"
    assert (path / "a.txt").exists()
    assert _git(path, "rev-parse", "--abbrev-ref", "HEAD").strip() == "brainstorm/my-idea"


def test_default_branch_worktree_finds_root_other_worktree_or_none(repo):
    assert worktrees.default_branch_worktree(repo).resolve() == repo.resolve()
    work = worktrees.make(repo, "plan", "x")
    _git(repo, "checkout", "-b", "side")
    assert worktrees.default_branch_worktree(work) is None
    _git(repo, "checkout", "main")
    assert worktrees.default_branch_worktree(work).resolve() == repo.resolve()


def test_name_is_limited_and_kind_checked(repo):
    path = worktrees.make(repo, "plan", "x" * 100)
    assert path.name == "plan-" + "x" * 40
    with pytest.raises(worktrees.WorktreeError):
        worktrees.make(repo, "other", "x")


def test_repeated_name_gets_suffix(repo):
    first = worktrees.make(repo, "plan", "same")
    second = worktrees.make(repo, "plan", "same")
    third = worktrees.make(repo, "plan", "same")
    assert [first.name, second.name, third.name] == [
        "plan-same",
        "plan-same-2",
        "plan-same-3",
    ]


def test_repeated_max_length_name_stays_within_cap(repo):
    first = worktrees.make(repo, "plan", "x" * 40)
    second = worktrees.make(repo, "plan", "x" * 40)
    assert first.name == "plan-" + "x" * 40
    assert second.name == "plan-" + "x" * 38 + "-2"
    assert len(second.name) - len("plan-") == 40


def test_list_all(repo):
    a = worktrees.make(repo, "brainstorm", "one")
    b = worktrees.make(repo, "plan", "two")
    found = {w.path.resolve(): w for w in worktrees.list_all(repo)}
    assert set(found) == {a.resolve(), b.resolve()}
    w = found[b.resolve()]
    assert (w.branch, w.kind, w.exists) == ("plan/two", "plan", True)


def test_remove(repo):
    path = worktrees.make(repo, "brainstorm", "gone")
    worktrees.remove(repo, path)
    assert not path.exists()
    assert worktrees.list_all(repo) == []


def test_remove_refuses_dirty(repo):
    path = worktrees.make(repo, "brainstorm", "dirty")
    (path / "new.txt").write_text("x")
    with pytest.raises(worktrees.WorktreeError, match="uncommitted"):
        worktrees.remove(repo, path)
    assert path.exists()


def test_remove_prunes_missing_folder(repo):
    path = worktrees.make(repo, "brainstorm", "lost")
    shutil.rmtree(path)
    listed = worktrees.list_all(repo)
    assert [w.exists for w in listed] == [False]
    worktrees.remove(repo, path)
    assert worktrees.list_all(repo) == []


@pytest.fixture
def repo_with_origin(repo, tmp_path):
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-u", "origin", "main")
    return repo, origin


def test_relay_make_starts_from_origin_main_when_local_behind(repo_with_origin, tmp_path):
    repo, origin = repo_with_origin
    other = tmp_path / "other"
    _git(tmp_path, "clone", str(origin), str(other))
    _git(other, "config", "user.email", "t@example.com")
    _git(other, "config", "user.name", "t")
    (other / "b.txt").write_text("from-origin")
    _git(other, "add", "b.txt")
    _git(other, "commit", "-m", "advance origin")
    _git(other, "push", "origin", "main")

    _git(repo, "fetch", "origin")
    assert not (repo / "b.txt").exists()

    path = worktrees.make(repo, "relay", "My Plan!!", base="origin/main")
    assert path == tmp_path / "home" / ".whyline" / "worktrees" / "proj" / "relay-my-plan"
    assert _git(path, "rev-parse", "--abbrev-ref", "HEAD").strip() == "relay/my-plan"
    assert (path / "b.txt").read_text() == "from-origin"


def test_for_plan_finds_existing_relay_worktree(repo_with_origin):
    repo, _ = repo_with_origin
    worktrees.make(repo, "plan", "alpha")
    assert worktrees.for_plan(repo, "alpha") is None

    path = worktrees.make(repo, "relay", "alpha", base="origin/main")
    found = worktrees.for_plan(repo, "alpha")
    assert found is not None
    assert found.path.resolve() == path.resolve()
    assert (found.branch, found.kind, found.exists) == ("relay/alpha", "relay", True)
    assert worktrees.for_plan(repo, "beta") is None


def test_relay_clash_gets_suffix(repo_with_origin):
    repo, _ = repo_with_origin
    first = worktrees.make(repo, "relay", "dup", base="origin/main")
    second = worktrees.make(repo, "relay", "dup", base="origin/main")
    assert [first.name, second.name] == ["relay-dup", "relay-dup-2"]
    assert _git(second, "rev-parse", "--abbrev-ref", "HEAD").strip() == "relay/dup-2"


def test_branch_merged_before_and_after_merge(repo_with_origin):
    repo, _ = repo_with_origin
    path = worktrees.make(repo, "relay", "feat", base="origin/main")
    (path / "feat.txt").write_text("new")
    _git(path, "add", "feat.txt")
    _git(path, "commit", "-m", "feat work")

    assert worktrees.branch_merged(repo, "relay/feat", "main") is False

    _git(repo, "merge", "--no-ff", "relay/feat", "-m", "merge feat")
    _git(repo, "push", "origin", "main")

    assert worktrees.branch_merged(repo, "relay/feat", "main") is True
